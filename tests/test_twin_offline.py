"""Offline check of the twin logic (no broker needed).

    python -m tools.make_synthetic_data --minutes 30 --out data/synthetic.csv
    python -m training.train_model --data data/synthetic.csv --out model
    python -m tests.test_twin_offline data/synthetic.csv model

Feeds the replayed period (after the training period) into TwinState and prints which
segments were flagged. With the synthetic file, rough sections were injected at the km
values printed by make_synthetic_data.
"""
import json
import sys
import time

from common.anomaly import AnomalyModel
from common.config import SENSORS, topic
from common.data import load_clean
from twin.state import TwinState


def run(csv, model_dir, from_begin=False):
    df = load_clean(csv)
    model = AnomalyModel.load(model_dir)
    t_start = df["t"].iloc[0] - 1 if from_begin else model.meta["train_end"]
    df = df[df["t"] > t_start]
    state = TwinState(model)
    topics = [topic(s) for s in SENSORS]
    vals = df[[s.column for s in SENSORS]].to_numpy(dtype=float)
    t = df["t"].to_numpy()
    t0 = time.time()
    for i in range(len(t)):
        row = vals[i].tolist()
        for j, tp in enumerate(topics):
            state.handle(tp, float(t[i]), row[j])
    print(f"processed {len(t):,} rows ({len(t) * len(topics):,} messages) in {time.time() - t0:.1f} s")
    return state


if __name__ == "__main__":
    csv, mdir = sys.argv[1], sys.argv[2]
    st = run(csv, mdir)
    snap = st.snapshot()
    print("train:", snap["train"])
    print("drift:", snap["drift"])
    flagged = {sid: s for sid, s in st.segments.items() if s.state in ("elevated", "anomalous")}
    print(f"{len(st.segments)} segments; elevated/anomalous: "
          f"{[(i, s.state) for i, s in sorted(flagged.items())]}")
    print("events:")
    for e in list(st.events)[:15]:
        print("  ", st._hms(e["t"]), e["type"], e["msg"])
    print("stats:", json.dumps({k: v for k, v in st.stats().items() if k != "sensors"}))
