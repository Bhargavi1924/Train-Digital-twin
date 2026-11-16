"""Shared definitions used by the replay, the training script and the twin.

Every column of the dataset that carries information becomes one sensor with
its own MQTT topic:  train/<name>   (e.g. train/imu/accel_x).
All sensors in this dataset are PERIODIC (none is event based).
"""
from dataclasses import dataclass

TOPIC_ROOT = "train"
STATUS_TOPIC = "replay/status"      # progress / summary published by the replay


@dataclass(frozen=True)
class Sensor:
    name: str       # topic suffix
    column: str     # column in vibration_raw.csv
    mode: str       # "every_row": one message per CSV row (sensor sampled at ~40 Hz)
                    # "on_change": one message only when the value changes (slower sensors,
                    #              the CSV just repeats the last value between updates)
    unit: str
    rate_hz: float  # measured update rate (changes per second, from the dataset)
    kind: str = "periodic"


SENSORS = [
    Sensor("gps/lat",         "LATITUDE",    "every_row", "deg", 40.0),
    Sensor("gps/lon",         "LONGITUDE",   "every_row", "deg", 40.0),
    Sensor("gps/alt",         "ALTITUDE",    "on_change", "m",    9.0),
    Sensor("imu/accel_x",     "ACCEL_X",     "every_row", "mg",  40.0),
    Sensor("imu/accel_y",     "ACCEL_Y",     "every_row", "mg",  40.0),
    Sensor("imu/accel_z",     "ACCEL_Z",     "every_row", "mg",  40.0),
    Sensor("imu/gyro_x",      "GYRO_X",      "every_row", "raw", 40.0),
    Sensor("imu/gyro_y",      "GYRO_Y",      "every_row", "raw", 40.0),
    Sensor("imu/gyro_z",      "GYRO_Z",      "every_row", "raw", 40.0),
    Sensor("mag/x",           "MAG_X",       "on_change", "uT",   8.0),
    Sensor("mag/y",           "MAG_Y",       "on_change", "uT",   8.0),
    Sensor("mag/z",           "MAG_Z",       "on_change", "uT",   8.0),
    Sensor("nav/heading",     "HEADING",     "on_change", "deg",  8.0),
    Sensor("env/temperature", "TEMPERATURE", "on_change", "C",    2.4),
    Sensor("env/humidity",    "HUMIDITY",    "on_change", "%",    9.0),
    Sensor("env/pressure",    "PRESSURE",    "on_change", "Pa",  10.0),
]

BY_NAME = {s.name: s for s in SENSORS}


def topic(sensor: Sensor) -> str:
    return f"{TOPIC_ROOT}/{sensor.name}"


# ---- plausibility ranges (values outside are flagged as bad quality) ----------------
VALID_RANGE = {
    "gps/alt": (-100.0, 3000.0),        # the file starts with -418 m = no GPS fix yet
    "env/temperature": (0.0, 60.0),
    "env/humidity": (0.0, 100.0),
    "env/pressure": (85000.0, 105000.0),  # file contains glitches down to ~71 kPa
}

# ---- machine learning / feature windows ---------------------------------------------
WINDOW_S = 1.0               # vibration is summarised in windows of 1 s of data time
MIN_WINDOW_SAMPLES = 20      # windows with fewer samples are dropped (data gaps)

# ---- twin model ---------------------------------------------------------------------
SEGMENT_LEN_M = 1000.0       # the route is cut into 1 km track segments
STOP_SPEED_MS = 1.0          # below this the train counts as stopped
ACCEL_THRESHOLD = 0.15       # m/s^2, above/below = accelerating/braking
GAP_S = 2.0                  # silence longer than this is reported as a data gap
ELEVATED_RATE = 0.10         # share of anomalous windows in a segment -> "elevated"
ANOMALOUS_RATE = 0.30        # ... -> "anomalous"
ALERT_COOLDOWN_S = 10.0      # at most one anomaly alert per 10 s of data time
DRIFT_WINDOWS = 300          # rolling window (in 1 s windows) used for the drift indicator
DRIFT_SIGMA = 1.0            # drift flagged when mean score moved > 1 training-sigma
