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
| Cabin environment | temperature, humidity, pressure, validity | `env/*` |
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
- A segment with an alert is at least *elevated*, whatever its share of flagged windows.
- Alert: a point on the route (shown as a circle). It starts as a warning and becomes serious when
  all of the last 3 windows are flagged.

**Stops.** The position staying within 100 m for 20 s or more. **Shape.** A segment is a curve if
its direction changes by more than 10 degrees, otherwise straight; unknown if the GPS is unreliable.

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

**Evidence.** For each alarm the twin keeps the windows from 30 s before to 30 s after, the cabin
values and reasons to trust it less. `GET /api/evidence?alert=<id>` or `?section=<id>` returns them,
and the dashboard shows them when an alarm or a section is clicked.

**Drift.** The mean of each feature over the last 300 judged windows is compared with training. A
feature drifts when it is further away than any stretch of the training period was; the state changes
only after 60 s of data.
Drift is not an alarm, because it names no place to inspect. The dashboard shows it in a Model
reliability panel, and alarms raised during drift are tagged as less reliable.
