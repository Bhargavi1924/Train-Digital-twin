"""Streams the recorded readings to the MQTT broker as if they were live.

Every sensor has its own topic and every reading is its own message. Timestamps and values are
sent exactly as recorded. The speed can be changed while running through `CONTROL_TOPIC`.
"""

import array
import json
import logging
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable

import numpy as np
import pandas as pd
from paho.mqtt.client import MQTT_ERR_NO_CONN, MQTT_ERR_SUCCESS

from ..config import REPLAY_SPEED_MAX, REPLAY_SPEED_MIN
from ..dataset import EPOCH_COLUMN, TIMESTAMP_COLUMN, publish_mask
from ..messaging import (
    CONTROL_TOPIC,
    INIT_TOPIC,
    QOS,
    SENSOR_QOS,
    STATUS_TOPIC,
    encode_reading,
    sensor_topic,
)
from ..sensors import SENSORS
from ..timeutil import format_utc
from .schedule import Schedule

STATUS_EVERY_S = 1.0
# Backpressure: at most about CHECKPOINT_EVERY * MAX_CHECKPOINTS readings may be waiting to be sent.
CHECKPOINT_EVERY = 1000
MAX_CHECKPOINTS = 10
PUBLISH_TIMEOUT_S = 60.0

log = logging.getLogger(__name__)


def lag_stats(lag_s) -> dict:
    """Lateness against the schedule, in milliseconds."""
    if len(lag_s) == 0:
        return {"mean": 0.0, "p95": 0.0, "max": 0.0}
    ms = np.asarray(lag_s) * 1000.0
    return {
        "mean": round(float(ms.mean()), 3),
        "p95": round(float(np.percentile(ms, 95)), 3),
        "max": round(float(ms.max()), 3),
    }


def valid_speed(speed: object) -> bool:
    return (
        isinstance(speed, int | float)
        and not isinstance(speed, bool)
        and REPLAY_SPEED_MIN <= speed <= REPLAY_SPEED_MAX
    )


