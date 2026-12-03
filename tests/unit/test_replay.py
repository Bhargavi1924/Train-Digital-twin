"""Replay timing, speed control and the choice of period."""

import json

import pytest

from conftest import SPEED_MS
from digital_twin.dataset import load_raw
from digital_twin.messaging import INIT_TOPIC, STATUS_TOPIC
from digital_twin.replay.__main__ import select_period
from digital_twin.replay.initial import initial_situation
from digital_twin.replay.publisher import Replayer
from digital_twin.replay.schedule import Schedule


def test_schedule_follows_the_assignment_formula():
    schedule = Schedule(wall_start=100.0, data_start=1000.0, speed=10.0)

    assert schedule.target(1000.0) == 100.0
    assert schedule.target(1050.0) == 105.0


def test_a_speed_change_continues_from_the_same_data_time():
    schedule = Schedule(wall_start=100.0, data_start=1000.0, speed=10.0)
    schedule.set_speed(2.0, now=103.0)  # data time is then 1030

    assert schedule.target(1030.0) == pytest.approx(103.0)
    assert schedule.target(1040.0) == pytest.approx(108.0)


class Delivered:
    rc = 0

    def wait_for_publish(self, timeout=None):
        pass


class FakeClient:
    def __init__(self, clock):
        self.clock = clock
        self.published = []

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((self.clock(), topic, payload))
        return Delivered()


class Message:
    def __init__(self, command):
        self.payload = json.dumps(command).encode()


class FakeTime:
    """A clock that only advances when the replay waits."""

    def __init__(self):
        self.now = 0.0

    def clock(self):
        return self.now


def run_replay(frame, speed, on_row=None):
    time = FakeTime()
    client = FakeClient(time.clock)
    replayer = Replayer(client, frame, speed, {"distance_m": 0}, clock=time.clock)

    def wait(delay):
        if delay is None:
            raise TimeoutError("waiting for a command that never comes")
        time.now += delay

    replayer._wait = wait
    publish_row = replayer._publish_row

    def publish_and_notify(i):
        publish_row(i)
        if on_row:
            on_row(replayer, i)

    replayer._publish_row = publish_and_notify
    replayer.run()
    return replayer, client


def sent_at(client, topic):
    return [wall for wall, t, _ in client.published if t == topic]


def test_replay_publishes_on_schedule_and_reports_what_it_sent(recording_file):
    frame = load_raw(recording_file)
    replayer, client = run_replay(frame, speed=10.0)

    assert client.published[0][1] == INIT_TOPIC
    times = sent_at(client, "train/imu/accel_x")
    assert len(times) == len(frame)
    assert times[400] - times[0] == pytest.approx(1.0)  # 400 rows = 10 s of data
    final = json.loads([p for _, t, p in client.published if t == STATUS_TOPIC][-1])
    assert final["state"] == "finished"
    assert final["sent"]["train/imu/accel_x"] == len(frame)
    assert final["sent"]["train/env/temperature"] == 2


def test_speed_can_change_while_running(recording_file):
    def change(replayer, row):
        if row == 400:
            replayer.on_control(None, None, Message({"cmd": "set_speed", "speed": 2}))

    _, client = run_replay(load_raw(recording_file), speed=10.0, on_row=change)
    times = sent_at(client, "train/imu/accel_x")

    assert len(times) == 1200  # nothing skipped
    assert times[400] - times[0] == pytest.approx(1.0)
    assert times[480] - times[400] == pytest.approx(1.0, abs=0.02)  # 2 s of data at 2x


@pytest.mark.parametrize(
    "command",
    [
        {"cmd": "set_speed", "speed": 0},
        {"cmd": "set_speed", "speed": 10_000},
        {"cmd": "set_speed", "speed": "fast"},
        {"cmd": "pause"},
        [1, 2],
    ],
)
def test_invalid_control_messages_are_ignored(recording_file, command):
    replayer = Replayer(None, load_raw(recording_file), 10.0, {})
    replayer.on_control(None, None, Message(command))

    assert not replayer._commands


def test_start_auto_is_after_the_training_period(recording_file):
    frame = load_raw(recording_file)
    train_end = float(frame["t"].iloc[399])

    history, period = select_period(frame, "auto", "end", 0, {"train_end": train_end})

    assert len(history) == 400 and len(period) == 800


def test_initial_situation_comes_from_the_rows_before_the_period(recording_file):
    frame = load_raw(recording_file)
    history, _ = select_period(frame, str(frame["t"].iloc[799]), "end", 0, None)

    situation = initial_situation(history)

    assert situation["distance_m"] == pytest.approx(SPEED_MS * 20, rel=0.02)
    assert initial_situation(frame.iloc[0:0])["distance_m"] == 0.0


