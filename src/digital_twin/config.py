"""Thresholds and limits of the twin, in one place."""

# ---- incoming data checks -----------------------------------------------------------------
# Readings outside these ranges are reported and not used for derived state.
VALID_RANGE: dict[str, tuple[float, float]] = {
    "gps/lat": (40.0, 42.0),  # a box around the Madrid - Barcelona route
    "gps/lon": (-4.0, 2.5),
    "gps/alt": (-100.0, 3000.0),  # the recording starts at -418 m (no GPS fix yet)
    "env/temperature": (0.0, 60.0),
    "env/humidity": (0.0, 100.0),
    "env/pressure": (85_000.0, 105_000.0),  # glitches down to about 71 kPa
}
GAP_S = 2.0  # a longer silence is reported as a data gap
MAX_SPEED_KMH = 320.0  # a higher GPS-derived speed is physically implausible on this line

# ---- speed estimation ----------------------------------------------------------------------
SPEED_WINDOW_S = 6.0  # speed = GPS displacement over this window
SPEED_SAMPLE_EVERY_S = 0.5
SPEED_MIN_BASELINE_S = 2.0
DISTANCE_DEAD_BAND_M = 10.0  # movement below this is GPS jitter

# ---- vibration windows ---------------------------------------------------------------------
WINDOW_S = 1.0
MIN_WINDOW_SAMPLES = 20  # windows with fewer samples are dropped (data gaps)

# ---- representation model -------------------------------------------------------------------
SEGMENT_LEN_M = 2000.0
# A segment crossed faster than this on average has positions that jumped, so its vibration cannot
# be located. A little above MAX_SPEED_KMH because positions arrive in steps.
SEGMENT_MAX_SPEED_KMH = 350.0
SEGMENT_PATH_STEP_M = 100.0  # spacing of the points drawn on the map
# Positions moving further than this within the window are jumping (e.g. the receiver filling in a
# straight line after a tunnel): they are not drawn or matched to the track. 150 m/s = 540 km/h.
JUMP_WINDOW_S = 1.0
JUMP_DISTANCE_M = 150.0
STOP_SPEED_MS = 1.0
# GPS compared with the mapped track. 99 % of the training period is within 26 m of a track and it
# is never further than 50 m for more than 1 s. Further away, the position shown is moved onto the
# track; the measured values are kept.
OFF_TRACK_M = 50.0
OFF_TRACK_HOLD_S = 5.0  # no track to move onto for this long: the segment is GPS unreliable
OFFSET_SEARCH_M = 200.0  # a position is moved at most this far
ADJUST_EVERY_M = 5.0  # compared with the map again after this much movement
# Bend of a segment, from the mapped track (OpenStreetMap). The levels are our own choice.
TRACK_MATCH_M = 50.0  # a position further than this from any mapped track is not matched
TRACK_READ_EVERY_M = 25.0  # the bend at the train's position is read again after this distance
NEAR_ALARM_M = 150.0  # what lies this close to an alarm is listed with it
BEND_MIN_POINTS = 5  # matched positions needed before a segment's bend is stated
BEND_QUANTILE = 0.8  # of the curvature along the segment: its tighter part, ignoring outliers
BEND_STRAIGHT_RADIUS_M = 20_000.0  # a larger radius counts as straight
BEND_TIGHT_RADIUS_M = 3_000.0  # a smaller radius counts as a tight curve
ACCEL_WINDOW_S = 30.0  # shorter windows make GPS jitter flip the motion state
ACCEL_THRESHOLD_MS2 = 0.15
MOTION_HOLD_COUNT = 5  # a new motion state must be seen this many times (once per second)
MIN_SCORED_WINDOWS = 3  # a segment stays "pending" below this
ELEVATED_RATE = 0.10  # share of anomalous windows
ANOMALOUS_RATE = 0.30

# ---- anomaly model: what it learns comes from the training period only -----------------------
TRAIN_MINUTES = 50.0  # training period, counted from the first reading of the recording
CV_BLOCKS = 5  # contiguous blocks for the cross-validation that sets the threshold
THRESHOLD_QUANTILE = 0.01  # share of held-out training windows above the anomaly threshold
PART_QUANTILE = 0.995  # training quantile that scales the strength and pattern parts
GYRO_LIMIT_FACTOR = 2.0  # sensor disturbed above this times the largest training rotation
BY_SPEED = False  # per speed band was tried and found worse here (docs/validation.md)
SPEED_FLOOR = 1e-3  # mg, keeps log() finite for a silent axis
SPEED_BANDS_KMH = (5, 40, 80, 120, 160, 200, 240, 280)  # edges; the first band is "standing"
MIN_BAND_WINDOWS = 20  # a band with fewer training windows gets no level of its own

# ---- anomaly alerts and drift ----------------------------------------------------------------
SPEED_RANGE_MARGIN = 1.05  # windows faster than 105 % of the training speed are not scored
ALERT_WINDOW_COUNT = 3  # alert when ALERT_MIN_FLAGS of the last ALERT_WINDOW_COUNT are flagged
ALERT_MIN_FLAGS = 2
ALERT_COOLDOWN_S = 10.0
EVIDENCE_S = 30.0  # vibration kept before and after an alarm
DRIFT_WINDOWS = 300  # recent scored windows compared with the training period
DRIFT_HOLD_S = 60.0  # a shift must last this long (data time) to change the drift state
DRIFT_MIN_LIMIT = 0.25  # smallest drift limit, in training standard deviations

# ---- replay -----------------------------------------------------------------------------------
REPLAY_SPEED_MIN = 1.0
REPLAY_SPEED_MAX = 20.0  # the highest speed the pipeline can keep up with
STALE_SENSOR_S = 3.0  # the dashboard marks a sensor stale after this
