"""Risk-state classification and monotonic hysteresis."""

import math

ORDER = {"SAFE": 0, "AT_RISK": 1, "LIKELY_MISS": 2}
# Synthetic calibration split selected 55% while retaining at least 98%
# recall on its holdout scenarios. Recalibrate on representative real data.
AMBER, RED, HYST = 0.55, 0.60, 0.10
THRESHOLDS = {"amber": AMBER, "red": RED, "hyst": HYST}


def _validate_probability(p):
    if (isinstance(p, bool) or not isinstance(p, (int, float))
            or not math.isfinite(p) or not 0.0 <= p <= 1.0):
        raise ValueError("p must be a finite probability between 0 and 1")


def classify(p):
    _validate_probability(p)
    return "LIKELY_MISS" if p > RED else "AT_RISK" if p > AMBER else "SAFE"


def next_state(prev, p):
    """Escalate immediately; de-escalate monotonically using hysteresis.

    Returns ``(new_state, should_alert)``. Alerts are emitted only on an
    upward transition, not on every evaluation while risk remains elevated.

    With AMBER=0.55, RED=0.60, HYST=0.10:
    - From LIKELY_MISS: drop to AT_RISK when p < 0.50; drop to SAFE only when p < 0.45.
    - From AT_RISK: drop to SAFE when p < 0.45.
    """
    if not isinstance(prev, str) or prev not in ORDER:
        raise ValueError(f"unknown previous state: {prev!r}")

    raw = classify(p)
    if ORDER[raw] > ORDER[prev]:
        return raw, True

    if ORDER[raw] < ORDER[prev]:
        if prev == "LIKELY_MISS":
            if p < AMBER - HYST:
                return "SAFE", False
            if p < RED - HYST:
                return "AT_RISK", False
            return "LIKELY_MISS", False
        if prev == "AT_RISK" and p < AMBER - HYST:
            return "SAFE", False

    return prev, False
