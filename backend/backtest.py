"""Dual-regime seeded synthetic backtest for Fog Mode.

Evaluates Fog Mode honestly on TWO distinct synthetic generators:
- Regime A (``bimodal_jump``): original bimodal step-jump generator.
- Regime B (``heavy_tail_drift``): out-of-distribution continuous drift +
  gamma/exponential fog hold + correlated leg-2 congestion.

Neither regime is real railway data; both expose model calibration,
discrimination, and baseline trade-offs under different assumptions.
"""

import json
import math
import os
import random
import statistics

from backtest_utils import jittered_train_delay
from risk import wilson_interval
from sim import load, simulate
from states import AMBER

corr = load("corridor.json")
N = 200
MISSED_WITHOUT_WARNING_COST = 5.0
FALSE_ALARM_COST = 1.0


def make_bimodal(rng):
    d0 = rng.uniform(0, 15)
    start = rng.choice([280, 285, 290])
    L = rng.randint(10, 35)
    final = d0 + (rng.uniform(20, 50) if rng.random() < 0.5 else rng.uniform(0, 8))
    vis = rng.uniform(0.2, 1.5)
    pf = rng.choice([3, 8])
    dep2 = 340 + rng.choice([0, 0, 0, 10])
    ev = [{"t": t, "delay": jittered_train_delay(d0, rng), "vis": vis} for t in range(270, start + 1, 5)]
    rv = start + L
    ev += [{"t": rv + k, "delay": final, "vis": vis, "pf": pf} for k in (0, 5)]
    tx = rng.lognormvariate(math.log(corr["walk"][f"{pf}-4"]), 0.3)
    d2 = rng.choice([0, 0, 0, 10, 20])
    miss = dep2 + d2 - (310 + final) - tx < 0
    return {"arr1": 310, "dep2": dep2, "arr_pf": 3, "dep_pf": 4}, ev, rv, rv + 5, miss, L


def make_heavy_tail_ood(rng):
    """Out-of-distribution stress generator: gamma drift + correlated fog delay."""
    d0 = rng.uniform(0, 12)
    start = rng.choice([280, 285, 290])
    L = rng.randint(10, 35)
    vis = rng.uniform(0.15, 1.8)
    fog_severity = max(0.2, 2.0 - vis)
    shared_corridor_delay = rng.gammavariate(1.5, 4.0 * fog_severity)
    extra_d1 = rng.gammavariate(2.0, 0.25 * L * fog_severity)
    final = d0 + extra_d1 + shared_corridor_delay
    pf = rng.choice([3, 8]) if rng.random() < 0.55 else 3
    dep2 = 340 + rng.choice([0, 0, 10, 15])
    ev = [{"t": t, "delay": jittered_train_delay(d0, rng), "vis": vis} for t in range(270, start + 1, 5)]
    rv = start + L
    ev += [{"t": rv + k, "delay": final, "vis": vis, "pf": pf} for k in (0, 5)]
    tx = rng.lognormvariate(math.log(corr["walk"][f"{pf}-4"]), 0.32)
    d2 = shared_corridor_delay * rng.uniform(0.4, 0.9) + rng.expovariate(1.0 / 3.0)
    miss = dep2 + d2 - (310 + final) - tx < 0
    return {"arr1": 310, "dep2": dep2, "arr_pf": 3, "dep_pf": 4}, ev, rv, rv + 5, miss, L


def rate_interval(successes, trials):
    if trials <= 0:
        return None
    return [round(value, 3) for value in wilson_interval(successes, trials)]


def log_loss(probs, outcomes, eps=1e-6):
    total = 0.0
    for p, y in zip(probs, outcomes):
        clipped = min(1.0 - eps, max(eps, p))
        total += -(y * math.log(clipped) + (1 - y) * math.log(1.0 - clipped))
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
            mean_p = statistics.mean(p for p, _ in bucket)
            obs = statistics.mean(y for _, y in bucket)
            ece += (len(bucket) / n) * abs(mean_p - obs)
            bins.append({
                "range": f"{lower:.1f}-{upper:.1f}",
                "count": len(bucket),
                "mean_predicted": round(mean_p, 3),
                "observed_miss_rate": round(obs, 3),
            })
    return ece, bins


def summarize_probabilistic(probs, outcomes, naive_probs, horizon_label):
    brier = statistics.mean((p - y) ** 2 for p, y in zip(probs, outcomes))
    naive_brier = statistics.mean((p - y) ** 2 for p, y in zip(naive_probs, outcomes))
    base_rate = statistics.mean(outcomes)
    base_brier = statistics.mean((base_rate - y) ** 2 for y in outcomes)
    ece, bins = expected_calibration_error(probs, outcomes)
    return {
        "horizon": horizon_label,
        "base_rate": round(base_rate, 3),
        "brier_score": round(brier, 4),
        "log_loss": round(log_loss(probs, outcomes), 4),
        "ece": round(ece, 4),
        "naive_binary_brier_score": round(naive_brier, 4),
        "base_rate_brier_score": round(base_brier, 4),
        "brier_skill_vs_base_rate": round(1.0 - brier / base_brier, 3) if base_brier else None,
        "reliability_bins": bins,
    }


