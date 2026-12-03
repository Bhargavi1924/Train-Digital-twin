"""The representation model of the digital twin and how incoming readings change it.

No network code here: `handle(name, message)` is called for every sensor message, so the model
can be tested without a broker. Call `score_pending()` after a batch of messages to run the
anomaly model on the vibration windows completed in that batch.

Events: motion state change, anomaly alert, sensor disturbed, data gap, failed data check,
drift on/off.
"""

import threading
from collections import deque
from dataclasses import dataclass

from ..config import (
    ADJUST_EVERY_M,
    ALERT_COOLDOWN_S,
    ALERT_MIN_FLAGS,
    ALERT_WINDOW_COUNT,
    GAP_S,
    JUMP_DISTANCE_M,
    JUMP_WINDOW_S,
    MOTION_HOLD_COUNT,
    NEAR_ALARM_M,
    OFF_TRACK_HOLD_S,
    OFF_TRACK_M,
    OFFSET_SEARCH_M,
    REPLAY_SPEED_MAX,
    REPLAY_SPEED_MIN,
    SEGMENT_LEN_M,
    SEGMENT_MAX_SPEED_KMH,
    SEGMENT_PATH_STEP_M,
    SPEED_RANGE_MARGIN,
    STALE_SENSOR_S,
    TRACK_MATCH_M,
    TRACK_READ_EVERY_M,
)
from ..messaging import sensor_topic
from ..ml.model import AnomalyModel, Assessment
from ..processing.align import Aligner
from ..processing.disturbance import DisturbanceFilter, Judged
from ..processing.features import FeatureStream, Window
from ..processing.geo import haversine_m
from ..processing.quality import Issue, QualityChecker
from ..processing.speed import SpeedEstimator
from ..sensors import ACCEL_NAMES, BY_NAME, GPS_NAMES, GYRO_NAMES, SENSORS
from ..timeutil import format_utc
from ..track.geometry import TrackGeometry
from .drift import DriftMonitor
from .entities import TrackSegment, Train
from .evidence import EvidenceStore, reliability_notes

# A value with one of these issues is shown as invalid; other failures are simply skipped.
INVALID_VALUE = {Issue.BAD_VALUE, Issue.OUT_OF_RANGE}


@dataclass
class _PendingWindow:
    window: Window
    segment: TrackSegment | None
    position: tuple[float | None, float | None]  # where the train was when the window ended
    disturbed: bool = False  # the sensor was being moved
    motion: str | None = None  # of the train when the window ended
    adjusted: bool = False  # `position` was moved onto the mapped track


