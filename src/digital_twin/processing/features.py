"""Vibration windows and their features.

Training and the live twin use exactly this code, so the model sees the same features offline
and online (no train/serve skew).
"""

from collections.abc import Iterator
from dataclasses import dataclass, field

import numpy as np

from ..config import MIN_WINDOW_SAMPLES, WINDOW_S
from .speed import SpeedEstimator

FEATURES = ["rms", "std_x", "std_y", "std_z", "peak_x", "peak_y", "peak_z"]


@dataclass(frozen=True)
class Window:
    t0: float
    t1: float
    n: int
    speed_kmh: float
    features: list[float]
    gyro_max: float  # largest rotation reading of any axis: is the sensor being moved?
    samples: np.ndarray = field(repr=False, compare=False)  # (n, 3) accelerometer values


def window_features(samples: np.ndarray) -> list[float]:
    """samples: (n, 3) accelerometer values of one window. Returned in the order of FEATURES."""
    centred = samples - samples.mean(axis=0)  # remove gravity and sensor offset
    rms = float(np.sqrt((centred**2).sum(axis=1).mean()))
    std = centred.std(axis=0)
    peak = np.abs(centred).max(axis=0)
    return [rms, *(float(v) for v in std), *(float(v) for v in peak)]


class FeatureStream:
    """Cuts the accelerometer stream into windows of WINDOW_S seconds of data time."""

    def __init__(self, speed: SpeedEstimator | None = None) -> None:
        self.speed = speed or SpeedEstimator()
        self._t0: float | None = None
        self._t_last = 0.0
        self._samples: list[tuple[float, float, float]] = []
        self._gyro_max = 0.0

    def add_gps(self, t: float, lat: float, lon: float) -> None:
        self.speed.update(t, lat, lon)

    def add_gyro(self, value: float) -> None:
        """A rotation reading of the row last given to `add_accel` (gyro follows accel)."""
        self._gyro_max = max(self._gyro_max, abs(value))

    def add_accel(self, t: float, x: float, y: float, z: float) -> Window | None:
        """Returns the previous window when this sample starts a new one."""
        finished = None
        if self._t0 is not None and (t < self._t0 or t - self._t0 >= WINDOW_S):
            if t >= self._t0:
                finished = self._close()
            self._samples, self._t0, self._gyro_max = [], None, 0.0
        if self._t0 is None:
            self._t0 = t
        self._samples.append((x, y, z))
        self._t_last = t
        return finished

    def _close(self) -> Window | None:
        if len(self._samples) < MIN_WINDOW_SAMPLES:
            return None
        samples = np.asarray(self._samples, dtype=float)
        return Window(
            t0=self._t0,
            t1=self._t_last,
            n=len(samples),
            speed_kmh=self.speed.speed_kmh,
            features=window_features(samples),
            gyro_max=self._gyro_max,
            samples=samples,
        )


def iter_windows(
    t: np.ndarray,
    lat: np.ndarray,
    lon: np.ndarray,
    accel: np.ndarray,
    gyro: np.ndarray | None = None,
    stream: FeatureStream | None = None,
) -> Iterator[Window]:
    """Offline equivalent of the live stream, applying the same checks the twin applies:
    rows repeating the previous timestamp and non-numeric values are not used."""
    stream = stream or FeatureStream()
    previous = None
    for i in range(len(t)):
        if t[i] == previous:
            continue
        previous = t[i]
        if np.isfinite(lat[i]) and np.isfinite(lon[i]):
            stream.add_gps(t[i], lat[i], lon[i])
        if np.isfinite(accel[i]).all():
            window = stream.add_accel(t[i], *accel[i])
            if window is not None:
                yield window
        if gyro is not None:
            for value in gyro[i]:
                if np.isfinite(value):
                    stream.add_gyro(value)
