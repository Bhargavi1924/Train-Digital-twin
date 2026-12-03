# Train Track Digital Twin

A digital shadow of one real train journey (Madrid → Barcelona). The recorded sensor data is
replayed as if it were live, a twin service turns the readings into a model of the train and the
track, unusual vibration is flagged, and a dashboard shows it on a route map.

**Problem.** Vibration measurements alone do not show where an unusual event occurred or the
operating conditions around it. **Users.** Maintenance engineers, who examine flagged track
sections and the supporting readings, and inspection planners, who prioritise locations for
follow-up inspections.

**How they use it.**
- After a run, a planner opens the route health and the alarm list and decides which sections go
  on the next inspection trip. Serious sections first, then warnings with several alarms.
- An engineer clicks an alarm and checks the evidence: the vibration around it, the speed, the
  bend, nearby bridges, tunnels and points, and the reasons to trust it less (GPS unreliable,
  drift, sensor moved). Then they decide whether it is worth a visit.
- To look at one stretch again, an engineer replays only that period, slower if needed, from the
  dashboard.

**Requirements.**

| | The twin must |
|---|---|
| R1 | replay every sensor as its own stream, with the original timing, at a chosen speed and period |
| R2 | always show the state of the most recent reading |
| R3 | locate vibration on the route, per 2 km track section |
| R4 | judge vibration against what is normal, learned only from data before the replay |
| R5 | explain each alarm: why, which axis, where, at what speed, with the readings around it |
| R6 | report invalid data, unreliable GPS, a moved sensor and drift instead of hiding them |
| R7 | run on another machine with one command |

```
vibration_raw.csv ─► replay ─► MQTT broker ─► twin (checks, model, ML) ─► dashboard
                       ▲            │                     │
                       └────────────┴── speed control ◄───┘
```

## Run it

