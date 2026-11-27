"""Loading and cleaning vibration_raw.csv (used by the replay and the training script)."""
import numpy as np
import pandas as pd

from .config import SENSORS

ROW_STEP_S = 0.025   # 40 Hz


def _spread_duplicates(ts: pd.Series) -> np.ndarray:
    """Rows that share one timestamp are spread out (max 25 ms apart, always before the
    next distinct timestamp), so every row gets a unique, increasing time."""
    k = ts.groupby(ts).cumcount().to_numpy()
    n = ts.groupby(ts).transform("size").to_numpy()
    uniq = ts.drop_duplicates().to_numpy()
    nxt = pd.Series(np.append(uniq[1:], np.nan), index=uniq)
    gap = ts.map(nxt).to_numpy() - ts.to_numpy()
    step = np.where(np.isnan(gap), ROW_STEP_S, np.minimum(ROW_STEP_S, gap / n))
    return ts.to_numpy() + k * step


def load_clean(path: str) -> pd.DataFrame:
    """Return a DataFrame with column `t` (epoch seconds, unique and increasing) plus one
    column per sensor (CSV column names). LUMINOSITY (always 0) is not loaded."""
    cols = ["TIMESTAMP"] + [s.column for s in SENSORS]
    df = pd.read_csv(path, usecols=cols)
    ts = pd.to_datetime(df["TIMESTAMP"], utc=True, format="ISO8601")
    sec = (ts - pd.Timestamp("1970-01-01", tz="UTC")).dt.total_seconds()
    df = df.drop(columns="TIMESTAMP")
    df.insert(0, "ts", sec.to_numpy())
    df = df.dropna(subset=["ts"]).sort_values("ts", kind="stable").reset_index(drop=True)
    df.insert(0, "t", _spread_duplicates(df["ts"]))
    return df.drop(columns="ts")
