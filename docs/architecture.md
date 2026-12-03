# Design notes

Describes what is implemented, how the parts talk to each other, and why the representation model
looks the way it does.

## Components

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

## Representation model

| Entity | Variables | Fed by |
|---|---|---|
| Train | position, speed, speed reliability, motion state, distance, current segment | `gps/lat`, `gps/lon` |
| Train | altitude, heading | `gps/alt`, `nav/heading` |
| Track segment (2 km) | path, vibration RMS, speed, windows scored and flagged, health | `imu/accel_*` with position |
| Environmental variables (at the monitoring unit; its place in the train is not documented) | temperature, humidity, pressure, validity | `env/*` |
| Sensor | last raw value, age, failed checks | every topic |

`imu/gyro_*` tells whether the sensor itself is being moved. `mag/*` is received and checked but
does not change the model.

**Relations.** Train *located on* Track segment; Track segment *next* Track segment (by number,
counted in kilometres from Madrid).

**Transitions.**
- Motion state: stopped, accelerating, cruising, braking. A new state must be seen 5 times, once
  per second. Acceleration is the speed change over the last 30 s.
- Segment health: pending (fewer than 3 scored windows) → normal / elevated (at least 10 % flagged)
  / anomalous (at least 30 % flagged and 2 windows). A segment crossed faster than 350 km/h on
  average becomes *GPS unreliable*; the segments next to it are marked location uncertain.
- The share of flagged windows counts once the train has left the segment (while inside, it swings
  with every second), and a segment never returns to a milder level.
- Positions moving more than 150 m within a second are *jumping* (seen after tunnels, where the
  receiver fills in a straight line). They are not drawn or matched to the track, and the segment
  becomes GPS unreliable. The raw readings stay as received.
- **GPS validation.** Latitude and longitude outside a box around the route fail the arrival check.
  A position more than 50 m from any mapped railway is counted as *off track*, and the position
  shown (train, route line, alarms) is moved to the nearest track point, up to 200 m away; the
  dashboard then says "Position (adj.)". With no track within 200 m for 5 s the segment becomes GPS
  unreliable. Raw readings, speed, distance and the model use the measured values.
- A segment with an alert is at least *elevated*, and with a serious alert *anomalous*, whatever its
  share of flagged windows. The dashboard calls these two levels *warning* and *serious*, the same
  colours as the alarm circles.
- Alert: a point on the route (shown as a circle). It starts as a warning and becomes serious when
  all of the last 3 windows are flagged.

**Track bend (second data source).** The railway lines of the route area come from OpenStreetMap
(© OpenStreetMap contributors, ODbL). `python -m digital_twin.track.prepare` downloads them once and
stores the curvature every 50 m in `track/railway.json.gz`; nothing is fetched while the twin runs.
Each 100 m of travel is matched to mapped track within 50 m, high-speed lines first. A segment's
radius is that of its tighter part: straight above 20 km, tight curve below 3 km, gentle curve in
between (our own levels). The panel shows the bend where the train is now; a segment's bend is
unknown if the GPS is unreliable or too little track matched.

**Bridges, tunnels, points.** Bridges and tunnels of the high-speed lines are drawn on the map from the
start. Each alarm lists the bridge, tunnel and points (switches) mapped within 150 m: a
possible explanation, not a diagnosis. Raw GPS
readings are not moved or changed.

**Sensor disturbed.** A window with a rotation reading above twice the training maximum, and the
window on each side, is shown but not judged and not counted for the segment. A window is therefore
applied one second of data time late.

**Events.** Motion state change, anomaly alert (2 of the last 3 windows flagged, at most one per
10 s), sensor disturbed, data gap, failed data check, drift on or off.

**Initial situation.** For a chosen start, the replay derives position and distance from the rows
before it and publishes them once on `replay/init`. Segment health starts empty. The start comes
from `START` when the replay is launched, or from the period typed on the dashboard
(`set_period`); either way it must lie after the training period.

## Why this representation

We looked at four other ways to represent the journey.

| Option | What it would give | Why not here |
|---|---|---|
| Raw time series (one chart per sensor) | simplest, nothing hidden | answers *when*, not *where*; the user has to find the place and the conditions themselves |
| Knowledge graph / ontology (e.g. RDF with a railway vocabulary) | links to asset registers, queries across trains and lines | one train, one sensor node and one line: the effort does not pay off, and updating a graph 40 times a second is slow |
| Physics model of train and track (multibody dynamics) | could estimate track irregularity itself, not just "unusual" | needs vehicle and track parameters we do not have, and the sensor position in the train is unknown |
| Grid over the map | easy spatial lookup | the track is a line; cells cut it in arbitrary places and mix parallel tracks |

We chose **entities with state machines on a chain of 2 km track sections**. The users' question is
"which kilometre of track should we look at", and the section is the unit of that answer. Each
reading changes a few fields and maybe one state, so the twin keeps up with the replay. Each state
has a rule that can be read and tested, which is what makes an alarm explainable.

The price: sections are a fixed 2 km, not real track assets (switches, bridges, rail joints), and a
fault on the border is split over two sections. Bridges, tunnels and points from OpenStreetMap are
listed with each alarm to partly make up for that.

## Anomaly detection

1 s accelerometer windows give the RMS and the standard deviation and peak per axis. The score is
the larger of *strength* (RMS against its training limit) and *pattern* (how unusual the mix over
the axes is). Windows above a threshold set on held-out training data are flagged, with a reason
("too strong" or "unusual pattern") and the axis that differs most. The model is trained once on the
first 50 minutes and never changes during the replay. Windows from the training period, faster than
105 % of the training speed, or with a disturbed sensor are not judged. Training and the twin share
the feature code. Details and results: [validation.md](validation.md).

**Evidence.** For each alarm the twin keeps the windows from 30 s before to 30 s after and reasons
to trust it less. `GET /api/evidence?alert=<id>` or `?section=<id>` returns them,
and the dashboard shows them when an alarm or a section is clicked.

**Drift.** The mean of each feature over the last 300 judged windows is compared with training. A
feature drifts when it is further away than any stretch of the training period was; the state changes
only after 60 s of data.
Drift is not an alarm, because it names no place to inspect. The dashboard shows it in a Model
reliability panel, and alarms raised during drift are tagged as less reliable.

**Handling drift.** The model is never changed by the twin. When drift lasts, an engineer decides
whether to train again with a later end of the training period (`--train-minutes`), leaving out
the windows the current model flagged (`--leave-out-flagged`), so a fault that was already
reported is not learned as normal. The replay then starts after the new training period.
