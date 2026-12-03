"""How good is the model? There are no labelled faults, so faults are simulated.

    python -m digital_twin.ml.evaluate                    # compare methods, training data only
    python -m digital_twin.ml.evaluate --replay-report    # also: the saved model afterwards

The comparison uses only the training period: each contiguous block is held out in turn, every
method is fitted on the other blocks, and faults are added to copies (in memory) of held-out
windows. The replay report only describes what the saved model does; nothing is tuned on it.
"""

import argparse
from collections.abc import Callable

import numpy as np
from sklearn.covariance import MinCovDet
from sklearn.ensemble import IsolationForest
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from ..config import CV_BLOCKS, SPEED_RANGE_MARGIN, THRESHOLD_QUANTILE, TRAIN_MINUTES, WINDOW_S
from ..dataset import load_raw
from ..processing.disturbance import DisturbanceFilter, Judged
from ..processing.features import FEATURES, Window, window_features
from ..settings import Settings
from ..timeutil import format_utc
from .model import AnomalyModel, VibrationModel, blocks
from .train import training_rows, windows_of

FAULTS_PER_BLOCK = 120
SAMPLE_HZ = 40.0
Score = Callable[[np.ndarray, np.ndarray], np.ndarray]  # (features (n, 7), km/h) -> score


# ---- simulated faults ---------------------------------------------------------------------------
def stronger(factor: float) -> Callable:
    """All vibration of the window multiplied."""
    return lambda samples, rng: samples + (factor - 1) * (samples - samples.mean(axis=0))


def shock(size: float) -> Callable:
    """A jolt of two samples on the vertical axis."""

    def apply(samples: np.ndarray, rng: np.random.Generator) -> np.ndarray:
        out = samples.copy()
        at = rng.integers(3, len(out) - 3)
        out[at : at + 2, 2] += [size, -0.7 * size]
        return out

    return apply


def sideways(amplitude: float) -> Callable:
    """A 3 Hz oscillation on one horizontal axis."""

    def apply(samples: np.ndarray, rng: np.random.Generator) -> np.ndarray:
        out = samples.copy()
        out[:, 1] += amplitude * np.sin(2 * np.pi * 3.0 * np.arange(len(out)) / SAMPLE_HZ)
        return out

    return apply


FAULTS = {
    "x1.5": stronger(1.5),
    "x2": stronger(2.0),
    "x3": stronger(3.0),
    "shock150": shock(150),
    "shock300": shock(300),
    "side40": sideways(40),
    "side100": sideways(100),
}


# ---- candidate methods, each fitted on training features and speeds -----------------------------
def _by_speed(features: np.ndarray, speed: np.ndarray) -> Score:
    return VibrationModel.fit_parts(features, speed).scores


def _one_limit(features: np.ndarray, speed: np.ndarray) -> Score:
    model = VibrationModel.fit_parts(features)
    return lambda x, v: model.scores(x)


def _strength_only(features: np.ndarray, speed: np.ndarray) -> Score:
    return lambda x, v: x[:, FEATURES.index("rms")]


def _pattern_only(features: np.ndarray, speed: np.ndarray) -> Score:
    model = VibrationModel.fit_parts(features)
    return lambda x, v: model.parts(x)[1]


def _robust_pattern(features: np.ndarray, speed: np.ndarray) -> Score:
    estimator = MinCovDet(random_state=0).fit(np.sqrt(features[:, 1:]))
    return lambda x, v: np.sqrt(estimator.mahalanobis(np.sqrt(x[:, 1:])))


def _isolation_forest(features: np.ndarray, speed: np.ndarray) -> Score:
    forest = make_pipeline(StandardScaler(), IsolationForest(random_state=0))
    forest.fit(features)
    return lambda x, v: -forest.score_samples(x)


METHODS = {
    "strength + pattern (used)": _one_limit,
    "strength + pattern, per speed": _by_speed,
    "strength only (RMS limit)": _strength_only,
    "pattern only": _pattern_only,
    "pattern only, robust covariance": _robust_pattern,
    "isolation forest": _isolation_forest,
}


