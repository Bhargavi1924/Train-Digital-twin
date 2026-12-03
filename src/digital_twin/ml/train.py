"""Train the anomaly model on the period before the replay, and nothing else.

    python -m digital_twin.ml.train --data data/vibration_raw.csv --out model

The training period is a fixed number of minutes from the first reading, so where it ends does not
depend on anything later. The rows are cut there before anything is computed from them. The replay
starts after it (START=auto) and refuses to start earlier. Nothing is learned during the replay.
"""

import argparse
import hashlib
import json
import logging
from pathlib import Path

import numpy as np
import pandas as pd

from ..config import (
    BY_SPEED,
    DRIFT_MIN_LIMIT,
    DRIFT_WINDOWS,
    GYRO_LIMIT_FACTOR,
    SPEED_RANGE_MARGIN,
    THRESHOLD_QUANTILE,
    TRAIN_MINUTES,
    WINDOW_S,
)
from ..dataset import EPOCH_COLUMN, load_raw, numeric
from ..logs import configure_logging
from ..processing.features import FEATURES, Window, iter_windows
from ..sensors import ACCEL_NAMES, BY_NAME, GPS_NAMES, GYRO_NAMES
from ..settings import Settings
from ..timeutil import format_utc
from .model import FORMAT, MODEL_FILE, OLD_FILES, AnomalyModel, fit

log = logging.getLogger(__name__)


def training_rows(df: pd.DataFrame, minutes: float = TRAIN_MINUTES) -> pd.DataFrame:
    """The rows of the training period: the only data the model ever learns from."""
    return df[df[EPOCH_COLUMN] <= df[EPOCH_COLUMN].iloc[0] + minutes * 60]


def windows_of(df: pd.DataFrame) -> list[Window]:
    """Vibration windows of a frame returned by `load_raw`."""

    def columns(names: tuple[str, ...]) -> np.ndarray:
        return np.column_stack([numeric(df, BY_NAME[name].column) for name in names])

    gps = columns(GPS_NAMES)
    windows = iter_windows(
        df[EPOCH_COLUMN].to_numpy(),
        gps[:, 0],
        gps[:, 1],
        columns(ACCEL_NAMES),
        columns(GYRO_NAMES),
    )
    return list(windows)


