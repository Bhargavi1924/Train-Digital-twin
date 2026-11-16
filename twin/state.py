"""Step 3 + 4: the representation model of the digital twin.

No network code in here: `TwinState.handle(topic, t, value)` is called for every sensor
message, so the model can be unit-tested without a broker.

Entities
  Train        position, speed, motion state (stopped/accelerating/cruising/braking),
               distance travelled, current track segment
  TrackSegment 1 km piece of the route: vibration statistics, share of anomalous windows,
               health (pending / normal / elevated / anomalous)
  Sensor       last value, age (data time), message count, bad-quality count
  Environment  temperature, humidity, pressure with a quality flag
  Window       1 s vibration window with its anomaly score (the ML result)
Relations     Train --located_on--> TrackSegment --next--> TrackSegment
Events        motion state change, anomaly alert, data gap, bad sensor value, drift on/off
"""
import threading
from collections import deque
from datetime import datetime, timezone

from common.config import (ALERT_COOLDOWN_S, ANOMALOUS_RATE, BY_NAME, DRIFT_SIGMA,
                           DRIFT_WINDOWS, ELEVATED_RATE, GAP_S, SEGMENT_LEN_M, SENSORS,
                           TOPIC_ROOT, VALID_RANGE)
from common.features import Aligner, FeatureStream, haversine_m

ACC_NAMES = ("imu/accel_x", "imu/accel_y", "imu/accel_z")
GPS_NAMES = ("gps/lat", "gps/lon")


class Segment:
    def __init__(self, idx, path):
        self.id = idx
        self.path = path                  # [[lat, lon], ...] for the map
        self.n = self.n_scored = self.n_anom = self.alerts = 0   # n = all windows, n_scored = ML scored
        self.rms_sum = self.rms_max = self.speed_sum = 0.0
        self.state = "pending"
        self.ver = 0

    def update_health(self, has_model):
        if not has_model or self.n_scored < 3:
            self.state = "pending"
            return
        rate = self.n_anom / self.n_scored
        if rate >= ANOMALOUS_RATE and self.n_anom >= 2:
            self.state = "anomalous"
        elif rate >= ELEVATED_RATE and self.n_anom >= 1:
            self.state = "elevated"
        else:
            self.state = "normal"

    def to_dict(self):
        n = max(self.n, 1)
        return {"id": self.id, "state": self.state, "n": self.n, "n_scored": self.n_scored,
                "n_anom": self.n_anom, "alerts": self.alerts, "rms_mean": round(self.rms_sum / n, 1),
                "rms_max": round(self.rms_max, 1), "speed_kmh": round(self.speed_sum / n, 1),
                "path": self.path}