def compare(windows: list[Window]) -> dict[str, dict[str, float]]:
    """False flags and share of simulated faults found, per method. Nested cross-validation:
    the threshold also comes from blocks other than the one being judged."""
    features = np.array([w.features for w in windows])
    speed = np.array([w.speed_kmh for w in windows])
    block = blocks(len(windows))
    rng = np.random.default_rng(0)
    faulty, picked = {}, {}
    for k in range(CV_BLOCKS):
        rows = np.flatnonzero(block == k)
        picked[k] = rng.choice(rows, min(FAULTS_PER_BLOCK, len(rows)), replace=False)
        for name, fault in FAULTS.items():
            faulty[k, name] = np.array(
                [window_features(fault(windows[i].samples, rng)) for i in picked[k]]
            )

    results = {}
    for method, build in METHODS.items():
        false_flags, found = [], {name: [] for name in FAULTS}
        for k in range(CV_BLOCKS):
            inner = []
            for j in range(CV_BLOCKS):
                if j != k:
                    rest = (block != k) & (block != j)
                    inner.append(
                        build(features[rest], speed[rest])(features[block == j], speed[block == j])
                    )
            threshold = np.quantile(np.concatenate(inner), 1 - THRESHOLD_QUANTILE)
            score = build(features[block != k], speed[block != k])
            false_flags.append((score(features[block == k], speed[block == k]) > threshold).mean())
            for name in FAULTS:
                found[name].append((score(faulty[k, name], speed[picked[k]]) > threshold).mean())
        results[method] = {
            "false": float(np.mean(false_flags)),
            "worst block": float(np.max(false_flags)),
            **{name: float(np.mean(values)) for name, values in found.items()},
        }
    return results


def print_comparison(results: dict[str, dict[str, float]]) -> None:
    names = ["false", "worst block", *FAULTS]
    print("method".ljust(38) + "".join(name.rjust(12) for name in names))
    for method, row in results.items():
        print(method.ljust(38) + "".join(f"{row[name]:12.1%}" for name in names))


# ---- the saved model on the period after training -----------------------------------------------
def judge_disturbance(windows: list[Window], limit: float) -> list[Judged[Window]]:
    disturbance: DisturbanceFilter[Window] = DisturbanceFilter(limit)
    judged = [out for w in windows if (out := disturbance.add(w, w.gyro_max))]
    if last := disturbance.flush():
        judged.append(last)
    return judged


def replay_report(windows: list[Window], model: AnomalyModel) -> None:
    meta = model.meta
    after = [
        j for j in judge_disturbance(windows, meta["gyro_limit"]) if j.item.t0 > meta["train_end"]
    ]
    disturbed = [j.item for j in after if j.disturbed]
    limit = meta["speed_max_kmh"] * SPEED_RANGE_MARGIN
    scored = [j.item for j in after if not j.disturbed and j.item.speed_kmh <= limit]
    assessments = model.assess([w.features for w in scored], [w.speed_kmh for w in scored])
    flagged = [
        (w, a) for w, a in zip(scored, assessments, strict=True) if a.score > model.threshold
    ]
    print(f"\nafter the training period: {len(after)} windows of {WINDOW_S:.0f} s")
    print(f"  sensor disturbed {len(disturbed)}, scored {len(scored)}, flagged {len(flagged)}")
    for w, a in flagged:
        print(
            f"  {format_utc(w.t0)}  score {a.score:5.2f}  {a.reason:15s}  axis {a.axis:12s}  "
            f"RMS {w.features[FEATURES.index('rms')]:4.0f} mg  {w.speed_kmh:3.0f} km/h"
        )
    if disturbed:
        times = ", ".join(format_utc(w.t0) for w in disturbed)
        print(f"  sensor disturbed at {times}")


def main() -> None:
    settings = Settings()
    parser = argparse.ArgumentParser(description="Evaluate the vibration anomaly model.")
    parser.add_argument("--data", default=settings.data_file)
    parser.add_argument("--model-dir", default=settings.model_dir)
    parser.add_argument("--train-minutes", type=float, default=TRAIN_MINUTES)
    parser.add_argument("--replay-report", action="store_true")
    args = parser.parse_args()

    df = load_raw(args.data)
    rows = training_rows(df, args.train_minutes)
    training = [w for w in windows_of(rows) if np.isfinite(w.features).all()]
    print(f"training period only: {len(training)} windows")
    print_comparison(compare(training))

    if args.replay_report:
        model = AnomalyModel.load(args.model_dir)
        if model is None:
            raise SystemExit("no trained model; run digital_twin.ml.train first")
        replay_report(windows_of(df), model)


if __name__ == "__main__":
    main()
