"""Streams the recorded readings to the MQTT broker as if they were live.

Every sensor has its own topic and every reading is its own message. Timestamps and values are
sent exactly as recorded. While running, the replay obeys commands on `CONTROL_TOPIC`:

    {"cmd": "start"}                    resume after a stop, or play again after the end
    {"cmd": "stop"}                     hold at the current position
    {"cmd": "restart"}                  play again from the beginning of the period
    {"cmd": "set_speed", "speed": 5}
    {"cmd": "set_period", "start": "2025-05-14T07:40:00Z", "end": "end"}   play another period

States: waiting (start-up delay) -> running <-> stopped, running -> finished.
Each playback from the beginning is a new "run" with its own id and message counters.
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

COMMANDS = ("start", "stop", "restart", "set_speed", "set_period")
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
        periods: Callable[[str, str], tuple[pd.DataFrame, dict]] | None = None,
    ) -> None:
        """`periods(start, end)` returns the rows and the initial situation of another period,
        or raises ValueError; without it the period cannot be changed while running."""
        if not valid_speed(speed):
            raise ValueError(f"speed must be {REPLAY_SPEED_MIN:g}..{REPLAY_SPEED_MAX:g}: {speed}")
        self.client = client
        self.speed = float(speed)
        self.clock = clock
        self.periods = periods
        self.error: str | None = None  # why the last period request was refused
        self._load(frame, initial)
        self.topics = [sensor_topic(s.name) for s in SENSORS]
        self._commands: deque[dict] = deque()  # filled by the MQTT thread
        self._wake = threading.Event()
        self._new_run()

    def _load(self, frame: pd.DataFrame, initial: dict) -> None:
        self.initial = initial
        self.t = frame[EPOCH_COLUMN].to_numpy()
        self.timestamps = frame[TIMESTAMP_COLUMN].to_numpy(dtype=object)
        self.values = frame[[s.column for s in SENSORS]].to_numpy(dtype=object)
        self.mask = publish_mask(frame)

    def _new_run(self) -> None:
        self.run_id = uuid.uuid4().hex[:8]
        self.state = "waiting"
        self.counts = [0] * len(SENSORS)
        self.lag = array.array("d")
        self.data_t = float(self.t[0])
        self._next_row = 0
        self._held_data_t = float(self.t[0])  # data time to continue from after a stop
        self._restart_requested = False
        self._schedule: Schedule | None = None
        self._checkpoints: deque = deque()
        self._since_checkpoint = 0

    # ---- control -------------------------------------------------------------------------------
    def on_control(self, client, userdata, message) -> None:
        """Called from the MQTT thread: validate and hand over to the replay thread."""
        try:
            command = json.loads(message.payload)
            name = command.get("cmd")
            if (
                name not in COMMANDS
                or (name == "set_speed" and not valid_speed(command.get("speed")))
                or (name == "set_period" and not isinstance(command.get("start"), str))
            ):
                log.warning("rejected control message: %s", command)
                return
        except (ValueError, AttributeError, TypeError):
            log.warning("unreadable control message: %r", message.payload)
            return
        self.request(command)

    def request(self, command: dict) -> None:
        self._commands.append(command)
        self._wake.set()

    def _handle_commands(self) -> None:
        while self._commands:
            command = self._commands.popleft()
            name = command["cmd"]
            if name == "set_speed":
                self._set_speed(float(command["speed"]))
            elif name == "set_period":
                self._set_period(command["start"], str(command.get("end") or "end"))
            elif name == "stop":
                self._hold()
            elif name == "restart" or (name == "start" and self.state == "finished"):
                self._restart_requested = True
            elif name == "start":
                self._resume()

    def _set_speed(self, speed: float) -> None:
        if speed == self.speed:
            return
        log.info("speed %gx -> %gx", self.speed, speed)
        self.speed = speed
        if self._schedule:
            self._schedule.set_speed(speed, self.clock())
        self.publish_status()

    def _set_period(self, start: str, end: str) -> None:
        """Replace the rows to play and start a new run on them. A refused period changes
        nothing; the reason is shown in the status."""
        if self.periods is None:
            self.error = "this replay cannot change its period"
        else:
            try:
                frame, initial = self.periods(start, end)
            except ValueError as error:
                self.error = str(error)
            else:
                self.error = None
                self._load(frame, initial)
                self._restart_requested = True
                log.info("new period %s - %s UTC", format_utc(self.t[0]), format_utc(self.t[-1]))
        if self.error:
            log.warning("period refused: %s", self.error)
        self.publish_status()

    def _hold(self) -> None:
        if self.state not in ("waiting", "running"):
            return
        if self._schedule:
            self._held_data_t = self._schedule.data_time(self.clock())
            self._schedule = None
        self.state = "stopped"
        log.info("stopped")
        self.publish_status()

    def _resume(self) -> None:
        if self.state not in ("waiting", "stopped"):
            return
        self._schedule = Schedule(self.clock(), self._held_data_t, self.speed)
        self.state = "running"
        log.info("running at %gx", self.speed)
        self.publish_status()

    def _wait(self, timeout: float | None) -> None:
        """Sleep until `timeout` passes or a command arrives."""
        self._wake.wait(timeout)
        self._wake.clear()

    # ---- publishing -----------------------------------------------------------------------------
    def publish_status(self, **extra):
        status = {
            "run": self.run_id,
            "state": self.state,
            "speed": self.speed,
            "start": float(self.t[0]),
            "end": float(self.t[-1]),
            "data_t": self.data_t,
            "sent_total": sum(self.counts),
            "lag_ms": lag_stats(self.lag[-5000:]),
            "error": self.error,
            **extra,
        }
        return self.client.publish(STATUS_TOPIC, json.dumps(status), qos=QOS, retain=True)

    def _announce_run(self) -> None:
        situation = {"run": self.run_id, **self.initial}
        self.client.publish(INIT_TOPIC, json.dumps(situation), qos=QOS, retain=True)
        self.publish_status()

    def run(self, startup_delay: float = 0.0, keep_alive: bool = False) -> None:
        """Play the period. With `keep_alive`, stay after the end and wait for commands."""
        log.info(
            "%d rows, %s - %s UTC at %gx; starting in %.0f s",
            len(self.t),
            format_utc(self.t[0]),
            format_utc(self.t[-1]),
            self.speed,
            startup_delay,
        )
        self._announce_run()
        self._count_down(startup_delay)
        while True:
            if self._play():
                self._finish()
                if not keep_alive:
                    return
                self._await_restart()
            self._new_run()
            self._announce_run()
            self._resume()

    def _count_down(self, delay: float) -> None:
        """The start-up delay; any command but a speed change ends it."""
        start_at = self.clock() + delay
        while True:
            self._handle_commands()
            if self.state != "waiting" or self._restart_requested:
                return
            remaining = start_at - self.clock()
            if remaining <= 0:
                self._resume()
                return
            self._wait(remaining)

    def _play(self) -> bool:
        """Publish the remaining rows. Returns False if a restart interrupted it."""
        last_status = self.clock()
        while self._next_row < len(self.t):
            if self._commands:
                self._handle_commands()
            if self._restart_requested:
                return False
            if self.state == "stopped":
                self._wait(None)
                continue
            t = float(self.t[self._next_row])
            due = self._schedule.target(t)
            now = self.clock()
            if due > now:
                self._wait(due - now)
                continue
            self.lag.append(now - due)
            self.data_t = t
            self._publish_row(self._next_row)
            self._next_row += 1
            if now - last_status >= STATUS_EVERY_S:
                last_status = now
                self.publish_status()
        return True

    def _await_restart(self) -> None:
        while True:
            self._handle_commands()
            if self._restart_requested:
                return
            self._wait(None)

    def _publish_row(self, i: int) -> None:
        timestamp = self.timestamps[i]
        row = self.values[i]
        for j in np.flatnonzero(self.mask[i]):
            self.counts[j] += 1
            payload = encode_reading(timestamp, row[j], self.counts[j], self.run_id)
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
        self._schedule = None
        final = lag_stats(self.lag)
        sent = dict(zip(self.topics, self.counts, strict=True))
        # wait until the broker has acknowledged everything, the final status last
        self.publish_status(sent=sent, lag_ms=final).wait_for_publish(PUBLISH_TIMEOUT_S)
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
