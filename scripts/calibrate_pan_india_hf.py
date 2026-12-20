#!/usr/bin/env python3
"""Download peak winter fog-season Pan-India Indian Railways delay Parquet files
from Hugging Face (pjay-in/indian-railways-delays: Dec 2025, Jan 2026, Dec 2026)
and compute compact per-station departure-delay priors with SHA-256 provenance.
"""

import concurrent.futures
import hashlib
import json
import time
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data_raw" / "hf_delays"
OUT_PATH = ROOT / "backend" / "data" / "pan_india_priors.json"
REPO = "pjay-in/indian-railways-delays"
UA = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
MIN_SAMPLES = 20


def target_files():
    items = []
    for d in range(1, 32):
        items.append((f"2025-12-{d:02d}", f"2025-02-08_2026-02-07/2025/12/2025-12-{d:02d}.parquet"))
    for d in range(1, 32):
        items.append((f"2026-01-{d:02d}", f"2025-02-08_2026-02-07/2026/01/2026-01-{d:02d}.parquet"))
    for d in range(1, 19):
        items.append((f"2026-12-{d:02d}", f"data/2026/12/2026-12-{d:02d}.parquet"))
    return items


def fetch_one(item):
    date_str, rel_path = item
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    out = RAW_DIR / f"{date_str}.parquet"
    if out.exists() and out.stat().st_size > 500_000:
        try:
            pq.read_metadata(out)
            raw = out.read_bytes()
            return date_str, out, hashlib.sha256(raw).hexdigest(), len(raw)
        except Exception:
            out.unlink(missing_ok=True)

    url = f"https://huggingface.co/datasets/{REPO}/resolve/main/{rel_path}"
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
            tmp = out.with_suffix(".tmp")
            tmp.write_bytes(raw)
            pq.read_metadata(tmp)
            tmp.replace(out)
            return date_str, out, hashlib.sha256(raw).hexdigest(), len(raw)
        except Exception:
            time.sleep(0.5 * (attempt + 1))
    return date_str, None, None, 0


def main():
    targets = target_files()
    hashes = {}
    valid_paths = []
    total_bytes = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for date_str, path, sha, nbytes in ex.map(fetch_one, targets):
            if path is None:
                print(f"SKIP {date_str}")
                continue
            hashes[date_str] = sha
            valid_paths.append((date_str, path))
            total_bytes += nbytes

    valid_paths.sort()
    print(f"Downloaded/verified {len(valid_paths)}/{len(targets)} daily parquet files ({total_bytes/1024/1024:.1f} MB raw).")

    frames = []
    for _, path in valid_paths:
        tbl = pq.read_table(path, columns=["station_code", "departure_delay_min"])
        frames.append(tbl.to_pandas())

    df = pd.concat(frames, ignore_index=True)
    df["station_code"] = df["station_code"].astype(str).str.strip().str.upper()
    df = df.dropna(subset=["departure_delay_min"])
    df = df[(df["departure_delay_min"] >= -60) & (df["departure_delay_min"] <= 2880)]
    df["delay"] = df["departure_delay_min"].clip(lower=0.0)

    total_rows = int(len(df))
    unique_stations = int(df["station_code"].nunique())

    priors = {}
    for code, grp in df.groupby("station_code", sort=True):
        vals = grp["delay"].to_numpy(dtype=np.float64)
        n = int(len(vals))
        if n < MIN_SAMPLES:
            continue
        q = np.quantile(vals, [0.25, 0.50, 0.75, 0.90, 0.95])
        priors[code] = [
            n,
            round(float(np.mean(vals)), 1),
            round(float(q[0]), 1),
            round(float(q[1]), 1),
            round(float(q[2]), 1),
            round(float(q[3]), 1),
            round(float(q[4]), 1),
        ]

    payload = {
        "source": f"huggingface:{REPO}",
        "window": "Dec 2025, Jan 2026, Dec 2026 (winter fog season)",
        "days": len(valid_paths),
        "total_valid_rows": total_rows,
        "unique_stations_seen": unique_stations,
        "calibrated_stations": len(priors),
        "min_samples": MIN_SAMPLES,
        "schema": ["n", "mean", "p25", "p50", "p75", "p90", "p95"],
        "file_sha256": dict(sorted(hashes.items())),
        "stations": priors,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUT_PATH.open("w", encoding="utf-8") as f:
        json.dump(payload, f, separators=(",", ":"), sort_keys=True)

    print(
        f"Calibrated {len(priors):,} / {unique_stations:,} stations "
        f"from {total_rows:,} valid winter-fog rows ({len(valid_paths)} days)."
    )
    print(f"Wrote {OUT_PATH} ({OUT_PATH.stat().st_size/1024:.1f} KB)")
    for sample in ("NDLS", "CNB", "LKO", "PNBE", "HWH", "MAS", "SBC", "MMCT"):
        if sample in priors:
            p = priors[sample]
            print(f"  {sample}: n={p[0]:,}, mean={p[1]}, p50={p[3]}, p90={p[5]}, p95={p[6]}")


if __name__ == "__main__":
    main()
