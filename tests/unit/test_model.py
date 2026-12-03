"""The anomaly model, the split between training and replay, disturbance and drift."""

import json

import numpy as np
import pytest

from conftest import HZ, make_recording
from digital_twin.config import DRIFT_HOLD_S, DRIFT_WINDOWS
from digital_twin.dataset import load_raw
from digital_twin.ml.evaluate import shock, sideways, stronger
from digital_twin.ml.model import PATTERN, STRENGTH, AnomalyModel, fit, read_meta
from digital_twin.ml.train import train, windows_of
from digital_twin.processing.disturbance import DisturbanceFilter
from digital_twin.processing.features import FEATURES, window_features
from digital_twin.replay.__main__ import select_period
from digital_twin.twin.drift import DriftMonitor

SENSOR_COLUMNS = ["ACCEL_X", "ACCEL_Y", "ACCEL_Z", "GYRO_X", "TEMPERATURE", "LATITUDE"]


def normal_samples(rng):
    return rng.normal(0, [15, 12, 30], (HZ, 3))


@pytest.fixture(scope="module")
def fitted():
    rng = np.random.default_rng(1)
    features = np.array([window_features(normal_samples(rng)) for _ in range(1500)])
    model, threshold, _ = fit(features)
    return model, threshold


def flagged_share(fitted, fault=None):
    model, threshold = fitted
    rng = np.random.default_rng(2)
    windows = [normal_samples(rng) for _ in range(300)]
    if fault:
        windows = [fault(samples, rng) for samples in windows]
    return (model.scores(np.array([window_features(w) for w in windows])) > threshold).mean()


def test_normal_vibration_is_rarely_flagged(fitted):
    assert flagged_share(fitted) < 0.04


@pytest.mark.parametrize("fault", [stronger(3.0), shock(300), sideways(60)])
def test_simulated_faults_are_flagged(fitted, fault):
    assert flagged_share(fitted, fault) > 0.9


def test_the_reason_and_axis_are_explained(fitted):
    model, _ = fitted
    rng = np.random.default_rng(3)
    samples = normal_samples(rng)
    louder = stronger(4.0)(samples, rng)
    swaying = sideways(25)(samples, rng)  # changes the mix, hardly the total

    first, second = model.assess(np.array([window_features(louder), window_features(swaying)]))

    assert first.reason == STRENGTH
    assert second.reason == PATTERN and second.axis == "y"


# ---- judging per speed -------------------------------------------------------------------------
def at_speed(rng, kmh):
    """Normal vibration that grows with speed, as on the real line."""
    return rng.normal(0, np.array([15, 12, 30]) * (0.3 + kmh / 150), (HZ, 3))


@pytest.fixture(scope="module")
def mixed_speeds():
    rng = np.random.default_rng(4)
    speeds = rng.uniform(20, 300, 2000)
    features = np.array([window_features(at_speed(rng, v)) for v in speeds])
    return features, speeds


def share_flagged(model, threshold, kmh, fault=None, by_speed=True):
    rng = np.random.default_rng(5)
    samples = [at_speed(rng, kmh) for _ in range(200)]
    if fault:
        samples = [fault(s, rng) for s in samples]
    features = np.array([window_features(s) for s in samples])
    speed = np.full(len(features), kmh) if by_speed else None
    return (model.scores(features, speed) > threshold).mean()


def test_a_fault_at_low_speed_is_found_only_when_judged_per_speed(mixed_speeds):
    features, speeds = mixed_speeds
    per_speed, t1, _ = fit(features, speed_kmh=speeds)
    one_limit, t2, _ = fit(features)

    assert share_flagged(per_speed, t1, 60, stronger(2.0)) > 0.9
    assert share_flagged(one_limit, t2, 60, stronger(2.0), by_speed=False) < 0.2


def test_normal_vibration_at_any_speed_is_rarely_flagged_per_speed(mixed_speeds):
    features, speeds = mixed_speeds
    model, threshold, _ = fit(features, speed_kmh=speeds)

    for kmh in (40, 150, 280):
        assert share_flagged(model, threshold, kmh) < 0.05


def test_a_model_per_speed_needs_the_speed(mixed_speeds):
    features, speeds = mixed_speeds
    model, _, _ = fit(features, speed_kmh=speeds)

    with pytest.raises(ValueError, match="speed"):
        model.scores(features[:3])


