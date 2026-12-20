from pathlib import Path
"""Probabilistic connection-risk estimation for Fog Mode.

Mathematical model (documented explicitly as uncalibrated prototype priors):
1. Incoming train delay (D1) during observation staleness ``stale`` minutes:
   - Continuous drift: ``mu_drift = drift_rate * stale * fog_factor``
   - Diffusion SD: ``sd1 = sqrt(base_d1_sd^2 + (stale_sd_rate * fog_factor)^2 * stale)``
     (``feed_health`` is intentionally NOT multiplied into ``sd1`` so staleness
     uncertainty is not double-counted super-linearly; ``feed_health`` remains a
     separate UI/observability data-quality score.)
   - Right-skewed fog-stall mixture (models sudden crossing holds / dense-fog
     crawl episodes that symmetric Gaussians systematically underestimate):
     with probability ``p_stall = min(0.55, stall_base * fog_factor * (1 - exp(-stale / 20)))``,
     an extra positive shock ``Exp(mean = stall_mean_min * fog_factor)`` is added.
2. Corridor congestion correlation:
   - A shared latent fog shock ``S_shared ~ max(0, N(0, corr_sd))`` adds positive
     delay to both Leg 1 and Leg 2 when visibility is poor, preventing the model
     from overstating miss risk when fog slows *both* trains simultaneously.
3. Transfer time (TX):
   - Log-normal ``LogNormal(ln(tx_median * mobility_mult), tx_sigma)``.

Uncertainty separation:
- ``p_miss_ci95`` and ``mc_se`` measure finite-sample Monte Carlo error ONLY
  (shrink toward 0 as ``n`` increases).
- ``sensitivity_p_miss`` evaluates the same common random draws across perturbed
  drift and stall priors to illustrate epistemic parameter uncertainty.
"""

import json
import math
import os
import random
from functools import lru_cache

MOBILITY = {"normal": 1.0, "luggage": 1.4, "wheelchair": 1.8}
MAX_STALE_MINUTES = 7 * 24 * 60
MAX_DELAY_MINUTES = 7 * 24 * 60
MAX_TX_MEDIAN_MINUTES = 24 * 60

DEFAULT_DRIFT_RATE = 0.0548  # Fitted on RSTGCN Sep-2024 train split (n=67,979 stop transitions)
DEFAULT_STALE_SD_RATE = 0.8363  # IQR/1.349 robust SD rate on Sep-2024 train split
DEFAULT_BASE_D1_SD = 3.0
DEFAULT_D2_SD = 4.0
DEFAULT_TX_SIGMA = 0.30
DEFAULT_STALL_PROB_MAX = 0.1732  # 2x empirical clear-weather P(dd>=15m)=0.0866 (non-winter baseline)
DEFAULT_STALL_MEAN_MIN = 41.38  # Empirical mean excess delay when dd>=15m on Sep-2024 train split
DEFAULT_CORR_SHOCK_SD = 4.0
DEFAULT_CORR_BETA1 = 1.0  # Incoming train exposure to shared corridor congestion factor
DEFAULT_CORR_BETA2 = 0.45  # Connecting train exposure (partial origin/yard coupling)


def _stale_horizon_bucket(stale_minutes):
    """Map observation staleness (minutes) to calibration horizon bucket name."""
    if stale_minutes <= 10:
        return "0-10m"
    if stale_minutes <= 20:
        return "10-20m"
    if stale_minutes <= 40:
        return "20-40m"
    if stale_minutes <= 60:
        return "40-60m"
    return "60m+_extrapolated"


