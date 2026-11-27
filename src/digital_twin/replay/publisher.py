"""Step 2: historical replay.

Streams the recorded sensor data to an MQTT broker as if it were live:
  * every sensor has its own topic (train/<sensor>), every reading is its own message
  * a reading with dataset time T is published at wall-clock  t0 + (T - T0) / SPEED
  * all sensors are periodic; slow ones are published only when their value changes

Configuration through environment variables (or command line flags):
  MQTT_HOST, MQTT_PORT, DATA_FILE, MODEL_DIR, SPEED, START, END, DURATION, STARTUP_DELAY
  START = auto (first moment after the training period) | begin | ISO time | epoch seconds
"""
import argparse
import array
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import paho.mqtt.client as mqtt

from common.config import SENSORS, STATUS_TOPIC, topic
from common.data import load_clean


def parse_time(s: str) -> float:
    try:
        return float(s)
    except ValueError:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()


def lag_stats(lag) -> dict:
    if len(lag) == 0:
        return {"mean": 0.0, "p95": 0.0, "max": 0.0}
    a = np.asarray(lag) * 1000.0
    return {"mean": round(float(a.mean()), 3), "p95": round(float(np.percentile(a, 95)), 3),
            "max": round(float(a.max()), 3)}


def connect(host, port) -> mqtt.Client:
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="replay")
    while True:
        try:
            c.connect(host, port, keepalive=60)
            break
        except OSError as e:
            print(f"broker not reachable ({e}), retrying ...", flush=True)
            time.sleep(1)
    c.loop_start()
    return c


def main():
    e = os.environ.get
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=e("MQTT_HOST", "localhost"))
    ap.add_argument("--port", type=int, default=int(e("MQTT_PORT", "1883")))
    ap.add_argument("--data", default=e("DATA_FILE", "data/vibration_raw.csv"))
    ap.add_argument("--model-dir", default=e("MODEL_DIR", "model"))
    ap.add_argument("--speed", type=float, default=float(e("SPEED", "10")))
    ap.add_argument("--start", default=e("START", "auto"))
    ap.add_argument("--end", default=e("END", "end"))
    ap.add_argument("--duration", type=float, default=float(e("DURATION", "0")),
                    help="replay only this many seconds of data time (0 = until END)")
    ap.add_argument("--startup-delay", type=float, default=float(e("STARTUP_DELAY", "10")))
    a = ap.parse_args()

    df = load_clean(a.data)
    t_all = df["t"].to_numpy()

    # ---- choose the replayed period (data time) ----------------------------------------
    if a.start == "auto":
        meta = Path(a.model_dir) / "meta.json"
        t_start = json.loads(meta.read_text())["train_end"] if meta.exists() else t_all[0]
        print("START=auto ->", "after the training period" if meta.exists() else
              "no model found, starting at the beginning", flush=True)
    elif a.start == "begin":
        t_start = t_all[0]
    else:
        t_start = parse_time(a.start)
    t_end = t_all[-1] if a.end == "end" else parse_time(a.end)
    if a.duration > 0:
        t_end = min(t_end, t_start + a.duration)
    df = df[(df["t"] > t_start) & (df["t"] <= t_end)].reset_index(drop=True)
    if df.empty:
        raise SystemExit("no data in the selected period")

    t = df["t"].to_numpy()
    vals = df[[s.column for s in SENSORS]].to_numpy(dtype=float)
    mask = ~np.isnan(vals)
    for j, s in enumerate(SENSORS):          # slow sensors: publish only on a new value
        if s.mode == "on_change":
            changed = np.ones(len(t), dtype=bool)
            changed[1:] = vals[1:, j] != vals[:-1, j]
            mask[:, j] &= changed
    topics = [topic(s) for s in SENSORS]
    T0 = float(t[0])
    n_rows = len(t)

    client = connect(a.host, a.port)

    def status(state, **extra):
        msg = {"state": state, "speed": a.speed, "start": T0, "end": float(t[-1]), **extra}
        client.publish(STATUS_TOPIC, json.dumps(msg), qos=0)

    print(f"{n_rows:,} rows to replay, {datetime.fromtimestamp(T0, timezone.utc):%H:%M:%S} - "
          f"{datetime.fromtimestamp(t[-1], timezone.utc):%H:%M:%S} UTC at {a.speed}x; "
          f"waiting {a.startup_delay:.0f} s so the dashboard can be opened ...", flush=True)
    time.sleep(a.startup_delay)
    status("started", rows=n_rows)
    time.sleep(0.5)

    # ---- the replay loop: absolute schedule, no drift ---------------------------------
    counts = [0] * len(SENSORS)
    lag = array.array("d")
    t_wall0 = time.perf_counter()
    last_status = t_wall0
    for i in range(n_rows):
        target = t_wall0 + (t[i] - T0) / a.speed
        now = time.perf_counter()
        if target > now:
            time.sleep(target - now)
            now = time.perf_counter()
        lag.append(now - target)                       # > 0 means we are late
        ti = t[i]
        row = vals[i].tolist()
        for j in np.flatnonzero(mask[i]):
            client.publish(topics[j], f'{{"t":{ti:.6f},"v":{row[j]!r}}}', qos=0)
            counts[j] += 1
        if now - last_status >= 2.0:
            last_status = now
            status("running", data_t=float(ti), sent_total=sum(counts),
                   lag_ms=lag_stats(lag[-5000:]))

    sent = {topics[j]: counts[j] for j in range(len(SENSORS))}
    final = lag_stats(lag)
    status("finished", data_t=float(t[-1]), sent_total=sum(counts), sent=sent, lag_ms=final)
    time.sleep(1.0)
    client.loop_stop()
    client.disconnect()
    print(f"finished: {sum(counts):,} messages, lateness mean {final['mean']} ms, "
          f"p95 {final['p95']} ms, max {final['max']} ms", flush=True)


if __name__ == "__main__":
    main()