class TwinState:
    def __init__(self, model=None):
        self.lock = threading.RLock()
        self.model = model
        self.epoch = 0
        self._init()

    # ------------------------------------------------------------------ lifecycle
    def _init(self):
        self.fs = FeatureStream()
        self.gps_align = Aligner(GPS_NAMES)
        self.acc_align = Aligner(ACC_NAMES)
        self.sensors = {}                 # name -> [t_last, value]
        self.received = {}                # topic -> message count
        self.invalid = {}                 # name -> number of out-of-range values
        self.env = {}                     # name -> {"v", "ok"}
        self.msg_count = 0
        self.data_t = None
        self.train = {"lat": None, "lon": None, "speed_kmh": 0.0, "state": None,
                      "heading": None, "altitude": None, "distance_km": 0.0, "segment": None}
        self.segments = {}
        self.cur = None
        self.seg_ver = self.win_seq = self.evt_seq = 0
        self.windows = deque(maxlen=3000)
        self.events = deque(maxlen=500)
        self.recent_flags = deque(maxlen=3)
        self.scores = deque(maxlen=DRIFT_WINDOWS)
        self.last_alert_t = -1e18
        self.flag_total = self.win_total = 0
        self.drift = {"active": False, "shift": None, "rate": None}
        self.out_of_range = False         # speed above the range the model was trained on
        self.replay = {}
        self._last_eval = None
        self._cand, self._cand_n = None, 0

    def reset(self):
        with self.lock:
            self._init()
            self.epoch += 1

    # ------------------------------------------------------------------ input
    def handle_status(self, d):
        """Message from the replay application (progress, summary)."""
        with self.lock:
            if d.get("state") == "started":
                self.reset()
            self.replay = d

    def handle(self, topic, t, v):
        """One sensor message. `t` = dataset timestamp (epoch s), `v` = value."""
        name = topic[len(TOPIC_ROOT) + 1:]
        with self.lock:
            self.msg_count += 1
            self.received[topic] = self.received.get(topic, 0) + 1
            if self.data_t is not None and t - self.data_t > GAP_S:
                self._event(t, "gap", f"No sensor data for {t - self.data_t:.1f} s")
            if self.data_t is None or t > self.data_t:
                self.data_t = t
            self.sensors[name] = [t, v]

            rng = VALID_RANGE.get(name)
            ok = rng is None or rng[0] <= v <= rng[1]
            if not ok:
                self.invalid[name] = self.invalid.get(name, 0) + 1
                if self.invalid[name] == 1:
                    self._event(t, "quality", f"Implausible {name} value {v:g} ignored")

            if name in GPS_NAMES:
                s = self.gps_align.add(name, t, v)
                if s:
                    self._on_gps(t, s["gps/lat"], s["gps/lon"])
            elif name in ACC_NAMES:
                s = self.acc_align.add(name, t, v)
                if s:
                    w = self.fs.add_accel(t, *(s[k] for k in ACC_NAMES))
                    if w:
                        self._on_window(w)
            elif name == "gps/alt":
                self.train["altitude"] = v if ok else None
            elif name == "nav/heading":
                self.train["heading"] = v
            elif name.startswith("env/"):
                self.env[name] = {"v": v, "ok": ok}

    # ------------------------------------------------------------------ derived state
    def _event(self, t, kind, msg):
        self.evt_seq += 1
        self.events.append({"seq": self.evt_seq, "t": t, "type": kind, "msg": msg})

    def _bump(self, seg):
        self.seg_ver += 1
        seg.ver = self.seg_ver

    def _on_gps(self, t, lat, lon):
        self.fs.add_gps(t, lat, lon)
        sp = self.fs.speed
        tr = self.train
        tr.update(lat=lat, lon=lon, speed_kmh=round(sp.speed_ms * 3.6, 1),
                  distance_km=round(sp.cum_m / 1000, 3))
        idx = int(sp.cum_m // SEGMENT_LEN_M)
        if self.cur is None or idx != self.cur.id:       # relation: Train located_on Segment
            start = self.cur.path[-1] if self.cur else [round(lat, 5), round(lon, 5)]
            seg = Segment(idx, [start, [round(lat, 5), round(lon, 5)]])
            self.segments[idx] = seg
            self.cur = seg
            self._bump(seg)
        else:
            last = self.cur.path[-1]
            if haversine_m(last[0], last[1], lat, lon) >= 100:
                self.cur.path.append([round(lat, 5), round(lon, 5)])
                self._bump(self.cur)
        tr["segment"] = self.cur.id
        self._eval_motion(t, sp)

    def _eval_motion(self, t, sp):
        if not sp.ready or (self._last_eval is not None and t - self._last_eval < 1.0):
            return
        self._last_eval = t
        cand = sp.motion_state
        cur = self.train["state"]
        if cur is None:
            self.train["state"] = cand
            return
        if cand == cur:
            self._cand, self._cand_n = None, 0
            return
        self._cand_n = self._cand_n + 1 if cand == self._cand else 1
        self._cand = cand
        if self._cand_n >= 3:                            # state must hold for 3 s
            self.train["state"] = cand
            self._event(t, "motion", f"Train is now {cand} ({self.train['speed_kmh']:.0f} km/h)")
            self._cand, self._cand_n = None, 0

    def _on_window(self, w):
        """A new 1 s vibration window: run the ML model and update the representation."""
        self.win_seq += 1
        feat = w["feat"]
        score = flagged = None
        if self.model is not None:
            # Do not judge conditions the model never saw: faster than the training data
            limit = self.model.meta.get("speed_max_kmh")
            in_range = limit is None or w["speed_kmh"] <= limit * 1.05
            if in_range:
                score = self.model.score(feat)
                flagged = score < self.model.threshold
            elif not self.out_of_range:
                self._event(w["t1"], "quality",
                            f"Speed {w['speed_kmh']:.0f} km/h is above the training range "
                            f"({limit:.0f} km/h): vibration is not scored. Retrain with more data.")
            self.out_of_range = not in_range
        seg = self.cur
        self.windows.append({
            "seq": self.win_seq, "t": w["t1"], "rms": round(feat[0], 2),
            "score": None if score is None else round(score, 4),
            "flag": bool(flagged), "speed_kmh": round(w["speed_kmh"], 1),
            "seg": seg.id if seg else None})
        if seg is not None:
            seg.n += 1
            seg.rms_sum += feat[0]
            seg.rms_max = max(seg.rms_max, feat[0])
            seg.speed_sum += w["speed_kmh"]
            if score is not None:
                seg.n_scored += 1
                seg.n_anom += 1 if flagged else 0
            seg.update_health(self.model is not None)
            self._bump(seg)
        if score is None:
            return
        self.win_total += 1
        self.flag_total += 1 if flagged else 0
        self.recent_flags.append(bool(flagged))
        if flagged and sum(self.recent_flags) >= 2 and w["t1"] - self.last_alert_t >= ALERT_COOLDOWN_S:
            self.last_alert_t = w["t1"]
            if seg is not None:
                seg.alerts += 1
            self._event(w["t1"], "anomaly",
                        f"Abnormal vibration in segment {seg.id if seg else '?'} "
                        f"(RMS {feat[0]:.0f} mg at {w['speed_kmh']:.0f} km/h)")
        self._update_drift(w["t1"], score)

    def _update_drift(self, t, score):
        """Drift indicator: has the score distribution moved away from the training data?"""
        self.scores.append(score)
        if len(self.scores) < DRIFT_WINDOWS // 2:      # wait for 2.5 min of windows
            return
        meta = self.model.meta
        mean = sum(self.scores) / len(self.scores)
        shift = (mean - meta["score_mean"]) / max(meta["score_std"], 1e-9)
        active = abs(shift) > DRIFT_SIGMA
        if active != self.drift["active"]:
            self._event(t, "drift", "Drift detected: scores differ from the training period "
                        f"({shift:+.1f} sigma). Consider retraining." if active
                        else "Drift indicator back to normal")
        self.drift = {"active": active, "shift": round(shift, 2),
                      "rate": round(self.flag_total / max(self.win_total, 1), 3)}

    # ------------------------------------------------------------------ output
    @staticmethod
    def _hms(t):
        return None if t is None else datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M:%S")

    def snapshot(self):
        with self.lock:
            d = self.data_t
            sensors = {n: {"v": v, "age": round(d - t, 1), "unit": BY_NAME[n].unit}
                       for n, (t, v) in self.sensors.items() if d is not None and n in BY_NAME}
            rep = dict(self.replay)
            rep.pop("sent", None)
            if rep.get("end") and rep.get("start") and d:
                rep["progress"] = round(min(1.0, max(0.0, (d - rep["start"]) /
                                                     max(rep["end"] - rep["start"], 1))), 4)
            return {"epoch": self.epoch, "data_t": d, "clock": self._hms(d),
                    "date": None if d is None else datetime.fromtimestamp(d, timezone.utc).strftime("%Y-%m-%d"),
                    "train": dict(self.train), "env": dict(self.env), "sensors": sensors,
                    "drift": dict(self.drift), "replay": rep, "received": self.msg_count,
                    "ml": {"enabled": self.model is not None,
                           "threshold": self.model.threshold if self.model else None,
                           "algorithm": self.model.meta.get("algorithm") if self.model else None}}

    def delta(self, cur, init=False):
        """Changes since the cursor `cur` (per websocket client). init=True sends history."""
        with self.lock:
            if init:
                segs = [s.to_dict() for s in self.segments.values()]
                wins = list(self.windows)[-300:]
                evts = list(self.events)[-100:]
            else:
                segs = [s.to_dict() for s in self.segments.values() if s.ver > cur["seg"]]
                wins = [w for w in self.windows if w["seq"] > cur["win"]]
                evts = [e for e in self.events if e["seq"] > cur["evt"]]
            cur = {"seg": self.seg_ver, "win": self.win_seq, "evt": self.evt_seq}
            return {"segments": segs, "windows": wins,
                    "events": [dict(e, clock=self._hms(e["t"])) for e in evts]}, cur

    def stats(self):
        """Validation helper: messages sent by the replay vs received by the twin."""
        with self.lock:
            sent = self.replay.get("sent")
            rows = []
            for s in SENSORS:
                tp = f"{TOPIC_ROOT}/{s.name}"
                rows.append({"topic": tp, "mode": s.mode, "kind": s.kind,
                             "received": self.received.get(tp, 0),
                             "sent": None if sent is None else sent.get(tp, 0),
                             "invalid": self.invalid.get(s.name, 0)})
            return {"replay_state": self.replay.get("state"), "lag_ms": self.replay.get("lag_ms"),
                    "windows_scored": self.win_total, "windows_flagged": self.flag_total,
                    "sensors": rows}
