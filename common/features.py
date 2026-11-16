"""Streaming signal processing shared by training and the twin.

Training and the live twin use exactly this code, so the model sees the same features
offline and online (no train/serve skew).
"""
import math
from collections import deque

import numpy as np

from .config import (ACCEL_THRESHOLD, MIN_WINDOW_SAMPLES, STOP_SPEED_MS, WINDOW_S)

FEATURES = ["rms", "std_x", "std_y", "std_z", "peak", "kurt_z", "speed_kmh"]


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


class Aligner:
    """Sensors publish separately (one message each). This joins messages that carry the
    same timestamp back into one sample, e.g. accel_x + accel_y + accel_z."""

    def __init__(self, names, max_pending=2000):
        self.n = len(names)
        self.pending = {}
        self.max_pending = max_pending

    def add(self, name, t, v):
        slot = self.pending.get(t)
        if slot is None:
            slot = self.pending[t] = {}
            if len(self.pending) > self.max_pending:
                self.pending.pop(next(iter(self.pending)))
        slot[name] = v
        if len(slot) == self.n:
            del self.pending[t]
            return slot
        return None


class SpeedEstimator:
    """Speed, acceleration and travelled distance from the GPS position stream.

    The GPS values change in almost every 40 Hz row, so they contain jitter. Speed is the
    displacement over a ~6 s window, distance only counts when the train moved > 10 m
    away from the last anchor point."""

    def __init__(self, window_s=6.0, sample_every_s=0.5, dead_m=10.0):
        self.window_s, self.sample_every_s, self.dead_m = window_s, sample_every_s, dead_m
        self.buf = deque()
        self.hist = deque()
        self.anchor = None
        self.cum_m = 0.0
        self.speed_ms = 0.0
        self.accel = 0.0
        self.ready = False        # True once >= 2 s of GPS give a valid speed

    def update(self, t, lat, lon):
        if self.anchor is None:
            self.anchor = (lat, lon)
            self.buf.append((t, lat, lon))
            return
        d = haversine_m(self.anchor[0], self.anchor[1], lat, lon)
        if d >= self.dead_m:
            self.cum_m += d
            self.anchor = (lat, lon)
        if t - self.buf[-1][0] < self.sample_every_s:
            return
        self.buf.append((t, lat, lon))
        while t - self.buf[0][0] > self.window_s:
            self.buf.popleft()
        t0, la0, lo0 = self.buf[0]
        dt = t - t0
        if dt >= 2.0:
            v = haversine_m(la0, lo0, lat, lon) / dt
            self.speed_ms = v if v >= STOP_SPEED_MS else 0.0
            self.ready = True
        if self.ready and (not self.hist or t - self.hist[-1][0] >= 1.0):
            self.hist.append((t, self.speed_ms))
        while self.hist and t - self.hist[0][0] > 6.0:
            self.hist.popleft()
        if self.hist and t - self.hist[0][0] >= 3.0:
            self.accel = (self.speed_ms - self.hist[0][1]) / (t - self.hist[0][0])

    @property
    def motion_state(self) -> str:
        if self.speed_ms < STOP_SPEED_MS:
            return "stopped"
        if self.accel > ACCEL_THRESHOLD:
            return "accelerating"
        if self.accel < -ACCEL_THRESHOLD:
            return "braking"
        return "cruising"


def window_features(a: np.ndarray, speed_kmh: float) -> list:
    """a: (n, 3) array of accelerometer samples of one window."""
    d = a - a.mean(axis=0)                       # remove gravity / sensor offset
    mag = np.sqrt((d ** 2).sum(axis=1))
    rms = float(np.sqrt((mag ** 2).mean()))
    std = d.std(axis=0)
    peak = float(np.abs(d).max())
    z = d[:, 2]
    m2 = float((z ** 2).mean())
    kurt = float((z ** 4).mean() / m2 ** 2) if m2 > 1e-9 else 0.0
    return [rms, float(std[0]), float(std[1]), float(std[2]), peak, kurt, float(speed_kmh)]


class FeatureStream:
    """Cuts the accelerometer stream into windows of WINDOW_S seconds (data time) and
    computes one feature vector per window. GPS samples feed the speed estimator."""

    def __init__(self, window_s=WINDOW_S, min_samples=MIN_WINDOW_SAMPLES):
        self.window_s, self.min_samples = window_s, min_samples
        self.speed = SpeedEstimator()
        self._t0 = None
        self._t_last = None
        self._buf = []

    def add_gps(self, t, lat, lon):
        self.speed.update(t, lat, lon)

    def add_accel(self, t, x, y, z):
        """Returns a finished window (dict) or None."""
        out = None
        if self._t0 is not None and (t < self._t0 or t - self._t0 >= self.window_s):
            if t >= self._t0:
                out = self._close()
            self._buf, self._t0 = [], None
        if self._t0 is None:
            self._t0 = t
        self._buf.append((x, y, z))
        self._t_last = t
        return out

    def _close(self):
        if len(self._buf) < self.min_samples:
            return None
        sp = self.speed.speed_ms * 3.6
        return {"t0": self._t0, "t1": self._t_last, "n": len(self._buf), "speed_kmh": sp,
                "feat": window_features(np.asarray(self._buf, dtype=float), sp)}
