"""The representation model, the ingest worker and the API."""

import json
import re

import pytest
from fastapi.testclient import TestClient

from conftest import HZ, SPEED_MS
from digital_twin.messaging import INIT_TOPIC, STATUS_TOPIC
from digital_twin.ml.model import Assessment
from digital_twin.track.geometry import TrackGeometry
from digital_twin.twin.api import create_app
from digital_twin.twin.entities import Health, TrackSegment
from digital_twin.twin.service import TwinService
from digital_twin.twin.state import TwinState

METRES_PER_DEGREE = 111_195
START = 1_747_206_000.0  # 2025-05-14T07:00:00Z


@pytest.fixture(autouse=True)
def one_km_segments(monkeypatch):
    monkeypatch.setattr("digital_twin.twin.state.SEGMENT_LEN_M", 1000.0)


class FakeModel:
    """Flags every window with a large vibration."""

    threshold = 1.0

    def __init__(self, train_end=0.0):
        self.meta = {"train_end": train_end, "gyro_limit": 6}

    def assess(self, features, speed_kmh):
        return [
            Assessment(score, score, 0.0, "too strong", "x")
            for score in (2.0 if f[0] > 100 else 0.5 for f in features)
        ]

    def normalise(self, features, speed_kmh):
        return features


def timestamp(second):
    return f"2025-05-14T07:{int(second // 60):02d}:{second % 60:06.3f}Z"


def feed(
    state,
    seconds,
    rough=lambda second: False,
    position=lambda s: SPEED_MS * s,
    moved=lambda second: False,
):
    """Drive north at constant speed; `rough` seconds shake ten times harder."""
    for i in range(int(seconds * HZ)):
        second = i / HZ
        ts = timestamp(second)
        amplitude = 200 if rough(second) else 20
        shake = amplitude if i % 2 else -amplitude
        readings = {
            "gps/lat": 40.0 + position(second) / METRES_PER_DEGREE,
            "gps/lon": -3.0,
            "imu/accel_x": shake,
            "imu/accel_y": shake,
            "imu/accel_z": 1000 + shake,
            "imu/gyro_x": 60 if moved(second) else 1,
        }
        for name, value in readings.items():
            state.handle(name, {"ts": ts, "v": value, "seq": i + 1})
        if i % HZ == 0:
            state.score_pending()
    state.score_pending()


def test_train_and_segments_follow_the_readings():
    state = TwinState(FakeModel())
    feed(state, 60)

    assert state.train.speed_kmh == pytest.approx(180, rel=0.02)
    assert state.train.state == "cruising"
    assert state.train.distance_km == pytest.approx(3.0, rel=0.02)
    assert sorted(state.segments) == [0, 1, 2]
    assert state.train.segment == 2
    assert state.segments[1].state is Health.NORMAL


def test_a_rough_stretch_marks_its_segment_and_raises_an_alert():
    state = TwinState(FakeModel())
    feed(state, 60, rough=lambda s: 25 <= s < 35)  # segment 1 covers 20 s to 40 s

    assert state.segments[1].state is Health.ANOMALOUS
    assert state.segments[0].state is Health.NORMAL
    alerts = [e for e in state.events if e["type"] == "anomaly"]
    assert alerts and "segment 1" in alerts[0]["msg"]


def test_windows_from_the_training_period_are_not_scored():
    state = TwinState(FakeModel(train_end=START + 10))
    feed(state, 20)

    assert 0 < state.win_total < 10


def test_initial_situation_offsets_distance_and_segment():
    state = TwinState()
    state.handle_init({"run": "a", "distance_m": 12_000, "lat": 40.0, "lon": -3.0})
    assert state.train.segment == 12

    feed(state, 10)
    assert state.train.distance_km == pytest.approx(12.5, rel=0.01)


def test_a_new_run_starts_from_a_clean_state():
    state = TwinState()
    state.handle_init({"run": "a", "distance_m": 0})
    feed(state, 5)

    state.handle_init({"run": "b", "distance_m": 0})

    assert state.epoch == 1 and state.msg_count == 0 and not state.segments


