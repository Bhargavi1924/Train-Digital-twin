"""The anomaly model: is the vibration of one window unlike the training period?

Two parts, each scaled by its own training limit:

    strength  how large the vibration is (RMS)
    pattern   how unusual the mix over the three axes is (Mahalanobis distance of the square
              root of the standard deviation and peak per axis)

The score is the larger of the two; higher is more unusual. Everything here is learned from the
rows given to `fit`, which training takes from the period before the replay only.

Vibration grows with speed. With a speed baseline, every feature is first divided by its typical
value at the window's speed (the median of the training windows in that speed band), so "strong"
means strong for that speed. Without it, one RMS limit holds for every speed and a fault at
low speed has to beat the vibration of the fastest stretch of the training period.
"""

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..config import (
    CV_BLOCKS,
    MIN_BAND_WINDOWS,
    PART_QUANTILE,
    SPEED_BANDS_KMH,
    SPEED_FLOOR,
    THRESHOLD_QUANTILE,
)
from ..processing.features import FEATURES

MODEL_FILE = "model.json"
OLD_FILES = ("model.joblib", "meta.json")
FORMAT = 3

STRENGTH = "too strong"
PATTERN = "unusual pattern"
AXES = ("x", "y", "z (vertical)")
_RMS = FEATURES.index("rms")
_SHAPE = [i for i, name in enumerate(FEATURES) if name != "rms"]  # std and peak per axis


@dataclass(frozen=True)
class Assessment:
    score: float
    strength: float  # 1.0 = the training limit
    pattern: float
    reason: str  # STRENGTH if the RMS itself is above its training limit, else PATTERN
    axis: str  # the axis that differs most from training


@dataclass(frozen=True)
class SpeedBaseline:
    """Typical value of each feature at a given speed.

    The training windows are grouped into speed bands; a band's level is the median log value of
    each feature. Between bands the level is interpolated, outside them it stays at the nearest
    band. No curve shape is assumed: a standing train still vibrates (air conditioning, the
    engine), so vibration does not go to zero with speed.
    """

    speed_kmh: np.ndarray  # median speed of each band
    level: np.ndarray  # (bands, features) median log value

    @classmethod
    def fit(cls, features: np.ndarray, speed_kmh: np.ndarray) -> "SpeedBaseline":
        logs = np.log(features + SPEED_FLOOR)
        band = np.digitize(speed_kmh, SPEED_BANDS_KMH)
        centres, levels = [], []
        for b in np.unique(band):
            rows = band == b
            if rows.sum() >= MIN_BAND_WINDOWS:
                centres.append(float(np.median(speed_kmh[rows])))
                levels.append(np.median(logs[rows], axis=0))
        if not centres:  # too few windows in every band: one level for all speeds
            return cls(np.array([0.0]), np.median(logs, axis=0)[None, :])
        return cls(np.array(centres), np.array(levels))

    def expected(self, speed_kmh: np.ndarray) -> np.ndarray:
        """(n, features) typical feature values at these speeds."""
        speed_kmh = np.asarray(speed_kmh, dtype=float)
        columns = [
            np.interp(speed_kmh, self.speed_kmh, self.level[:, j])
            for j in range(self.level.shape[1])
        ]
        return np.exp(np.column_stack(columns))

    def normalise(self, features: np.ndarray, speed_kmh: np.ndarray) -> np.ndarray:
        return (features + SPEED_FLOOR) / self.expected(speed_kmh)


