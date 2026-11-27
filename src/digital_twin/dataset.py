"""Reading vibration_raw.csv without altering it.

Values and timestamps are kept as the exact text found in the file. Checking whether they make
sense is the receiver's job (see processing/quality.py). The only thing done here is ordering the
rows by their own timestamp, which the replay schedule requires.
"""

import numpy as np
import pandas as pd

from .sensors import SENSORS, PublishMode

TIMESTAMP_COLUMN = "TIMESTAMP"
EPOCH_COLUMN = "t"  # parsed TIMESTAMP, only used for scheduling


def load_raw(path: str) -> pd.DataFrame:
    """Rows in timestamp order (stable, so equal timestamps keep their file order).

    Columns: `t` (epoch seconds), TIMESTAMP and one text column per sensor.
    `df.attrs["out_of_order_rows"]` counts rows that go back in time in the file.
    """
    columns = [TIMESTAMP_COLUMN] + [sensor.column for sensor in SENSORS]
    df = pd.read_csv(path, usecols=columns, dtype=str, keep_default_na=False)
    stamps = pd.to_datetime(df[TIMESTAMP_COLUMN], utc=True, format="ISO8601")
    epoch = (stamps - pd.Timestamp("1970-01-01", tz="UTC")).dt.total_seconds().to_numpy()
    df.insert(0, EPOCH_COLUMN, epoch)
    backwards = int((np.diff(epoch) < 0).sum())
    df = df.sort_values(EPOCH_COLUMN, kind="stable").reset_index(drop=True)
    df.attrs["out_of_order_rows"] = backwards
    return df


def numeric(df: pd.DataFrame, column: str) -> np.ndarray:
    """A sensor column as floats; text that is not a number becomes NaN."""
    return pd.to_numeric(df[column], errors="coerce").to_numpy(dtype=float)


def publish_mask(df: pd.DataFrame) -> np.ndarray:
    """(rows, sensors) booleans: which cells become a message.

    Empty cells are never sent. Slow sensors are sent only when the logged text changes.
    """
    values = df[[sensor.column for sensor in SENSORS]].to_numpy(dtype=object)
    mask = (values != "").astype(bool)
    for j, sensor in enumerate(SENSORS):
        if sensor.mode is PublishMode.ON_CHANGE and len(df) > 1:
            mask[1:, j] &= (values[1:, j] != values[:-1, j]).astype(bool)
    return mask
