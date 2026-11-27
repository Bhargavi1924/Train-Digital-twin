"""The raw data must reach the broker exactly as recorded."""

import json

import numpy as np
import pandas as pd

from conftest import make_recording
from digital_twin.dataset import TIMESTAMP_COLUMN, load_raw, publish_mask
from digital_twin.messaging import encode_reading
from digital_twin.sensors import BY_NAME, SENSORS

TEMPERATURE = [s.name for s in SENSORS].index("env/temperature")
ACCEL_X = [s.name for s in SENSORS].index("imu/accel_x")


def test_values_and_timestamps_keep_their_text(recording_file):
    original = pd.read_csv(recording_file, dtype=str)
    loaded = load_raw(recording_file)

    for column in [TIMESTAMP_COLUMN] + [s.column for s in SENSORS]:
        assert loaded[column].tolist() == original[column].tolist()


def test_rows_are_ordered_by_time_and_backward_steps_are_counted(tmp_path):
    frame = make_recording(2)
    shuffled = pd.concat([frame.iloc[40:], frame.iloc[:40]])
    path = tmp_path / "shuffled.csv"
    shuffled.to_csv(path, index=False)

    loaded = load_raw(str(path))

    assert loaded.attrs["out_of_order_rows"] == 1
    assert np.all(np.diff(loaded["t"]) >= 0)
    assert len(loaded) == len(frame)


def test_slow_sensors_are_sent_only_when_they_change(recording_file):
    mask = publish_mask(load_raw(recording_file))

    assert mask[:, TEMPERATURE].sum() == 2
    assert mask[:, ACCEL_X].all()


def test_empty_cells_are_not_sent(recording_file):
    frame = load_raw(recording_file)
    frame.loc[3, BY_NAME["imu/accel_x"].column] = ""

    assert not publish_mask(frame)[3, ACCEL_X]


def test_payload_carries_the_value_text_unchanged():
    payload = encode_reading("2025-05-14T07:00:00.000Z", "22.729999542236328", 7)

    assert payload == '{"ts":"2025-05-14T07:00:00.000Z","v":22.729999542236328,"seq":7}'
    assert json.loads(payload)["v"] == 22.729999542236328


def test_text_that_is_not_a_json_number_is_still_valid_json():
    for value in ("nan", "inf", "1,5", "007", "broken"):
        assert json.loads(encode_reading("x", value, 1))["v"] == value