def test_raw_values_are_kept_when_a_check_fails():
    state = TwinState()
    state.handle("env/pressure", {"ts": timestamp(0), "v": 71317.234375, "seq": 1})

    assert state.sensors["env/pressure"][1] == 71317.234375
    assert state.env["env/pressure"] == {"v": 71317.234375, "ok": False}
    assert state.stats()["sensors"][-1]["issues"] == {"out_of_range": 1}
    assert [e["type"] for e in state.events] == ["quality"]


def test_ingest_processes_queued_mqtt_payloads():
    service = TwinService(TwinState(), "localhost", 1883)
    reading = json.dumps({"ts": timestamp(0), "v": 21.5, "seq": 1}).encode()
    service.process(
        [
            (INIT_TOPIC, b'{"run": "a", "distance_m": 0}'),
            (STATUS_TOPIC, b'{"run": "a", "state": "running", "speed": 10}'),
            ("train/env/temperature", reading),
            ("train/env/temperature", b"not json"),
        ]
    )

    assert service.state.msg_count == 1
    assert service.state.replay["state"] == "running"


@pytest.fixture
def api():
    service = TwinService(TwinState(), "localhost", 1883)
    requested = []
    service.send_replay_command = lambda command, **args: requested.append((command, args))
    return service, TestClient(create_app(service)), requested  # lifespan not started


def test_speed_endpoint_forwards_valid_requests(api):
    service, client, requested = api
    service.subscribed.set()
    service.state.replay = {"state": "running"}

    assert client.post("/api/replay/speed", json={"speed": 20}).status_code == 202
    assert requested == [("set_speed", {"speed": 20})]


@pytest.mark.parametrize("body", [{"speed": 0}, {"speed": 1000}, {"speed": "x"}, {}])
def test_speed_endpoint_rejects_bad_values(api, body):
    _, client, requested = api

    assert client.post("/api/replay/speed", json=body).status_code == 422
    assert not requested


def test_speed_endpoint_needs_a_running_replay(api):
    _, client, _ = api

    assert client.post("/api/replay/speed", json={"speed": 5}).status_code == 409


def test_health_and_dashboard(api):
    service, client, _ = api

    assert client.get("/api/health").status_code == 503
    service.subscribed.set()
    assert client.get("/api/health").status_code == 200
    for path in ("/", "/dashboard/js/main.js", "/dashboard/style.css"):
        assert client.get(path).status_code == 200


def test_readings_lost_at_the_end_are_reported():
    state = TwinState()
    state.handle("env/temperature", {"ts": timestamp(0), "v": 20.0, "seq": 1})

    state.handle_status({"run": None, "state": "finished", "sent": {"train/env/temperature": 4}})

    assert state.events[-1]["msg"] == "3 readings sent but not received"


def test_segments_the_positions_jump_across_are_marked_gps_unreliable():
    state = TwinState(FakeModel())
    # a steady 50 m/s, then the positions leap 3 km ahead within one second at t = 30 s
    feed(state, 90, position=lambda s: 50 * s + 3000 * min(max(s - 30, 0), 1))

    unreliable = [i for i, seg in state.segments.items() if seg.state is Health.GPS_UNRELIABLE]
    assert {2, 3} <= set(unreliable)  # crossed entirely within the leap
    assert unreliable == list(range(unreliable[0], unreliable[-1] + 1))
    assert state.segments[0].state is Health.NORMAL
    assert state.segments[unreliable[0] - 1].location_uncertain
    assert state.segments[unreliable[-1] + 1].location_uncertain
    assert sum("GPS unreliable from segment" in e["msg"] for e in state.events) == 1


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
def test_control_endpoint_forwards_commands(api, action):
    service, client, requested = api
    service.subscribed.set()
    service.state.replay = {"state": "finished"}

    assert client.post("/api/replay/control", json={"action": action}).status_code == 202
    assert requested == [(action, {})]


def test_control_endpoint_rejects_unknown_actions_and_an_offline_replay(api):
    service, client, requested = api
    service.subscribed.set()
    service.state.replay = {"state": "offline"}

    assert client.post("/api/replay/control", json={"action": "pause"}).status_code == 422
    assert client.post("/api/replay/control", json={"action": "start"}).status_code == 409
    assert not requested


