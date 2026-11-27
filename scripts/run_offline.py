"""Run the replayed period through the twin without a broker and print a summary.

    python scripts/run_offline.py --data data/vibration_raw.csv --model-dir model

The twin receives the same messages the replay would publish, as fast as it can process them.
"""

import argparse
import json
import time
from collections import Counter

import numpy as np

from digital_twin.dataset import TIMESTAMP_COLUMN, load_raw, publish_mask
from digital_twin.messaging import encode_reading
from digital_twin.ml.model import AnomalyModel
from digital_twin.replay.__main__ import select_period
from digital_twin.replay.initial import initial_situation
from digital_twin.sensors import SENSORS
from digital_twin.twin.state import TwinState

BATCH_ROWS = 125


def run(data: str, model_dir: str, start: str = "auto") -> tuple[TwinState, Counter]:
    model = AnomalyModel.load(model_dir)
    df = load_raw(data)
    history, period = select_period(df, start, "end", 0, model.meta if model else None)

    state = TwinState(model)
    state.handle_init({"run": "offline", **initial_situation(history)})
    events = Counter()
    seen = 0
    timestamps = period[TIMESTAMP_COLUMN].to_numpy(dtype=object)
    values = period[[s.column for s in SENSORS]].to_numpy(dtype=object)
    mask = publish_mask(period)
    seq = [0] * len(SENSORS)
    for i in range(len(period)):
        for j in np.flatnonzero(mask[i]):
            seq[j] += 1
            message = json.loads(encode_reading(timestamps[i], values[i][j], seq[j]))
            state.handle(SENSORS[j].name, message)
        if i % BATCH_ROWS == 0 or i == len(period) - 1:
            state.score_pending()
            for event in state.events:
                if event["seq"] > seen:
                    events[event["type"]] += 1
                    seen = event["seq"]
    return state, events


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", default="data/vibration_raw.csv")
    parser.add_argument("--model-dir", default="model")
    parser.add_argument("--start", default="auto")
    args = parser.parse_args()

    started = time.perf_counter()
    state, events = run(args.data, args.model_dir, args.start)
    elapsed = time.perf_counter() - started

    print(f"{state.msg_count:,} messages in {elapsed:.1f} s")
    print("train:", state.train.to_dict())
    print("drift:", state.drift)
    print("windows scored:", state.win_total, "flagged:", state.flag_total)
    health = Counter(segment.state.value for segment in state.segments.values())
    print("segments:", len(state.segments), dict(health))
    flagged = [s.id for s in state.segments.values() if s.state in ("elevated", "anomalous")]
    print("elevated or anomalous:", flagged)
    print("events:", dict(events))
    print("failed checks:", {k: dict(v) for k, v in state.quality.counts.items() if v})


if __name__ == "__main__":
    main()
