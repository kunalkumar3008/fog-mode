"""Minute-by-minute simulation of a trip with intermittent observations."""

import hashlib
import json
import os
import random

from backup import rank_backups
from risk import calibrated_risk_kwargs, d2_prior_quantiles_for_departure, feed_health, p_miss
from states import THRESHOLDS, next_state


def load(name):
    path = os.path.join(os.path.dirname(__file__), "data", name)
    with open(path, encoding="utf-8") as source:
        return json.load(source)


def _observation_rng(seed, observation):
    """Reuse Monte Carlo draws while the same observation ages."""
    material = (
        f"{seed}:{observation['t']}:{observation['delay']}:"
        f"{observation.get('vis')}:{observation.get('pf')}"
    ).encode("utf-8")
    stable_seed = int.from_bytes(hashlib.sha256(material).digest()[:8], "big")
    return random.Random(stable_seed)


def simulate(
    trip, events, corr, t0, t1, chaos_from=None, n=1000, seed=7,
    include_backups=True, include_diagnostics=True,
):
    """Replay pings minute by minute; compare Fog Mode with a simple tracker.

    Benchmark callers can disable UI-only backup ranking and sensitivity/slack
    diagnostics without changing the central Monte Carlo probability.
    """
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise ValueError("n must be a positive integer")
    if t1 < t0:
        raise ValueError("t1 must not be earlier than t0")

    events_by_time = {}
    for event in events:
        if "t" not in event or "delay" not in event:
            raise ValueError("each event must include 't' and 'delay'")
        events_by_time.setdefault(event["t"], []).append(event)

    state = "SAFE"
    last = None
    rows = []
    mobility = trip.get("mobility", "normal")

    for minute in range(t0, t1 + 1):
        feed_down = chaos_from is not None and minute >= chaos_from
        if not feed_down:
            for event in events_by_time.get(minute, []):
                last = event
        if last is None:
            continue

        platform = last.get("pf", trip["arr_pf"])
        walk_key = f"{platform}-{trip['dep_pf']}"
        transfer_median = corr["walk"].get(walk_key, 10)
        stale = max(0, minute - last["t"])
        health = feed_health(stale)
        rng = _observation_rng(seed, last)

        result = p_miss(
            arr1=trip["arr1"],
            dep2=trip["dep2"],
            d1=last["delay"],
            d2=last.get("d2", 0),
            d2_prior_quantiles=(
                d2_prior_quantiles_for_departure(trip["dep2"])
                if " ".join(str(trip.get("transfer", "")).casefold().split())
                in {" ".join(str(value).casefold().split())
                    for value in corr.get("supported_route", {}).get("transfer", [])}
                else None
            ),
            tx_median=transfer_median,
            stale=stale,
            vis_km=last.get("vis"),
            health=health,
            mobility=mobility,
            n=n,
            rng=rng,
            include_diagnostics=include_diagnostics,
            use_horizon_priors=True,
            **calibrated_risk_kwargs(),
        )
        state, alert = next_state(state, result["p_miss"])
        naive_slack = trip["dep2"] - (trip["arr1"] + last["delay"]) - transfer_median
        naive = "MISSED" if naive_slack < 0 else "OK"
        backups = (
            rank_backups(
                corr, trip["arr1"], last["delay"], stale,
                last.get("vis"), health, platform, minute, mobility,
                max(1, n // 2), rng,
            )
            if include_backups and state != "SAFE" else []
        )

        rows.append({
            "t": minute,
            "p_miss": result["p_miss"],
            "p_miss_ci95": [round(value, 3) for value in result["p_miss_ci95"]],
            "mc_se": result["mc_se"],
            "sensitivity_p_miss": result["sensitivity_p_miss"],
            "components": result["components"],
            "state": state,
            "alert": alert,
            "naive": naive,
            "stale": stale,
            "health": health,
            "vis": last.get("vis"),
            "pf": platform,
            "delay": last["delay"],
            "slack_p50": (round(result["slack_p50"], 1)
                          if result["slack_p50"] is not None else None),
            "backups": backups,
            "thresholds": THRESHOLDS,
        })
    return rows
