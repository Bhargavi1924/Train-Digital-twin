# Design notes

Describes what is implemented. The assignment's discussion of alternative representation models
still has to be written.

## Components

| Component | Runs as | Responsibility |
|---|---|---|
| Replay | `python -m digital_twin.replay` | publishes the recording on schedule; start, stop, restart, speed |
| Broker | Mosquitto | decouples replay and twin |
| Twin | `python -m digital_twin.twin` | checks readings, maintains the model, scores vibration, serves the dashboard |
| Training | `python -m digital_twin.ml.train` | fits the anomaly model on the first 50 minutes |
| Evaluation | `python -m digital_twin.ml.evaluate` | compares methods with simulated faults ([results](validation.md)) |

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

**Initial situation.** For a chosen START, the replay derives position and distance from the rows
before START and publishes them once on `replay/init`. Segment health starts empty.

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
