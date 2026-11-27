"""Incoming data checks, alignment, speed estimation and vibration windows."""

import numpy as np
import pytest

from digital_twin.processing.align import Aligner
from digital_twin.processing.features import iter_windows
from digital_twin.processing.quality import Issue, QualityChecker
from digital_twin.processing.speed import SpeedEstimator

TS = "2025-05-14T07:00:{:06.3f}Z"
METRES_PER_DEGREE = 111_195


def check(checker, second, value=1.0, name="imu/accel_x", seq=None):
    return checker.check(name, TS.format(second), value, seq)


def test_a_good_reading_passes():
    result = check(QualityChecker(), 0)

    assert result.usable and not result.issues and result.value == 1.0


@pytest.mark.parametrize(
    ("timestamp", "value", "issue"),
    [
        ("yesterday", 1.0, Issue.BAD_TIMESTAMP),
        ("2025-05-14T07:00:00", 1.0, Issue.BAD_TIMESTAMP),  # no time zone
        (None, 1.0, Issue.BAD_TIMESTAMP),
        (TS.format(0), "broken", Issue.BAD_VALUE),
        (TS.format(0), None, Issue.BAD_VALUE),
        (TS.format(0), float("nan"), Issue.BAD_VALUE),
    ],
)
def test_unreadable_readings_are_not_used(timestamp, value, issue):
    result = QualityChecker().check("imu/accel_x", timestamp, value)

    assert issue in result.issues and not result.usable


def test_out_of_range_values_are_flagged():
    result = check(QualityChecker(), 0, value=71_317.0, name="env/pressure")

    assert result.issues == [Issue.OUT_OF_RANGE] and not result.usable


def test_order_duplicates_and_gaps():
    checker = QualityChecker()
    check(checker, 1)

    assert check(checker, 1).issues == [Issue.DUPLICATE_TIMESTAMP]
    assert check(checker, 0.5).issues == [Issue.OUT_OF_ORDER]
    after_gap = check(checker, 10)
    assert after_gap.issues == [Issue.GAP] and after_gap.usable
    assert checker.counts["imu/accel_x"][Issue.GAP] == 1


def test_lost_and_repeated_messages():
    checker = QualityChecker()
    check(checker, 0, seq=1)
    check(checker, 1, seq=4)
    repeated = check(checker, 1, seq=4)

    assert checker.counts["imu/accel_x"][Issue.LOST_MESSAGE] == 2
    assert repeated.issues == [Issue.REDELIVERED] and not repeated.usable


def test_aligner_joins_axes_with_the_same_timestamp():
    aligner = Aligner(("x", "y"))

    assert aligner.add("x", 1.0, 10) is None
    assert aligner.add("x", 2.0, 30) is None
    assert aligner.add("y", 1.0, 20) == {"x": 10, "y": 20}


def drive(estimator, speed_ms, seconds, start_t=0.0, start_m=0.0, hz=10):
    for i in range(int(seconds * hz)):
        t = start_t + i / hz
        position = start_m + speed_ms * i / hz
        estimator.update(t, 40.0 + position / METRES_PER_DEGREE, -3.0)


def test_speed_and_distance_of_a_steady_train():
    estimator = SpeedEstimator()
    drive(estimator, 50.0, 30)

    assert estimator.speed_kmh == pytest.approx(180, rel=0.02)
    assert estimator.cum_m == pytest.approx(1500, rel=0.02)
    assert estimator.motion_state == "cruising" and estimator.reliable


def test_an_implausible_speed_is_rejected_and_the_last_speed_kept():
    estimator = SpeedEstimator(max_speed_kmh=350)
    drive(estimator, 50.0, 20)
    drive(estimator, 500.0, 5, start_t=20, start_m=1000)  # 1800 km/h

    assert estimator.speed_kmh <= 350
    assert not estimator.reliable and estimator.rejected > 0

    drive(estimator, 50.0, 20, start_t=25, start_m=3500)
    assert estimator.reliable
    assert estimator.speed_kmh == pytest.approx(180, rel=0.02)


def test_windows_skip_repeated_timestamps():
    t = np.repeat(np.arange(0, 3, 0.025), 2)
    n = len(t)
    windows = list(iter_windows(t, np.full(n, 40.0), np.full(n, -3.0), np.ones((n, 3))))

    assert len(windows) == 2
    assert all(window.n == 40 for window in windows)