class Scripted:
    """A replayer on a fake clock that receives commands while it waits or publishes."""

    def __init__(self, frame):
        self.time = FakeTime()
        self.client = FakeClient(self.time.clock)
        self.replayer = Replayer(self.client, frame, 10.0, {}, clock=self.time.clock)
        self.on_idle = []  # one list of commands per time the replay waits without a deadline
        self.on_row = {}  # row number -> commands, applied once
        self.replayer._wait = self.wait
        publish_row = self.replayer._publish_row

        def publish_and_notify(i):
            publish_row(i)
            for command in self.on_row.pop(i, []):
                self.send(command)

        self.replayer._publish_row = publish_and_notify

    def send(self, command):
        self.replayer.on_control(None, None, Message({"cmd": command}))

    def wait(self, delay):
        if delay is not None:
            self.time.now += delay
            return
        if not self.on_idle:
            raise StopIteration  # nothing more to do: end the test run
        self.time.now += 100.0  # someone takes a while to press a button
        for command in self.on_idle.pop(0):
            self.send(command)

    def run(self):
        with pytest.raises(StopIteration):
            self.replayer.run(keep_alive=True)

    def states(self):
        states = [json.loads(p)["state"] for _, t, p in self.client.published if t == STATUS_TOPIC]
        return [s for i, s in enumerate(states) if i == 0 or s != states[i - 1]]

    def runs(self):
        return [json.loads(p)["run"] for _, t, p in self.client.published if t == INIT_TOPIC]


def test_stop_holds_the_position_and_start_continues_from_it(recording_file):
    script = Scripted(load_raw(recording_file))
    script.on_row = {399: ["stop"]}
    script.on_idle = [["start"]]
    script.run()
    times = sent_at(script.client, "train/imu/accel_x")

    assert script.states() == ["waiting", "running", "stopped", "running", "finished"]
    assert len(times) == 1200 and len(script.runs()) == 1  # nothing repeated or skipped
    assert times[400] - times[399] >= 100  # held while stopped
    assert times[800] - times[400] == pytest.approx(1.0, abs=0.02)  # then on schedule again


def test_restart_plays_from_the_beginning_as_a_new_run(recording_file):
    script = Scripted(load_raw(recording_file))
    script.on_row = {399: ["restart"]}
    script.run()

    first, second = script.runs()
    readings = [json.loads(p) for _, t, p in script.client.published if t == "train/imu/accel_x"]
    assert first != second and len(readings) == 400 + 1200
    assert readings[400]["run"] == second and readings[400]["seq"] == 1
    assert readings[400]["ts"] == readings[0]["ts"]


@pytest.mark.parametrize("command", ["start", "restart"])
def test_a_finished_replay_can_be_played_again(recording_file, command):
    script = Scripted(load_raw(recording_file))
    script.on_idle = [[command]]
    script.run()

    assert len(script.runs()) == 2
    assert len(sent_at(script.client, "train/imu/accel_x")) == 2400
    assert script.states()[-1] == "finished"


def test_stop_during_the_start_up_delay_prevents_the_start(recording_file):
    script = Scripted(load_raw(recording_file))
    script.replayer.request({"cmd": "stop"})
    with pytest.raises(StopIteration):
        script.replayer.run(startup_delay=10, keep_alive=True)

    assert script.states() == ["waiting", "stopped"]
    assert not sent_at(script.client, "train/imu/accel_x")


# ---- another period chosen while running ---------------------------------------------------
def period_script(frame, train_end):
    def periods(start, end):
        history, period = select_period(frame, start, end, 0, {"train_end": train_end})
        return period, initial_situation(history)

    script = Scripted(frame.iloc[400:])
    script.replayer.periods = periods
    return script


def test_a_new_period_starts_a_new_run_with_its_own_initial_situation(recording_file):
    frame = load_raw(recording_file)
    script = period_script(frame, float(frame["t"].iloc[399]))
    later = str(frame["t"].iloc[999])
    script.replayer.request({"cmd": "set_period", "start": later, "end": "end"})
    script.run()

    first, second = script.runs()
    inits = [json.loads(p) for _, t, p in script.client.published if t == INIT_TOPIC]
    readings = [json.loads(p) for _, t, p in script.client.published if t == "train/imu/accel_x"]
    assert first != second
    assert inits[1]["distance_m"] == pytest.approx(SPEED_MS * 25, rel=0.02)
    assert {r["run"] for r in readings} == {second}  # the old period was never played
    assert len(readings) == 200


@pytest.mark.parametrize(
    ("start", "end", "reason"),
    [
        ("begin", "end", "after the training period"),
        ("2025-05-14T07:00:25Z", "2025-05-14T07:00:20Z", "after its start"),
        ("2025-05-14T09:00:00Z", "end", "after its start"),  # later than the recording
        ("yesterday", "end", ""),
    ],
)
def test_a_refused_period_changes_nothing_and_says_why(recording_file, start, end, reason):
    frame = load_raw(recording_file)
    script = period_script(frame, float(frame["t"].iloc[399]))
    script.replayer.request({"cmd": "set_period", "start": start, "end": end})
    script.run()

    statuses = [json.loads(p) for _, t, p in script.client.published if t == STATUS_TOPIC]
    assert len(script.runs()) == 1
    assert len(sent_at(script.client, "train/imu/accel_x")) == 800
    assert any(s["error"] and reason in s["error"] for s in statuses)
