"""Creates a SYNTHETIC vibration_raw.csv with the same columns as the real dataset.

Only meant for testing the pipeline before/without the real file. Never use it as your
project dataset (the assignment requires real data).

    python scripts/make_synthetic_data.py --minutes 30 --out data/synthetic.csv
"""

import argparse
import math

import numpy as np
import pandas as pd

HZ = 40


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=30)
    ap.add_argument("--out", default="data/synthetic.csv")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)

    n = int(a.minutes * 60 * HZ)
    t = np.arange(n) / HZ  # seconds since start
    # speed profile: stand 60 s, accelerate 4 min to 250 km/h, cruise, brake at the end
    v_max = 250 / 3.6
    speed = np.clip((t - 60) / 240, 0, 1) * v_max
    speed *= np.clip((t[-1] - t) / 240, 0, 1)
    speed += np.where(speed > 5, 3 * np.sin(t / 40), 0)  # small speed wobble
    speed = np.clip(speed, 0, None)
    dist = np.cumsum(speed) / HZ  # metres travelled

    bearing = math.radians(55) + 0.15 * np.sin(dist / 20000)  # gentle curves
    lat0, lon0 = 40.401527, -3.682724
    dn = np.cumsum(speed * np.cos(bearing)) / HZ
    de = np.cumsum(speed * np.sin(bearing)) / HZ
    lat = lat0 + dn / 111320
    lon = lon0 + de / (111320 * math.cos(math.radians(lat0)))
    lat += rng.normal(0, 3e-7, n)  # GPS jitter (~3 cm)
    lon += rng.normal(0, 3e-7, n)

    # vibration: grows with speed; three injected rough track sections
    sigma = 12 + 0.25 * speed
    spots_km = [a.minutes * 0.9, a.minutes * 1.7, a.minutes * 2.4]  # injected anomalies
    for km in spots_km:
        sigma = np.where((dist > km * 1000) & (dist < km * 1000 + 250), sigma * 5, sigma)
    ax = rng.normal(-95, 1, n) + rng.normal(0, 1, n) * sigma * 0.8
    ay = rng.normal(-90, 1, n) + rng.normal(0, 1, n) * sigma * 0.8
    az = 980 + rng.normal(0, 1, n) * sigma

    gyro = np.zeros((n, 3))
    spikes = rng.random((n, 3)) < 0.03
    gyro[spikes] = rng.integers(-40, 40, spikes.sum())

    heading = (np.degrees(bearing) + 180) % 360
    mag_x = -900 + 200 * np.sin(t / 300)
    mag_y = -300 + 150 * np.cos(t / 300)
    mag_z = 400 + 60 * np.sin(t / 500)

    temp = np.round(25 + t / 3600 * 6 + rng.normal(0, 0.05, n), 2)
    hum = np.round(45 + 10 * np.sin(t / 900) + rng.normal(0, 0.3, n), 2)
    alt = np.where(t < 20, -418.0, 600 + dist / 500 + rng.normal(0, 0.5, n))
    pres = np.round(94000 + 2000 * np.sin(t / 1200) + rng.normal(0, 20, n), 1)
    pres[rng.random(n) < 0.0005] = 71317.0  # sensor glitches

    # slow sensors only update a few times per second -> value repeated between updates
    def hold(x, hz):
        k = max(1, int(HZ / hz))
        return np.repeat(x[::k], k)[:n]

    df = pd.DataFrame(
        {
            "TIMESTAMP": pd.Timestamp("2025-05-14T06:36:14.526Z") + pd.to_timedelta(t, unit="s"),
            "LATITUDE": np.round(lat, 6),
            "LONGITUDE": np.round(lon, 6),
            "ALTITUDE": np.round(hold(alt, 9), 1),
            "ACCEL_X": ax.round().astype(int),
            "ACCEL_Y": ay.round().astype(int),
            "ACCEL_Z": az.round().astype(int),
            "GYRO_X": gyro[:, 0].astype(int),
            "GYRO_Y": gyro[:, 1].astype(int),
            "GYRO_Z": gyro[:, 2].astype(int),
            "MAG_X": hold(mag_x, 8),
            "MAG_Y": hold(mag_y, 8),
            "MAG_Z": hold(mag_z, 8),
            "HEADING": hold(heading, 8),
            "LUMINOSITY": 0.0,
            "TEMPERATURE": hold(temp, 2.4),
            "HUMIDITY": hold(hum, 9),
            "PRESSURE": hold(pres, 10),
        }
    )
    # like the real file: a 16.7 s outage and some rows sharing one timestamp
    gap_at = int(6 * 60 * HZ)
    df = df.drop(index=range(gap_at, gap_at + int(16.7 * HZ))).reset_index(drop=True)
    for i in range(500, len(df), 4000):
        df.loc[i : i + 2, "TIMESTAMP"] = df.loc[i, "TIMESTAMP"]
    df["TIMESTAMP"] = df["TIMESTAMP"].dt.strftime("%Y-%m-%dT%H:%M:%S.%f").str[:-3] + "Z"
    df.to_csv(a.out, index=False)
    print(
        f"wrote {a.out}: {len(df)} rows; injected rough sections start at km "
        f"{[round(k, 1) for k in spots_km]}"
    )


if __name__ == "__main__":
    main()