def first_buffer_warning(series, trip, buffer_min):
    for row in series:
        pf = row["pf"]
        tx = corr["walk"].get(f"{pf}-{trip['dep_pf']}", 10)
        if trip["dep2"] - (trip["arr1"] + row["delay"]) - tx < buffer_min:
            return row["t"]
    return None


def summarize_rule(tp, fp, fn, total):
    expected_cost = (MISSED_WITHOUT_WARNING_COST * fn + FALSE_ALARM_COST * fp) / max(1, total)
    return {
        "recall": round(tp / max(1, tp + fn), 3),
        "recall_ci95": rate_interval(tp, tp + fn),
        "precision": round(tp / max(1, tp + fp), 3),
        "precision_ci95": rate_interval(tp, tp + fp),
        "false_alarms_per_100_trips": round(100 * fp / max(1, total), 1),
        "false_alarms_per_100_trips_ci95": [round(100 * value, 1) for value in wilson_interval(fp, total)],
        "expected_cost_per_trip": round(expected_cost, 3),
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
    }


def evaluate_regime(name, maker, seed):
    rng = random.Random(seed)
    counts = {k: [0, 0, 0] for k in ("fog", "naive", "buffer_10", "buffer_15")}
    post_probs, post_naive_probs = [], []
    pre_probs, pre_naive_probs = [], []
    outcomes = []
    fog_earlier = fog_same = fog_later = fog_only = 0
    leads = []

    for i in range(N):
        trip, ev, rv, t1, miss, L = maker(rng)
        rows = simulate(
            trip, ev, corr, 270, t1, n=500, seed=seed + i,
            include_backups=False, include_diagnostics=False,
        )
        outcomes.append(int(miss))

        post_probs.append(rows[-1]["p_miss"])
        post_naive_probs.append(float(rows[-1]["naive"] == "MISSED"))

        pre_row = next((r for r in reversed(rows) if r["t"] < rv), rows[0])
        pre_probs.append(pre_row["p_miss"])
        pre_naive_probs.append(float(pre_row["naive"] == "MISSED"))

        alerts = {
            "fog": next((r["t"] for r in rows if r["state"] != "SAFE"), None),
            "naive": next((r["t"] for r in rows if r["naive"] == "MISSED"), None),
            "buffer_10": first_buffer_warning(rows, trip, 10),
            "buffer_15": first_buffer_warning(rows, trip, 15),
        }
        for k, v in alerts.items():
            counts[k][0] += int(bool(miss and v is not None))
            counts[k][1] += int(bool(not miss and v is not None))
            counts[k][2] += int(bool(miss and v is None))

        if miss and alerts["fog"] is not None:
            if alerts["naive"] is None:
                fog_only += 1
            else:
                lead = alerts["naive"] - alerts["fog"]
                if lead > 0:
                    fog_earlier += 1
                    leads.append((L, lead))
                elif lead == 0:
                    fog_same += 1
                else:
                    fog_later += 1

    early_leads = [lead for _, lead in leads]
    return {
        "regime": name,
        "scenarios": N,
        "actual_misses": sum(outcomes),
        "fog_warned_earlier_than_naive": fog_earlier,
        "fog_warned_same_minute": fog_same,
        "fog_warned_later": fog_later,
        "fog_caught_when_naive_missed": fog_only,
        "median_lead_min_when_earlier": statistics.median(early_leads) if early_leads else None,
        "rules": {k: summarize_rule(*v, N) for k, v in counts.items()},
        "post_reveal_forecast_evaluation": summarize_probabilistic(
            post_probs, outcomes, post_naive_probs, "post_reveal (rv + 5): final delay observed",
        ),
        "pre_reveal_forecast_evaluation": summarize_probabilistic(
            pre_probs, outcomes, pre_naive_probs, "pre_reveal (rv - 1): end of blackout",
        ),
    }


def main():
    regime_a = evaluate_regime("bimodal_jump", make_bimodal, seed=2026)
    regime_b = evaluate_regime("heavy_tail_ood", make_heavy_tail_ood, seed=7070)

    out = {
        "type": "dual_regime_simulated_backtest",
        "disclaimer": "All scenarios are synthetic; not independent real-world railway validation.",
        "active_amber_threshold": AMBER,
        "cost_ratio_assumption": {
            "missed_without_warning_cost": MISSED_WITHOUT_WARNING_COST,
            "false_alarm_cost": FALSE_ALARM_COST,
        },
        "regimes": {
            "bimodal_jump": regime_a,
            "heavy_tail_ood": regime_b,
        },
        # Backward-compatible top-level summary fields pointing to Regime A.
        "scenarios": regime_a["scenarios"],
        "actual_misses": regime_a["actual_misses"],
        "fog": regime_a["rules"]["fog"],
        "naive": regime_a["rules"]["naive"],
        "buffer_10": regime_a["rules"]["buffer_10"],
        "buffer_15": regime_a["rules"]["buffer_15"],
        "forecast_evaluation": regime_a["post_reveal_forecast_evaluation"],
        "pre_reveal_forecast_evaluation": regime_a["pre_reveal_forecast_evaluation"],
    }

    output_path = os.path.join(os.path.dirname(__file__), "data", "backtest_results.json")
    with open(output_path, "w", encoding="utf-8") as output_file:
        json.dump(out, output_file, indent=1)
        output_file.write("\n")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