def test_period_endpoint_forwards_the_period_to_the_replay(api):
    service, client, requested = api
    service.subscribed.set()
    service.state.replay = {"state": "running"}

    body = {"start": "2025-05-14T07:40:00Z", "end": ""}
    assert client.post("/api/replay/period", json=body).status_code == 202
    assert client.post("/api/replay/period", json={"start": ""}).status_code == 422
    assert requested == [("set_period", {"start": "2025-05-14T07:40:00Z", "end": "end"})]


def test_leftover_messages_of_an_earlier_run_are_ignored():
    state = TwinState()
    reading = {"ts": timestamp(0), "v": 20.0, "seq": 500}
    state.handle("env/temperature", {**reading, "run": "a"})
    state.handle_init({"run": "b", "distance_m": 0})

    state.handle("env/temperature", {**reading, "run": "a"})
    state.handle_status({"run": "a", "state": "running"})
    assert state.run_id == "b" and state.msg_count == 0 and not state.replay

    state.handle("env/temperature", {**reading, "seq": 1, "run": "b"})
    assert state.msg_count == 1


def test_a_short_burst_in_a_long_segment_turns_it_elevated_and_leaves_a_circle():
    state = TwinState(FakeModel())
    # 2 s of 100: far below the 10 % share, as when the train is slow
    feed(state, 100, rough=lambda s: 5 <= s < 7, position=lambda s: 8 * s)

    assert state.segments[0].anomalous / state.segments[0].scored < 0.10
    assert state.segments[0].state is Health.ELEVATED
    (alert,) = state.delta()[0]["alerts"]
    assert alert["severity"] == "warning" and alert["seg"] == 0
    assert alert["lat"] == pytest.approx(40.0 + 8 * 7 / METRES_PER_DEGREE, abs=1e-4)


def test_an_alert_becomes_serious_when_the_vibration_goes_on():
    state = TwinState(FakeModel())
    feed(state, 20, rough=lambda s: 5 <= s < 10)
    changes, cursor = state.delta()

    assert [a["severity"] for a in changes["alerts"]] == ["serious"]
    assert state.segments[changes["alerts"][0]["seg"]].state is Health.ANOMALOUS
    assert state.delta(cursor)[0]["alerts"] == []  # unchanged alerts are not sent again


def test_the_bend_of_a_segment_comes_from_the_mapped_track():
    straight = [[40.0 + i * 0.0005, -3.0, 0.0, 1] for i in range(100)]
    state = TwinState(track=TrackGeometry(straight))
    feed(state, 40)

    assert state.segments[0].bend == "straight"
    assert state.segments[0].to_dict()["radius_m"] is None


@pytest.mark.parametrize(
    ("curvature", "bend", "radius"),
    [(0.2, "gentle curve", 5000), (2.0, "tight curve", 500), (0.01, "straight", None)],
)
def test_bend_levels(curvature, bend, radius):
    segment = TrackSegment(0, [], curvatures=[curvature] * 6)

    assert segment.to_dict()["bend"] == bend and segment.to_dict()["radius_m"] == radius


def test_the_bend_is_unknown_without_enough_track_or_with_unreliable_gps():
    assert TrackSegment(0, [], curvatures=[0.2] * 4).bend is None
    unreliable = TrackSegment(0, [], curvatures=[0.2] * 6)
    unreliable.mark_gps_unreliable()
    assert unreliable.bend is None


def test_vibration_while_the_sensor_is_moved_does_not_count_against_the_track():
    state = TwinState(FakeModel())
    shaken = lambda s: 25 <= s < 30  # noqa: E731
    feed(state, 40, rough=shaken, moved=shaken)

    changes, _ = state.delta()
    assert changes["alerts"] == []
    assert state.segments[1].state is Health.NORMAL and state.segments[1].anomalous == 0
    assert state.segments[1].disturbed >= 5
    (disturbance,) = changes["disturbances"]
    assert disturbance["seg"] == 1
    assert all(w["score"] is None for w in state.windows if w["disturbed"])


