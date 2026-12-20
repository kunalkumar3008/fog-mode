#!/usr/bin/env python3
"""Synchronize README.md and AUDIT_REPORT.md metrics from backtest_results.json."""
import json
import re
from pathlib import Path

root = Path(__file__).resolve().parent.parent
bt = json.loads((root / "backend/data/backtest_results.json").read_text(encoding="utf-8"))

bim = bt["regimes"]["bimodal_jump"]
ood = bt["regimes"]["heavy_tail_ood"]

bim_brier = f"{bim['pre_reveal_forecast_evaluation']['brier_score']:.4f}"
bim_base = f"{bim['pre_reveal_forecast_evaluation']['base_rate_brier_score']:.4f}"
bim_naive_brier = f"{bim['pre_reveal_forecast_evaluation']['naive_binary_brier_score']:.4f}"
bim_bss = f"{bim['pre_reveal_forecast_evaluation']['brier_skill_vs_base_rate']:+.3f}"
bim_cost = f"{bim['rules']['fog']['expected_cost_per_trip']:.3f}"
bim_naive_cost = f"{bim['rules']['naive']['expected_cost_per_trip']:.3f}"
bim_recall = f"{bim['rules']['fog']['recall'] * 100:.1f}%"
bim_prec = f"{bim['rules']['fog']['precision'] * 100:.1f}%"
bim_fa = f"{bim['rules']['fog']['false_alarms_per_100_trips']:.1f}"
bim_same = bim["fog_warned_same_minute"]
bim_misses = bim["actual_misses"]
bim_earlier = bim["fog_warned_earlier_than_naive"]

ood_brier = f"{ood['pre_reveal_forecast_evaluation']['brier_score']:.4f}"
ood_base = f"{ood['pre_reveal_forecast_evaluation']['base_rate_brier_score']:.4f}"
ood_naive_brier = f"{ood['pre_reveal_forecast_evaluation']['naive_binary_brier_score']:.4f}"
ood_bss = f"{ood['pre_reveal_forecast_evaluation']['brier_skill_vs_base_rate']:+.3f}"
ood_cost = f"{ood['rules']['fog']['expected_cost_per_trip']:.3f}"
ood_naive_cost = f"{ood['rules']['naive']['expected_cost_per_trip']:.3f}"

def cmp_word(a, b):
    if a < b:
        return "lower"
    if a > b:
        return "higher"
    return "equal"

bim_cmp = cmp_word(bim["rules"]["fog"]["expected_cost_per_trip"], bim["rules"]["naive"]["expected_cost_per_trip"])
ood_cmp = cmp_word(ood["rules"]["fog"]["expected_cost_per_trip"], ood["rules"]["naive"]["expected_cost_per_trip"])

# README.md
readme_path = root / "README.md"
readme = readme_path.read_text(encoding="utf-8")
readme = re.sub(
    r"\| `bimodal_jump` \| [0-9.]+ \| [0-9.]+ \| [0-9.]+ \|",
    f"| `bimodal_jump` | {bim_brier} | {bim_base} | {bim_naive_brier} |",
    readme,
)
readme = re.sub(
    r"\| `heavy_tail_ood` \| [0-9.]+ \| [0-9.]+ \| [0-9.]+ \|",
    f"| `heavy_tail_ood` | {ood_brier} | {ood_base} | {ood_naive_brier} |",
    readme,
)
readme = re.sub(
    r"\d+\s+of \d+ missed scenarios;[^.]+\.\s+Its rule recall is\s+[0-9.]+%, precision [0-9.]+%, and it produces [0-9.]+ false alarms per 100 trips\.",
    f"{bim_same}\nof {bim_misses} missed scenarios; it warns earlier in {bim_earlier} scenarios in this run. Its rule recall is\n{bim_recall}, precision {bim_prec}, and it produces {bim_fa} false alarms per 100 trips.",
    readme,
)
# Fallback single-line form if line breaks differ
readme = re.sub(
    r"Its rule recall is\s+[0-9.]+%, precision [0-9.]+%, and it produces [0-9.]+ false alarms per 100 trips\.",
    f"Its rule recall is\n{bim_recall}, precision {bim_prec}, and it produces {bim_fa} false alarms per 100 trips.",
    readme,
)
readme = re.sub(
    r"its expected cost is [0-9.]+ per trip,\nversus [0-9.]+ for the naive tracker\.",
    f"its expected cost is {bim_cost} per trip,\nversus {bim_naive_cost} for the naive tracker.",
    readme,
)
readme = re.sub(
    r"In `heavy_tail_ood`, its expected cost is\n[0-9.]+ versus [0-9.]+ for the naive tracker,",
    f"In `heavy_tail_ood`, its expected cost is\n{ood_cost} versus {ood_naive_cost} for the naive tracker,",
    readme,
)
readme_path.write_text(readme, encoding="utf-8")

