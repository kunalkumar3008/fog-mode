## V7.5.1 — 2026-12-18 (Complete Drift Assertions)
- Added assertions in `scripts/check_metrics.py` for same-minute warning count (`96`), denominator (`101`), and `lower`/`higher` expected-cost comparison prose across both `README.md` and `AUDIT_REPORT.md`.

## V7.5 — 2026-12-18 (Complete Benchmark Doc Sync)
- Expanded `scripts/sync_metrics.py` and `scripts/check_metrics.py` to synchronize and enforce recall, precision, false alarms per 100 trips, and earlier/same-minute warning counts alongside Brier scores and expected costs.
- Corrected the two cost-comparison prose sentences in `AUDIT_REPORT.md` to match the regenerated V7.3/V7.4 backtest (`bimodal_jump`: `0.170` lower than naive `0.210`; `heavy_tail_ood`: `0.250` higher than naive `0.220`).

## V7.4 — 2026-12-18 (Replay Fixture Regeneration & Automatic Backtest Metric Sync)
- Regenerated both `frontend/sample_replay.json` and `frontend/sample_replay_chaos.json` using the V7.3 horizon-adaptive simulator (`use_horizon_priors=True`, `horizon_priors_applied=True` on every row).
- Tightened `scripts/check_frontend.py` to fail if any replay fixture row lacks `components.horizon_priors_applied == True`.
- Added `scripts/sync_metrics.py` and wired it into `make backtest` so `make backtest && make check` stays automatically synchronized across `backtest_results.json`, `README.md`, and `AUDIT_REPORT.md`.
- Updated `README.md` and `AUDIT_REPORT.md` with V7.3/V7.4 synthetic backtest metrics (`bimodal_jump`: Brier `0.3687`, cost `0.170`; `heavy_tail_ood`: Brier `0.1565`, cost `0.250`) and retained the explicit caveat that offline horizon validation uses scheduled segment duration as a proxy rather than live telemetry blackout timestamps.

## V7.3 — 2026-12-18 (Production Horizon Wiring, Prior Caching & Staleness Semantics)
- Enabled `use_horizon_priors=True` across all three production inference paths (`backend/handler.py`, `backend/sim.py`, `backend/backup.py`) so runtime inference uses the exact horizon-adaptive model evaluated in offline holdout (`0.1139` Brier, `+0.345` BSS).
- Cached `load_horizon_priors()` with `@lru_cache(maxsize=1)` in `backend/risk.py` so `calibrated_priors_sep2024.json` is parsed once per process.
- Fixed `components["stale_sd_rate"]` to report the effective bucketed `eff_stale_sd_rate` and added `components["drift_rate"]`.
- Added explicit `staleness_semantics` to `backend/calibrate.py` and `backend/data/calibrated_priors_sep2024.json` distinguishing scheduled segment-duration proxy from live telemetry blackout age (`obs_ts_ms` / `obs_min`).
- Added handler-level horizon bucket verification test and `load_horizon_priors` caching test in `backend/tests/test_fog_mode.py`.
- Tightened `scripts/check_metrics.py` to enforce `staleness_semantics.proxy_caveat` and `use_horizon_priors=True` in `handler.py`, `sim.py`, and `backup.py`.

## V7.2 — Root Fixes: Provenance Hashes, Stale-Horizon Holdout & Model Consumption (2026-12-18)

1. **Permanent dataset provenance & SHA-256 hashes (`backend/calibrate.py`):** `main()` now calls `file_sha256()` on both source CSVs and persists `provenance.source_sha256` inside `calibrated_priors_sep2024.json`. Guarded by `scripts/check_metrics.py` and unit tests so hashes can never be dropped silently.
2. **Real stale-horizon holdout evaluation (`holdout_by_stale_horizon`):** evaluated `sep2024_horizon_adaptive_with_empirical_d2` across all 5 staleness buckets (`0-10m`, `10-20m`, `20-40m`, `40-60m`, `60m+_extrapolated`) on the `1,500` real CNB holdout pairs, plus **grouped-by-date bootstrap 95% CIs**:
   - Pooled empirical `d2`: Brier **`0.1310`**, BSS **`+0.247`**, date-grouped 95% CI **`[0.1176, 0.1434]`**.
   - **Horizon-adaptive empirical `d2`: Brier `0.1139`, BSS `+0.345`, date-grouped 95% CI `[0.1006, 0.1263]`** (**-43.8% vs. naive `0.2027`**).
   - Largest gain occurs in `60m+_extrapolated` (`n=1,174`), cutting Brier from `0.1426` → **`0.1214`** (vs. naive `0.2240`).
3. **Runtime consumption (`backend/risk.py`):** added `load_horizon_priors()`, `horizon_prior_for_stale()`, optional `use_horizon_priors=False`, and `components.horizon_bucket` / `components.horizon_priors_applied`.
4. **Regression tests:** added `test_calibration_artifact_has_provenance_hashes_and_horizon_holdout` and `test_horizon_adaptive_priors_consume_bucket_stats`.

## V7.1 — Focused Three-Item Patch (2026-12-18)

1. **Horizon-stratified calibration (`backend/calibrate.py`):** wired `horizon_bucket(dt)` into the training transition loop to emit `horizon_stratified_transitions` (count, mean/median drift rate, and robust SD rate per elapsed bucket: `0-10m`, `10-20m`, `20-40m`, `40-60m`, `60m+_extrapolated`).
2. **Playwright E2E selector fix (`tests/e2e/smoke.spec.mjs`):** now targets `#chaos` directly, checks `#chart` before/after toggling, asserts the SVG actually changes, and asserts `#replayError` is empty.
3. **Automated synthetic metric sync (`scripts/check_metrics.py`, `README.md`, `AUDIT_REPORT.md`):** fixed stale `0.3834 / 0.1581 / 0.235 / 0.200` references to match `backend/data/backtest_results.json` (`0.3758 / 0.1563 / 0.210 / 0.215`) and expanded `check_metrics.py` so `make check` enforces both real-calibration and synthetic-backtest parity.

