"""MQTT topics, message formats and client creation shared by the replay and the twin."""

import json
import logging
import re
import time

import paho.mqtt.client as mqtt

TOPIC_ROOT = "train"
STATUS_TOPIC = "replay/status"  # retained: replay state and progress
INIT_TOPIC = "replay/init"  # retained: situation at the start of the replayed period
CONTROL_TOPIC = "replay/control"  # commands to the replay
# Sensor readings use QoS 0: per-message acknowledgements cut the throughput of the Python client
# below what a 10x replay needs. Nothing is dropped as long as subscribers do not block and the
# broker queue is large enough; sequence numbers make any loss visible.
SENSOR_QOS = 0
# Control, status and initial situation are rare and must arrive.
QOS = 1
# A busy subscriber gets the broker's ping reply only after the data queued before it, so the
# keep-alive has to be longer than any backlog. A timeout would discard that backlog.
KEEPALIVE_S = 600

_JSON_NUMBER = re.compile(r"-?(0|[1-9]\d*)(\.\d+)?([eE][+-]?\d+)?")

log = logging.getLogger(__name__)


def sensor_topic(name: str) -> str:
    return f"{TOPIC_ROOT}/{name}"


def sensor_name(topic: str) -> str:
    return topic.removeprefix(f"{TOPIC_ROOT}/")


def encode_reading(timestamp: str, value: str, seq: int, run: str | None = None) -> str:
    """JSON payload that carries timestamp and value exactly as written in the file."""
    if not _JSON_NUMBER.fullmatch(value):
        value = json.dumps(value)  # sent as text; the twin will flag it
    run_field = "" if run is None else f',"run":"{run}"'
    return f'{{"ts":{json.dumps(timestamp)},"v":{value},"seq":{seq}{run_field}}}'


def create_client(client_id: str) -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    # paho rescans its whole backlog on every acknowledgement when a limit is set
    client.max_inflight_messages_set(0)
    return client


def connect_with_retry(client: mqtt.Client, host: str, port: int) -> None:
    while True:
        try:
            client.connect(host, port, keepalive=KEEPALIVE_S)
            return
        except OSError as error:
            log.warning("broker not reachable (%s), retrying", error)
            time.sleep(1)
