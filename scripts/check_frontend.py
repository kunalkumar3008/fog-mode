"""Static consistency checker for frontend/index.html, frontend/app.js, and replay JSON."""

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
from states import THRESHOLDS  # noqa: E402


def main():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")

    html_ids = set(re.findall(r'id="([^"]+)"', html))
    js_ids = set(re.findall(r'\$\("([^"]+)"\)', js))
    missing = sorted(js_ids - html_ids)
    assert not missing, f"app.js references missing HTML IDs: {missing}"

    amber_pct = int(round(THRESHOLDS["amber"] * 100))
    red_pct = int(round(THRESHOLDS["red"] * 100))
    assert f"amber above {amber_pct}%" in html, f"index.html amber guide missing {amber_pct}%"
    assert f"red above {red_pct}%" in html, f"index.html red guide missing {red_pct}%"
    assert f"amber: {THRESHOLDS['amber']}" in js, "app.js amber default out of sync with states.py"
    assert f"red: {THRESHOLDS['red']}" in js, "app.js red default out of sync with states.py"

    for name in ("sample_replay.json", "sample_replay_chaos.json"):
        data = json.loads((ROOT / "frontend" / name).read_text(encoding="utf-8"))
        assert data.get("mode") == "simulated_replay", f"{name} missing simulated_replay mode"
        assert data.get("thresholds") == THRESHOLDS, f"{name} thresholds out of sync"
        assert isinstance(data.get("rows"), list) and len(data["rows"]) > 0, f"{name} empty rows"
        for row in data["rows"]:
            assert 0.0 <= row["p_miss"] <= 1.0
            assert len(row["p_miss_ci95"]) == 2
            assert len(row["sensitivity_p_miss"]) == 2
            assert isinstance(row["components"], dict)
            assert row["components"].get("horizon_priors_applied") is True, (
                f"{name} row t={row.get('t')} missing horizon_priors_applied=True (stale fixture?)"
            )

    print("frontend wiring and replay fixture checks PASSED")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"frontend check FAILED: {exc}", file=sys.stderr)
        sys.exit(1)