def test_an_alarm_keeps_its_evidence():
    state = TwinState(FakeModel())
    feed(state, 80, rough=lambda s: 40 <= s < 43)

    found = state.alert_evidence(1)

    t = found["alert"]["t"]
    times = [w["t"] - t for w in found["windows"]]
    assert -30 <= min(times) < -28 and 28 < max(times) <= 30
    assert found["alert"]["reason"] == "too strong" and found["alert"]["axis"] == "x"
    assert found["section"]["reasons"] == {"too strong, x axis": found["section"]["n_anom"]}
    assert state.section_evidence(2)["alerts"][0]["id"] == 1
    assert state.alert_evidence(9) is None


def test_evidence_endpoint():
    service = TwinService(TwinState(FakeModel()), "localhost", 1)
    feed(service.state, 20, rough=lambda s: 5 <= s < 8)
    client = TestClient(create_app(service))

    assert client.get("/api/evidence?alert=1").json()["alert"]["id"] == 1
    assert client.get("/api/evidence?section=0").json()["section"]["id"] == 0
    assert client.get("/api/evidence?section=99").status_code == 404
    assert client.get("/api/evidence").status_code == 422


def test_browsers_are_told_to_check_for_new_dashboard_files():
    client = TestClient(create_app(TwinService(TwinState(), "localhost", 1)))

    for path in ("/", "/dashboard/js/main.js"):
        assert client.get(path).headers["cache-control"] == "no-cache"


def test_the_page_addresses_script_and_style_by_their_content():
    client = TestClient(create_app(TwinService(TwinState(), "localhost", 1)))

    page = client.get("/").text

    assert re.search(r"/dashboard/js/main\.js\?v=[0-9a-f]{8}", page)
    assert re.search(r"/dashboard/style\.css\?v=[0-9a-f]{8}", page)


def test_bend_here_is_known_at_once_and_an_alarm_lists_what_is_near():
    line = [[40.0 + i * 0.0005, -3.0, 0.2, 1] for i in range(100)]
    bridge = {
        "kind": "bridge",
        "highspeed": True,
        "path": [[40.002, -3.0], [40.003, -3.0]],
        "points": [[40.002 + i * 0.0002, -3.0] for i in range(6)],
    }
    track = TrackGeometry(line, [bridge], [[40.0035, -3.0]])
    state = TwinState(FakeModel(), track)
    feed(state, 8, rough=lambda s: 4 <= s < 7)

    assert state.train.to_dict()["bend"] == "gentle curve"
    changes, _ = state.delta()
    near = changes["alerts"][0]["near"]
    assert {text.split()[0] for text in near} == {"bridge", "points"}


def test_a_serious_alarm_turns_its_segment_red_however_long_the_train_spent_there():
    segment = TrackSegment(0, [])
    for _ in range(100):
        segment.add_window(20.0, 100.0, False)
    segment.add_alert()
    assert segment.state is Health.ELEVATED

    segment.add_serious_alert()
    assert segment.state is Health.ANOMALOUS


def test_all_bridges_and_tunnels_of_high_speed_lines_are_offered_before_any_reading():
    structures = [
        {"kind": "tunnel", "highspeed": fast, "path": [[40.0, -3.0]], "points": [[40.0, -3.0]]}
        for fast in (True, False)
    ]
    state = TwinState(track=TrackGeometry([], structures))
    client = TestClient(create_app(TwinService(state, "localhost", 1)))

    assert client.get("/api/structures").json() == [{"kind": "tunnel", "path": [[40.0, -3.0]]}]


def test_a_colour_is_decided_by_share_only_after_leaving_and_never_goes_back():
    segment = TrackSegment(0, [])
    for flagged in (True, False, False, False, False):  # 20 % so far, but the train is inside
        segment.add_window(20.0, 100.0, flagged)
    assert segment.state is Health.NORMAL

    segment.close()
    assert segment.state is Health.ELEVATED

    for _ in range(100):  # a late result cannot turn it green again
        segment.add_window(20.0, 100.0, False)
    assert segment.state is Health.ELEVATED


