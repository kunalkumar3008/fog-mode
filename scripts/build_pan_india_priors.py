#!/usr/bin/env python3
"""Aggregate the Kaggle Pan-India delay CSV into compact per-station priors.

Expected input (from https://www.kaggle.com/datasets/rxydenxd/indian-railways-delay-dataset):
  --delay-csv PATH       Path to combined_delay.csv (~900 MB)
  --output PATH          Default: backend/data/pan_india_priors.json
  --min-samples N        Minimum observations per station to emit a prior (default: 100)

Streams row-by-row with Python's stdlib csv module so it runs in low memory.
"""

import argparse
import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path


def _reservoir_add(bucket, value, max_size=500):
    # Simple bounded sample for approximate quantiles without pandas/numpy.
    if len(bucket) < max_size:
        bucket.append(value)


def _quantile(sorted_vals, q):
    if not sorted_vals:
        return None
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac, 1)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_priors(delay_csv, output_path, min_samples=100, sample_cap=500):
    counts = defaultdict(int)
    totals = defaultdict(float)
    samples = defaultdict(list)

    with open(delay_csv, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        cols = {c.lower().strip(): c for c in (reader.fieldnames or [])}
        stn_col = cols.get("station_code") or cols.get("station") or cols.get("stn_code")
        delay_col = (
            cols.get("delay_minutes")
            or cols.get("delay_min")
            or cols.get("delay")
            or cols.get("arrival_delay")
        )
        if not stn_col or not delay_col:
            raise ValueError(
                f"Could not detect station/delay columns in {reader.fieldnames}"
            )

        for row in reader:
            code = str(row.get(stn_col) or "").strip().upper()
            if not code:
                continue
            try:
                delay = float(row.get(delay_col))
            except (TypeError, ValueError):
                continue
            if delay < -60 or delay > 2880:
                continue
            delay = max(0.0, delay)
            counts[code] += 1
            totals[code] += delay
            _reservoir_add(samples[code], delay, max_size=sample_cap)

    priors = {}
    for code, n in counts.items():
        if n < min_samples:
            continue
        vals = sorted(samples[code])
        priors[code] = {
            "n": n,
            "mean": round(totals[code] / n, 1),
            "p50": _quantile(vals, 0.50),
            "p75": _quantile(vals, 0.75),
            "p90": _quantile(vals, 0.90),
        }

    out = {
        "source": "kaggle:rxydenxd/indian-railways-delay-dataset",
        "sha256": _sha256(delay_csv),
        "min_samples": min_samples,
        "station_count": len(priors),
        "stations": dict(sorted(priors.items())),
    }
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"), sort_keys=True)
    print(f"Wrote {len(priors)} station priors to {output_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--delay-csv", required=True, help="Path to combined_delay.csv")
    parser.add_argument(
        "--output",
        default="backend/data/pan_india_priors.json",
        help="Destination JSON path",
    )
    parser.add_argument("--min-samples", type=int, default=100)
    args = parser.parse_args()
    build_priors(args.delay_csv, args.output, min_samples=args.min_samples)