Requirements: Docker Desktop, and the dataset file
[`vibration_raw.csv`](https://zenodo.org/records/17607068) (65.6 MB) in `data/`.

```bash
docker compose run --rm --build train   # once: train the anomaly model into model/
docker compose up --build               # start broker, twin and replay
```

Open <http://localhost:8000>. The replay starts after about 10 s, right after the training period.
The dashboard controls the replay: **Start**, **Stop** (holds the current position),
**Restart** (from the beginning, with a clean twin), the speed, and the **period**: type a start and
end time (for example `07:40` to `07:50`, UTC on the day of the recording) and press **Play**. A new
period starts a new run with a clean twin and its own initial situation. A start inside the
training period is refused and the reason is shown next to the button.

| Task | Command |
|---|---|
| Stop | `Ctrl+C`, then `docker compose down` |
| Other period or speed | create a `.env` file next to `compose.yaml`, see below |

`.env` settings: `SPEED` (1–20), `START` (`auto`, `begin`, ISO time or epoch seconds), `END`,
`DURATION` (seconds of data, 0 = to the end), `STARTUP_DELAY`. Without a trained model the twin
runs without anomaly detection. With one, the replay refuses to start inside its training period.
After updating the code, train again before starting.

## Repository layout

```
src/digital_twin/
  config.py        thresholds and limits          sensors.py     sensor catalogue
  dataset.py       reads the CSV unchanged        messaging.py   topics and payloads
  processing/      quality checks, speed, alignment, vibration features
  replay/          schedule, publisher, initial situation
  twin/            representation model, MQTT ingest, web API, dashboard (dashboard/;
                   Leaflet and Chart.js are kept in dashboard/vendor, so no CDN is needed;
                   the map tiles still come from openstreetmap.org)
  ml/              training, evaluation and the anomaly model
tests/             unit and integration tests
docker/            broker configuration
docs/              design notes
```

| Project step | Code |
|---|---|
| 1 Dataset | `sensors.py`, `dataset.py` |
| 2 Replay | `replay/` |
| 3 Representation model | `twin/entities.py`, `twin/state.py` ([notes](docs/architecture.md)) |
| Second data source: track geometry | `track/` (© OpenStreetMap contributors, ODbL) |
| 4 Machine learning | `ml/`, `processing/features.py` ([validation](docs/validation.md)) |
| 5 Visualisation | `twin/dashboard/`, `twin/api.py` |
| 6 Docker | `Dockerfile`, `compose.yaml` |

## Sensor streams

Every sensor has its own topic (`train/<name>`) and every reading is its own message. All sensors
are **periodic**; none is event based. The dataset logs rows at about 40 Hz and repeats the last
value of the slower sensors, so those are published only when the logged value changes.

| Topic | Measures | Unit | Changes/s | Published |
|---|---|---|---|---|
| `gps/lat`, `gps/lon` | position | deg | 37–39 | every row |
| `gps/alt` | altitude | m | 9.0 | on change |
| `imu/accel_x`, `_y`, `_z` | acceleration | mg | 39–40 | every row |
| `imu/gyro_x`, `_y`, `_z` | rotation | raw | 0.8–3.1 | every row |
| `mag/x`, `/y`, `/z` | magnetic field | uT | 7.7 | on change |
| `nav/heading` | heading | deg | 7.9 | on change |
| `env/temperature` | temperature at the unit | C | 2.4 | on change |
| `env/humidity` | humidity at the unit | % | 9.3 | on change |
| `env/pressure` | air pressure | Pa | 10.2 | on change |

The units `mg` and `uT` are assumptions; the dataset page does not document them.

## Replay and messaging

- **Raw data is not modified.** A message is `{"ts": "<timestamp text>", "v": <value text>,
  "seq": n, "run": id}`, with both texts exactly as in the file. `seq` counts messages per topic so the twin
  can detect loss.
- **Timing.** A reading with timestamp `T` is published at `t0 + (T - T0) / speed`. A speed change
  re-anchors `t0` and `T0` to the current moment, so nothing is skipped.
- **Order.** The file goes back in time twice near the start. Rows are published in timestamp
  order (rows with equal timestamps keep their file order).
- **Delivery.** Sensor readings use MQTT QoS 0; control, status and initial situation use QoS 1.
  With the Python client, QoS 1 for every reading was too slow for a 10x replay. Loss is prevented
  by a subscriber that never blocks and a large broker queue, and is detected by `seq` and by the
  replay's final counts.

| Topic | Content |
|---|---|
| `replay/init` (retained) | position and distance at the start of the replayed period |
| `replay/status` (retained) | state, speed, progress, timing error, final counts |
| `replay/control` | `{"cmd": "start"}`, `"stop"`, `"restart"`, `{"cmd": "set_speed", "speed": 5}`, `{"cmd": "set_period", "start": "2025-05-14T07:40:00Z", "end": "end"}` |

## Incoming data checks

The twin treats the data as unknown until it arrives. Failed readings stay visible (dashboard and
`/api/stats`) but are not used to derive state: unreadable timestamp or value, timestamp that is
repeated or goes backwards, value outside its valid range, repeated MQTT delivery. Gaps, lost
messages and implausible GPS speeds are also counted and reported.

## Anomaly detection

The model learns what vibration looks like in the first 50 minutes of the journey and is then
frozen. During the replay it flags seconds that are unlike that, saying why (too strong, or an
unusual pattern across the three axes). We also tried judging vibration per speed band
(`train --by-speed`); on this recording it gave more false alarms and found fewer faults, so it is
off. While the sensor itself is being moved, nothing is judged.
Click an alarm or a track section on the dashboard to see the evidence. The **Model reliability**
panel warns when vibration has drifted from training; its details show
which features moved away from training. Drift does not change the model by itself. If it lasts,
an engineer can train again on a longer period, leaving out what the current model flagged:

```bash
docker compose run --rm train python -m digital_twin.ml.train --data /data/vibration_raw.csv \
    --out /model --train-minutes 70 --leave-out-flagged /model
```

The replay then starts after the new training period. `python -m digital_twin.ml.evaluate --replay-report`
compares methods and describes the result; see [docs/validation.md](docs/validation.md).

## Performance

Measured on a Windows laptop with Docker Desktop; it depends on what else the machine runs.

| Speed | Result |
|---|---|
| 10x (default) | all readings received, twin keeps up, mean timing error a few ms |
| 20x (maximum) | all readings received, but the twin can fall behind by tens of seconds or more |

The dashboard shows how far the twin is behind. `/api/stats` compares sent and received counts per
topic after the replay has finished.

## Development

```bash
python -m venv .venv
.venv\Scripts\activate          # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt -e ".[dev]"
ruff check . && ruff format --check .
pytest
```

The broker test needs a broker of its own:

```bash
docker run -d --rm -p 18830:1883 -v ./docker/mosquitto.conf:/mosquitto/config/mosquitto.conf:ro eclipse-mosquitto:2
TEST_MQTT_PORT=18830 pytest -m integration     # PowerShell: $env:TEST_MQTT_PORT=18830; pytest -m integration
```

On Windows, if the Docker build fails with `invalid file request`, OneDrive has marked files as
online-only links; move the repository outside OneDrive or re-save the file named in the error.

## Known limits

- **Track sections with unreliable GPS** are drawn dashed. A 2 km segment crossed faster than
  350 km/h on average gets no health status, and its neighbours are marked as uncertain.
  Vibration recorded while the positions lag may still be credited to a segment further back.
- **GPS speed.** In parts of the recording the positions lag and then catch up. Speeds above
  320 km/h are rejected and the last plausible speed is shown (about 5 % of the journey). The
  catch-up cannot be repaired, so speed and motion state can be wrong around those stretches.
- **Machine learning** has no labelled anomalies, so its accuracy on real defects is unknown. It
  knows only the first 50 minutes, and mostly misses small increases in vibration. One limit holds
  for every speed, so a fault at low speed has to be stronger to be noticed.
- One journey and one sensor node. Thresholds are in `config.py` and are not yet validated.
