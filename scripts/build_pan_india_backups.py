#!/usr/bin/env python3
"""Build a compact Pan-India alternate-train timetable index from DataMeet schedules.json
for the busiest Indian Railways stations (weighted by Dec 2025–2026 winter volume).
"""

import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHED_PATH = ROOT / "data_raw" / "datameet_railways" / "schedules.json"
PRIORS_PATH = ROOT / "backend" / "data" / "pan_india_priors.json"
OUT_PATH = ROOT / "backend" / "data" / "pan_india_backups.json"

TOP_HUBS = 80
MAX_TRAINS_PER_PAIR = 8


def _to_min(hhmmss):
    if not hhmmss or hhmmss == "None":
        return None
    parts = str(hhmmss).split(":")
    if len(parts) < 2:
        return None
    try:
        return (int(parts[0]) * 60 + int(parts[1])) % 1440
    except ValueError:
        return None


def main():
    priors = json.loads(PRIORS_PATH.read_text(encoding="utf-8"))["stations"]
    # Pick top hubs by real winter observation count + ensure key corridors
    ranked = sorted(priors.items(), key=lambda kv: kv[1][0], reverse=True)
    hubs = {code for code, _ in ranked[:TOP_HUBS]}
    hubs.update({"NDLS", "NZM", "ANVT", "CNB", "LKO", "PNBE", "HWH", "SDAH", "MMCT", "BCT", "CSMT", "CSTM", "MAS", "SBC", "SC", "JP", "AGC", "BSB", "BSBS", "MUV", "GKP", "PRYJ", "ALD", "DDU", "MGS", "VGLJ", "JHS", "ADI", "PUNE", "BPL", "NGP", "MFP"})

    with SCHED_PATH.open(encoding="utf-8") as f:
        sched = json.load(f)

    # Group stops by train_number preserving stop sequence (day + time)
    by_train = defaultdict(list)
    for row in sched:
        code = str(row.get("station_code") or "").strip().upper()
        if code not in hubs:
            continue
        tno = str(row.get("train_number") or "").strip()
        if not tno:
            continue
        tname = str(row.get("train_name") or tno).strip()
        # Skip local suburban/MMTS noise if huge
        day = int(row.get("day") or 1)
        arr = _to_min(row.get("arrival"))
        dep = _to_min(row.get("departure"))
        by_train[tno].append((row.get("id", 0), day, code, tname, arr, dep))

    pairs = defaultdict(list)
    for tno, stops in by_train.items():
        if len(stops) < 2:
            continue
        stops.sort(key=lambda x: x[0])
        for i in range(len(stops)):
            _, d1, c1, tname, _, dep1 = stops[i]
            if dep1 is None:
                continue
            for j in range(i + 1, len(stops)):
                _, d2, c2, _, arr2, _ = stops[j]
                if c2 == c1 or arr2 is None:
                    continue
                # Total elapsed travel time in minutes (cap reasonable direct rail legs <= 24h)
                dur = (d2 - d1) * 1440 + (arr2 - dep1)
                if dur <= 10 or dur > 2880:
                    continue
                k1 = {"ALD": "PRYJ", "MGS": "DDU", "BCT": "MMCT", "CSTM": "CSMT", "JHS": "VGLJ", "MUV": "BSBS"}.get(c1, c1)
                k2 = {"ALD": "PRYJ", "MGS": "DDU", "BCT": "MMCT", "CSTM": "CSMT", "JHS": "VGLJ", "MUV": "BSBS"}.get(c2, c2)
                if k1 == k2:
                    continue
                pairs[f"{k1}-{k2}"].append((dep1, dur, f"{tno} {tname[:28]}", arr2))

    # Deduplicate by train label and keep up to MAX_TRAINS_PER_PAIR spread across the day
    compact = {}
    for key, entries in sorted(pairs.items()):
        seen = set()
        uniq = []
        for dep, dur, label, arr in sorted(entries, key=lambda x: (x[0], x[1])):
            tno = label.split(" ", 1)[0]
            if tno in seen:
                continue
            seen.add(tno)
            uniq.append([label, dep, arr, dur])
        if not uniq:
            continue
        if len(uniq) > MAX_TRAINS_PER_PAIR:
            step = len(uniq) / MAX_TRAINS_PER_PAIR
            uniq = [uniq[int(i * step)] for i in range(MAX_TRAINS_PER_PAIR)]
        compact[key] = uniq

    payload = {
        "source": "datameet/railways (schedules.json, historical snapshot)",
        "hub_count": len(hubs),
        "pair_count": len(compact),
        "schema": ["train", "dep_min", "arr_min", "dur_min"],
        "pairs": compact,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    print(f"Built {OUT_PATH}: {len(compact):,} hub-to-hub pairs across {len(hubs)} hubs ({OUT_PATH.stat().st_size/1024:.1f} KB)")
    for k in ("CNB-LKO", "NDLS-CNB", "PNBE-HWH", "MMCT-ADI", "MAS-SBC", "SC-MAS", "JP-NDLS", "BPL-NGP"):
        print(f"  {k}: {len(compact.get(k, []))} trains -> {compact.get(k, [])[:2]}")


if __name__ == "__main__":
    main()