def drift_reference(features: np.ndarray) -> dict:
    """Training mean and spread per feature, and how far stretches of the training period itself
    strayed from them. Only a larger shift counts as drift."""
    mean = features.mean(axis=0)
    std = np.maximum(features.std(axis=0), 1e-9)
    size = min(DRIFT_WINDOWS, len(features))
    shifts = [
        np.abs(features[start : start + size].mean(axis=0) - mean) / std
        for start in range(0, len(features) - size + 1, max(size // 10, 1))
    ]
    limit = np.maximum(np.max(shifts, axis=0), DRIFT_MIN_LIMIT)
    return {"mean": mean.tolist(), "std": std.tolist(), "limit": limit.tolist()}


def without_flagged(windows: list[Window], previous: str) -> tuple[list[Window], int]:
    """The windows an earlier model did not flag, and how many were left out."""
    old = AnomalyModel.load(previous)
    if old is None:
        raise ValueError(f"no model in {previous}")
    scores = [
        a.score for a in old.assess([w.features for w in windows], [w.speed_kmh for w in windows])
    ]
    kept = [w for w, score in zip(windows, scores, strict=True) if score <= old.threshold]
    log.info("left out %d windows the model in %s flagged", len(windows) - len(kept), previous)
    return kept, len(windows) - len(kept)


def train(
    data: str,
    out: str,
    train_minutes: float = TRAIN_MINUTES,
    quantile: float = THRESHOLD_QUANTILE,
    by_speed: bool = BY_SPEED,
    previous: str | None = None,
) -> dict:
    """Fits the model on the first `train_minutes`. With `previous` (the folder of an earlier
    model), windows that model flagged are left out, so a longer training period does not
    learn a fault that was already reported as normal."""
    df = load_raw(data)
    start = float(df[EPOCH_COLUMN].iloc[0])
    training = training_rows(df, train_minutes)
    del df  # nothing after the training period can be used from here on
    log.info("training on %d rows, the first %.0f minutes", len(training), train_minutes)

    windows = windows_of(training)
    gyro_limit = max(1.0, GYRO_LIMIT_FACTOR * max(w.gyro_max for w in windows))
    windows = [w for w in windows if np.isfinite(w.features).all()]
    left_out = 0
    if previous is not None:
        windows, left_out = without_flagged(windows, previous)
    features = np.array([w.features for w in windows])
    speeds = np.array([w.speed_kmh for w in windows])
    speed_max = float(np.percentile(speeds, 99.5))

    model, threshold, block_rates = fit(features, quantile, speeds if by_speed else None)
    rms = features[:, FEATURES.index("rms")]
    meta = {
        "format": FORMAT,
        "algorithm": "vibration strength and axis pattern compared with the training period"
        + (", per speed" if by_speed else ""),
        "by_speed": by_speed,
        "features": FEATURES,
        "window_s": WINDOW_S,
        "train_start": start,
        "train_end": start + train_minutes * 60,
        "train_rows": len(training),
        "train_sha256": hashlib.sha256(
            training.to_csv(index=False, lineterminator="\n").encode()
        ).hexdigest(),
        "n_windows": len(windows),
        "left_out_flagged": left_out,
        "previous_model": previous,
        "quantile": quantile,
        "threshold": threshold,
        "held_out_flag_rate_per_block": [round(rate, 4) for rate in block_rates],
        "speed_max_kmh": speed_max,
        "gyro_limit": gyro_limit,
        "rms_p99": float(np.quantile(rms, 0.99)),
        "rms_max": float(rms.max()),
        # drift is measured on what the model compares, so a change of speed alone is not drift
        "drift": drift_reference(model.normalise(features, speeds)),
        "parameters": {
            "mean": model.mean.tolist(),
            "std": model.std.tolist(),
            "precision": model.precision.tolist(),
            "strength_limit": model.strength_limit,
            "pattern_limit": model.pattern_limit,
            "speed_baseline": None
            if model.baseline is None
            else {
                "speed_kmh": model.baseline.speed_kmh.tolist(),
                "level": model.baseline.level.tolist(),
            },
        },
    }
    directory = Path(out)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / MODEL_FILE).write_text(json.dumps(meta, indent=2))
    for name in OLD_FILES:
        (directory / name).unlink(missing_ok=True)

    log.info(
        "training period ends %s UTC; %d windows; speed up to %.0f km/h (faster than %.0f km/h "
        "is not scored)",
        format_utc(meta["train_end"]),
        len(windows),
        speed_max,
        speed_max * SPEED_RANGE_MARGIN,
    )
    log.info(
        "threshold %.3f; flagged in each held-out block %s; sensor disturbed above gyro %.0f",
        threshold,
        meta["held_out_flag_rate_per_block"],
        gyro_limit,
    )
    log.info("model written to %s", directory / MODEL_FILE)
    return meta


def main() -> None:
    settings = Settings()
    parser = argparse.ArgumentParser(description="Train the vibration anomaly model.")
    parser.add_argument("--data", default=settings.data_file)
    parser.add_argument("--out", default=settings.model_dir)
    parser.add_argument(
        "--train-minutes",
        type=float,
        default=TRAIN_MINUTES,
        help="length of the training period from the first reading",
    )
    parser.add_argument(
        "--quantile",
        type=float,
        default=THRESHOLD_QUANTILE,
        help="share of held-out training windows that fall above the threshold",
    )
    parser.add_argument(
        "--by-speed",
        action="store_true",
        help="judge vibration per speed band (tried, worse on this recording)",
    )
    parser.add_argument(
        "--leave-out-flagged",
        metavar="MODEL_DIR",
        help="after drift: train on a longer period, without the windows this model flagged",
    )
    args = parser.parse_args()
    configure_logging()
    train(
        args.data,
        args.out,
        args.train_minutes,
        args.quantile,
        by_speed=args.by_speed,
        previous=args.leave_out_flagged,
    )


if __name__ == "__main__":
    main()
