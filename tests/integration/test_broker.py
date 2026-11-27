"""End to end through a real MQTT broker: nothing may be lost.

    docker run -d -p 18830:1883 -v ./docker/mosquitto.conf:/mosquitto/config/mosquitto.conf:ro \
        eclipse-mosquitto:2
    TEST_MQTT_PORT=18830 pytest -m integration

Use a broker of its own, not the one of a running demo.
"""

import os
import time
import uuid

import pytest

from conftest import make_recording
from digital_twin.dataset import load_raw
from digital_twin.messaging import connect_with_retry, create_client
from digital_twin.replay.publisher import Replayer
from digital_twin.twin.service import TwinService
from digital_twin.twin.state import TwinState

PORT = os.environ.get("TEST_MQTT_PORT")
HOST = os.environ.get("TEST_MQTT_HOST", "localhost")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(PORT is None, reason="set TEST_MQTT_PORT to run"),
]


def wait_for(condition, timeout=30.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def test_every_published_reading_reaches_the_twin(tmp_path):
    path = tmp_path / "recording.csv"
    make_recording(60).to_csv(path, index=False)
    suffix = uuid.uuid4().hex[:6]

    service = TwinService(TwinState(), HOST, int(PORT), client_id=f"twin-test-{suffix}")
    service.start()
    publisher = create_client(f"replay-test-{suffix}")
    try:
        assert service.subscribed.wait(15)
        replayer = Replayer(publisher, load_raw(str(path)), 20.0, {"distance_m": 0})
        replayer.subscribe_control()
        connect_with_retry(publisher, HOST, int(PORT))
        publisher.loop_start()
        time.sleep(0.5)
        service.send_replay_command("set_speed", speed=15)  # control goes through the broker too
        replayer.run(startup_delay=0.5)
        wait_for(lambda: service.state.replay.get("state") == "finished")

        stats = service.state.stats()
        assert stats["replay_speed"] == 15
        for sensor in stats["sensors"]:
            assert sensor["received"] == sensor["sent"], sensor["topic"]
            assert "lost_message" not in sensor["issues"]
    finally:
        publisher.disconnect()
        publisher.loop_stop()
        service.stop()
        for topic in ("replay/status", "replay/init"):  # clear retained test messages
            cleaner = create_client(f"clean-{suffix}")
            cleaner.connect(HOST, int(PORT))
            cleaner.loop_start()
            cleaner.publish(topic, b"", qos=1, retain=True).wait_for_publish(5)
            cleaner.disconnect()
            cleaner.loop_stop()
