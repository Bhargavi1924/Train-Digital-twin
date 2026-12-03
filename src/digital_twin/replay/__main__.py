"""Command line entry point of the historical replay.

    python -m digital_twin.replay --speed 10

Environment variables: MQTT_HOST, MQTT_PORT, DATA_FILE, MODEL_DIR, SPEED, START, END, DURATION,
STARTUP_DELAY. START = auto (after the training period) | begin | ISO time | epoch seconds.
"""

import argparse
import json
import logging
import signal

import pandas as pd

from ..dataset import EPOCH_COLUMN, load_raw
from ..logs import configure_logging
from ..messaging import QOS, STATUS_TOPIC, connect_with_retry, create_client
from ..ml.model import read_meta
from ..settings import Settings, env
from ..timeutil import format_utc, parse_timestamp
from .initial import initial_situation
from .publisher import Replayer

log = logging.getLogger(__name__)


def parse_time(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return parse_timestamp(text)


def select_period(
    df: pd.DataFrame, start: str, end: str, duration: float, meta: dict | None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Returns (rows before the period, rows to replay).

    With a model, the period must start after its training period: the model must never be
    asked about data it learned from.
    """
    t = df[EPOCH_COLUMN]
    if start == "begin" or (start == "auto" and meta is None):
        t_start = float("-inf")
    elif start == "auto":
        t_start = meta["train_end"]
    else:
        t_start = parse_time(start)
    t_end = t.iloc[-1] if end in ("end", "") else parse_time(end)
    if duration > 0:
        t_end = min(t_end, max(t_start, t.iloc[0]) + duration)
    if t_end <= t_start:
        raise ValueError("the end of the period must be after its start")
    if meta is not None and t_start < meta["train_end"]:
        raise ValueError(
            "the replay must start after the training period of the model, which ends at "
            f"{format_utc(meta['train_end'], '%Y-%m-%dT%H:%M:%SZ')}: use START=auto or a later "
            "time"
        )
    return df[t <= t_start], df[(t > t_start) & (t <= t_end)]


def _terminate(signum, frame) -> None:
    raise SystemExit(0)


def main() -> None:
    settings = Settings()
    parser = argparse.ArgumentParser(description="Replay the recorded journey over MQTT.")
    parser.add_argument("--host", default=settings.mqtt_host)
    parser.add_argument("--port", type=int, default=settings.mqtt_port)
    parser.add_argument("--data", default=settings.data_file)
    parser.add_argument("--model-dir", default=settings.model_dir)
    parser.add_argument("--speed", type=float, default=float(env("SPEED", "10")))
    parser.add_argument("--start", default=env("START", "auto"))
    parser.add_argument("--end", default=env("END", "end"))
    parser.add_argument(
        "--duration",
        type=float,
        default=float(env("DURATION", "0")),
        help="replay only this many seconds of data time (0 = until END)",
    )
    parser.add_argument("--startup-delay", type=float, default=float(env("STARTUP_DELAY", "10")))
    args = parser.parse_args()
    configure_logging()

    df = load_raw(args.data)
    if df.attrs["out_of_order_rows"]:
        log.info(
            "the file goes back in time %d times; rows are sent in timestamp order",
            df.attrs["out_of_order_rows"],
        )
    meta = read_meta(args.model_dir)

    def periods(start: str, end: str, duration: float = 0.0) -> tuple[pd.DataFrame, dict]:
        history, period = select_period(df, start, end, duration, meta)
        if period.empty:
            raise ValueError("no data in the selected period")
        return period, initial_situation(history)

    try:
        period, initial = periods(args.start, args.end, args.duration)
    except ValueError as error:
        raise SystemExit(str(error)) from None

    client = create_client("replay")
    replayer = Replayer(client, period, args.speed, initial, periods=periods)
    replayer.subscribe_control()
    # If this process dies, the broker tells everyone the replay is gone.
    offline = json.dumps({"state": "offline"})
    client.will_set(STATUS_TOPIC, offline, qos=QOS, retain=True)
    signal.signal(signal.SIGTERM, _terminate)  # `docker compose stop` ends us cleanly
    connect_with_retry(client, args.host, args.port)
    client.loop_start()
    try:
        replayer.run(args.startup_delay, keep_alive=True)
    finally:
        client.publish(STATUS_TOPIC, offline, qos=QOS, retain=True).wait_for_publish(5)
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    main()
