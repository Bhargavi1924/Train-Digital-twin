"""MQTT side of the twin.

The network thread only puts messages on a queue, so it never blocks and the broker does not
have to drop anything. A worker thread applies them to the state in batches and scores the
vibration windows of each batch together.
"""

import json
import logging
import queue
import threading
import time

from ..messaging import (
    CONTROL_TOPIC,
    INIT_TOPIC,
    KEEPALIVE_S,
    QOS,
    SENSOR_QOS,
    STATUS_TOPIC,
    TOPIC_ROOT,
    create_client,
    sensor_name,
)
from .state import TwinState

BATCH_SIZE = 2000
# The worker wakes at this interval rather than per message: handing messages over one at a time
# costs more (thread switches on Python's global lock) than processing them.
WORKER_INTERVAL_S = 0.02

log = logging.getLogger(__name__)


class TwinService:
    def __init__(self, state: TwinState, host: str, port: int, client_id: str = "twin") -> None:
        self.state = state
        self.host, self.port = host, port
        self.client = create_client(client_id)
        self.client.on_connect = self._on_connect
        self.client.on_subscribe = self._on_subscribe
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.subscribed = threading.Event()
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._run, name="twin-worker", daemon=True)

    def start(self) -> None:
        self._worker.start()
        # retries by itself if the broker is late
        self.client.connect_async(self.host, self.port, keepalive=KEEPALIVE_S)
        self.client.loop_start()

    def stop(self) -> None:
        self.client.disconnect()
        self.client.loop_stop()
        self._stop.set()
        self._worker.join(timeout=5)

    @property
    def queue_length(self) -> int:
        return self._queue.qsize()

    def send_replay_command(self, command: str, **arguments) -> None:
        payload = json.dumps({"cmd": command, **arguments})
        self.client.publish(CONTROL_TOPIC, payload, qos=QOS)

    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            log.error("broker refused the connection: %s", reason_code)
            return
        client.subscribe([(f"{TOPIC_ROOT}/#", SENSOR_QOS), (INIT_TOPIC, QOS), (STATUS_TOPIC, QOS)])

    def _on_subscribe(self, client, userdata, mid, reason_codes, properties) -> None:
        self.subscribed.set()
        log.info("connected to the broker and subscribed")

    def _on_disconnect(self, client, userdata, flags, reason_code, properties) -> None:
        self.subscribed.clear()
        log.warning("disconnected from the broker: %s", reason_code)

    def _on_message(self, client, userdata, message) -> None:
        self._queue.put((message.topic, message.payload))

    def _run(self) -> None:
        while not self._stop.is_set():
            time.sleep(WORKER_INTERVAL_S)
            try:
                batch = [self._queue.get_nowait()]
            except queue.Empty:
                continue
            while len(batch) < BATCH_SIZE and not self._queue.empty():
                batch.append(self._queue.get())
            self.process(batch)

    def process(self, batch: list[tuple[str, bytes]]) -> None:
        for topic, payload in batch:
            try:
                message = json.loads(payload)
                if topic == INIT_TOPIC:
                    self.state.handle_init(message)
                elif topic == STATUS_TOPIC:
                    # score first, so a "finished" status never precedes its last results
                    self.state.score_pending()
                    self.state.handle_status(message)
                else:
                    self.state.handle(sensor_name(topic), message)
            except Exception:  # one bad message must not stop the worker
                log.exception("could not process a message on %s", topic)
        try:
            self.state.score_pending()
        except Exception:
            log.exception("anomaly scoring failed")