@lru_cache(maxsize=1)
def load_horizon_priors():
    """Return cached horizon_stratified_transitions dict from calibrated_priors_sep2024.json."""
    path = os.path.join(os.path.dirname(__file__), "data", "calibrated_priors_sep2024.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        artifact = json.load(fh)
    return artifact.get("horizon_stratified_transitions") or {}


def horizon_prior_for_stale(stale_minutes):
    """Return (bucket_name, bucket_stats_or_None) for the given staleness."""
    bucket = _stale_horizon_bucket(stale_minutes)
    stats = load_horizon_priors().get(bucket)
    return bucket, stats


def wilson_interval(successes, trials, z=1.96):
    """Return a Wilson score interval for a binomial Monte Carlo estimate."""
    if isinstance(trials, bool) or not isinstance(trials, int) or trials < 1:
        raise ValueError("trials must be a positive integer")
    if (isinstance(successes, bool) or not isinstance(successes, int)
            or not 0 <= successes <= trials):
        raise ValueError("successes must be an integer between zero and trials")
    if (isinstance(z, bool) or not isinstance(z, (int, float))
            or not math.isfinite(z) or z <= 0):
        raise ValueError("z must be a finite positive number")
    p = successes / trials
    z2 = z * z
    denominator = 1.0 + z2 / trials
    center = (p + z2 / (2.0 * trials)) / denominator
    margin = z / denominator * math.sqrt(
        p * (1.0 - p) / trials + z2 / (4.0 * trials * trials)
    )
    return max(0.0, center - margin), min(1.0, center + margin)


def feed_health(stale):
    """Smooth data-quality score in [0.4, 1.0] for observability/UI only.

    Anchors: 1.0 at 10 min, 0.7 at 30 min, 0.4 at 60+ min.
    Not multiplied into predictive variance (avoids double-counting ``stale``).
    """
    if (isinstance(stale, bool) or not isinstance(stale, (int, float))
            or not math.isfinite(stale) or stale < 0):
        raise ValueError("stale must be a finite, non-negative number")
    if stale <= 10:
        return 1.0
    if stale <= 30:
        return 1.0 - 0.015 * (stale - 10)
    return max(0.4, 0.7 - 0.01 * (stale - 30))


def fog_factor(vis_km):
    """Return the uncertainty multiplier associated with visibility in [1.0, 2.0]."""
    if vis_km is None:
        return 1.0
    if (isinstance(vis_km, bool) or not isinstance(vis_km, (int, float))
            or not math.isfinite(vis_km) or vis_km < 0):
        raise ValueError("vis_km must be a finite, non-negative number")
    return 1.0 + min(2.0, max(0.0, 2.0 - vis_km)) / 2.0


def connection_gap_min(arr1, dep2, allow_overnight=False):
    """Compute scheduled connection gap in minutes (supports optional midnight wrap)."""
    if not (0 <= arr1 < 1440 and 0 <= dep2 < 1440):
        raise ValueError("arr1 and dep2 must be minutes within one service day")
    if dep2 > arr1:
        return dep2 - arr1
    if allow_overnight and dep2 < arr1:
        return (1440 - arr1) + dep2
    raise ValueError("dep2 must be later than arr1 in the same service day")


def analytical_gaussian_limit(gap_min, d1, d2, tx_median_eff, d1_sd, d2_sd, tx_sigma=DEFAULT_TX_SIGMA):
    """Closed-form moment-matched Gaussian P(miss) approximation (no truncation/stalls).

    Matches mean and variance of LogNormal(ln(tx_median_eff), tx_sigma) to verify
    Monte Carlo correctness in regression tests.
    """
    tx_mean = tx_median_eff * math.exp(0.5 * tx_sigma * tx_sigma)
    tx_var = (math.exp(tx_sigma * tx_sigma) - 1.0) * tx_mean * tx_mean
    mean_slack = gap_min + d2 - d1 - tx_mean
    sd_slack = math.sqrt(d1_sd * d1_sd + d2_sd * d2_sd + tx_var)
    if sd_slack == 0:
        return 1.0 if mean_slack < 0 else 0.0
    z = -mean_slack / sd_slack
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _quantile(sorted_values, q):
    """Return a linearly interpolated quantile from a non-empty sorted list."""
    n = len(sorted_values)
    if n == 1:
        return sorted_values[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return sorted_values[lo] + frac * (sorted_values[hi] - sorted_values[lo])


def departure_time_bucket(dep2_min, bucket_hours=4):
    """Return a stable scheduled-departure bucket such as ``08-11``."""
    if (isinstance(dep2_min, bool) or not isinstance(dep2_min, (int, float))
            or not math.isfinite(dep2_min) or not 0 <= dep2_min < 1440):
        raise ValueError("dep2_min must be a finite minute-of-day value")
    if isinstance(bucket_hours, bool) or not isinstance(bucket_hours, int) or not 1 <= bucket_hours <= 24:
        raise ValueError("bucket_hours must be an integer from 1 to 24")
    hour = int(dep2_min) // 60
    start = (hour // bucket_hours) * bucket_hours
    end = min(23, start + bucket_hours - 1)
    return f"{start:02d}-{end:02d}"


@lru_cache(maxsize=1)
def _load_empirical_d2_prior():
    """Load the training-only empirical CNB departure prior bundled with the app."""
    path = os.path.join(os.path.dirname(__file__), "data", "calibrated_priors_sep2024.json")
    try:
        with open(path, encoding="utf-8") as source:
            report = json.load(source)
        prior = report.get("leg2_departure_delay_prior")
        if not isinstance(prior, dict) or not isinstance(prior.get("buckets"), dict):
            return None
        return prior
    except (OSError, json.JSONDecodeError, TypeError):
        return None


@lru_cache(maxsize=1)
def calibrated_risk_kwargs():
    """Return clear-weather risk parameters fitted on the temporal train split.

    Static defaults remain available when the calibration artifact is absent.
    The production API and replay path call this once per process so the fitted
    values used in evaluation are the same values used at inference.
    """
    fallback = {
        "drift_rate": DEFAULT_DRIFT_RATE,
        "stale_sd_rate": DEFAULT_STALE_SD_RATE,
        "stall_prob_max": DEFAULT_STALL_PROB_MAX,
        "stall_mean_min": DEFAULT_STALL_MEAN_MIN,
    }
    path = os.path.join(os.path.dirname(__file__), "data", "calibrated_priors_sep2024.json")
    try:
        with open(path, encoding="utf-8") as source:
            report = json.load(source)
        fitted = report.get("fitted_clear_weather_priors", {})
        empirical_stall = float(fitted["empirical_stall_prob_ge_15m"])
        values = {
            "drift_rate": float(fitted["mean_drift_rate_min_per_min"]),
            "stale_sd_rate": float(fitted["robust_stale_sd_rate"]),
            "stall_prob_max": min(0.60, 2.0 * empirical_stall),
            "stall_mean_min": float(fitted["empirical_stall_mean_min"]),
        }
        if all(math.isfinite(value) and value >= 0 for value in values.values()):
            return values
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        pass
    return fallback


def d2_prior_quantiles_for_departure(dep2_min):
    """Return training-only empirical leg-2 delay quantiles for a scheduled time.

    Returns ``None`` if the calibration artifact is absent, preserving explicit
    legacy/model-only use for unit tests and synthetic experiments.
    """
    prior = _load_empirical_d2_prior()
    if prior is None:
        return None
    bucket = departure_time_bucket(dep2_min, int(prior.get("bucket_hours", 4)))
    record = prior["buckets"].get(bucket) or prior.get("pooled")
    if not isinstance(record, dict):
        return None
    values = record.get("quantiles")
    if not isinstance(values, list) or len(values) < 2:
        return None
    return values


def _simulate_draws(
    gap_min,
    d1,
    d2,
    drift,
    sd1,
    d2_sd,
    mu_tx,
    tx_sigma,
    p_stall,
    stall_mean,
    corr_sd,
    corr_beta1,
    corr_beta2,
    n,
    rng,
    d2_prior_quantiles=None,
    collect_slacks=True,
):
    """Run n Monte Carlo draws using common random numbers."""
    missed = 0
    slacks = [] if collect_slacks else None
    inv_mean = 1.0 / stall_mean if stall_mean > 0 else 0.0
    for _ in range(n):
        latent_corridor = max(0.0, rng.gauss(0.0, corr_sd)) if corr_sd > 0 else 0.0
        stall_shock = rng.expovariate(inv_mean) if (p_stall > 0 and rng.random() < p_stall) else 0.0
        first_delay = max(
            0.0, d1 + drift + corr_beta1 * latent_corridor + stall_shock + rng.gauss(0.0, sd1)
        )
        if d2_prior_quantiles is None:
            second_delay = max(
                0.0, d2 + corr_beta2 * latent_corridor + rng.gauss(0.0, d2_sd)
            )
        else:
            # Resample the empirical right-skewed delay distribution. ``d2``
            # remains an optional additive live correction; it is zero when
            # no current observation for the connecting train is available.
            empirical_d2 = _quantile(d2_prior_quantiles, rng.random())
            second_delay = max(0.0, d2 + empirical_d2 + corr_beta2 * latent_corridor)
        transfer_time = rng.lognormvariate(mu_tx, tx_sigma)
        slack = gap_min + second_delay - first_delay - transfer_time
        if collect_slacks:
            slacks.append(slack)
        missed += int(slack < 0.0)
    if collect_slacks:
        slacks.sort()
    return missed, slacks


def p_miss(
    arr1,
    dep2,
    d1,
    d2=0.0,
    tx_median=8.0,
    stale=0.0,
    vis_km=2.0,
    health=1.0,
    mobility="normal",
    n=2000,
    rng=None,
    drift_rate=None,
    stale_sd_rate=None,
    d2_sd=DEFAULT_D2_SD,
    stall_prob_max=None,
    stall_mean_min=None,
    corr_shock_sd=DEFAULT_CORR_SHOCK_SD,
    corr_beta1=DEFAULT_CORR_BETA1,
    corr_beta2=DEFAULT_CORR_BETA2,
    allow_overnight=False,
    use_horizon_priors=False,
    d2_prior_quantiles=None,
    include_diagnostics=True,
):
    """Estimate P(missing a connection) using a mixture-shock Monte Carlo model.

    Returns Monte Carlo sampling error (``p_miss_ci95``, ``mc_se``). By default
    it also returns an epistemic sensitivity range (``sensitivity_p_miss``) and
    slack quantiles. ``include_diagnostics=False`` skips those extra simulations
    and slack sorting for benchmark callers without changing the central estimate.
    """
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise ValueError("n must be a positive integer")

    fitted_defaults = calibrated_risk_kwargs()
    if drift_rate is None:
        drift_rate = fitted_defaults["drift_rate"]
    if stale_sd_rate is None:
        stale_sd_rate = fitted_defaults["stale_sd_rate"]
    if stall_prob_max is None:
        stall_prob_max = fitted_defaults["stall_prob_max"]
    if stall_mean_min is None:
        stall_mean_min = fitted_defaults["stall_mean_min"]

    numeric_values = {
        "arr1": arr1,
        "dep2": dep2,
        "d1": d1,
        "d2": d2,
        "tx_median": tx_median,
        "stale": stale,
        "health": health,
        "drift_rate": drift_rate,
        "stale_sd_rate": stale_sd_rate,
        "d2_sd": d2_sd,
        "stall_prob_max": stall_prob_max,
        "stall_mean_min": stall_mean_min,
        "corr_shock_sd": corr_shock_sd,
        "corr_beta1": corr_beta1,
        "corr_beta2": corr_beta2,
    }
    for name, value in numeric_values.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{name} must be a finite number")

    gap_min = connection_gap_min(arr1, dep2, allow_overnight=allow_overnight)
    if d1 < 0 or d2 < 0:
        raise ValueError("train delays cannot be negative")
    if d1 > MAX_DELAY_MINUTES or d2 > MAX_DELAY_MINUTES:
        raise ValueError(f"train delays cannot exceed {MAX_DELAY_MINUTES} minutes")
    if not (0 < tx_median <= MAX_TX_MEDIAN_MINUTES):
        raise ValueError(f"tx_median must be in (0, {MAX_TX_MEDIAN_MINUTES}] minutes")
    if not (0 <= stale <= MAX_STALE_MINUTES):
        raise ValueError(f"stale must be in [0, {MAX_STALE_MINUTES}] minutes")
    if not 0.0 <= health <= 1.0:
        raise ValueError("health must be between 0 and 1")
    if drift_rate < 0 or stale_sd_rate < 0 or d2_sd < 0 or stall_mean_min < 0 or corr_shock_sd < 0:
        raise ValueError("rate, SD, and shock parameters cannot be negative")
    if corr_beta1 < 0 or corr_beta2 < 0:
        raise ValueError("corridor exposure coefficients cannot be negative")
    if not 0.0 <= stall_prob_max <= 1.0:
        raise ValueError("stall_prob_max must be between 0 and 1")
    if not isinstance(mobility, str) or mobility not in MOBILITY:
        raise ValueError(f"mobility must be one of: {', '.join(MOBILITY)}")
    if d2_prior_quantiles is not None:
        if (not isinstance(d2_prior_quantiles, (list, tuple))
                or len(d2_prior_quantiles) < 2 or len(d2_prior_quantiles) > 501):
            raise ValueError("d2_prior_quantiles must be a list/tuple of 2..501 values")
        previous = -1.0
        for value in d2_prior_quantiles:
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value < 0 or value > MAX_DELAY_MINUTES
                    or value < previous):
                raise ValueError("d2_prior_quantiles must be finite, non-negative, bounded and sorted")
            previous = value

    rng = rng if rng is not None else random.Random()
    seed_state = rng.getstate()
    factor = fog_factor(vis_km)

    h_bucket, h_stats = horizon_prior_for_stale(stale)
    eff_drift_rate = drift_rate
    eff_stale_sd_rate = stale_sd_rate
    if use_horizon_priors and isinstance(h_stats, dict) and h_stats.get("robust_sd_rate") is not None:
        eff_drift_rate = max(0.0, float(h_stats["mean_drift_rate_min_per_min"]))
        eff_stale_sd_rate = float(h_stats["robust_sd_rate"])

    # Decoupled staleness diffusion: no double-counting of feed_health.
    drift = eff_drift_rate * stale * factor
    sd1 = math.sqrt(DEFAULT_BASE_D1_SD ** 2 + ((eff_stale_sd_rate * factor) ** 2) * stale)

    # Right-skewed stall shock probability saturating with staleness and fog.
    silence_ramp = 1.0 - math.exp(-stale / 20.0) if stale > 0 else 0.0
    p_stall = min(0.55, stall_prob_max * (factor / 2.0) * silence_ramp)
    stall_mean = stall_mean_min * factor

    # Shared corridor congestion shock grows gently in poor visibility.
    eff_corr_sd = corr_shock_sd * (factor - 0.5) if stale >= 0 else 0.0

    # Connecting-train uncertainty increases modestly in dense fog.
    # Empirical quantiles replace the Gaussian leg-2 residual; do not add a
    # second variance term on top of the observed right-skewed distribution.
    eff_d2_sd = 0.0 if d2_prior_quantiles is not None else d2_sd * math.sqrt(factor)

    tx_median_eff = tx_median * MOBILITY[mobility]
    mu_tx = math.log(tx_median_eff)

    if not isinstance(include_diagnostics, bool):
        raise ValueError("include_diagnostics must be a boolean")

    missed, slacks = _simulate_draws(
        gap_min, d1, d2, drift, sd1, eff_d2_sd, mu_tx, DEFAULT_TX_SIGMA,
        p_stall, stall_mean, eff_corr_sd, corr_beta1, corr_beta2, n, rng, d2_prior_quantiles,
        collect_slacks=include_diagnostics,
    )
    p_hat = missed / n
    mc_se = math.sqrt(p_hat * (1.0 - p_hat) / n)
    ci_low, ci_high = wilson_interval(missed, n)

    # Epistemic sensitivity is useful in the user-facing API, but the benchmark
    # only scores the central probability. Skip two extra simulations there.
    if include_diagnostics:
        sens_low_rng = random.Random()
        sens_low_rng.setstate(seed_state)
        missed_low, _ = _simulate_draws(
            gap_min, d1, d2, 0.5 * drift, sd1, eff_d2_sd, mu_tx, DEFAULT_TX_SIGMA,
            min(1.0, 0.5 * p_stall), stall_mean, eff_corr_sd, corr_beta1, corr_beta2, n, sens_low_rng,
            d2_prior_quantiles, collect_slacks=False,
        )
        sens_high_rng = random.Random()
        sens_high_rng.setstate(seed_state)
        missed_high, _ = _simulate_draws(
            gap_min, d1, d2, 1.5 * drift, sd1, eff_d2_sd, mu_tx, DEFAULT_TX_SIGMA,
            min(1.0, 1.5 * p_stall), stall_mean, eff_corr_sd, corr_beta1, corr_beta2, n, sens_high_rng,
            d2_prior_quantiles, collect_slacks=False,
        )
        sensitivity = [round(missed_low / n, 4), round(missed_high / n, 4)]
        slack_p50 = _quantile(slacks, 0.50)
        slack_p10 = _quantile(slacks, 0.10)
    else:
        sensitivity = None
        slack_p50 = None
        slack_p10 = None

    return {
        "p_miss": p_hat,
        # Finite-sample Monte Carlo error only (shrinks with sqrt(n)).
        "p_miss_ci95": [ci_low, ci_high],
        "mc_se": round(mc_se, 5),
        # Epistemic sensitivity across 0.5x..1.5x assumed drift and stall priors.
        "sensitivity_p_miss": sensitivity,
        "samples": n,
        "slack_p50": slack_p50,
        "slack_p10": slack_p10,
        "components": {
            "gap_min": round(gap_min, 1),
            "drift_min": round(drift, 2),
            "drift_rate": round(eff_drift_rate, 4),
            "delay_sd_min": round(sd1, 2),
            "stale_sd_rate": round(eff_stale_sd_rate, 4),
            "stall_prob": round(p_stall, 3),
            "stall_mean_min": round(stall_mean, 1),
            "corr_shock_sd_min": round(eff_corr_sd, 2),
            "corr_beta1": round(corr_beta1, 2),
            "corr_beta2": round(corr_beta2, 2),
            "tx_median_eff_min": round(tx_median_eff, 2),
            "fog_factor": round(factor, 2),
            "d2_sd_min": round(eff_d2_sd, 2),
            "horizon_bucket": h_bucket,
            "horizon_priors_applied": bool(use_horizon_priors and isinstance(h_stats, dict)),
            "horizon_extrapolated": bool(stale > 60.0),
            "horizon_note": (
                "stale > 60 min extrapolates beyond short stop-to-stop calibration segments (scheduled-duration proxy, not live blackout timestamps)"
                if stale > 60.0 else "within typical short-horizon window (<= 60 min; calibrated on scheduled-duration proxy)"
            ),
            "d2_prior_source": "empirical_quantiles" if d2_prior_quantiles is not None else "gaussian_default",
            "d2_prior_median_min": round(_quantile(d2_prior_quantiles, 0.5), 2) if d2_prior_quantiles is not None else None,
            "d2_prior_p90_min": round(_quantile(d2_prior_quantiles, 0.9), 2) if d2_prior_quantiles is not None else None,
        },
    }


_PAN_INDIA_PRIORS_PATH = Path(__file__).resolve().parent / "data" / "pan_india_priors.json"


@lru_cache(maxsize=1)
def load_pan_india_priors():
    """Load real Dec 2026 Pan-India station departure-delay priors."""
    if not _PAN_INDIA_PRIORS_PATH.exists():
        return {}
    try:
        with _PAN_INDIA_PRIORS_PATH.open(encoding="utf-8") as handle:
            data = json.load(handle)
        return data.get("stations") or {}
    except (OSError, ValueError):
        return {}


def _expand_knots_to_uniform_101(p25, p50, p75, p90, p95):
    """Piecewise-linearly interpolate [p0=0, p25, p50, p75, p90, p95, p100=p95]
    onto a uniform 101-point CDF grid (0%, 1%, ..., 100%) so _quantile(q, u)
    preserves exact station percentiles instead of shifting p50 to u=0.25.
    """
    knots = (
        (0.00, 0.0),
        (0.25, float(p25)),
        (0.50, float(p50)),
        (0.75, float(p75)),
        (0.90, float(p90)),
        (0.95, float(p95)),
        (1.00, float(p95)),
    )
    out = []
    k = 0
    for i in range(101):
        u = i / 100.0
        while k < len(knots) - 2 and u > knots[k + 1][0]:
            k += 1
        u0, v0 = knots[k]
        u1, v1 = knots[k + 1]
        frac = 0.0 if u1 == u0 else (u - u0) / (u1 - u0)
        out.append(round(v0 + (v1 - v0) * frac, 2))
    return out


def pan_india_station_prior(station_code):
    """Return dict with 101-point uniform CDF quantiles & metadata for a calibrated station."""
    if not station_code:
        return None
    row = load_pan_india_priors().get(str(station_code).strip().upper())
    if not row or len(row) < 7:
        return None
    n, mean, p25, p50, p75, p90, p95 = row[:7]
    return {
        "n": int(n),
        "mean": float(mean),
        "quantiles": _expand_knots_to_uniform_101(p25, p50, p75, p90, p95),
        "p50": float(p50),
        "p90": float(p90),
    }

_PAN_INDIA_TOD_PATH = Path(__file__).resolve().parent / "data" / "pan_india_tod_priors.json"


@lru_cache(maxsize=1)
def load_pan_india_tod_priors():
    """Load 4-hour IST time-of-day departure-delay buckets for 5,975 Indian stations."""
    if not _PAN_INDIA_TOD_PATH.exists():
        return {}
    try:
        with _PAN_INDIA_TOD_PATH.open(encoding="utf-8") as handle:
            return json.load(handle).get("stations") or {}
    except (OSError, ValueError):
        return {}


def pan_india_station_tod_prior(station_code, dep2_min):
    """Return CNB-style 4-hour time-of-day prior (101-pt CDF) for any calibrated station.

    Falls back to the station's pooled winter prior if that 4-hour bucket has <15 runs.
    """
    if not station_code:
        return None
    code = str(station_code).strip().upper()
    if dep2_min is not None:
        bucket = departure_time_bucket(dep2_min, 4)
        bmap = load_pan_india_tod_priors().get(code)
        if isinstance(bmap, dict) and bucket in bmap:
            row = bmap[bucket]
            if len(row) >= 7:
                n, mean, p25, p50, p75, p90, p95 = row[:7]
                return {
                    "n": int(n),
                    "mean": float(mean),
                    "quantiles": _expand_knots_to_uniform_101(p25, p50, p75, p90, p95),
                    "p50": float(p50),
                    "p90": float(p90),
                    "bucket": bucket,
                    "source": "pan_india_tod_winter_2025_26",
                }
    pooled = pan_india_station_prior(code)
    if pooled is not None:
        pooled["bucket"] = "pooled"
        pooled["source"] = "pan_india_pooled_winter_2025_26"
    return pooled
