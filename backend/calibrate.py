"""Calibrate and evaluate Fog Mode priors on real Indian Railways delay logs.

Uses a strict temporal split on RSTGCN September 2024 data:
- Train: 2024-09-01 .. 2024-09-20
- Holdout test: 2024-09-21 .. 2024-09-30 (strictly unseen future dates)

IMPORTANT LIMITATION: September 2024 is non-winter (non-fog) data, so this
calibrates *clear-weather baseline* dynamics (vis_km=None, fog_factor=1.0).
Winter fog multipliers (vis_km < 2 km) remain illustrative until Dec-Jan
visibility-linked delay logs are available.
"""

import csv
import hashlib
import json
import math
import os
import random
import statistics
import sys
from collections import defaultdict
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from risk import (  # noqa: E402
    DEFAULT_DRIFT_RATE,
    DEFAULT_STALE_SD_RATE,
    DEFAULT_STALL_MEAN_MIN,
    DEFAULT_STALL_PROB_MAX,
    p_miss,
)

TRAIN_CUTOFF = "2024-09-20"
TARGET_STATION = "CNB"
NOMINAL_TRANSFER_MIN = 8.0
STALL_THRESHOLD_MIN = 15.0
MAX_TRAIN_CONNECTIONS = 1500
MAX_EVAL_CONNECTIONS = 1500
D2_BUCKET_HOURS = 4
D2_QUANTILE_COUNT = 101


def parse_time_min(value):
    """Parse 'HH:MM AM/PM' to minutes since midnight, or None."""
    if not value:
        return None
    text = value.strip()
    if text.upper() in ("", "SRC", "DSTN", "-", "NA", "NULL", "NONE"):
        return None
    try:
        dt = datetime.strptime(text, "%I:%M %p")
        return dt.hour * 60 + dt.minute
    except ValueError:
        return None


def elapsed_min(t_prev, t_next):
    """Forward elapsed minutes with midnight wrap."""
    diff = (t_next - t_prev) % 1440
    return diff


