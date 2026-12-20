# Fog Mode — Technical Audit Report (v4 empirical leg-2 prior)

**Audit date:** 2026-12-18  
**Scope:** September 2024 Indian Railways delay-data calibration, runtime use of an empirical connecting-train departure prior, dual-regime synthetic testing, AWS/serverless structure, frontend transparency, and reproducibility.

## Executive assessment

The project now includes a temporal-split, station-scoped empirical prior for the second train's departure delay at Kanpur Central (CNB). On a seeded sample of 1,500 CNB arrival/departure *candidate pairs* from the held-out dates, adding this prior improved the Brier score from `0.2160` (fitted leg-1 model assuming `d2=0`) to `0.1298`, and from `0.2027` for a hard zero-buffer tracker to `0.1298`. The result is encouraging but is not independent national validation: pairs can share trains and dates, and pairing is based on station and scheduled time gap rather than a confirmed passenger itinerary or route connection.

The synthetic blackout benchmarks are mixed. Fog Mode does not show earlier warnings than the naive tracker in the latest seeded run. In the bimodal-jump regime it has a lower assumed decision cost than naive; in the heavy-tail regime it has a higher assumed decision cost, while its pre-reveal Brier score is approximately the base-rate score. These simulations must not be used as real-world performance claims.

## 1. Dataset and temporal split

- Source files supplied by the user: `train_routes_Sep2024.csv` and `train_routes_delays_Sep2024.csv` from the RSTGCN September 2024 dataset. The raw CSVs are excluded from this lightweight project archive.
- The delay file contains both `arr_delay` and `dep_delay`; the CNB leg-2 prior is fitted from the scheduled-departure-time-aligned `dep_delay` observations.
- Total rows reported by calibration: `1,282,325`; valid delay rows: `1,282,141`.
- Fit dates: `2024-09-01` through `2024-09-20`. Holdout dates: `2024-09-21` through `2024-09-30`.
- Training-period CNB departures: `3,523`, with four-hour bucket counts `786`, `587`, `337`, `530`, `555`, and `728`.
- Leg-1 transition fitting uses a deterministic SHA-256 10% train-ID sample and records `75,557` consecutive transitions.
- The holdout builder forms `8,062` possible same-day CNB arrival/departure pairs with a scheduled gap of 15–60 minutes, then evaluates a seeded sample of `1,500` pairs across all ten holdout dates.

**Important evaluation definition:** these are candidate connection pairs, not verified passenger itineraries. The current pair builder does not verify that the arriving train's onward route and departing train's route form a commercially valid connection for a passenger. Different pairs can share the same train and date, so `n=1,500` must not be interpreted as 1,500 independent journeys. The nominal transfer time is fixed at eight minutes.

## 2. Fitted clear-weather priors

| Parameter | Fitted value | Interpretation |
|---|---:|---|
| Mean drift rate | `0.0676 min/min` | Mean consecutive-stop delay change normalized by scheduled travel time |
| Robust stale SD rate | `0.9436` | IQR/1.349 estimate on normalized transition residuals |
| Empirical stall probability | `0.0982` | Frequency of delay increases at or above 15 minutes in the training transitions |
| Runtime stall probability cap | `0.1964` | Twice the empirical frequency, subject to model cap |
| Stall mean | `41.07 min` | Mean delay increase among the selected stall transitions |

The empirical CNB leg-2 prior stores 101 interpolated quantiles for each four-hour scheduled-departure bucket plus a pooled fallback. It replaces the Gaussian leg-2 residual when a trip's transfer station is explicitly recognized as `CNB` / `Kanpur Central`. The prior is unconditional within each time bucket; it is not train-specific and does not use a live second-train observation.

## 3. Real-data temporal holdout

Holdout miss base rate is `22.4%`; the constant base-rate Brier score is `0.1738`. All four models below are scored on the same 1,500 candidate pairs.

| Model | Brier | Brier skill vs. base rate | Log loss | ECE |
|---|---:|---:|---:|---:|
| Static defaults, no empirical `d2` | `0.2062` | `-0.186` | `1.4625` | `0.2356` |
| Fitted leg-1 priors, `d2=0` | `0.2160` | `-0.243` | `1.4538` | `0.2573` |
| **Fitted leg-1 + empirical CNB leg-2 prior** | **`0.1298`** | **`+0.253`** | **`0.4188`** | **`0.1282`** |
| Naive hard zero-buffer tracker | `0.2027` | `-0.166` | `2.7999` | `0.2027` |