@dataclass(frozen=True)
class VibrationModel:
    mean: np.ndarray  # of the square-rooted shape features
    std: np.ndarray
    precision: np.ndarray  # inverse covariance
    strength_limit: float
    pattern_limit: float
    baseline: SpeedBaseline | None = None

    @classmethod
    def fit_parts(
        cls, features: np.ndarray, speed_kmh: np.ndarray | None = None
    ) -> "VibrationModel":
        baseline = None if speed_kmh is None else SpeedBaseline.fit(features, speed_kmh)
        if baseline is not None:
            features = baseline.normalise(features, speed_kmh)
        shape = np.sqrt(features[:, _SHAPE])
        unscaled = cls(
            mean=shape.mean(axis=0),
            std=shape.std(axis=0),
            precision=np.linalg.pinv(np.cov(shape, rowvar=False)),
            strength_limit=1.0,
            pattern_limit=1.0,
        )
        strength, pattern = unscaled.parts(features)
        return cls(
            unscaled.mean,
            unscaled.std,
            unscaled.precision,
            strength_limit=float(np.quantile(strength, PART_QUANTILE)) or 1.0,
            pattern_limit=float(np.quantile(pattern, PART_QUANTILE)) or 1.0,
            baseline=baseline,
        )

    def normalise(self, features: np.ndarray, speed_kmh=None) -> np.ndarray:
        """The features the model compares: divided by their typical value at that speed if the
        model has a speed baseline, unchanged otherwise."""
        if self.baseline is None:
            return features
        if speed_kmh is None:
            raise ValueError("this model judges vibration per speed: give the speed of each window")
        return self.baseline.normalise(features, speed_kmh)

    def parts(self, features: np.ndarray, speed_kmh=None) -> tuple[np.ndarray, np.ndarray]:
        """(strength, pattern) of each row, as multiples of their training limits."""
        features = self.normalise(features, speed_kmh)
        centred = np.sqrt(features[:, _SHAPE]) - self.mean
        distance = np.einsum("ij,jk,ik->i", centred, self.precision, centred)
        return (
            features[:, _RMS] / self.strength_limit,
            np.sqrt(np.maximum(distance, 0.0)) / self.pattern_limit,
        )

    def scores(self, features: np.ndarray, speed_kmh=None) -> np.ndarray:
        return np.maximum(*self.parts(features, speed_kmh))

    def assess(self, features: np.ndarray, speed_kmh=None) -> list[Assessment]:
        strength, pattern = self.parts(features, speed_kmh)
        shape = np.sqrt(self.normalise(features, speed_kmh)[:, _SHAPE])
        deviation = np.abs(shape - self.mean) / np.maximum(self.std, 1e-9)
        # the shape features are three standard deviations then three peaks, each in x, y, z
        axes = (deviation[:, :3] + deviation[:, 3:]).argmax(axis=1)
        return [
            Assessment(
                score=float(max(s, p)),
                strength=float(s),
                pattern=float(p),
                reason=STRENGTH if s > 1 else PATTERN,
                axis=AXES[a],
            )
            for s, p, a in zip(strength, pattern, axes, strict=True)
        ]


def blocks(n: int, count: int = CV_BLOCKS) -> np.ndarray:
    """Block number of each of `n` rows in time order. Neighbouring seconds are alike, so
    cross-validation must hold out contiguous stretches, not random rows."""
    return np.arange(n) * count // n


def fit(
    features: np.ndarray,
    quantile: float = THRESHOLD_QUANTILE,
    speed_kmh: np.ndarray | None = None,
) -> tuple[VibrationModel, float, list[float]]:
    """Returns (model, threshold, share flagged in each held-out block). With `speed_kmh` the
    model gets a speed baseline (see the module docstring)."""
    block = blocks(len(features))
    held_out = np.empty(len(features))

    def speed(rows):
        return None if speed_kmh is None else speed_kmh[rows]

    for k in range(CV_BLOCKS):
        fold, rest = block == k, block != k
        part = VibrationModel.fit_parts(features[rest], speed(rest))
        held_out[fold] = part.scores(features[fold], speed(fold))
    threshold = float(np.quantile(held_out, 1 - quantile))
    rates = [float((held_out[block == k] > threshold).mean()) for k in range(CV_BLOCKS)]
    return VibrationModel.fit_parts(features, speed_kmh), threshold, rates


def read_meta(model_dir: str) -> dict | None:
    """The saved model file, or None if no model has been trained."""
    directory = Path(model_dir)
    path = directory / MODEL_FILE
    if not path.exists():
        if any((directory / name).exists() for name in OLD_FILES):
            raise ValueError(
                f"{directory} holds a model of an older version; train again: "
                "docker compose run --rm --build train"
            )
        return None
    meta = json.loads(path.read_text())
    if meta.get("format") != FORMAT or meta.get("features") != FEATURES:
        raise ValueError(f"{path} does not fit this version of the code; train again")
    return meta


class AnomalyModel:
    """The trained model with its metadata, as the twin uses it."""

    def __init__(self, meta: dict) -> None:
        self.meta = meta
        self.threshold: float = meta["threshold"]
        parameters = meta["parameters"]
        baseline = parameters.get("speed_baseline")
        self.model = VibrationModel(
            mean=np.array(parameters["mean"]),
            std=np.array(parameters["std"]),
            precision=np.array(parameters["precision"]),
            strength_limit=parameters["strength_limit"],
            pattern_limit=parameters["pattern_limit"],
            baseline=None
            if baseline is None
            else SpeedBaseline(np.array(baseline["speed_kmh"]), np.array(baseline["level"])),
        )

    @classmethod
    def load(cls, model_dir: str) -> "AnomalyModel | None":
        meta = read_meta(model_dir)
        return None if meta is None else cls(meta)

    @property
    def by_speed(self) -> bool:
        return self.model.baseline is not None

    def assess(self, features: list[list[float]], speed_kmh: list[float]) -> list[Assessment]:
        """Judge several windows in one call."""
        return self.model.assess(np.asarray(features, dtype=float), np.asarray(speed_kmh, float))

    def normalise(self, features: list[float], speed_kmh: float) -> list[float]:
        """One window's features as the model and the drift monitor see them."""
        row = self.model.normalise(np.asarray([features], dtype=float), np.asarray([speed_kmh]))
        return row[0].tolist()
