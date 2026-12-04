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

## Performance

Measured on a Windows laptop with Docker Desktop; it depends on what else the machine runs.

| Speed | Result |
|---|---|
| 10x (default) | all readings received, twin keeps up, mean timing error a few ms |
| 20x (maximum) | all readings received, but the twin can fall behind by tens of seconds or more |

The dashboard shows how far the twin is behind. `/api/stats` compares sent and received counts per
topic after the replay has finished.






