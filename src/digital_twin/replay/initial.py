"""The situation at the start of the replayed period, derived from the recording before it."""

import numpy as np
import pandas as pd

from ..dataset import EPOCH_COLUMN, TIMESTAMP_COLUMN, numeric
from ..processing.speed import SpeedEstimator
from ..sensors import BY_NAME, GPS_NAMES


def initial_situation(history: pd.DataFrame) -> dict:
    """Position and distance travelled at the end of `history` (rows before the replay).

    An empty history means the replay starts at the beginning of the journey.
    """
    situation = {"ts": None, "lat": None, "lon": None, "distance_m": 0.0}
    if history.empty:
        return situation
    t = history[EPOCH_COLUMN].to_numpy()
    lat, lon = (numeric(history, BY_NAME[name].column) for name in GPS_NAMES)
    estimator = SpeedEstimator()
    previous = None
    last = None
    for i in np.flatnonzero(np.isfinite(lat) & np.isfinite(lon)):
        if t[i] == previous:  # same rule as the twin: repeated timestamps are not used
            continue
        previous, last = t[i], i
        estimator.update(t[i], lat[i], lon[i])
    if last is not None:
        situation.update(
            ts=history[TIMESTAMP_COLUMN].iloc[last],
            lat=float(lat[last]),
            lon=float(lon[last]),
            distance_m=round(estimator.cum_m, 1),
        )
    return situation
