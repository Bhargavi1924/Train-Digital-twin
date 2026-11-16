"""Loading the trained anomaly model (scikit-learn IsolationForest pipeline)."""
import json
from pathlib import Path

import joblib


class AnomalyModel:
    def __init__(self, pipe, meta):
        self.pipe = pipe
        self.meta = meta
        self.threshold = meta["threshold"]

    @classmethod
    def load(cls, model_dir):
        d = Path(model_dir)
        if not (d / "model.joblib").exists() or not (d / "meta.json").exists():
            return None
        return cls(joblib.load(d / "model.joblib"), json.loads((d / "meta.json").read_text()))

    def score(self, feat) -> float:
        """Lower = more abnormal. Scores below `threshold` are flagged as anomalies."""
        return float(self.pipe.score_samples([feat])[0])