def test_retraining_leaves_out_what_the_earlier_model_flagged(tmp_path):
    frame = make_recording(seconds=150)
    path = tmp_path / "r.csv"
    frame.to_csv(path, index=False)
    first = train(str(path), str(tmp_path / "first"), train_minutes=1.0)
    rough = frame.copy()
    rough.loc[np.arange(len(frame)) // HZ % 20 == 10, "ACCEL_Z"] *= 8  # one rough second in 20
    rough.to_csv(path, index=False)

    second = train(
        str(path), str(tmp_path / "second"), train_minutes=2.0, previous=str(tmp_path / "first")
    )

    assert first["left_out_flagged"] == 0
    assert second["left_out_flagged"] >= 5
    assert second["previous_model"] == str(tmp_path / "first")


# ---- nothing after the training period reaches the model ----------------------------------------
def trained(tmp_path, frame, name):
    path = tmp_path / f"{name}.csv"
    frame.to_csv(path, index=False)
    train(str(path), str(tmp_path / name), train_minutes=1.0)
    return (tmp_path / name / "model.json").read_text()


def test_data_after_the_training_period_cannot_change_the_model(tmp_path):
    frame = make_recording(seconds=150)
    after = np.arange(len(frame)) > 60 * HZ
    changed = frame.copy()
    for column in SENSOR_COLUMNS:
        changed.loc[after, column] = changed.loc[after, column].to_numpy()[::-1]
    changed.loc[after, "ACCEL_X"] = 5000
    changed.loc[after, "GYRO_X"] = 900

    original = trained(tmp_path, frame, "original")

    assert trained(tmp_path, changed, "changed") == original
    assert trained(tmp_path, frame[~after], "removed") == original
    assert json.loads(original)["train_rows"] == 60 * HZ + 1


def test_the_replay_refuses_to_start_inside_the_training_period(recording_file):
    frame = load_raw(recording_file)
    meta = {"train_end": float(frame["t"].iloc[399])}

    for start in ("begin", str(frame["t"].iloc[100])):
        with pytest.raises(ValueError, match="after the training period"):
            select_period(frame, start, "end", 0, meta)


def test_judging_data_does_not_change_the_model(tmp_path):
    frame = make_recording(seconds=150)
    path = tmp_path / "r.csv"
    frame.to_csv(path, index=False)
    train(str(path), str(tmp_path), train_minutes=1.0)
    model = AnomalyModel.load(str(tmp_path))
    before = (model.model.mean.copy(), model.model.precision.copy(), model.threshold)

    windows = windows_of(load_raw(str(path)))
    model.assess([w.features for w in windows], [w.speed_kmh for w in windows])

    assert np.array_equal(model.model.mean, before[0])
    assert np.array_equal(model.model.precision, before[1])
    assert model.threshold == before[2]


def test_a_model_of_an_older_version_is_rejected(tmp_path):
    assert read_meta(str(tmp_path)) is None
    (tmp_path / "meta.json").write_text("{}")

    with pytest.raises(ValueError, match="train again"):
        read_meta(str(tmp_path))


# ---- disturbance and drift -----------------------------------------------------------------------
def test_a_moved_sensor_excludes_the_neighbouring_windows_too():
    disturbance = DisturbanceFilter(limit=6)
    released = [disturbance.add(i, gyro) for i, gyro in enumerate([1, 2, 50, 3, 1, 1])]
    released.append(disturbance.flush())

    assert [(r.item, r.disturbed) for r in released if r] == [
        (0, False),
        (1, True),
        (2, True),
        (3, True),
        (4, False),
        (5, False),
    ]


def test_drift_is_reported_per_feature_only_when_it_lasts():
    n = len(FEATURES)
    monitor = DriftMonitor({"mean": [10.0] * n, "std": [1.0] * n, "limit": [1.0] * n})
    shifted = [13.0] + [10.0] * (n - 1)

    messages = [monitor.update(t, shifted) for t in range(DRIFT_WINDOWS // 2 + int(DRIFT_HOLD_S))]

    (message,) = [m for m in messages if m]
    assert "(rms higher)" in message and monitor.active
    assert messages.index(message) >= DRIFT_WINDOWS // 2 - 1 + DRIFT_HOLD_S
    assert monitor.to_dict()["direction"] == "higher" and monitor.to_dict()["since"]
    assert [f["beyond"] for f in monitor.to_dict()["features"]] == [True] + [False] * (n - 1)