class Replayer:
    def __init__(
        self,
        client,
        frame: pd.DataFrame,
        speed: float,
        initial: dict,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        if not valid_speed(speed):
            raise ValueError(f"speed must be {REPLAY_SPEED_MIN:g}..{REPLAY_SPEED_MAX:g}: {speed}")
        self.client = client
        self.speed = float(speed)
        self.initial = initial
        self.clock = clock
        self.run_id = uuid.uuid4().hex[:8]
        self.t = frame[EPOCH_COLUMN].to_numpy()
        self.timestamps = frame[TIMESTAMP_COLUMN].to_numpy(dtype=object)
        self.values = frame[[s.column for s in SENSORS]].to_numpy(dtype=object)
        self.mask = publish_mask(frame)
        self.topics = [sensor_topic(s.name) for s in SENSORS]
        self.counts = [0] * len(SENSORS)
        self.lag = array.array("d")
        self.state = "waiting"
        self.data_t = float(self.t[0])
        self._schedule: Schedule | None = None
        self._requested: float | None = None
        self._wake = threading.Event()
        self._checkpoints: deque = deque()
        self._since_checkpoint = 0

    # ---- control (called from the MQTT thread) --------------------------------------------
    def on_control(self, client, userdata, message) -> None:
        try:
            command = json.loads(message.payload)
            if command.get("cmd") != "set_speed" or not valid_speed(command.get("speed")):
                log.warning("rejected control message: %s", command)
                return
        except (ValueError, AttributeError):
            log.warning("unreadable control message: %r", message.payload)
            return
        self.request_speed(command["speed"])

    def request_speed(self, speed: float) -> None:
        self._requested = float(speed)
        self._wake.set()

    # ---- publishing -------------------------------------------------------------------------
    def publish_status(self, **extra):
        status = {
            "run": self.run_id,
            "state": self.state,
            "speed": self.speed,
            "start": float(self.t[0]),
            "end": float(self.t[-1]),
            "data_t": self.data_t,
            "sent_total": sum(self.counts),
            **extra,
        }
        return self.client.publish(STATUS_TOPIC, json.dumps(status), qos=QOS, retain=True)

    def _apply_requested_speed(self) -> None:
        speed, self._requested = self._requested, None
        if speed is None or speed == self.speed:
            return
        log.info("speed %gx -> %gx", self.speed, speed)
        self.speed = speed
        if self._schedule:
            self._schedule.set_speed(speed, self.clock())
        self.publish_status(lag_ms=lag_stats(self.lag[-5000:]))

    def _wait_until(self, deadline: Callable[[], float]) -> float:
        """Sleep until `deadline()`, reacting to speed changes. Returns the current time."""
        while True:
            if self._requested is not None:
                self._apply_requested_speed()
            now = self.clock()
            delay = deadline() - now
            if delay <= 0:
                return now
            self._wake.wait(delay)
            self._wake.clear()

    def run(self, startup_delay: float = 0.0) -> None:
        self.client.publish(
            INIT_TOPIC,
            json.dumps({"run": self.run_id, **self.initial}),
            qos=QOS,
            retain=True,
        )
        self.publish_status()
        log.info(
            "%d rows, %s - %s UTC at %gx; starting in %.0f s",
            len(self.t),
            format_utc(self.t[0]),
            format_utc(self.t[-1]),
            self.speed,
            startup_delay,
        )
        start_at = self.clock() + startup_delay
        self._wait_until(lambda: start_at)

        self.state = "running"
        self._schedule = Schedule(self.clock(), float(self.t[0]), self.speed)
        self.publish_status()
        last_status = self.clock()
        for i, t in enumerate(self.t):
            now = self._wait_until(lambda t=t: self._schedule.target(t))
            self.lag.append(now - self._schedule.target(t))
            self.data_t = float(t)
            self._publish_row(i)
            if now - last_status >= STATUS_EVERY_S:
                last_status = now
                self.publish_status(lag_ms=lag_stats(self.lag[-5000:]))
        self._finish()

    def _publish_row(self, i: int) -> None:
        timestamp = self.timestamps[i]
        row = self.values[i]
        for j in np.flatnonzero(self.mask[i]):
            self.counts[j] += 1
            payload = encode_reading(timestamp, row[j], self.counts[j])
            self._track(self.client.publish(self.topics[j], payload, qos=SENSOR_QOS))

    def _track(self, info) -> None:
        """Fail loudly if a reading cannot be queued, and wait when the broker falls behind."""
        if info.rc != MQTT_ERR_SUCCESS and info.rc != MQTT_ERR_NO_CONN:
            raise RuntimeError(f"could not publish a reading: MQTT error {info.rc}")
        self._since_checkpoint += 1
        if self._since_checkpoint < CHECKPOINT_EVERY:
            return
        self._since_checkpoint = 0
        self._checkpoints.append(info)
        if len(self._checkpoints) > MAX_CHECKPOINTS:
            self._checkpoints.popleft().wait_for_publish(PUBLISH_TIMEOUT_S)

    def _finish(self) -> None:
        self.state = "finished"
        final = lag_stats(self.lag)
        sent = dict(zip(self.topics, self.counts, strict=True))
        status = {"sent": sent, "lag_ms": final}
        # wait until the broker has acknowledged everything, the final status last
        self.publish_status(**status).wait_for_publish(PUBLISH_TIMEOUT_S)
        log.info(
            "finished: %d messages, lateness mean %s ms, p95 %s ms, max %s ms",
            sum(self.counts),
            final["mean"],
            final["p95"],
            final["max"],
        )

    def subscribe_control(self) -> None:
        self.client.message_callback_add(CONTROL_TOPIC, self.on_control)
        self.client.on_connect = lambda client, *args: client.subscribe(CONTROL_TOPIC, qos=QOS)
