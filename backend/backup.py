"""Rank alternative connecting services by their estimated make probability."""

import math
import random

from risk import (
    calibrated_risk_kwargs,
    d2_prior_quantiles_for_departure,
    p_miss,
    pan_india_station_prior,
    pan_india_station_tod_prior,
)


def _departure_prior_for_station(prior_station, departure):
    """Return station-specific leg-2 delay quantiles for a candidate departure.

    CNB (or omitted ``prior_station``) retains the Sep 2024 holdout prior used
    by the benchmark replay. Other Indian Railways stations use their own
    calibrated 4-hour IST winter 2025-26 prior, falling back to the flat
    station prior when a bucket is sparse.
    """
    if prior_station is None:
        return d2_prior_quantiles_for_departure(departure)
    code = str(prior_station).strip().upper()
    if not code or code == "CNB":
        return d2_prior_quantiles_for_departure(departure)
    tod = pan_india_station_tod_prior(code, departure)
    if isinstance(tod, dict) and tod.get("quantiles"):
        return tod["quantiles"]
    flat = pan_india_station_prior(code)
    if isinstance(flat, dict) and flat.get("quantiles"):
        return flat["quantiles"]
    return None


def rank_backups(
    corr,
    arr1,
    d1,
    stale,
    vis,
    health,
    arr_pf,
    now,
    mobility,
    n=500,
    rng=None,
    prior_station=None,
    use_trip_window=False,
    window_min=360,
):
    if not isinstance(corr, dict):
        return []
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise ValueError("n must be a positive integer")
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
        raise ValueError("now must be a finite number")

    candidates = []
    for backup in corr.get("backups", []):
        if not isinstance(backup, dict):
            continue
        departure = backup.get("dep")
        arrival = backup.get("arr")
        dep_pf = backup.get("dep_pf")
        if (isinstance(departure, bool) or not isinstance(departure, (int, float))
                or not math.isfinite(departure) or not (0 <= departure < 1440)):
            continue
        if (isinstance(arrival, bool) or not isinstance(arrival, (int, float))
                or not math.isfinite(arrival)):
            continue
        if (isinstance(dep_pf, bool) or not isinstance(dep_pf, (int, float))
                or not math.isfinite(dep_pf)):
            continue

        if use_trip_window:
            # Anchor candidate departures to the user's scheduled Train 1
            # arrival (wrapping across midnight) so morning/future queries work
            # regardless of the current wall-clock time.
            gap = (departure - arr1) % 1440
            if not (0 < gap <= window_min):
                continue
            eff_dep = departure
            allow_overnight = departure < arr1
        else:
            # Simulation replay mode: a backup must depart after both the
            # simulated current clock and Train 1's scheduled arrival.
            if not max(now, arr1) < departure <= now + window_min:
                continue
            gap = departure - arr1
            eff_dep = departure
            allow_overnight = False

        raw_dur = backup.get("dur")
        if (not isinstance(raw_dur, bool) and isinstance(raw_dur, (int, float))
                and math.isfinite(raw_dur) and raw_dur > 0):
            duration = float(raw_dur)
        else:
            # Treat arr < dep as an overnight arrival on the next service day.
            duration = float((arrival - departure) % 1440)
            if duration == 0.0:
                duration = 1440.0
        eff_arr = arr1 + gap + duration

        walk_key = f"{int(arr_pf)}-{int(dep_pf)}" if arr_pf is not None and dep_pf is not None else ""
        transfer_median = corr.get("walk", {}).get(walk_key, 10)
        # Give each candidate an independent stream. With a seeded parent RNG,
        # repeated requests produce stable, comparable estimates.
        candidate_rng = random.Random(rng.getrandbits(64)) if rng is not None else None
        result = p_miss(
            arr1=arr1,
            dep2=eff_dep,
            d1=d1,
            d2=0.0,
            d2_prior_quantiles=_departure_prior_for_station(prior_station, departure),
            tx_median=transfer_median,
            stale=stale,
            vis_km=vis,
            health=health,
            mobility=mobility,
            n=n,
            rng=candidate_rng,
            allow_overnight=allow_overnight,
            use_horizon_priors=True,
            **calibrated_risk_kwargs(),
        )
        candidates.append({
            "train": backup.get("train", "Alternative train"),
            "dep": departure,
            "arr": arrival,
            "pf": int(dep_pf),
            # Keep full precision for ranking; sort ties by true arrival time
            # (with overnight wrap accounted for), not wrapped clock minutes.
            "_p_make": 1.0 - result["p_miss"],
            "_eff_arr": eff_arr,
            "_gap": gap,
        })

    best = sorted(candidates, key=lambda item: (-item["_p_make"], item["_eff_arr"], item["_gap"]))[:3]
    for item in best:
        item["p_make"] = round(item.pop("_p_make"), 2)
        item.pop("_eff_arr", None)
        item.pop("_gap", None)
    return best