def departure_bucket(minute, bucket_hours=D2_BUCKET_HOURS):
    """Four-hour scheduled departure bucket, e.g. 08-11."""
    hour = minute // 60
    start = (hour // bucket_hours) * bucket_hours
    return f"{start:02d}-{min(23, start + bucket_hours - 1):02d}"


def stable_train_sample(train, modulo=10):
    """Deterministically select about 10% of train IDs across Python runs."""
    digest = hashlib.sha256(train.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % modulo == 0


def linear_quantile(sorted_values, q):
    """Linearly interpolated empirical quantile."""
    if not sorted_values:
        raise ValueError("cannot compute quantiles from an empty sample")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = q * (len(sorted_values) - 1)
    lo = int(math.floor(position))
    hi = min(len(sorted_values) - 1, lo + 1)
    fraction = position - lo
    return float(sorted_values[lo] + fraction * (sorted_values[hi] - sorted_values[lo]))


def empirical_prior_record(values):
    values = sorted(max(0.0, float(value)) for value in values)
    return {
        "count": len(values),
        "mean_min": round(statistics.mean(values), 3),
        "median_min": round(statistics.median(values), 3),
        "p90_min": round(linear_quantile(values, 0.90), 3),
        "quantiles": [round(linear_quantile(values, i / (D2_QUANTILE_COUNT - 1)), 3)
                      for i in range(D2_QUANTILE_COUNT)],
    }


def load_station_sequences(routes_path):
    """Map (train, station) -> stnSerialNumber for ordering stops accurately."""
    order = {}
    with open(routes_path, encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f)
        for row in reader:
            train = row.get("trainNumber", "").strip()
            stn = row.get("station_code", "").strip()
            seq = row.get("stnSerialNumber", "").strip()
            if train and stn and seq.isdigit():
                order[(train, stn)] = int(seq)
    return order


def log_loss(probs, outcomes, eps=1e-6):
    total = 0.0
    for p, y in zip(probs, outcomes):
        c = min(1.0 - eps, max(eps, p))
        total += -(y * math.log(c) + (1 - y) * math.log(1.0 - c))
    return total / max(1, len(probs))


def expected_calibration_error(probs, outcomes):
    bins = []
    ece = 0.0
    n = max(1, len(probs))
    for lower in (0.0, 0.2, 0.4, 0.6, 0.8):
        upper = lower + 0.2
        bucket = [
            (p, y) for p, y in zip(probs, outcomes)
            if lower <= p < upper or (upper == 1.0 and lower <= p <= upper)
        ]
        if bucket:
            mp = statistics.mean(p for p, _ in bucket)
            obs = statistics.mean(y for _, y in bucket)
            ece += (len(bucket) / n) * abs(mp - obs)
            bins.append({
                "range": f"{lower:.1f}-{upper:.1f}",
                "count": len(bucket),
                "mean_predicted": round(mp, 3),
                "observed_miss_rate": round(obs, 3),
            })
    return ece, bins


def summarize_eval(probs, outcomes, label):
    brier = statistics.mean((p - y) ** 2 for p, y in zip(probs, outcomes))
    base_rate = statistics.mean(outcomes)
    base_brier = statistics.mean((base_rate - y) ** 2 for y in outcomes)
    ece, bins = expected_calibration_error(probs, outcomes)
    return {
        "label": label,
        "count": len(outcomes),
        "base_rate": round(base_rate, 3),
        "brier_score": round(brier, 4),
        "base_rate_brier_score": round(base_brier, 4),
        "brier_skill_vs_base_rate": round(1.0 - brier / base_brier, 3) if base_brier else None,
        "log_loss": round(log_loss(probs, outcomes), 4),
        "ece": round(ece, 4),
        "reliability_bins": bins,
    }


def main():
    if len(sys.argv) < 3:
        print("Usage: python calibrate.py <train_routes_Sep2024.csv> <train_routes_delays_Sep2024.csv> [out.json]")
        sys.exit(1)

    routes_path = sys.argv[1]
    delays_path = sys.argv[2]
    out_path = sys.argv[3] if len(sys.argv) > 3 else os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data", "calibrated_priors_sep2024.json"
    )

    seq_map = load_station_sequences(routes_path)
    cnb_seq_by_train = {
        train: seq for (train, station), seq in seq_map.items()
        if station == TARGET_STATION
    }

    # Collect per-(train, date) stops for CNB-passing trains (corridor-focused)
    # and CNB station arrivals/departures for real connection construction.
    train_runs = defaultdict(list)
    cnb_train_arr = defaultdict(list)   # date -> list of dicts (train set)
    cnb_holdout_arr = defaultdict(list)
    cnb_holdout_dep = defaultdict(list)
    cnb_train_dep_by_bucket = defaultdict(list)
    holdout_previous_stops = {}
    all_rows = 0
    valid_delay_rows = 0
    train_cnb_delays = []

    # First pass: read delays CSV streamingly to keep RAM low.
    with open(delays_path, encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f)
        for row in reader:
            all_rows += 1
            date = row.get("date", "").strip()
            train = row.get("train", "").strip()
            stn = row.get("station", "").strip()
            if not date or not train or not stn:
                continue
            try:
                arr_d = float(row["arr_delay"])
                dep_d = float(row["dep_delay"])
            except (KeyError, ValueError, TypeError):
                continue
            if not (math.isfinite(arr_d) and math.isfinite(dep_d)):
                continue
            if arr_d < -60 or arr_d > 1440 or dep_d < -60 or dep_d > 1440:
                continue
            arr_d = max(0.0, arr_d)
            dep_d = max(0.0, dep_d)
            sch_arr = parse_time_min(row.get("sch_arr"))
            sch_dep = parse_time_min(row.get("sch_dep"))
            valid_delay_rows += 1

            seq = seq_map.get((train, stn))
            is_train = date <= TRAIN_CUTOFF

            if is_train and stn == TARGET_STATION:
                train_cnb_delays.append(arr_d)

            if stn == TARGET_STATION and sch_arr is not None and sch_dep is not None:
                rec = {"train": train, "sch_arr": sch_arr, "sch_dep": sch_dep, "arr_d": arr_d, "dep_d": dep_d}
                if is_train:
                    cnb_train_arr[date].append(rec)
                    cnb_train_dep_by_bucket[departure_bucket(sch_dep)].append(dep_d)
                else:
                    cnb_holdout_arr[date].append(rec)
                    cnb_holdout_dep[date].append(rec)

            # Preserve the immediately preceding scheduled stop for every
            # holdout train, so the evaluation forecast has a genuine last
            # observation without relying on a process-random train sample.
            if (not is_train and seq is not None and sch_arr is not None
                    and cnb_seq_by_train.get(train) == seq + 1):
                holdout_previous_stops[(train, date)] = (sch_arr, dep_d)

            # Sample 10% of train IDs deterministically for transition fitting.
            if seq is not None and sch_arr is not None:
                if stable_train_sample(train):
                    train_runs[(train, date)].append((seq, stn, sch_arr, arr_d, dep_d))

    pooled_d2 = [value for values in cnb_train_dep_by_bucket.values() for value in values]
    if not pooled_d2:
        raise RuntimeError("No training-period CNB departure-delay observations were found")
    d2_prior = {
        "source": "empirical_training_period_cnb_departure_delay",
        "station": TARGET_STATION,
        "train_dates": f"<= {TRAIN_CUTOFF}",
        "bucket_hours": D2_BUCKET_HOURS,
        "quantile_count": D2_QUANTILE_COUNT,
        "pooled": empirical_prior_record(pooled_d2),
        "buckets": {
            bucket: empirical_prior_record(values)
            for bucket, values in sorted(cnb_train_dep_by_bucket.items())
        },
    }

    # Build consecutive stop-to-stop transition statistics on TRAIN dates only.
    delta_rates = []       # (d_next - d_prev) / dt
    norm_deltas = []       # (d_next - d_prev) / sqrt(dt)
    stall_excesses = []    # d_next - d_prev when >= STALL_THRESHOLD_MIN
    total_transitions = 0
    stall_count = 0
    horizon_deltas = defaultdict(list)
    horizon_norms = defaultdict(list)

    for (train, date), stops in train_runs.items():
        if date > TRAIN_CUTOFF or len(stops) < 2:
            continue
        stops.sort(key=lambda s: s[0])
        for a, b in zip(stops, stops[1:]):
            seq_a, _, sch_a, _, dep_a = a
            seq_b, _, sch_b, arr_b, _ = b
            if seq_b != seq_a + 1:
                continue
            dt = elapsed_min(sch_a, sch_b)
            if not (10 <= dt <= 180):
                continue
            dd = arr_b - dep_a
            total_transitions += 1
            hb = horizon_bucket(dt)
            horizon_deltas[hb].append(dd / dt)
            horizon_norms[hb].append(dd / math.sqrt(dt))
            delta_rates.append(dd / dt)
            norm_deltas.append(dd / math.sqrt(dt))
            if dd >= STALL_THRESHOLD_MIN:
                stall_count += 1
                stall_excesses.append(dd)

    # Robust estimation on training split.
    med_rate = max(0.0, statistics.median(delta_rates)) if delta_rates else 0.0
    mean_rate = max(0.0, statistics.mean(delta_rates)) if delta_rates else 0.0
    # Use IQR / 1.349 for robust Gaussian diffusion SD (resistant to outliers).
    norm_sorted = sorted(norm_deltas)
    n_nd = len(norm_sorted)
    if n_nd >= 20:
        q25 = norm_sorted[n_nd // 4]
        q75 = norm_sorted[(3 * n_nd) // 4]
        robust_sd_rate = max(0.25, (q75 - q25) / 1.349)
    else:
        robust_sd_rate = 0.75

    emp_stall_prob = stall_count / max(1, total_transitions)
    emp_stall_mean = statistics.mean(stall_excesses) if stall_excesses else 18.0

    # Build real CNB connection evaluation cases on HOLDOUT dates (2024-09-21..30).
    # Leg 1 observation uses its *previous stop's* delay when available; fallback uses CNB arr_d.
    # Ground truth miss: (sch_dep2 + dep_d2) - (sch_arr1 + arr_d1) - NOMINAL_TRANSFER_MIN < 0
    rng = random.Random(2026)
    holdout_cases = []
    # Build complete lookup of previous-stop delay on holdout dates so Leg 1
    # is genuinely forecasted BEFORE CNB. This is no longer train-subsampled.
    prev_stop_lookup = {}
    for date, arrivals in cnb_holdout_arr.items():
        for arrival in arrivals:
            previous = holdout_previous_stops.get((arrival["train"], date))
            if previous is None:
                continue
            previous_sch_arr, previous_dep_delay = previous
            dt = elapsed_min(previous_sch_arr, arrival["sch_arr"])
            if 10 <= dt <= 180:
                prev_stop_lookup[(arrival["train"], date)] = (previous_dep_delay, dt)

    for date in sorted(cnb_holdout_arr.keys()):
        arrivals = cnb_holdout_arr[date]
        departures = cnb_holdout_dep[date]
        for t1 in arrivals:
            prev_info = prev_stop_lookup.get((t1["train"], date))
            if prev_info is None:
                continue
            obs_d1, stale_gap = prev_info
            for t2 in departures:
                if t2["train"] == t1["train"]:
                    continue
                gap = elapsed_min(t1["sch_arr"], t2["sch_dep"])
                if not (15 <= gap <= 60):
                    continue
                actual_slack = gap + t2["dep_d"] - t1["arr_d"] - NOMINAL_TRANSFER_MIN
                holdout_cases.append({
                    "date": date,
                    "t1": t1["train"],
                    "t2": t2["train"],
                    "arr1": t1["sch_arr"],
                    "dep2": t2["sch_dep"],
                    "gap": gap,
                    "obs_d1": obs_d1,
                    "stale": stale_gap,
                    "actual_miss": int(actual_slack < 0),
                })

    holdout_candidate_count = len(holdout_cases)
    holdout_date_count = len({case["date"] for case in holdout_cases})
    if len(holdout_cases) > MAX_EVAL_CONNECTIONS:
        holdout_cases = rng.sample(holdout_cases, MAX_EVAL_CONNECTIONS)

    # Compare prior static defaults, newly fitted clear-weather leg-1 priors,
    # and those same fitted priors plus empirical CNB leg-2 delay quantiles.
    v2_probs, cal_probs, empirical_d2_probs, horizon_adaptive_probs, naive_probs, outcomes = [], [], [], [], [], []
    holdout_by_stale = defaultdict(lambda: {"d2": [], "hor": [], "naive": []})
    holdout_by_date_d2 = defaultdict(list)
    holdout_by_date_hor = defaultdict(list)
    horizon_stats = {
        bucket: {
            "count": len(horizon_deltas[bucket]),
            "mean_drift_rate_min_per_min": round(statistics.mean(horizon_deltas[bucket]), 4),
            "median_drift_rate_min_per_min": round(statistics.median(horizon_deltas[bucket]), 4),
            "robust_sd_rate": round(
                max(
                    0.25,
                    (
                        sorted(horizon_norms[bucket])[(3 * len(horizon_norms[bucket])) // 4]
                        - sorted(horizon_norms[bucket])[len(horizon_norms[bucket]) // 4]
                    ) / 1.349,
                ),
                4,
            ) if len(horizon_norms[bucket]) >= 4 else None,
        }
        for bucket in sorted(horizon_deltas)
    }
    holdout_d2_bucket_counts = defaultdict(int)
    for idx, case in enumerate(holdout_cases):
        outcomes.append(case["actual_miss"])
        # Naive tracker uses last observed delay + nominal transfer time.
        naive_slack = case["gap"] - case["obs_d1"] - NOMINAL_TRANSFER_MIN
        naive_probs.append(float(naive_slack < 0))
        bucket = departure_bucket(case["dep2"])
        d2_record = d2_prior["buckets"].get(bucket, d2_prior["pooled"])
        d2_quantiles = d2_record["quantiles"]
        holdout_d2_bucket_counts[bucket] += 1

        r_v2 = p_miss(
            arr1=case["arr1"],
            dep2=case["dep2"],
            d1=case["obs_d1"],
            d2=0.0,
            tx_median=NOMINAL_TRANSFER_MIN,
            stale=case["stale"],
            vis_km=None,
            n=400,
            rng=random.Random(10000 + idx),
            allow_overnight=True,
            drift_rate=DEFAULT_DRIFT_RATE,
            stale_sd_rate=DEFAULT_STALE_SD_RATE,
            stall_prob_max=DEFAULT_STALL_PROB_MAX,
            stall_mean_min=DEFAULT_STALL_MEAN_MIN,
        )
        v2_probs.append(r_v2["p_miss"])

        r_cal = p_miss(
            arr1=case["arr1"],
            dep2=case["dep2"],
            d1=case["obs_d1"],
            d2=0.0,
            tx_median=NOMINAL_TRANSFER_MIN,
            stale=case["stale"],
            vis_km=None,
            n=400,
            rng=random.Random(10000 + idx),
            drift_rate=round(mean_rate, 4),
            stale_sd_rate=round(robust_sd_rate, 4),
            stall_prob_max=round(min(0.60, emp_stall_prob * 2.0), 4),
            stall_mean_min=round(emp_stall_mean, 2),
            allow_overnight=True,
        )
        cal_probs.append(r_cal["p_miss"])

        r_d2 = p_miss(
            arr1=case["arr1"],
            dep2=case["dep2"],
            d1=case["obs_d1"],
            d2=0.0,
            tx_median=NOMINAL_TRANSFER_MIN,
            stale=case["stale"],
            vis_km=None,
            n=400,
            rng=random.Random(10000 + idx),
            drift_rate=round(mean_rate, 4),
            stale_sd_rate=round(robust_sd_rate, 4),
            stall_prob_max=round(min(0.60, emp_stall_prob * 2.0), 4),
            stall_mean_min=round(emp_stall_mean, 2),
            allow_overnight=True,
            d2_prior_quantiles=d2_quantiles,
        )
        empirical_d2_probs.append(r_d2["p_miss"])
        stale_bucket = horizon_bucket(case["stale"])
        hp = horizon_stats.get(stale_bucket)
        if hp and hp["robust_sd_rate"] is not None:
            h_drift = max(0.0, hp["mean_drift_rate_min_per_min"])
            h_sd = hp["robust_sd_rate"]
        else:
            h_drift = round(mean_rate, 4)
            h_sd = round(robust_sd_rate, 4)
        r_hor = p_miss(
            arr1=case["arr1"],
            dep2=case["dep2"],
            d1=case["obs_d1"],
            d2=0.0,
            tx_median=NOMINAL_TRANSFER_MIN,
            stale=case["stale"],
            vis_km=None,
            n=400,
            rng=random.Random(10000 + idx),
            drift_rate=h_drift,
            stale_sd_rate=h_sd,
            stall_prob_max=round(min(0.60, emp_stall_prob * 2.0), 4),
            stall_mean_min=round(emp_stall_mean, 2),
            allow_overnight=True,
            d2_prior_quantiles=d2_quantiles,
        )
        horizon_adaptive_probs.append(r_hor["p_miss"])
        y = case["actual_miss"]
        holdout_by_stale[stale_bucket]["d2"].append((r_d2["p_miss"], y))
        holdout_by_stale[stale_bucket]["hor"].append((r_hor["p_miss"], y))
        holdout_by_stale[stale_bucket]["naive"].append((float(naive_slack < 0), y))
        holdout_by_date_d2[case["date"]].append((r_d2["p_miss"], y))
        holdout_by_date_hor[case["date"]].append((r_hor["p_miss"], y))

    report = {
        "dataset": "KoyenaChowdhury/RSTGCN train_routes_delays_Sep2024.csv (non-winter baseline)",
        "provenance": {
            "source_files": [os.path.basename(routes_path), os.path.basename(delays_path)],
            "source_sha256": {
                "routes_csv": file_sha256(routes_path),
                "delays_csv": file_sha256(delays_path),
            },
            "model_version": "v7.3 (horizon-adaptive production wiring + cached priors + staleness semantics)",
            "seed": 42,
        },
        "caveat": (
            "September 2024 is non-fog weather. Holdout connections evaluate "
            "clear-weather baseline transfer forecasting at CNB with nominal "
            f"{NOMINAL_TRANSFER_MIN}-min walk time. Winter fog multipliers (vis_km < 2 km) "
            "remain uncalibrated heuristics."
        ),
        "split": {
            "train_dates": f"<= {TRAIN_CUTOFF}",
            "holdout_dates": f"> {TRAIN_CUTOFF}",
            "transition_fit_train_id_sample": "deterministic SHA-256 10% sample",
            "total_csv_rows": all_rows,
            "valid_delay_rows": valid_delay_rows,
            "train_cnb_arrivals": len(train_cnb_delays),
            "train_cnb_mean_delay_min": round(statistics.mean(train_cnb_delays), 2) if train_cnb_delays else None,
            "train_cnb_median_delay_min": round(statistics.median(train_cnb_delays), 2) if train_cnb_delays else None,
            "train_cnb_p90_delay_min": round(sorted(train_cnb_delays)[int(0.9 * len(train_cnb_delays))], 2) if train_cnb_delays else None,
            "train_consecutive_transitions": total_transitions,
        },
        "staleness_semantics": {
            "offline_holdout_stale_definition": "scheduled_duration_prev_stop_to_cnb_min (forecast-horizon proxy)",
            "live_inference_stale_definition": "elapsed_minutes_since_last_telemetry_ping (obs_ts_ms or obs_min blackout age)",
            "proxy_caveat": "Sep-2024 CSVs lack live telemetry outage timestamps; scheduled segment duration is used as a forecast-horizon proxy rather than a direct measurement of communication blackout duration.",
        },
        "horizon_stratified_transitions": horizon_stats,
        "fitted_clear_weather_priors": {
            "median_drift_rate_min_per_min": round(med_rate, 4),
            "mean_drift_rate_min_per_min": round(mean_rate, 4),
            "robust_stale_sd_rate": round(robust_sd_rate, 4),
            "empirical_stall_prob_ge_15m": round(emp_stall_prob, 4),
            "empirical_stall_mean_min": round(emp_stall_mean, 2),
        },
        "leg2_departure_delay_prior": d2_prior,
        "leg2_prior_holdout_coverage": {
            "evaluated_connections": len(holdout_cases),
            "candidate_connections_before_cap": holdout_candidate_count,
            "holdout_dates_with_candidates": holdout_date_count,
            "scheduled_departure_buckets": dict(sorted(holdout_d2_bucket_counts.items())),
            "all_buckets_use_training_dates_only": True,
        },
        "holdout_cnb_evaluation": {
            "static_defaults_without_empirical_d2": summarize_eval(
                v2_probs, outcomes, "Static default priors without empirical leg-2 delay",
            ),
            "sep2024_calibrated": summarize_eval(cal_probs, outcomes, "Sep-2024 calibrated priors"),
            "sep2024_calibrated_with_empirical_d2": {
                **summarize_eval(
                    empirical_d2_probs, outcomes, "Sep-2024 calibrated priors + empirical leg-2 departure prior",
                ),
                "grouped_date_brier_ci95": grouped_date_brier_ci(holdout_by_date_d2),
            },
            "sep2024_horizon_adaptive_with_empirical_d2": {
                **summarize_eval(
                    horizon_adaptive_probs, outcomes, "Sep-2024 horizon-adaptive priors + empirical leg-2 departure prior",
                ),
                "grouped_date_brier_ci95": grouped_date_brier_ci(holdout_by_date_hor),
            },
            "naive_binary": summarize_eval(naive_probs, outcomes, "Naive zero-buffer tracker"),
        },
        "holdout_by_stale_horizon": {
            b: {
                "count": len(vals["d2"]),
                "base_rate": round(sum(y for _, y in vals["d2"]) / len(vals["d2"]), 3),
                "pooled_empirical_d2_brier": round(
                    sum((p - y) ** 2 for p, y in vals["d2"]) / len(vals["d2"]), 4
                ),
                "horizon_adaptive_d2_brier": round(
                    sum((p - y) ** 2 for p, y in vals["hor"]) / len(vals["hor"]), 4
                ),
                "naive_brier": round(
                    sum((p - y) ** 2 for p, y in vals["naive"]) / len(vals["naive"]), 4
                ),
            }
            for b, vals in sorted(holdout_by_stale.items())
            if vals["d2"]
        },
    }
    d2_eval = report["holdout_cnb_evaluation"]["sep2024_calibrated_with_empirical_d2"]
    naive_eval = report["holdout_cnb_evaluation"]["naive_binary"]
    naive_brier = naive_eval["brier_score"]
    d2_brier = d2_eval["brier_score"]
    report["empirical_d2_vs_naive"] = {
        "same_holdout_cases": True,
        "brier_reduction_absolute": round(naive_brier - d2_brier, 4),
        "brier_reduction_relative_pct": round(100.0 * (naive_brier - d2_brier) / naive_brier, 2)
        if naive_brier > 0 else None,
        "interpretation": "Positive values mean the empirical leg-2 model has lower Brier score than the naive binary tracker.",
    }

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
        f.write("\n")
    print(json.dumps(report, indent=1))


def file_sha256(path):
    """Compute SHA-256 hex digest of a local source CSV for provenance logging."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def horizon_bucket(dt_minutes):
    """Classify elapsed horizon into explicit reporting buckets."""
    if dt_minutes <= 10:
        return "0-10m"
    if dt_minutes <= 20:
        return "10-20m"
    if dt_minutes <= 40:
        return "20-40m"
    if dt_minutes <= 60:
        return "40-60m"
    return "60m+_extrapolated"


def grouped_date_brier_ci(rows_by_date, n_boot=500, seed=7):
    """Cluster-bootstrap 95% CI for Brier score grouped by service date."""
    dates = sorted(d for d, vals in rows_by_date.items() if vals)
    if len(dates) < 2:
        return None
    rng = random.Random(seed)
    scores = []
    for _ in range(n_boot):
        sq_sum = 0.0
        cnt = 0
        for _ in dates:
            chosen = rng.choice(dates)
            for pred, obs in rows_by_date[chosen]:
                sq_sum += (pred - obs) ** 2
                cnt += 1
        if cnt:
            scores.append(sq_sum / cnt)
    scores.sort()
    return [round(linear_quantile(scores, 0.025), 4), round(linear_quantile(scores, 0.975), 4)]


if __name__ == "__main__":
    main()

