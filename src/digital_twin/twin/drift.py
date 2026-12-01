"""Has the vibration moved away from the training period?

Each feature's mean over the recent scored windows is compared with its training mean, in
training standard deviations. Its limit is how far stretches of the training period itself strayed.
This only reports: the model is never changed while the replay runs.
"""

from collections import deque

import numpy as np

from ..config import DRIFT_HOLD_S, DRIFT_WINDOWS
from ..processing.features import FEATURES
from ..timeutil import format_utc


class DriftMonitor:
    def __init__(self, reference: dict | None) -> None:
        """`reference` is the "drift" entry of the model file; None without a model."""
        self.reference = (
            None
            if reference is None
            else {key: np.array(reference[key]) for key in ("mean", "std", "limit")}
        )
        self.active = False
        self.since: float | None = None  # data time at which the current drift was reported
        self.shift: np.ndarray | None = None
        self._recent: deque[list[float]] = deque(maxlen=DRIFT_WINDOWS)
        self._change_since: float | None = None

    def update(self, t: float, features: list[float]) -> str | None:
        """Returns a message when drift starts or ends."""
        if self.reference is None:
            return None
        self._recent.append(features)
        if len(self._recent) < DRIFT_WINDOWS // 2:
            return None
        mean = np.mean(self._recent, axis=0)
        self.shift = (mean - self.reference["mean"]) / self.reference["std"]
        drifting = bool(self._beyond().any())
        if drifting == self.active:
            self._change_since = None
            return None
        if self._change_since is None:
            self._change_since = t
        if t - self._change_since < DRIFT_HOLD_S:
            return None
        self.active, self._change_since = drifting, None
        self.since = t if drifting else None
        if not drifting:
            return "Vibration is back within the range of the training period"
        names = ", ".join(
            f"{name} {'higher' if shift > 0 else 'lower'}"
            for name, shift, beyond in zip(FEATURES, self.shift, self._beyond(), strict=True)
            if beyond
        )
        return f"Drift: vibration differs from the training period ({names})"

    def _direction(self) -> str:
        """Whether the drifting features lie above or below training, in one word."""
        beyond = self.shift[self._beyond()]
        shifts = beyond if beyond.size else self.shift
        if (shifts > 0).all():
            return "higher"
        return "lower" if (shifts < 0).all() else "different"

    def _beyond(self) -> np.ndarray:
        return np.abs(self.shift) > self.reference["limit"]

    def to_dict(self) -> dict:
        if self.shift is None:
            return {"active": False, "features": []}
        rows = zip(FEATURES, self.shift, self.reference["limit"], self._beyond(), strict=True)
        return {
            "active": self.active,
            "since": None if self.since is None else format_utc(self.since),
            "direction": self._direction() if self.active else None,
            "features": [
                {
                    "name": name,
                    "shift": round(float(shift), 2),
                    "limit": round(float(limit), 2),
                    "beyond": bool(beyond),
                }
                for name, shift, limit, beyond in rows
            ],
        }
