"""The trained anomaly model (scikit-learn IsolationForest pipeline) and its metadata."""

import json
from pathlib import Path

import joblib

MODEL_FILE = "model.joblib"
META_FILE = "meta.json"


def read_meta(model_dir: str) -> dict | None:
    path = Path(model_dir) / META_FILE
    return json.loads(path.read_text()) if path.exists() else None


class AnomalyModel:
    def __init__(self, pipeline, meta: dict) -> None:
        self.pipeline = pipeline
        self.meta = meta
        self.threshold: float = meta["threshold"]

    @classmethod
    def load(cls, model_dir: str) -> "AnomalyModel | None":
        meta = read_meta(model_dir)
        path = Path(model_dir) / MODEL_FILE
        if meta is None or not path.exists():
            return None
        return cls(joblib.load(path), meta)

    def score_many(self, features: list[list[float]]) -> list[float]:
        """Lower = more abnormal; below `threshold` is an anomaly.

        Scoring several windows in one call is much cheaper than one call per window.
        """
        return [float(score) for score in self.pipeline.score_samples(features)]
