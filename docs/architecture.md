# Design notes

Describes what is implemented. The assignment's discussion of alternative representation models
still has to be written.

## Components

| Component | Runs as | Responsibility |
|---|---|---|
| Replay | `python -m digital_twin.replay` | publishes the recording on schedule; start, stop, restart, speed |
| Broker | Mosquitto | decouples replay and twin |
| Twin | `python -m digital_twin.twin` | checks readings, maintains the model, scores vibration, serves the dashboard |
| Training | `python -m digital_twin.ml.train` | fits the anomaly model on the first 35 % of the journey |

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

`imu/gyro_*` and `mag/*` are received and checked but do not yet change the model.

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

**Events.** Motion state change, anomaly alert (2 of the last 3 windows flagged, at most one per
10 s), data gap, failed data check, drift on or off.

**Initial situation.** For a chosen START, the replay derives position and distance from the rows
before START and publishes them once on `replay/init`. Segment health starts empty.

## Anomaly detection

1 s accelerometer windows give 7 features (RMS, standard deviation per axis, peak, kurtosis,
speed). An Isolation Forest is trained on the training period; windows below the 1 % quantile of
the training scores are flagged. Windows from the training period, or faster than 105 % of the
training speed, are not scored. Training and the twin share the feature code.