## Pass 7 — P1/P2 Automation & Schema Readiness (v7, 2026-12-18)

- Added `scripts/deploy_and_verify.sh` (`sam validate --lint` → `sam build` → `sam deploy` → `scripts/smoke_test.py`) with safe `EnableAlerts=false` default.
- Added optional Playwright E2E script `tests/e2e/smoke.spec.mjs` checking title, `#liveExplain`, replay interaction, console errors, and failed requests.
- Added explicit `provenance: "illustrative_unmeasured"` and `transfer_time_priors` schema to `backend/data/corridor.json` without inventing station survey numbers.
- No fake live AWS results or synthetic winter-fog datasets were added; `make check` passed (**33/33** tests + `check_metrics.py`).

## Pass 6 — Recommendations Implemented (v6, 2026-12-18)

- **P0 #1 (Horizon semantics):** Documented the `dt` vs. `stale` distinction and added `horizon_extrapolated` (`stale > 60 min`) and `horizon_note` to `p_miss()` diagnostics (`backend/risk.py`). Added `horizon_bucket()` to `backend/calibrate.py` and `test_horizon_extrapolated_flag_and_midnight_stale`.
- **P0 #2 (Conditional outbox acknowledgement):** Added immutable `pending_alert_id` and `pending_alert_created_at_ms` committed atomically with `last_state` (`backend/handler.py`). Clears are now conditional on matching `pending_alert_id`, SNS messages include `[alert_id=...]`, and delivery is explicitly documented as at-least-once. Added `test_stale_outbox_ack_cannot_clear_newer_pending_alert` and `test_at_least_once_alert_id_included_in_sns_message`.
- **P1 #3 (Synchronized calibration artifact):** Promoted `calibration_recheck_v5_diagnostic.json` to `backend/data/calibrated_priors_sep2024.json` with provenance block (`0.1310` Brier, `+0.247` BSS, `0.4218` Log Loss, `0.1315` ECE, `-35.37%` vs. naive `0.2027`). Added `scripts/check_metrics.py` and wired it into `make check`.
- **P1 #4 (Provenance & grouped uncertainty helpers):** Added `file_sha256()` and `grouped_date_brier_ci()` to `backend/calibrate.py`.
- **Honest scope note (P1 #5, P2 #6–7):** Live AWS `sam validate --lint` / `sam deploy --guided` / SNS delivery / Playwright E2E, verified bookable itineraries, multi-station/Dec–Jan winter fog datasets, and physical station walk-time surveys cannot be executed or fabricated in this offline environment and remain clearly documented as external next steps.

# CHANGELOG — Fog Mode (v5 Unified)

## Pass 5 Unified — Merged Empirical Leg-2 Prior + Asymmetric Corridor Shock + Atomic Outbox (2026-12-18)

Starting from `fog-mode-v4-empirical-d2.zip`, merged the two Pass 4 engineering fixes that had been missing:

1. **Asymmetric latent corridor congestion factor (`backend/risk.py`):**
   - Replaced symmetric `+ shared_shock` (which canceled in `(D2 + S) - (D1 + S) = D2 - D1`) with `corr_beta1 = 1.0` (incoming train) and `corr_beta2 = 0.45` (connecting train) in both the Gaussian fallback and empirical CNB `d2` quantile branches.
   - Exposed `corr_beta1` and `corr_beta2` in `components`.
   - Added regression test `test_asymmetric_corridor_shock_does_not_cancel`.
2. **Crash-safe atomic notification outbox (`backend/handler.py`):**
   - `pending_alert=True` and `pending_alert_state=new_state` are now written **atomically inside the same conditional `TRIPS.update_item()`** as `last_state`, preventing lost alerts if Lambda terminates between DynamoDB commit and `sns.publish()`.
   - Cleared (and `pending_alert_state` removed) only after `sns.publish()` succeeds or alerts are disabled.
   - Updated `FakeTable.update_item` and added regression test `test_atomic_outbox_commits_pending_alert_before_sns_call`.
3. **Regenerated fixtures & fast backtest (`15.4s`):**
   - `sample_replay.json`: `05:00` `0.149 (SAFE)` → `05:05` `0.771 (LIKELY_MISS)`.
   - `sample_replay_chaos.json`: `05:00` `0.149 (SAFE)` → `05:20` `0.234 (SAFE)`.
   - `bimodal_jump` (`rv - 1`): Brier `0.3834 → 0.3758`, expected cost `0.235 → 0.210` (matches naive `0.210`).
   - `heavy_tail_ood` (`rv - 1`): Brier `0.1581 → 0.1563` (BSS `+0.004` vs. base rate `0.1570`), expected cost `0.215` vs. naive `0.220`.
4. **Verification:** `make check` exited `0` (**30/30** unit tests passing in `0.644s`, `compileall`, `node --check`, JSON validation, `check_template.py`, `check_frontend.py`). Live AWS deploy, `sam validate --lint`, SNS delivery, and Playwright E2E remain unverified in this offline VM.

*(Earlier Pass 1–4 history preserved in `CHANGES.md` and prior reports; empirical CNB leg-2 prior remains unchanged from `fog-mode-v4-empirical-d2.zip` with `1,500` candidate pairs, Brier `0.1298`, BSS `+0.253`.)*
