# Train Track Digital Twin

Digital shadow of one real train journey (Madrid → Barcelona): the recorded sensor data is
replayed through an MQTT broker, a twin service turns the readings into a model of the
train and the track, an anomaly detector scores the vibration, and a dashboard shows it live.

```
vibration_raw.csv ─► replay ─► MQTT broker ─► twin (model + ML) ─► dashboard (browser)
                     (Step 2)  (mosquitto)     (Steps 3, 4)          (Step 5)
                                  all four run as Docker containers (Step 6)
```

## Run it

1. Put the dataset in `data/vibration_raw.csv`
   (https://zenodo.org/records/17607068, file `vibration_raw.csv`, 65.6 MB).
2. Train the anomaly model once (uses the first 35 % of the journey):
   `docker compose run --rm train`
3. Start everything: `docker compose up --build`
4. Open http://localhost:8000. After 10 s the replay starts, right after the training period.

Other speed or period: `SPEED=50 docker compose up`, `START=2025-05-14T07:30:00Z DURATION=600 docker compose up`.
Run the replay again: `docker compose restart replay`.
Without a trained model the twin still runs, but without anomaly detection.

## Where each project step lives

| Step | Code |
|---|---|
| 1 Dataset | `common/config.py` (the 16 sensors, periodic, measured rates), `common/data.py` (cleaning) |
| 2 Replay | `replay/replay.py`: one topic per sensor, schedule `t0 + (T - T0)/speed` |
| 3 Representation model | `twin/state.py`: Train, TrackSegment, Sensor, Environment, events |
| 4 Machine learning | `training/train_model.py` (offline), `common/features.py` (shared features), `twin/state.py` (live scoring) |
| 5 Visualisation | `twin/static/index.html` (map, charts, alerts), `twin/app.py` (websocket) |
| 6 Docker | `Dockerfile`, `docker-compose.yml`, `mosquitto/mosquitto.conf` |

## How it works

**Replay.** All 16 sensors are periodic. The IMU and GPS position (about 40 Hz) are published
for every CSV row. Slower sensors (altitude, magnetometer, heading, temperature, humidity,
pressure) repeat their last value in the CSV, so they are published only when the value
changes. Rows that share one timestamp are spread out (max 25 ms apart). Every message is
`{"t": <dataset time, epoch s>, "v": <value>}` on `train/<sensor>`. The replay also publishes
progress and a final summary (messages sent, timing error) on `replay/status`.

**Twin model.** Sensor messages update the model; the twin never reads the CSV.
- *Train*: position, speed (GPS displacement over 6 s), motion state (stopped / accelerating /
  cruising / braking, must hold 3 s), distance travelled.
- *TrackSegment*: the route is cut into 1 km segments by distance travelled. Each segment keeps
  vibration statistics and its share of anomalous windows → pending / normal / elevated / anomalous.
- *Relations*: Train located_on Segment, Segment next Segment.
- *Environment and sensors*: last values, age, plausibility check (e.g. pressure outside
  85–105 kPa and altitude below -100 m are flagged and ignored).
- *Events*: motion changes, anomaly alerts, data gaps, bad values, drift.

**Machine learning.** Accelerometer data is cut into 1 s windows; each window gives 7 features
(RMS, std per axis, peak, kurtosis, speed). An Isolation Forest is trained on the first 35 % of
the journey only (no labels needed). Windows scoring below the 1 % quantile of the training scores
are flagged; 2 flagged windows out of the last 3 raise an alert. The replay starts after the
training period (`START=auto` reads `model/meta.json`), so there is no data leakage.
The model only judges conditions it has seen: windows faster than 105 % of the top training
speed are not scored (the twin reports this as an event), and `train_model` prints a warning
when the training period does not reach the journey's top speed. Choose `--train-frac` so the
training period includes the normal cruising speeds.

**Drift.** The twin compares the mean anomaly score of the last 300 windows with the training
period; a shift of more than 1 training standard deviation shows "Drift: DETECTED" and an event.
Handling: retrain on newer data (`docker compose run --rm train` with a larger `--train-frac`),
or switch to online retraining.

## Validation (for the report)

- `http://localhost:8000/api/stats`: messages sent by the replay vs received by the twin per
  sensor (should be equal), windows scored and flagged, replay timing error.
- The dashboard shows the timing error (mean, max) of the replay: how late a message was
  published relative to `t0 + (T - T0)/speed`.
- Compare the twin with the raw data: the twin's distance at the end vs. the haversine length of
  the GPS track; flagged segments vs. curves and speed changes on the map.
- `python -m tests.test_twin_offline data/vibration_raw.csv model` runs the twin without a broker.

## Test without the real data

`python -m tools.make_synthetic_data --minutes 30 --out data/synthetic.csv` creates a synthetic
file with the same columns and three injected rough track sections. Use it only to check that
the pipeline runs. It is not a valid project dataset.

## Known limits

One journey, one sensor node, no anomaly labels, and the model only knows the speeds and track
sections of the training period (anything new looks unusual, which is what drift detection
is for). Units in `common/config.py` (mg, uT) are
assumptions, the dataset page does not document them. GPS position changes in almost every
row, so speed is smoothed. Thresholds (`common/config.py`, `--quantile`) need tuning on the
real data.

Local run without Docker: `pip install -r requirements.txt`, start a broker (`mosquitto`), then
`python -m training.train_model`, `python -m uvicorn twin.app:app --port 8000`, `python -m replay.replay`.
