#!/usr/bin/env python3
"""Train CNB-style 4-hour time-of-day departure-delay buckets across all Indian
stations using the cached 73-day real winter-fog Parquet dataset
(pjay-in/indian-railways-delays: Dec 2025, Jan 2026, Dec 2026).

Output: backend/data/pan_india_tod_priors.json
  - Exact same 4-hour IST bucket names as CNB: 00-03, 04-07, 08-11, 12-15, 16-19, 20-23
  - Stores compact [n, mean, p25, p50, p75, p90, p95] per bucket (min 15 obs)
    which risk.py expands to an exact 101-point uniform CDF grid.
"""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data_raw" / "hf_delays"
OUT_PATH = ROOT / "backend" / "data" / "pan_india_tod_priors.json"

MIN_BUCKET_SAMPLES = 15
BUCKET_LABELS = {
    0: "00-03",
    1: "04-07",
    2: "08-11",
    3: "12-15",
    4: "16-19",
    5: "20-23",
}


def _summ(vals):
    q = np.quantile(vals, [0.25, 0.50, 0.75, 0.90, 0.95])
    return [
        int(len(vals)),
        round(float(np.mean(vals)), 1),
        round(float(q[0]), 1),
        round(float(q[1]), 1),
        round(float(q[2]), 1),
        round(float(q[3]), 1),
        round(float(q[4]), 1),
    ]


def main():
    files = sorted(RAW_DIR.glob("*.parquet"))
    if not files:
        raise SystemExit(f"No parquet files found in {RAW_DIR}")

    frames = []
    for f in files:
        tbl = pq.read_table(f, columns=["station_code", "scheduled_departure", "departure_delay_min"])
        frames.append(tbl.to_pandas())

    df = pd.concat(frames, ignore_index=True)
    df["station_code"] = df["station_code"].astype(str).str.strip().str.upper()
    df = df.dropna(subset=["scheduled_departure", "departure_delay_min"])
    df = df[(df["departure_delay_min"] >= -60) & (df["departure_delay_min"] <= 2880)]
    df["delay"] = df["departure_delay_min"].clip(lower=0.0)

    # Convert scheduled_departure to IST hour
    ts = pd.to_datetime(df["scheduled_departure"], utc=True, errors="coerce")
    df = df[ts.notna()].copy()
    ts_ist = ts.dt.tz_convert("Asia/Kolkata")
    df["bucket"] = (ts_ist.dt.hour // 4).map(BUCKET_LABELS)

    total_rows = int(len(df))
    stations_tod = {}
    bucket_entries = 0

    for (code, bkt), grp in df.groupby(["station_code", "bucket"], sort=True):
        if len(grp) < MIN_BUCKET_SAMPLES:
            continue
        vals = grp["delay"].to_numpy(dtype=np.float64)
        stations_tod.setdefault(code, {})[bkt] = _summ(vals)
        bucket_entries += 1

    # Also compute a fast network-wide time-of-day prior as fallback for tiny halts
    global_tod = {}
    for bkt, grp in df.groupby("bucket", sort=True):
        vals = grp["delay"].to_numpy(dtype=np.float64)
        global_tod[bkt] = _summ(vals)

    payload = {
        "source": "huggingface:pjay-in/indian-railways-delays",
        "window": "Dec 2025, Jan 2026, Dec 2026 (73 winter-fog days)",
        "bucket_hours": 4,
        "min_bucket_samples": MIN_BUCKET_SAMPLES,
        "total_valid_rows": total_rows,
        "station_count": len(stations_tod),
        "total_station_buckets": bucket_entries,
        "schema": ["n", "mean", "p25", "p50", "p75", "p90", "p95"],
        "global_tod": global_tod,
        "stations": dict(sorted(stations_tod.items())),
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, separators=(",", ":"), sort_keys=True), encoding="utf-8")

    print(
        f"Trained 4h time-of-day priors: {len(stations_tod):,} stations, "
        f"{bucket_entries:,} station-hour buckets from {total_rows:,} winter rows."
    )
    print(f"Wrote {OUT_PATH} ({OUT_PATH.stat().st_size/1024:.1f} KB)")
    for sample in ("NDLS", "CNB", "LKO", "PNBE", "HWH", "MAS", "SBC", "MMCT"):
        if sample in stations_tod:
            b = stations_tod[sample]
            summary = ", ".join(f"{k}:p50={v[3]}/p90={v[5]}" for k, v in sorted(b.items()))
            print(f"  {sample} ({len(b)} buckets): {summary}")


if __name__ == "__main__":
    main()