# AUDIT_REPORT.md
audit_path = root / "AUDIT_REPORT.md"
audit = audit_path.read_text(encoding="utf-8")
audit = re.sub(
    r"\| Fog Mode Brier \| `[0-9.]+` \| `[0-9.]+` \|",
    f"| Fog Mode Brier | `{bim_brier}` | `{ood_brier}` |",
    audit,
)
audit = re.sub(
    r"\| Fog Mode expected cost/trip \| `[0-9.]+` \| `[0-9.]+` \|",
    f"| Fog Mode expected cost/trip | `{bim_cost}` | `{ood_cost}` |",
    audit,
)
audit = re.sub(
    r"\| Naive expected cost/trip \| `[0-9.]+` \| `[0-9.]+` \|",
    f"| Naive expected cost/trip | `{bim_naive_cost}` | `{ood_naive_cost}` |",
    audit,
)
audit = re.sub(
    r"In the bimodal-jump regime it has a (?:higher|lower|equal) assumed decision cost than naive; in the heavy-tail regime it has a (?:higher|lower|equal) assumed decision cost,",
    f"In the bimodal-jump regime it has a {bim_cmp} assumed decision cost than naive; in the heavy-tail regime it has a {ood_cmp} assumed decision cost,",
    audit,
)
audit = re.sub(
    r"In `bimodal_jump`, Fog Mode warns in the same minute as naive in `\d+` of `\d+` misses, gives [^,]+, and has (?:higher|lower|equal) assumed cost than naive\. In `heavy_tail_ood`, its assumed cost is (?:higher|lower|equal) than naive,",
    f"In `bimodal_jump`, Fog Mode warns in the same minute as naive in `{bim_same}` of `{bim_misses}` misses, gives `{bim_earlier}` earlier warnings in this run, and has {bim_cmp} assumed cost than naive (`{bim_cost}` vs `{bim_naive_cost}`). In `heavy_tail_ood`, its assumed cost is {ood_cmp} than naive (`{ood_cost}` vs `{ood_naive_cost}`),",
    audit,
)
audit = re.sub(
    r"- `bimodal_jump` \(`rv - 1`\): Brier \*\*`[0-9.]+`\*\*[^\n]+",
    f"- `bimodal_jump` (`rv - 1`): Brier **`{bim_brier}`** (BSS **`{bim_bss}`** vs. base rate `{bim_base}`), recall `{bim_recall}`, precision `{bim_prec}`, false alarms/100 `{bim_fa}`, cost/trip **`{bim_cost}`** vs. naive `{bim_naive_cost}`.",
    audit,
)
audit = re.sub(
    r"- `heavy_tail_ood` \(`rv - 1`\): Brier \*\*`[0-9.]+`\*\*[^\n]+",
    f"- `heavy_tail_ood` (`rv - 1`): Brier **`{ood_brier}`** (BSS **`{ood_bss}`** vs. base rate `{ood_base}`), cost/trip **`{ood_cost}`** vs. naive `{ood_naive_cost}`.",
    audit,
)
audit_path.write_text(audit, encoding="utf-8")
print(
    f"Synced README.md & AUDIT_REPORT.md: bimodal={bim_brier}/{bim_cost} "
    f"(recall={bim_recall}, prec={bim_prec}, fa={bim_fa}, earlier={bim_earlier}), "
    f"heavy_tail={ood_brier}/{ood_cost}"
)
