"""The sensor catalogue: every informative column of the dataset is one sensor.

All sensors are periodic. Slow sensors are logged at 40 Hz by repeating their last value, so the
replay publishes those only when the logged value changes.
"""

from dataclasses import dataclass
from enum import StrEnum


class PublishMode(StrEnum):
    EVERY_ROW = "every_row"
    ON_CHANGE = "on_change"


@dataclass(frozen=True)
class Sensor:
    name: str  # topic suffix
    column: str  # column in vibration_raw.csv
    mode: PublishMode
    unit: str
    changes_per_s: float  # measured on the dataset
    kind: str = "periodic"


_ROW = PublishMode.EVERY_ROW
_CHANGE = PublishMode.ON_CHANGE

SENSORS: tuple[Sensor, ...] = (
    Sensor("gps/lat", "LATITUDE", _ROW, "deg", 37.2),
    Sensor("gps/lon", "LONGITUDE", _ROW, "deg", 39.4),
    Sensor("gps/alt", "ALTITUDE", _CHANGE, "m", 9.0),
    Sensor("imu/accel_x", "ACCEL_X", _ROW, "mg", 39.2),
    Sensor("imu/accel_y", "ACCEL_Y", _ROW, "mg", 38.9),
    Sensor("imu/accel_z", "ACCEL_Z", _ROW, "mg", 39.8),
    Sensor("imu/gyro_x", "GYRO_X", _ROW, "raw", 1.1),
    Sensor("imu/gyro_y", "GYRO_Y", _ROW, "raw", 3.1),
    Sensor("imu/gyro_z", "GYRO_Z", _ROW, "raw", 0.8),
    Sensor("mag/x", "MAG_X", _CHANGE, "uT", 7.7),
    Sensor("mag/y", "MAG_Y", _CHANGE, "uT", 7.7),
    Sensor("mag/z", "MAG_Z", _CHANGE, "uT", 7.7),
    Sensor("nav/heading", "HEADING", _CHANGE, "deg", 7.9),
    Sensor("env/temperature", "TEMPERATURE", _CHANGE, "C", 2.4),
    Sensor("env/humidity", "HUMIDITY", _CHANGE, "%", 9.3),
    Sensor("env/pressure", "PRESSURE", _CHANGE, "Pa", 10.2),
)

BY_NAME = {sensor.name: sensor for sensor in SENSORS}

ACCEL_NAMES = ("imu/accel_x", "imu/accel_y", "imu/accel_z")
GPS_NAMES = ("gps/lat", "gps/lon")
GYRO_NAMES = ("imu/gyro_x", "imu/gyro_y", "imu/gyro_z")
