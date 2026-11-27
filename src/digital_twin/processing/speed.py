"""Speed, acceleration, motion state and travelled distance from GPS positions."""

from collections import deque

from ..config import (
    ACCEL_THRESHOLD_MS2,
    ACCEL_WINDOW_S,
    DISTANCE_DEAD_BAND_M,
    MAX_SPEED_KMH,
    SPEED_MIN_BASELINE_S,
    SPEED_SAMPLE_EVERY_S,
    SPEED_WINDOW_S,
    STOP_SPEED_MS,
)
from .geo import haversine_m


class SpeedEstimator:
    """GPS positions change in almost every 40 Hz row, so they contain jitter. Speed is the
    displacement over a ~6 s window; distance only counts movement beyond a dead band.

    A speed above `max_speed_kmh` is rejected: the last plausible speed is kept and
    `reliable` is False until the positions make sense again.
    """

    def __init__(self, max_speed_kmh: float = MAX_SPEED_KMH, distance_m: float = 0.0) -> None:
        self.max_speed_ms = max_speed_kmh / 3.6
        self.cum_m = distance_m
        self.speed_ms = 0.0
        self.accel = 0.0
        self.ready = False  # True once there is a plausible speed
        self.reliable = True
        self.rejected = 0  # number of rejected speed samples
        self._positions: deque[tuple[float, float, float]] = deque()
        self._speeds: deque[tuple[float, float]] = deque()
        self._anchor: tuple[float, float] | None = None

    def update(self, t: float, lat: float, lon: float) -> None:
        if self._anchor is None:
            self._anchor = (lat, lon)
            self._positions.append((t, lat, lon))
            return
        moved = haversine_m(*self._anchor, lat, lon)
        if moved >= DISTANCE_DEAD_BAND_M:
            self.cum_m += moved
            self._anchor = (lat, lon)
        if t - self._positions[-1][0] < SPEED_SAMPLE_EVERY_S:
            return
        self._positions.append((t, lat, lon))
        while t - self._positions[0][0] > SPEED_WINDOW_S:
            self._positions.popleft()
        self._update_speed(t, lat, lon)
        self._update_acceleration(t)

    def _update_speed(self, t: float, lat: float, lon: float) -> None:
        t0, lat0, lon0 = self._positions[0]
        dt = t - t0
        if dt < SPEED_MIN_BASELINE_S:
            return
        speed = haversine_m(lat0, lon0, lat, lon) / dt
        if speed > self.max_speed_ms:
            self.reliable = False
            self.rejected += 1
            self.accel = 0.0
            self._speeds.clear()
            return
        self.reliable = True
        self.ready = True
        self.speed_ms = speed if speed >= STOP_SPEED_MS else 0.0

    def _update_acceleration(self, t: float) -> None:
        if not self.reliable:
            return
        if self.ready and (not self._speeds or t - self._speeds[-1][0] >= 1.0):
            self._speeds.append((t, self.speed_ms))
        while self._speeds and t - self._speeds[0][0] > ACCEL_WINDOW_S:
            self._speeds.popleft()
        if self._speeds and t - self._speeds[0][0] >= 3.0:
            self.accel = (self.speed_ms - self._speeds[0][1]) / (t - self._speeds[0][0])

    @property
    def speed_kmh(self) -> float:
        return self.speed_ms * 3.6

    @property
    def motion_state(self) -> str:
        if self.speed_ms < STOP_SPEED_MS:
            return "stopped"
        if self.accel > ACCEL_THRESHOLD_MS2:
            return "accelerating"
        if self.accel < -ACCEL_THRESHOLD_MS2:
            return "braking"
        return "cruising"