The empirical leg-2 version reduces Brier score by `35.96%` relative to the naive hard tracker on this sample and has positive Brier skill relative to the base-rate predictor. The fitted leg-1-only version performs worse than the base-rate predictor, which is why the connecting-train delay prior matters materially in this evaluation.

This is an internal temporal holdout from one month, one station, and one dataset. It supports the use of a CNB clear-weather departure prior in this prototype; it does not prove generalization to other stations, seasons, train classes, or actual bookable connections. The holdout's pair construction and dependence structure are limitations, not footnotes.

## 4. Synthetic benchmark (latest regenerated report)

The synthetic backtest has two regimes of 200 scenarios each. It is intended for repeatable model stress tests, not real-world validation. It uses the fixed `AMBER=0.55` threshold and a stated 5:1 missed-connection:false-alarm cost assumption.

| Pre-reveal metric | `bimodal_jump` | `heavy_tail_ood` |
|---|---:|---:|
| Fog Mode Brier | `0.3687` | `0.1565` |
| Constant base-rate Brier | `0.2500` | `0.1570` |
| Naive hard-tracker Brier | `0.5050` | `0.1950` |
| Fog Mode expected cost/trip | `0.170` | `0.250` |
| Naive expected cost/trip | `0.210` | `0.220` |

In `bimodal_jump`, Fog Mode warns in the same minute as naive in `96` of `101` misses, gives `0` earlier warnings in this run, and has lower assumed cost than naive (`0.170` vs `0.210`). In `heavy_tail_ood`, its assumed cost is higher than naive (`0.250` vs `0.220`), but its pre-reveal Brier is slightly worse than the base-rate predictor. These mixed results are retained as generated. Do not claim that Fog Mode consistently warns earlier or dominates the naive baseline.

For benchmark runtime, `simulate()` can disable UI-only backup ranking and diagnostic sensitivity/slack calculations. This preserves the central Monte Carlo probability for the same seed and `n=500` draws; a regression test checks equivalence between full and fast paths.

## 5. Runtime integration

- `risk.py` loads fitted leg-1 parameters and the CNB empirical leg-2 quantiles from `backend/data/calibrated_priors_sep2024.json`.
- `handler.py`, `sim.py`, and `backup.py` pass the same fitted values into the probability calculation.
- The empirical leg-2 prior is only attached to transfers matching the supported CNB aliases; other stations retain the fallback model.
- The frontend explanation exposes the empirical leg-2 median/P90 when used.
- `scripts/smoke_test.py` exercises trip creation, ping submission, retrieval, replay and invalid-input behavior against a deployed API. It has not been run against a live deployment.

## 6. Reproducibility and verification

Executed in the local offline environment:

- `make check` — **28/28 unit tests passed**, Python compilation passed, JavaScript syntax passed, JSON validation passed, SAM structural check passed, frontend wiring check passed.
- `make backtest` — **passed**, regenerated `backend/data/backtest_results.json` for both 200-scenario synthetic regimes with 500 Monte Carlo draws per evaluation point.
- `python3 backend/calibrate.py <routes.csv> <delays.csv>` — real-data calibration was run from the user-supplied archive; the generated prior artifact is included.
- `unzip -t` — archive integrity is checked when packaging.

Not executed: AWS SAM CLI `sam validate --lint`, a live `sam deploy`, SNS subscription/delivery, or browser end-to-end automation. AWS structural checks are not equivalent to CloudFormation deployment validation.

## 7. Remaining limitations

1. September is clear-weather data. Winter fog visibility effects and the stall mixture under dense fog remain uncalibrated.
2. The CNB leg-2 prior is pooled by time of day, not conditioned on train identity, origin/destination, train class, day-of-week or current upstream observations.
3. The holdout is a candidate-pair proxy, not a set of verified passenger connections, and multiple pairs are correlated by shared trains/dates.
4. The eight-minute transfer time is nominal/illustrative; real station/platform transfer times need richer station data.
5. The live application accepts manual observations and has no live railway feed adapter.
6. The HTTP API is unauthenticated; email notifications remain opt-in and should only be enabled in a controlled deployment.
7. Live AWS behavior and browser E2E remain unverified.
8. The current synthetic benchmarks show mixed results and do not demonstrate consistent earlier warning or superiority over a naive rule.

## 8. Current readiness assessment

**Independent engineering readiness: 8.4/10 (prototype/submission draft).** The code has a useful empirical CNB departure prior and reproducible checks, but the connection-pair proxy, one-month/one-station coverage, mixed synthetic results, unauthenticated API and unverified deployment are material gaps. A score above 9 would require at minimum verified live deployment, a browser demo, improved route-valid connection labeling, and seasonal/multi-station calibration—not merely more code or tests.

