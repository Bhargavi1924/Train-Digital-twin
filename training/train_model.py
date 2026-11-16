"""Step 4: train the anomaly model on the EARLY part of the journey only.

    python -m training.train_model --data data/vibration_raw.csv --out model --train-frac 0.35

The replay later starts right after the training period (START=auto reads meta.json), so
the model never sees the data it is judging (no data leakage).
"""
import argparse
import json
import time
from pathlib import Path

import joblib
import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from common.config import WINDOW_S
from common.data import load_clean
from common.features import FEATURES, FeatureStream, SpeedEstimator


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/vibration_raw.csv")
    ap.add_argument("--out", default="model")
    ap.add_argument("--train-frac", type=float, default=0.35,
                    help="share of the journey (by time) used for training")
    ap.add_argument("--quantile", type=float, default=0.01,
                    help="share of training windows allowed above the anomaly threshold")
    a = ap.parse_args()

    df = load_clean(a.data)
    t_end = df["t"].iloc[0] + a.train_frac * (df["t"].iloc[-1] - df["t"].iloc[0])
    train = df[df["t"] <= t_end]
    print(f"training on {len(train):,} rows ({a.train_frac:.0%} of the journey)")

    fs = FeatureStream()
    t, lat, lon = train["t"].to_numpy(), train["LATITUDE"].to_numpy(), train["LONGITUDE"].to_numpy()
    ax, ay, az = (train[c].to_numpy(dtype=float) for c in ("ACCEL_X", "ACCEL_Y", "ACCEL_Z"))
    feats = []
    for i in range(len(train)):
        fs.add_gps(t[i], lat[i], lon[i])
        w = fs.add_accel(t[i], ax[i], ay[i], az[i])
        if w is not None:
            feats.append(w["feat"])
    X = np.asarray(feats)
    X = X[np.isfinite(X).all(axis=1)]
    print(f"{len(X):,} feature windows of {WINDOW_S:.0f} s, features: {FEATURES}")

    # The model can only judge conditions it has seen. Compare the speeds in the training
    # period with the speeds of the whole journey.
    speed_max = float(np.percentile(X[:, FEATURES.index("speed_kmh")], 99.5))
    est = SpeedEstimator()
    journey_max = 0.0
    for t_i, la, lo in zip(df["t"].to_numpy(), df["LATITUDE"].to_numpy(), df["LONGITUDE"].to_numpy()):
        est.update(t_i, la, lo)
        journey_max = max(journey_max, est.speed_ms * 3.6)
    print(f"speed in training data up to {speed_max:.0f} km/h, whole journey up to {journey_max:.0f} km/h")
    if journey_max > speed_max * 1.05:
        print("WARNING: the training period does not cover the top speeds of the journey. The twin "
              "will not score windows above the trained range. Use a larger --train-frac.")

    pipe = make_pipeline(StandardScaler(),
                         IsolationForest(n_estimators=100, random_state=0, n_jobs=-1))
    pipe.fit(X)
    scores = pipe.score_samples(X)
    threshold = float(np.quantile(scores, a.quantile))

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    joblib.dump(pipe, out / "model.joblib")
    meta = {
        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "algorithm": "IsolationForest(100 trees) on standardised window features",
        "features": FEATURES, "window_s": WINDOW_S,
        "train_start": float(df["t"].iloc[0]), "train_end": float(t_end),
        "n_windows": int(len(X)), "quantile": a.quantile,
        "threshold": threshold, "speed_max_kmh": speed_max,
        "score_mean": float(scores.mean()), "score_std": float(scores.std()),
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2))
    print(f"threshold {threshold:.4f}; model + meta.json written to {out}/")


if __name__ == "__main__":
    main()
