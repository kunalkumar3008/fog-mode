#!/usr/bin/env python3
"""Verify README.md and AUDIT_REPORT.md match committed calibration & backtest JSON artifacts."""
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
cal = json.loads((root / "backend/data/calibrated_priors_sep2024.json").read_text())
bt = json.loads((root / "backend/data/backtest_results.json").read_text())

emp = cal["holdout_cnb_evaluation"]["sep2024_calibrated_with_empirical_d2"]
naive_real = cal["holdout_cnb_evaluation"]["naive_binary"]
bim = bt["regimes"]["bimodal_jump"]
ood = bt["regimes"]["heavy_tail_ood"]

required_tokens = {
    "README.md": [
        f"{emp['brier_score']:.4f}",
        f"{emp['brier_skill_vs_base_rate']:+.3f}",
        f"{naive_real['brier_score']:.4f}",
        f"{bim['pre_reveal_forecast_evaluation']['brier_score']:.4f}",
        f"{ood['pre_reveal_forecast_evaluation']['brier_score']:.4f}",
        f"{bim['rules']['fog']['expected_cost_per_trip']:.3f}",
        f"{ood['rules']['fog']['expected_cost_per_trip']:.3f}",
        f"{bim['rules']['fog']['recall'] * 100:.1f}%",
        f"{bim['rules']['fog']['precision'] * 100:.1f}%",
        f"{bim['rules']['fog']['false_alarms_per_100_trips']:.1f} false alarms per 100",
        f"{bim['fog_warned_earlier_than_naive']} scenarios",
    ],
    "AUDIT_REPORT.md": [
        f"{bim['rules']['fog']['recall'] * 100:.1f}%",
        f"{bim['rules']['fog']['precision'] * 100:.1f}%",
        f"{bim['rules']['fog']['false_alarms_per_100_trips']:.1f}",
        f"`{bim['fog_warned_earlier_than_naive']}` earlier warnings",
        f"{bim['pre_reveal_forecast_evaluation']['brier_score']:.4f}",
        f"{ood['pre_reveal_forecast_evaluation']['brier_score']:.4f}",
        f"{bim['rules']['fog']['expected_cost_per_trip']:.3f}",
        f"{ood['rules']['fog']['expected_cost_per_trip']:.3f}",
    ],
}

errors = []
for doc, tokens in required_tokens.items():
    text = (root / doc).read_text()
    missing = [tok for tok in tokens if tok not in text]
    if missing:
        errors.append(f"{doc} missing: {missing}")


# Ensure provenance SHA-256 digests and stale-horizon holdout are never dropped on rerun.
sha = cal.get("provenance", {}).get("source_sha256", {})
for k in ("routes_csv", "delays_csv"):
    if len(sha.get(k, "")) != 64:
        errors.append(f"calibrated_priors_sep2024.json missing 64-char SHA-256 for {k}")
if not cal.get("holdout_by_stale_horizon"):
    errors.append("calibrated_priors_sep2024.json missing holdout_by_stale_horizon")
if not cal.get("staleness_semantics", {}).get("proxy_caveat"):
    errors.append("calibrated_priors_sep2024.json missing staleness_semantics.proxy_caveat")
for prod_file in ("backend/handler.py", "backend/sim.py", "backend/backup.py"):
    prod_text = (root / prod_file).read_text(encoding="utf-8")
    if "use_horizon_priors=True" not in prod_text:
        errors.append(f"{prod_file} does not enable use_horizon_priors=True in production")


# Enforce same-minute warning count/denominator and lower/higher cost-comparison prose.
bim_same = bim["fog_warned_same_minute"]
bim_misses = bim["actual_misses"]
def _cmp_word(a, b):
    return "lower" if a < b else ("higher" if a > b else "equal")
bim_cmp = _cmp_word(bim["rules"]["fog"]["expected_cost_per_trip"], bim["rules"]["naive"]["expected_cost_per_trip"])
ood_cmp = _cmp_word(ood["rules"]["fog"]["expected_cost_per_trip"], ood["rules"]["naive"]["expected_cost_per_trip"])

audit_text = (root / "AUDIT_REPORT.md").read_text(encoding="utf-8")
readme_text = (root / "README.md").read_text(encoding="utf-8")

if f"`{bim_same}` of `{bim_misses}` misses" not in audit_text:
    errors.append(f"AUDIT_REPORT.md missing same-minute count/denominator `{bim_same}` of `{bim_misses}` misses")
if f"{bim_same}\nof {bim_misses} missed scenarios" not in readme_text and f"{bim_same} of {bim_misses} missed scenarios" not in readme_text:
    errors.append(f"README.md missing same-minute count/denominator {bim_same} of {bim_misses} missed scenarios")

expected_intro = (
    f"In the bimodal-jump regime it has a {bim_cmp} assumed decision cost than naive; "
    f"in the heavy-tail regime it has a {ood_cmp} assumed decision cost,"
)
if expected_intro not in audit_text:
    errors.append(f"AUDIT_REPORT.md intro cost-comparison prose mismatch (expected {bim_cmp}/{ood_cmp})")

expected_bim_cost = f"has {bim_cmp} assumed cost than naive (`{bim['rules']['fog']['expected_cost_per_trip']:.3f}` vs `{bim['rules']['naive']['expected_cost_per_trip']:.3f}`)"
expected_ood_cost = f"its assumed cost is {ood_cmp} than naive (`{ood['rules']['fog']['expected_cost_per_trip']:.3f}` vs `{ood['rules']['naive']['expected_cost_per_trip']:.3f}`)"
if expected_bim_cost not in audit_text:
    errors.append(f"AUDIT_REPORT.md missing bimodal cost comparison: {expected_bim_cost}")
if expected_ood_cost not in audit_text:
    errors.append(f"AUDIT_REPORT.md missing heavy-tail cost comparison: {expected_ood_cost}")

if errors:
    for err in errors:
        print(f"METRIC DRIFT: {err}", file=sys.stderr)
    sys.exit(1)

print("README.md and AUDIT_REPORT.md match both calibration and backtest JSON artifacts")