def test_every_import_of_the_dashboard_modules_is_served_and_exported():
    client = TestClient(create_app(TwinService(TwinState(), "localhost", 1)))
    seen, queue = {}, ["main.js"]
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        reply = client.get(f"/dashboard/js/{name}")
        assert reply.status_code == 200, name
        seen[name] = reply.text
        queue += re.findall(r'from "\./([\w.]+)"', reply.text)

    for code in seen.values():
        for names, module in re.findall(r'import \{([^}]+)\} from "\./([\w.]+)"', code):
            for wanted in names.split(","):
                declared = (
                    rf"export (?:async )?(?:function|const|let) {re.escape(wanted.strip())}(?!\w)"
                )
                assert re.search(declared, seen[module]), (wanted, module)


def test_an_alarm_says_where_the_train_was_and_how_it_moved():
    state = TwinState(FakeModel())
    feed(state, 60, rough=lambda s: 25 <= s < 35)

    alert = state.alerts[0]
    assert alert["lat"] == pytest.approx(40.0 + SPEED_MS * 26 / METRES_PER_DEGREE, abs=0.002)
    assert alert["lon"] == -3.0
    assert alert["adjusted"] is False
    assert alert["motion"] == "cruising"


def test_positions_that_jump_are_not_drawn_and_make_the_segment_unreliable():
    state = TwinState()
    # steady driving, then 600 m within half a second (30 m per reading), then steady again
    jump = lambda s: SPEED_MS * s + 600 * min(max((s - 10) / 0.5, 0), 1)  # noqa: E731
    feed(state, 20, position=jump)

    segment = state.segments[1]  # 1 km segments here: the jump runs from 500 m to 1100 m
    assert state.segments[0].gps_unreliable
    drawn = [
        p
        for s in state.segments.values()
        for part in s.to_dict()["path"]
        for p in zip(part, part[1:], strict=False)
    ]
    longest = max((b[0] - a[0]) * METRES_PER_DEGREE for a, b in drawn)
    assert longest < 250, "no line across the jump"
    assert segment.to_dict()["path"], "drawing continues after the jump"


def straight_track():
    """A mapped line running north along the synthetic route, a point every 50 m."""
    return TrackGeometry([[40.0 + m / METRES_PER_DEGREE, -3.0, 0.0, 1] for m in range(0, 3000, 50)])


def drive(state, seconds, lon):
    for i in range(int(seconds * HZ)):
        second = i / HZ
        lat = 40.0 + SPEED_MS * second / METRES_PER_DEGREE
        for name, value in (("gps/lat", lat), ("gps/lon", lon)):
            state.handle(name, {"ts": timestamp(second), "v": value, "seq": i + 1})


def east_of_the_line(metres):
    return -3.0 + metres / (METRES_PER_DEGREE * 0.766)


def test_a_position_near_the_track_is_shown_as_measured():
    state = TwinState(track=straight_track())
    drive(state, 15, east_of_the_line(20))
    assert state.train.lon == east_of_the_line(20)
    assert not state.train.adjusted


def test_a_position_too_far_from_the_track_is_moved_onto_it():
    state = TwinState(track=straight_track())
    drive(state, 15, east_of_the_line(100))
    assert state.train.lon == -3.0
    assert state.train.adjusted
    assert all(p[1] == -3.0 for part in state.segments[0].to_dict()["path"] for p in part)
    assert not state.segments[0].gps_unreliable
    # the check still records what was measured
    assert state.quality.counts["gps/lat"]["off_track"] >= 14
    assert state.sensors["gps/lon"][1] == east_of_the_line(100)


def test_a_position_with_no_track_to_move_onto_makes_the_segment_unreliable():
    state = TwinState(track=straight_track())
    drive(state, 15, east_of_the_line(500))
    assert not state.train.adjusted
    assert state.segments[0].gps_problem == "far from the mapped track"
    assert state.segments[0].state is Health.GPS_UNRELIABLE


def test_coordinates_outside_the_route_are_not_used():
    state = TwinState()
    for seq, (lat, lon) in enumerate([(40.4, -3.7), (999.0, 0.0), (0.0, 0.0)], start=1):
        ts = timestamp(seq)
        state.handle("gps/lat", {"ts": ts, "v": lat, "seq": seq})
        state.handle("gps/lon", {"ts": ts, "v": lon, "seq": seq})
    assert (state.train.lat, state.train.lon) == (40.4, -3.7)
    assert state.quality.counts["gps/lat"]["out_of_range"] == 2
