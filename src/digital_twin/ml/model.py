"""The anomaly model: is the vibration of one window unlike the training period?

Two parts, each scaled by its own training limit:

    strength  how large the vibration is (RMS)
    pattern   how unusual the mix over the three axes is (Mahalanobis distance of the square
              root of the standard deviation and peak per axis)

The score is the larger of the two; higher is more unusual. Everything here is learned from the
rows given to `fit`, which training takes from the period before the replay only.
"""

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..config import CV_BLOCKS, PART_QUANTILE, THRESHOLD_QUANTILE
from ..processing.features import FEATURES

MODEL_FILE = "model.json"
OLD_FILES = ("model.joblib", "meta.json")
FORMAT = 2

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
class VibrationModel:
    mean: np.ndarray  # of the square-rooted shape features
    std: np.ndarray
    precision: np.ndarray  # inverse covariance
    strength_limit: float
    pattern_limit: float

    @classmethod
    def fit_parts(cls, features: np.ndarray) -> "VibrationModel":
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
        )

    def parts(self, features: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(strength, pattern) of each row, as multiples of their training limits."""
        centred = np.sqrt(features[:, _SHAPE]) - self.mean
        distance = np.einsum("ij,jk,ik->i", centred, self.precision, centred)
        return (
            features[:, _RMS] / self.strength_limit,
            np.sqrt(np.maximum(distance, 0.0)) / self.pattern_limit,
        )

    def scores(self, features: np.ndarray) -> np.ndarray:
        return np.maximum(*self.parts(features))

    def assess(self, features: np.ndarray) -> list[Assessment]:
        strength, pattern = self.parts(features)
        deviation = np.abs(np.sqrt(features[:, _SHAPE]) - self.mean) / np.maximum(self.std, 1e-9)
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
    features: np.ndarray, quantile: float = THRESHOLD_QUANTILE
) -> tuple[VibrationModel, float, list[float]]:
    """Returns (model, threshold, share flagged in each held-out block)."""
    block = blocks(len(features))
    held_out = np.empty(len(features))
    for k in range(CV_BLOCKS):
        part = VibrationModel.fit_parts(features[block != k])
        held_out[block == k] = part.scores(features[block == k])
    threshold = float(np.quantile(held_out, 1 - quantile))
    rates = [float((held_out[block == k] > threshold).mean()) for k in range(CV_BLOCKS)]
    return VibrationModel.fit_parts(features), threshold, rates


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
        self.model = VibrationModel(
            mean=np.array(parameters["mean"]),
            std=np.array(parameters["std"]),
            precision=np.array(parameters["precision"]),
            strength_limit=parameters["strength_limit"],
            pattern_limit=parameters["pattern_limit"],
        )

    @classmethod
    def load(cls, model_dir: str) -> "AnomalyModel | None":
        meta = read_meta(model_dir)
        return None if meta is None else cls(meta)

    def assess(self, features: list[list[float]]) -> list[Assessment]:
        """Judge several windows in one call."""
        return self.model.assess(np.asarray(features, dtype=float))