class TwinState:
    def __init__(
        self, model: AnomalyModel | None = None, track: TrackGeometry | None = None
    ) -> None:
        self.lock = threading.RLock()
        self.model = model
        self.track = track  # mapped railway, for the bend of each segment
        self.epoch = 0  # increases when a new replay run starts
        self.run_id: str | None = None
        self._old_runs: set[str] = set()
        self._clear()

    def _clear(self) -> None:
        self.quality = QualityChecker()
        self.features = FeatureStream(SpeedEstimator())
        self._gps = Aligner(GPS_NAMES)
        self._accel = Aligner(ACCEL_NAMES)
        self.sensors: dict[str, tuple[float | None, object]] = {}  # name -> (time, raw value)
        self.received: dict[str, int] = {}
        self.env: dict[str, dict] = {}
        self.msg_count = 0
        self.data_t: float | None = None
        self.train = Train()
        self.segments: dict[int, TrackSegment] = {}
        self.current: TrackSegment | None = None
        self._entry = (0.0, 0.0)  # time and distance when the train entered `current`
        self.windows: deque[dict] = deque(maxlen=3000)
        self.events: deque[dict] = deque(maxlen=500)
        self.replay: dict = {}
        self.win_total = self.flag_total = self.disturbed_total = 0
        meta = {} if self.model is None else self.model.meta
        self.disturbance: DisturbanceFilter[_PendingWindow] = DisturbanceFilter(
            meta.get("gyro_limit")
        )
        self.drift = DriftMonitor(meta.get("drift"))
        self.evidence = EvidenceStore()
        self.disturbances: list[dict] = []  # stretches during which the sensor was moved
        self._disturbance_version = 0
        self._last_disturbed_t = float("-inf")
        self._segment_version = self._window_seq = self._event_seq = 0
        self._pending: list[_PendingWindow] = []
        self._recent_flags: deque[bool] = deque(maxlen=ALERT_WINDOW_COUNT)
        self._last_alert_t = float("-inf")
        self.alerts: list[dict] = []  # places on the route where vibration raised an alert
        self._alert_version = 0
        self._out_of_range = False  # speed above what the model was trained on
        self._initialised = False
        self._checked_at: tuple[float, float] | None = None
        self._recent_positions: deque[tuple[float, float, float]] = deque()
        self._jumping = False
        self._offset_checked_t: float | None = None
        # measured position last compared with the map, and where it was moved to (if it was)
        self._compared: tuple[float, float] | None = None
        self._moved_to: tuple[float, float] | None = None
        self._off_track_since: float | None = None
        self._last_motion_eval: float | None = None
        self._candidate, self._candidate_count = None, 0

    # ---- replay messages ---------------------------------------------------------------------
    def _begin_run(self, run_id: str | None) -> bool:
        """Switch to a new run if `run_id` is one. False for leftovers of an earlier run."""
        if run_id is None or run_id == self.run_id:
            return True
        if run_id in self._old_runs:
            return False
        if self.run_id is not None:
            self._old_runs.add(self.run_id)
        if self.run_id is not None or self.msg_count:
            self._clear()
            self.epoch += 1
        self.run_id = run_id
        return True

    def handle_init(self, situation: dict) -> None:
        """Initial situation of a run: where the train is before the first reading arrives."""
        with self.lock:
            if not self._begin_run(situation.get("run")) or self._initialised:
                return
            self._initialised = True
            distance_m = situation.get("distance_m") or 0.0
            self.features.speed.cum_m += distance_m
            self.train.distance_km = round(self.features.speed.cum_m / 1000, 3)
            if self.train.lat is None and situation.get("lat") is not None:
                self.train.lat, self.train.lon = situation["lat"], situation["lon"]
                self.train.segment = int(distance_m // SEGMENT_LEN_M)

    def handle_status(self, status: dict) -> None:
        with self.lock:
            if not self._begin_run(status.get("run")):
                return
            if status.get("state") == "finished":
                last = self.disturbance.flush()  # no further window will release it
                if last:
                    self._release(last)
                    self.score_pending()
                if self.current:  # the journey ends here
                    self.current.close()
                    self._touch(self.current)
            if status.get("state") == "finished" and "sent" in status:
                self._verify_delivery(status["sent"])
            # an "offline" notice has no progress fields: keep what is already known
            self.replay = {**self.replay, **status}

    def _verify_delivery(self, sent: dict[str, int]) -> None:
        """The replay's final counts reveal losses that sequence numbers cannot (at the end)."""
        missing = sum(max(0, n - self.received.get(topic, 0)) for topic, n in sent.items())
        if missing:
            self._event(self.data_t, "quality", f"{missing} readings sent but not received")

    # ---- sensor readings ------------------------------------------------------------------------
    def handle(self, name: str, message: dict) -> None:
        """One sensor message: {"ts": ..., "v": <value>, "seq": <counter>, "run": <id>}."""
        if name not in BY_NAME:
            return
        value = message.get("v")
        with self.lock:
            if not self._begin_run(message.get("run")):
                return
            checked = self.quality.check(name, message.get("ts"), value, message.get("seq"))
            self._report(name, value, checked.t, checked.issues)
            if Issue.REDELIVERED in checked.issues:
                return
            self.msg_count += 1
            topic = sensor_topic(name)
            self.received[topic] = self.received.get(topic, 0) + 1
            self.sensors[name] = (checked.t, value)
            if checked.t is not None:
                if self.data_t is not None and checked.t - self.data_t > GAP_S:
                    silence = checked.t - self.data_t
                    self._event(checked.t, "gap", f"No sensor data for {silence:.1f} s")
                if self.data_t is None or checked.t > self.data_t:
                    self.data_t = checked.t

            if name.startswith("env/") or name == "gps/alt":
                invalid = bool(INVALID_VALUE.intersection(checked.issues))
                if checked.usable or invalid:
                    self._on_slow_value(name, value, ok=not invalid)
            if not checked.usable:
                return
            if name in GPS_NAMES:
                sample = self._gps.add(name, checked.t, checked.value)
                if sample:
                    self._on_position(checked.t, *(sample[n] for n in GPS_NAMES))
            elif name in ACCEL_NAMES:
                sample = self._accel.add(name, checked.t, checked.value)
                if sample:
                    window = self.features.add_accel(checked.t, *(sample[n] for n in ACCEL_NAMES))
                    if window:
                        self._queue_window(window)
            elif name in GYRO_NAMES:
                self.features.add_gyro(checked.value)
            elif name == "nav/heading":
                self.train.heading = checked.value

    def _queue_window(self, window: Window) -> None:
        """A window can be judged once the next one shows the sensor was not about to move."""
        train = self.train
        item = _PendingWindow(
            window,
            self.current,
            (train.lat, train.lon),
            motion=train.state,
            adjusted=train.adjusted,
        )
        released = self.disturbance.add(item, window.gyro_max)
        if released:
            self._release(released)

    def _release(self, released: Judged[_PendingWindow]) -> None:
        released.item.disturbed = released.disturbed
        self._pending.append(released.item)

    def _on_slow_value(self, name: str, value: object, ok: bool) -> None:
        if name == "gps/alt":
            self.train.altitude = value if ok else None
        else:
            self.env[name] = {"v": value, "ok": ok}

    def _report(self, name: str, value: object, t: float | None, issues: list[Issue]) -> None:
        """One event the first time a sensor fails a given check."""
        for issue in issues:
            if issue is Issue.GAP or self.quality.counts[name][issue] > 1:
                continue
            label = issue.value.replace("_", " ")
            self._event(t or self.data_t, "quality", f"{name}: {label} (value {value})")

    # ---- derived state ------------------------------------------------------------------------
    def _event(self, t: float | None, kind: str, message: str) -> None:
        self._event_seq += 1
        self.events.append({"seq": self._event_seq, "t": t, "type": kind, "msg": message})

    def _touch(self, segment: TrackSegment) -> None:
        self._segment_version += 1
        segment.version = self._segment_version

    def _on_position(self, t: float, lat: float, lon: float) -> None:
        speed = self.features.speed
        rejected = speed.rejected
        self.features.add_gps(t, lat, lon)
        if speed.rejected > rejected:
            self.quality.record("gps/lat", Issue.GPS_JUMP)
            if self.quality.counts["gps/lat"][Issue.GPS_JUMP] == 1:
                self._event(t, "quality", "GPS positions imply an impossible speed: speed held")
        train = self.train
        shown_lat, shown_lon = self._on_track(lat, lon)
        train.lat, train.lon = shown_lat, shown_lon
        train.adjusted = self._moved_to is not None
        train.speed_kmh = round(speed.speed_kmh, 1)
        train.speed_reliable = speed.reliable
        train.distance_km = round(speed.cum_m / 1000, 3)
        jumped_before, self._jumping = self._jumping, self._is_jumping(t, lat, lon)
        if jumped_before and not self._jumping and self.current:
            self.current.break_path()  # do not draw a line across the jump
        self._locate(t, shown_lat, shown_lon, speed.cum_m)
        if self._jumping:
            self._mark_jump(t, self.current)
        else:
            self._read_track(shown_lat, shown_lon)
        self._check_against_track(t, lat, lon)
        self._evaluate_motion(t, speed)

    def _on_track(self, lat: float, lon: float) -> tuple[float, float]:
        """The position to show: the measured one, or the nearest point of the mapped track if
        the measured one is too far from any track. Speed and distance use the measured one."""
        if self.track is None:
            return lat, lon
        last = self._compared
        if last is None or haversine_m(*last, lat, lon) >= ADJUST_EVERY_M:
            self._compared = (lat, lon)
            self._moved_to = (
                None
                if self.track.has_track(lat, lon, OFF_TRACK_M)
                else self.track.nearest_point(lat, lon, OFFSET_SEARCH_M)
            )
        return self._moved_to or (lat, lon)

    def _check_against_track(self, t: float, lat: float, lon: float) -> None:
        """Once per second: counts measured positions off the mapped railway. Where there is no
        track near enough to move them onto, the segment becomes GPS unreliable."""
        if self.track is None:
            return
        if self._offset_checked_t is not None and t - self._offset_checked_t < 1.0:
            return
        self._offset_checked_t = t
        if self.track.has_track(lat, lon, OFF_TRACK_M):
            self._off_track_since = None
            return
        self.quality.record("gps/lat", Issue.OFF_TRACK)
        if self.track.has_track(lat, lon, OFFSET_SEARCH_M):
            self._off_track_since = None
            return
        if self._off_track_since is None:
            self._off_track_since = t
        segment = self.current
        if t - self._off_track_since >= OFF_TRACK_HOLD_S and not segment.gps_unreliable:
            segment.mark_gps_unreliable("far from the mapped track")
            self._touch(segment)
            self._unreliable_from(t, segment)

    def _is_jumping(self, t: float, lat: float, lon: float) -> bool:
        """Has the position moved further in the last moment than a train can?"""
        recent = self._recent_positions
        recent.append((t, lat, lon))
        while t - recent[0][0] > JUMP_WINDOW_S:
            recent.popleft()
        return haversine_m(recent[0][1], recent[0][2], lat, lon) > JUMP_DISTANCE_M

    def _mark_jump(self, t: float, segment: TrackSegment) -> None:
        if segment.gps_unreliable:
            return
        segment.mark_gps_unreliable()
        self._touch(segment)
        self._unreliable_from(t, segment)

    def _unreliable_from(self, t: float, segment: TrackSegment) -> None:
        """The neighbour of an unreliable segment is uncertain; say so once per stretch."""
        before = self.segments.get(segment.id - 1)
        if before and not before.gps_unreliable:  # start of an unreliable stretch
            before.location_uncertain = True
            self._touch(before)
            self._event(
                t,
                "quality",
                f"GPS unreliable from segment {segment.id}: {segment.gps_problem}, "
                "vibration there cannot be located",
            )

    def _locate(self, t: float, lat: float, lon: float, distance_m: float) -> None:
        """Maintains the relation Train located_on TrackSegment and the segment's map path."""
        point = [round(lat, 5), round(lon, 5)]
        index = int(distance_m // SEGMENT_LEN_M)
        if self.current is None or index != self.current.id:
            previous = self.current
            if previous:
                self._leave(previous, t, distance_m)
            start = previous.path[-1] if previous and previous.path else point
            path = [] if self._jumping else [start, point]
            self.current = self.segments[index] = TrackSegment(index, path)
            self.current.location_uncertain = bool(previous and previous.gps_unreliable)
            self._entry = (t, distance_m)
            if not self._jumping:
                self._match_track(self.current, lat, lon)
            self._touch(self.current)
        elif not self._jumping and (
            not self.current.path
            or haversine_m(*self.current.path[-1], lat, lon) >= SEGMENT_PATH_STEP_M
        ):
            self.current.path.append(point)
            self._match_track(self.current, lat, lon)
            self._touch(self.current)
        self.train.segment = index

    def _read_track(self, lat: float, lon: float) -> None:
        """The bend of the mapped track at the train's position."""
        if self.track is None:
            return
        last = self._checked_at
        if last is not None and haversine_m(*last, lat, lon) < TRACK_READ_EVERY_M:
            return
        self._checked_at = (lat, lon)
        self.train.curvature = self.track.curvature(lat, lon, TRACK_MATCH_M)

    def _match_track(self, segment: TrackSegment, lat: float, lon: float) -> None:
        if self.track is None:
            return
        curvature = self.track.curvature(lat, lon, TRACK_MATCH_M)
        if curvature is not None:
            segment.curvatures.append(curvature)

    def _leave(self, segment: TrackSegment, t: float, distance_m: float) -> None:
        """A segment crossed at an impossible speed has no usable location data."""
        segment.close()
        self._touch(segment)
        entry_t, entry_m = self._entry
        if t <= entry_t:
            return
        segment.gps_speed_kmh = (distance_m - entry_m) / (t - entry_t) * 3.6
        self._touch(segment)
        if segment.gps_speed_kmh <= SEGMENT_MAX_SPEED_KMH or segment.gps_unreliable:
            return
        segment.mark_gps_unreliable()
        self._unreliable_from(t, segment)

    def _evaluate_motion(self, t: float, speed: SpeedEstimator) -> None:
        if not speed.ready or not speed.reliable:
            return
        if self._last_motion_eval is not None and t - self._last_motion_eval < 1.0:
            return
        self._last_motion_eval = t
        candidate = speed.motion_state
        if self.train.state is None:
            self.train.state = candidate
            return
        if candidate == self.train.state:
            self._candidate, self._candidate_count = None, 0
            return
        self._candidate_count = self._candidate_count + 1 if candidate == self._candidate else 1
        self._candidate = candidate
        if self._candidate_count >= MOTION_HOLD_COUNT:
            self.train.state = candidate
            self._event(t, "motion", f"Train is now {candidate} ({self.train.speed_kmh:.0f} km/h)")
            self._candidate, self._candidate_count = None, 0

    # ---- anomaly detection ---------------------------------------------------------------------
    def score_pending(self) -> None:
        """Score the completed vibration windows in one model call and apply the results."""
        with self.lock:
            pending, self._pending = self._pending, []
            epoch = self.epoch
        if not pending:
            return
        scorable = [not item.disturbed and self._can_score(item.window) for item in pending]
        judged = [item.window for item, ok in zip(pending, scorable, strict=True) if ok]
        assessments = iter(
            self.model.assess([w.features for w in judged], [w.speed_kmh for w in judged])
            if judged
            else []
        )
        with self.lock:
            if epoch != self.epoch:
                return
            for item, ok in zip(pending, scorable, strict=True):
                self._apply_window(item, next(assessments) if ok else None)

    def _can_score(self, window: Window) -> bool:
        if self.model is None:
            return False
        # never judge data the model was trained on
        if window.t0 <= self.model.meta.get("train_end", float("-inf")):
            return False
        # never judge conditions the model has not seen
        limit = self.model.meta.get("speed_max_kmh")
        in_range = limit is None or window.speed_kmh <= limit * SPEED_RANGE_MARGIN
        if not in_range and not self._out_of_range:
            self._event(
                window.t1,
                "quality",
                f"Speed {window.speed_kmh:.0f} km/h is above the training range "
                f"({limit:.0f} km/h): vibration is not scored",
            )
        self._out_of_range = not in_range
        return in_range

    def _apply_window(self, item: _PendingWindow, result: Assessment | None) -> None:
        window, segment = item.window, item.segment
        rms = window.features[0]
        flagged = None if result is None else result.score > self.model.threshold
        self._window_seq += 1
        entry = {
            "seq": self._window_seq,
            "t": window.t1,
            "rms": round(rms, 2),
            "score": None if result is None else round(result.score, 3),
            "flag": bool(flagged),
            "reason": result.reason if flagged else None,
            "axis": result.axis if flagged else None,
            "disturbed": item.disturbed,
            "speed_kmh": round(window.speed_kmh, 1),
            "seg": segment.id if segment else None,
        }
        self.windows.append(entry)
        self.evidence.add_window(entry)
        if item.disturbed:
            self._on_disturbed(item)
            return
        if segment is not None:
            cause = f"{result.reason}, {result.axis} axis" if flagged else None
            segment.add_window(rms, window.speed_kmh, flagged, cause)
            self._touch(segment)
        if result is None:
            return
        self.win_total += 1
        self.flag_total += int(flagged)
        self._recent_flags.append(flagged)
        # every one of the last windows unusual: a sustained event, shown as more serious
        sustained = sum(self._recent_flags) == ALERT_WINDOW_COUNT
        if (
            flagged
            and sum(self._recent_flags) >= ALERT_MIN_FLAGS
            and window.t1 - self._last_alert_t >= ALERT_COOLDOWN_S
        ):
            self._raise_alert(item, result)
        if sustained:
            self._escalate_alert(window.t1)
        change = self.drift.update(
            window.t1, self.model.normalise(window.features, window.speed_kmh)
        )
        if change:
            self._event(window.t1, "drift", change)

    def _on_disturbed(self, item: _PendingWindow) -> None:
        """Vibration while the sensor is moved says nothing about the track: it is shown, but
        not judged and not counted for the segment."""
        t = item.window.t1
        self.disturbed_total += 1
        self._recent_flags.clear()
        if item.segment is not None:
            item.segment.disturbed += 1
            self._touch(item.segment)
        seg = item.segment.id if item.segment else None
        self._disturbance_version += 1
        if t - self._last_disturbed_t > 2 * GAP_S:
            self.disturbances.append(
                {"id": len(self.disturbances) + 1, "from": format_utc(t), "seg": seg}
            )
            self._event(t, "sensor", f"Sensor disturbed in segment {seg}: vibration not judged")
        self.disturbances[-1].update(to=format_utc(t), version=self._disturbance_version)
        self._last_disturbed_t = t

    def _raise_alert(self, item: _PendingWindow, result: Assessment) -> None:
        window, segment = item.window, item.segment
        rms = window.features[0]
        self._last_alert_t = window.t1
        note = ""
        if segment is not None:
            segment.add_alert()
            self._touch(segment)
            if segment.gps_unreliable or segment.location_uncertain:
                note = ", location uncertain"
        self._add_alert(item, result)
        self._event(
            window.t1,
            "anomaly",
            f"Abnormal vibration in segment {segment.id if segment else '?'}: {result.reason} "
            f"(RMS {rms:.0f} mg at {window.speed_kmh:.0f} km/h){note}",
        )

    def _add_alert(self, item: _PendingWindow, result: Assessment) -> None:
        lat, lon = item.position
        if lat is None:
            return
        self._alert_version += 1
        alert = {
            "id": len(self.alerts) + 1,
            "version": self._alert_version,
            "t": item.window.t1,
            "clock": format_utc(item.window.t1),
            "lat": lat,
            "lon": lon,
            "adjusted": item.adjusted,
            "motion": item.motion,
            "rms": round(item.window.features[0], 1),
            "speed_kmh": round(item.window.speed_kmh, 1),
            "seg": item.segment.id if item.segment else None,
            "severity": "warning",
            "reason": result.reason,
            "axis": result.axis,
            "score": round(result.score, 3),
            "drifting": self.drift.active,  # judged while conditions differed from training
            "near": [] if self.track is None else self.track.features_near(lat, lon, NEAR_ALARM_M),
        }
        self.alerts.append(alert)
        self.evidence.open(alert, self.windows)

    def _escalate_alert(self, t: float) -> None:
        """The latest alert turns serious if its vibration goes on."""
        if not self.alerts:
            return
        alert = self.alerts[-1]
        if alert["severity"] == "warning" and t - alert["t"] < ALERT_COOLDOWN_S:
            self._alert_version += 1
            alert.update(severity="serious", version=self._alert_version)
            segment = self.segments.get(alert["seg"])
            if segment is not None:
                segment.add_serious_alert()
                self._touch(segment)
            self._event(t, "anomaly", f"Sustained abnormal vibration in segment {alert['seg']}")

    # ---- evidence ----------------------------------------------------------------------------
    def alert_evidence(self, alert_id: int) -> dict | None:
        with self.lock:
            record = self.evidence.get(alert_id)
            if record is None:
                return None
            alert = self.alerts[alert_id - 1]
            segment = self.segments.get(alert["seg"])
            windows = list(record["windows"])
            return {
                "alert": dict(alert),
                "section": None if segment is None else segment.to_dict(),
                "windows": windows,
                "notes": reliability_notes(segment, windows, alert["drifting"]),
                "threshold": self.model.threshold,
            }

    def section_evidence(self, segment_id: int) -> dict | None:
        with self.lock:
            segment = self.segments.get(segment_id)
            if segment is None:
                return None
            windows = [w for w in self.windows if w["seg"] == segment_id]
            return {
                "section": segment.to_dict(),
                "alerts": [dict(a) for a in self.alerts if a["seg"] == segment_id],
                "windows": windows,
                "notes": reliability_notes(segment, windows, drifting=False),
                "threshold": None if self.model is None else self.model.threshold,
            }

    # ---- output --------------------------------------------------------------------
    def snapshot(self) -> dict:
        with self.lock:
            now = self.data_t
            sensors = {
                name: {
                    "v": value,
                    "age": None if t is None or now is None else round(now - t, 1),
                    "unit": BY_NAME[name].unit,
                    "mode": BY_NAME[name].mode,
                    "issues": dict(self.quality.counts.get(name, {})),
                }
                for name, (t, value) in self.sensors.items()
            }
            replay = {k: v for k, v in self.replay.items() if k != "sent"}
            if now and "start" in replay and "end" in replay:
                span = max(replay["end"] - replay["start"], 1)
                replay["progress"] = round(min(1.0, max(0.0, (now - replay["start"]) / span)), 4)
            model = self.model
            return {
                "epoch": self.epoch,
                "data_t": now,
                "clock": None if now is None else format_utc(now),
                "date": None if now is None else format_utc(now, "%Y-%m-%d"),
                "train": self.train.to_dict(),
                "env": dict(self.env),
                "sensors": sensors,
                "drift": self.drift.to_dict(),
                "replay": replay,
                "received": self.msg_count,
                "limits": {
                    "speed_min": REPLAY_SPEED_MIN,
                    "speed_max": REPLAY_SPEED_MAX,
                    "stale_s": STALE_SENSOR_S,
                },
                "ml": {
                    "enabled": model is not None,
                    "threshold": model.threshold if model else None,
                    "algorithm": model.meta.get("algorithm") if model else None,
                    "train_end": format_utc(model.meta["train_end"]) if model else None,
                    # where the vibration dial turns orange and red: above 99 % of the training
                    # period, and above anything seen in it
                    "rms_p99": model.meta.get("rms_p99") if model else None,
                    "rms_max": model.meta.get("rms_max") if model else None,
                },
            }

    def delta(self, cursor: dict | None = None) -> tuple[dict, dict]:
        """Changes since `cursor` (one per dashboard client). None returns recent history."""
        with self.lock:
            if cursor is None:
                segments = list(self.segments.values())
                windows = list(self.windows)[-300:]
                events = list(self.events)[-100:]
                alerts = self.alerts
                disturbances = self.disturbances
            else:
                disturbances = [
                    d for d in self.disturbances if d["version"] > cursor["disturbance"]
                ]
                alerts = [a for a in self.alerts if a["version"] > cursor["alert"]]
                segments = [s for s in self.segments.values() if s.version > cursor["segment"]]
                windows = [w for w in self.windows if w["seq"] > cursor["window"]]
                events = [e for e in self.events if e["seq"] > cursor["event"]]
            cursor = {
                "segment": self._segment_version,
                "window": self._window_seq,
                "event": self._event_seq,
                "alert": self._alert_version,
                "disturbance": self._disturbance_version,
            }
            changes = {
                "segments": [s.to_dict() for s in segments],
                "windows": windows,
                "alerts": [dict(a) for a in alerts],
                "disturbances": [dict(d) for d in disturbances],
                "events": [
                    dict(e, clock="-" if e["t"] is None else format_utc(e["t"])) for e in events
                ],
            }
            return changes, cursor

    def stats(self) -> dict:
        """Validation: messages sent by the replay vs received here, and failed checks."""
        with self.lock:
            sent = self.replay.get("sent")
            sensors = []
            for sensor in SENSORS:
                topic = sensor_topic(sensor.name)
                sensors.append(
                    {
                        "topic": topic,
                        "mode": sensor.mode,
                        "kind": sensor.kind,
                        "received": self.received.get(topic, 0),
                        "sent": None if sent is None else sent.get(topic, 0),
                        "issues": dict(self.quality.counts.get(sensor.name, {})),
                    }
                )
            return {
                "replay_state": self.replay.get("state"),
                "replay_speed": self.replay.get("speed"),
                "lag_ms": self.replay.get("lag_ms"),
                "windows_scored": self.win_total,
                "windows_flagged": self.flag_total,
                "windows_disturbed": self.disturbed_total,
                "sensors": sensors,
            }