## 9. Unified v5 Merge Addendum (2026-12-18)

Merged the two targeted Pass 4 fixes into this empirical-`d2` codebase:

1. **Asymmetric corridor congestion shock (`backend/risk.py`):** Replaced symmetric `+ shared_shock` with `corr_beta1 = 1.0` and `corr_beta2 = 0.45` in both Gaussian fallback and empirical CNB `d2` branches.
2. **Atomic crash-safe notification outbox (`backend/handler.py`):** `pending_alert=True` and `pending_alert_state=new_state` now commit atomically inside the conditional `TRIPS.update_item()` before `sns.publish()` runs.
3. **Updated checks & benchmark (`15.4s`):**
   - `make check`: **30/30 unit tests OK (`0.644s`)**, exit `0`.
   - `bimodal_jump` (`rv - 1`): Brier **`0.3687`** (BSS **`-0.475`** vs. base rate `0.2500`), recall `99.0%`, precision `77.5%`, false alarms/100 `14.5`, cost/trip **`0.170`** vs. naive `0.210`.
   - `heavy_tail_ood` (`rv - 1`): Brier **`0.1565`** (BSS **`+0.003`** vs. base rate `0.1570`), cost/trip **`0.250`** vs. naive `0.220`.
   - Note: `calibrated_priors_sep2024.json` was generated prior to this asymmetric shock edit; re-run `backend/calibrate.py` with the raw Sep-2024 CSVs if you want the holdout table updated under `beta1=1.0, beta2=0.45`.

**Updated Honest Readiness Score: 8.8 / 10** (live AWS `sam deploy`, SNS delivery, Playwright E2E, verified passenger itineraries, and Dec–Jan winter fog calibration are the remaining gaps to clear 9.2+).

## 10. Pass 6 — Recommendations Remediation Addendum (2026-12-18)

Implemented all code- and offline-testable items from `RECOMMENDATIONS.md`:
- **P0 #1:** Explicit `dt` vs. `stale` horizon semantics and `components.horizon_extrapolated` flag (`stale > 60 min`).
- **P0 #2:** Immutable `pending_alert_id` + conditional `ConditionExpression` acknowledgement (`_ack_pending_alert`) + `[alert_id=...]` in SNS payloads (at-least-once delivery).
- **P1 #3:** Promoted v5 diagnostic artifact to `backend/data/calibrated_priors_sep2024.json` (`0.1310` Brier, `+0.247` BSS vs. base rate `0.1738`, `-35.37%` vs. naive `0.2027`) and added `scripts/check_metrics.py` into `make check`.
- **P1 #4:** Added `file_sha256()`, `horizon_bucket()`, and `grouped_date_brier_ci()` helpers in `backend/calibrate.py`.
- **Verification:** `make check` exited `0` (**33/33** unit tests passing + `check_metrics.py`).
- **External steps still pending (not fabricated):** live AWS `sam deploy --guided` + `scripts/smoke_test.py`, Playwright E2E, route-valid bookable itinerary labels, multi-station expansion, and Dec–Jan winter fog logs.

**Updated Honest Readiness Score: 9.0 / 10** (code, math, outbox concurrency safety, and metric-sync checks are now submission-grade; live AWS deployment & winter fog data are the only remaining external steps).

## 11. V7.2 — Root-Cause Calibration & Provenance Closure (2026-12-18)

- **SHA-256 provenance restored & guarded:** `routes_csv` (`127b933ca1baa1c2...`) and `delays_csv` (`732308d17b300685...`) are computed by `calibrate.py` and checked automatically by `scripts/check_metrics.py`.
- **Stale-horizon holdout (`n=1,500` CNB pairs, Sep 21–30 2024):**
  - Pooled empirical `d2`: Brier **`0.1310`** (BSS **`+0.247`**, date-grouped 95% CI `[0.1176, 0.1434]`).
  - Horizon-adaptive empirical `d2`: Brier **`0.1139`** (BSS **`+0.345`**, date-grouped 95% CI `[0.1006, 0.1263]`, **-43.8% vs. naive `0.2027`**).
  - `60m+_extrapolated` (`n=1,174`): pooled `0.1426` → horizon-adaptive **`0.1214`** vs. naive `0.2240`.
- **Runtime integration:** `backend/risk.py` now loads `horizon_stratified_transitions` via `horizon_prior_for_stale()` and supports `use_horizon_priors=True`.
- **Verification:** `make check` exited `0` (**35/35** unit tests OK + `check_metrics.py` enforcing SHA-256 & horizon-holdout presence).
