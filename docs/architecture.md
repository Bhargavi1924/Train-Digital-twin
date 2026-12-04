# Design notes

## Components

![Architecture: replay, broker, twin, dashboard, training and the OpenStreetMap track data](images/architecture.png)

Solid arrows are data, the dashed arrow is replay control, the dotted arrow is map tiles fetched
by the browser.

| Component | Runs as | Responsibility |
|---|---|---|
| Replay | `python -m digital_twin.replay` | publishes the recording on schedule; start, stop, restart, speed |
| Broker | Mosquitto | decouples replay and twin |
| Twin | `python -m digital_twin.twin` | checks readings, maintains the model, scores vibration, serves the dashboard |
| Training | `python -m digital_twin.ml.train` | fits the anomaly model on the first 50 minutes |
| Evaluation | `python -m digital_twin.ml.evaluate` | compares methods with simulated faults ([results](validation.md)) |

**Data flow.** `vibration_raw.csv` → replay (one topic per sensor, `train/<name>`) → Mosquitto →
twin: arrival checks → speed, position and 1 s vibration windows → model → segments, alarms,
drift → snapshot and changes over a websocket → dashboard. The twin only reads the sensor topics.

**Control flow.** Dashboard button → `POST /api/replay/...` on the twin → `replay/control` →
replay. The replay answers on `replay/status` (retained) and, for every new run, `replay/init`
(retained) with the initial situation. A new run id makes the twin start from a clean state, and
readings still in flight from the old run are ignored.

**Libraries.** paho-mqtt (MQTT client), pandas and numpy (reading the file, features), FastAPI
and uvicorn (API, websocket, dashboard files), pydantic (checking API requests), scikit-learn
(only in `ml/evaluate.py`, for the methods we compared against), Leaflet (map) and Chart.js
(charts) in the browser, Mosquitto as broker. Tests use pytest and httpx, linting ruff.

Inside the twin, the MQTT network thread only queues messages. A worker thread applies them in
batches every 20 ms and scores the finished vibration windows in one model call.


