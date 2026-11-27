"""Train the anomaly model on the early part of the journey only.

    python -m digital_twin.ml.train --data data/vibration_raw.csv --out model

The replay later starts after the training period (START=auto reads meta.json), and the twin
never scores windows from the training period, so there is no data leakage.
"""

import argparse
import json
import logging
import time
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from ..config import SPEED_RANGE_MARGIN, WINDOW_S
from ..dataset import EPOCH_COLUMN, load_raw, numeric
from ..logs import configure_logging
from ..processing.features import FEATURES, iter_windows
from ..sensors import ACCEL_NAMES, BY_NAME, GPS_NAMES
from ..settings import Settings
from .model import META_FILE, MODEL_FILE

log = logging.getLogger(__name__)


def extract_features(df: pd.DataFrame) -> np.ndarray:
    """(windows, features) for a frame returned by `load_raw`."""
    lat, lon = (numeric(df, BY_NAME[name].column) for name in GPS_NAMES)
    accel = np.column_stack([numeric(df, BY_NAME[name].column) for name in ACCEL_NAMES])
    windows = iter_windows(df[EPOCH_COLUMN].to_numpy(), lat, lon, accel)
    features = np.asarray([window.features for window in windows])
    return features[np.isfinite(features).all(axis=1)]


def train(data: str, out: str, train_frac: float = 0.35, quantile: float = 0.01) -> dict:
    df = load_raw(data)
    t = df[EPOCH_COLUMN]
    train_end = t.iloc[0] + train_frac * (t.iloc[-1] - t.iloc[0])
    training = df[t <= train_end]
    log.info("training on %d rows (%.0f %% of the journey)", len(training), train_frac * 100)

    x = extract_features(training)
    log.info("%d windows of %.0f s, features: %s", len(x), WINDOW_S, FEATURES)
    speed_max = float(np.percentile(x[:, FEATURES.index("speed_kmh")], 99.5))
    log.info(
        "speed in the training period up to %.0f km/h; faster than %.0f km/h is not scored",
        speed_max,
        speed_max * SPEED_RANGE_MARGIN,
    )

    pipeline = make_pipeline(StandardScaler(), IsolationForest(n_estimators=100, random_state=0))
    pipeline.fit(x)
    scores = pipeline.score_samples(x)
    meta = {
        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "algorithm": "IsolationForest(100 trees) on standardised window features",
        "features": FEATURES,
        "window_s": WINDOW_S,
        "train_start": float(t.iloc[0]),
        "train_end": float(train_end),
        "n_windows": len(x),
        "quantile": quantile,
        "threshold": float(np.quantile(scores, quantile)),
        "speed_max_kmh": speed_max,
        "score_mean": float(scores.mean()),
        "score_std": float(scores.std()),
    }
    directory = Path(out)
    directory.mkdir(parents=True, exist_ok=True)
    joblib.dump(pipeline, directory / MODEL_FILE)
    (directory / META_FILE).write_text(json.dumps(meta, indent=2))
    log.info("threshold %.4f; model and metadata written to %s", meta["threshold"], directory)
    return meta


def main() -> None:
    settings = Settings()
    parser = argparse.ArgumentParser(description="Train the vibration anomaly model.")
    parser.add_argument("--data", default=settings.data_file)
    parser.add_argument("--out", default=settings.model_dir)
    parser.add_argument(
        "--train-frac", type=float, default=0.35, help="share of the journey used for training"
    )
    parser.add_argument(
        "--quantile",
        type=float,
        default=0.01,
        help="share of training windows that fall below the anomaly threshold",
    )
    args = parser.parse_args()
    configure_logging()
    train(args.data, args.out, args.train_frac, args.quantile)


if __name__ == "__main__":
    main()
