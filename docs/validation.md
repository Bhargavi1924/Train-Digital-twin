# Validation of the anomaly model and the twin

There are no labelled faults for this journey, so the accuracy of the model on real track defects
is unknown. What can be checked: that it learns only from the past, how often it raises false
flags, which simulated faults it finds, and whether the twin agrees with the recording.

## Training and replay are separated

| Rule | Enforced by |
|---|---|
| Training uses the first 50 minutes (to 07:26 UTC), counted from the first reading | `ml/train.py` cuts the rows there before computing anything |
| Everything learned comes from those rows: model, threshold, speed range, rotation limit, drift reference, gauge colours | `model/model.json`, with row count and hash of the training rows |
| The replay starts after the training period and refuses to start earlier | `replay/__main__.py` |
| Windows that start in the training period are never judged | `twin/state.py` |
| Nothing is learned during the replay | the twin only reads the model; drift is only reported |

Tests (`tests/unit/test_model.py`) change, scramble and remove every row after the training period
and require an identical model file.

The choice of method was also made on training data only. Not learned, but set by hand in
`config.py` after looking at the whole recording: valid sensor ranges, maximum GPS speed, segment,
motion, stop, health and alarm rules.

## Method

A window of 1 s has the RMS and, per axis, the standard deviation and peak. The score is the larger
of *strength* (RMS against its training limit) and *pattern* (Mahalanobis distance of the per-axis
values, which notices an unusual mix of the axes). The threshold is the 99 % quantile of scores on
held-out training blocks.

**Pretrained and frozen, not learning during the replay.** A model that keeps learning would slowly
accept a worsening track as normal, and training on replayed data is not allowed. The cost is that
it does not adapt: drift is reported, and retraining is a manual decision.

## Comparison on the training period

`python -m digital_twin.ml.evaluate`: five contiguous blocks; each is judged by a method fitted on
the others, with a threshold from the others. Faults are added to copies of held-out windows.
Percentages are windows flagged.

| Method | Unchanged (false) | Worst block | x1.5 | x2 | x3 | Shock 150 mg | Shock 300 mg | Sideways 40 mg | Sideways 100 mg |
|---|---|---|---|---|---|---|---|---|---|
| **Strength + pattern (used)** | 1.0 | 1.7 | 8 | 26 | 64 | 14 | 86 | 53 | 100 |
| RMS limit only | 1.2 | 3.1 | 12 | 33 | 70 | 2 | 7 | 1 | 15 |
| Pattern only | 0.8 | 1.4 | 5 | 16 | 47 | 18 | 92 | 73 | 100 |
| Pattern only, robust covariance | 0.7 | 1.0 | 3 | 8 | 32 | 16 | 92 | 51 | 100 |
| Isolation forest (earlier model) | 0.9 | 3.2 | 10 | 29 | 68 | 2 | 5 | 2 | 23 |

The earlier isolation forest hardly noticed shocks or sideways movement. "Pattern only" is better
at those, but clearly worse at generally stronger vibration; the combination is a compromise.

## The saved model on the replayed period

`--replay-report` (a description only, nothing is tuned on it): 5,461 windows, 19 not judged
because the sensor was moved, 25 of the other 5,442 flagged (0.5 %), 4 alarms.

**Sensor disturbance.** From 07:42:28 to 07:42:46 the gyroscope reads up to 109 (training: at most
3) and the direction of gravity moves by tens of degrees: the sensor was being moved. The earlier
model reported this as the most serious track anomaly of the journey.

## Does the twin agree with the recording?

| Quantity | Twin | Note |
|---|---|---|
| Distance travelled | 624 km | Madrid–Barcelona high-speed line is about 620 km |
| Highest speed | 320 km/h | GPS speeds above this are rejected |
| Messages | sent equals received at 10x | `/api/stats` after a finished replay |

**Against an outside source (OpenStreetMap railway lines).** One GPS position per second over the
whole recording lies a median 3.5 m from the nearest mapped track; 96 % within 20 m, 99 % within
50 m, worst 751 m. Positions where the GPS speed is rejected are close to the track too (median
5 m), which suggests they lag along the line rather than leave it. With parallel tracks the nearest
one makes the fit look better, and neither source is proven exact. Between 08:26 and 08:36 the fit
is weaker (median 15 m), cause unknown.

**Live check and adjustment.** The twin makes the same comparison while running and calls a
position *off track* beyond 50 m. The limit was set on the training period (99 % within 26 m, never
beyond 50 m for more than 1 s). In the replayed period 107 of 5,462 seconds (2 %) are off track,
most of them single seconds; the longer stretches are between 08:33 and 08:36. The position shown is
then moved to the nearest track point. This assumes the map is right, and with parallel tracks it
may pick the wrong one. Distances are to track points stored every 50 m.

**Track bend.** Sections called straight turn a median 1 degree on the GPS path, gentle curves 9 and
tight curves 23, so the mapped bend and the GPS agree in order.

**No train stops are shown.** Near Lleida (08:20) and Camp de Tarragona (08:44) the GPS position
barely moves for about 40 s, but vibration there is at its normal running level (29 to 33 mg;
about 11 mg in the slow first minutes), so a standstill cannot be claimed from position alone.

**Invalid conditions reported:** repeated timestamps (1,218 rows), implausible GPS jumps (328),
values outside their range, gaps, lost messages, unreliable GPS per track section, speed outside
the training range, a moved sensor, and drift.

**Drift.** Compared per feature with how much the training period itself varied. On this recording
it starts at 08:56, on the slow approach to Barcelona, where vibration is lower than in training.

## Limitations

- One journey, one sensor, no labels. Flags mean "unlike the first 50 minutes", not "defect".
- A small increase in vibration is mostly missed: x1.5 is found in 8 % of seconds.
- The faults are simulated and simpler than real track defects.
- The sensor samples at about 40 Hz, so vibration above 20 Hz cannot be seen.
- The model does not know the cause: track, train, points and bridges can all give a flag.
- Its idea of normal depends on the first 50 minutes, including the slow start in Madrid.
