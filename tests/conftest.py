"""Shared test helpers: a small recording in the format of vibration_raw.csv."""

import numpy as np
import pandas as pd
import pytest

from digital_twin.sensors import SENSORS

SPEED_MS = 50.0  # the synthetic train drives north at a constant 180 km/h
HZ = 40


def make_recording(seconds: float = 30.0) -> pd.DataFrame:
    n = int(seconds * HZ)
    t = np.arange(n) / HZ
    stamps = pd.Timestamp("2025-05-14T07:00:00Z") + pd.to_timedelta(t, unit="s")
    rng = np.random.default_rng(0)
    data = {"TIMESTAMP": stamps.strftime("%Y-%m-%dT%H:%M:%S.%f").str[:-3] + "Z"}
    for sensor in SENSORS:
        data[sensor.column] = np.zeros(n, dtype=int)
    data["LATITUDE"] = np.round(40.0 + SPEED_MS * t / 111_195, 6)
    data["LONGITUDE"] = np.full(n, -3.0)
    for column in ("ACCEL_X", "ACCEL_Y", "ACCEL_Z"):
        data[column] = rng.integers(-20, 20, n)
    data["TEMPERATURE"] = np.repeat(["22.729999542236328", "22.75"], [n // 2, n - n // 2])
    data["PRESSURE"] = np.full(n, "94000.5")
    return pd.DataFrame(data)


@pytest.fixture
def recording_file(tmp_path):
    path = tmp_path / "recording.csv"
    make_recording().to_csv(path, index=False)
    return str(path)
