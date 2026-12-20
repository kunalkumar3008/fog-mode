# Fog Mode v5 — Engineering Recommendations

**Prepared:** 2026-12-18  
**Baseline:** `fog-mode-v5-unified.zip`  
**Purpose:** A prioritized engineering plan for the next iteration. This document records recommendations; it does not claim that the changes below have already been implemented.

## Executive summary

Fog Mode v5 is a substantially stronger prototype than the first draft. It includes a station-scoped empirical connecting-train departure-delay prior, asymmetric corridor-shock modelling, a conditional DynamoDB state transition, a durable pending-alert flag, reproducible tests, and a repeatable synthetic benchmark.

The next pass should focus on **correctness at the boundary between calibration, live inference, and alert delivery**. Avoid adding features until the two P0 items below have been addressed and regression-tested.

## Priority 0 — fix before treating the live path as reliable

### 1. Define and verify the prediction horizon consistently

**Why this matters**

`backend/calibrate.py` estimates delay-change rates from consecutive stops using scheduled elapsed time (`dt`), while `backend/handler.py` calculates `stale` from the wall-clock age of the last observation. Both values are measured in minutes, but they represent different operational intervals. They should not be treated as interchangeable without evidence that the fitted transition process transfers to arbitrary observation-silence windows.

The runtime model applies drift and diffusion over `stale`. The calibration data should therefore demonstrate that the learned rates are predictive over comparable elapsed observation gaps—not merely over scheduled stop-to-stop segment durations.

**Recommended work**

1. Document the model's forecast target precisely: for example, probability of missing the connection at the scheduled departure of leg 2, conditional on the latest observation timestamp and reported delay.
2. In the calibration pipeline, preserve actual observation/measurement timestamps if available. Derive elapsed observation gaps separately from scheduled segment duration.
3. Evaluate delay residuals by elapsed gap buckets (for example 0–5, 5–10, 10–20, 20–40, and 40–60 minutes). Report counts and uncertainty in every bucket.
4. Verify that the runtime `stale` input corresponds to the same time variable used to fit drift and diffusion. If the dataset cannot support this, label the extrapolation and widen uncertainty rather than silently equating the two.
5. Add tests for observations with irregular reporting intervals, delayed ingestion, and stale observations that cross midnight.

**Acceptance criteria**

- Calibration and inference code use explicitly named, semantically matching time quantities.
- A test proves the same observation produces the same forecast when evaluated through the calibration/replay and live-handler paths with equivalent inputs.
- A horizon-stratified holdout report is generated; unsupported horizons are identified instead of extrapolated without warning.

### 2. Make outbox acknowledgement conditional on the exact alert being delivered

**Why this matters**

The state transition now writes `pending_alert=True` atomically with the new state, closing the original crash window. However, `backend/handler.py`'s `_set_pending_alert()` performs an unconditional update when clearing the flag. A delayed successful delivery from an older evaluation could clear a newer pending alert written by a concurrent evaluation.

**Recommended work**

1. Assign each alert an immutable `alert_id` (or monotonically increasing outbox version) when the state transition is committed.
2. Store `pending_alert_id`, `pending_alert_state`, and creation time atomically with the state transition.
3. On successful SNS publish, clear the pending record only with a DynamoDB `ConditionExpression` matching the exact `alert_id` being acknowledged.
4. If the condition fails, leave the newer pending item untouched.
5. Treat SNS delivery as at-least-once: retries can duplicate a publish if a timeout occurs after SNS accepted the message. Include the stable alert ID in the notification so clients/operators can recognize duplicates.
6. Add race tests in which an older publisher completes after a newer escalation has already replaced the pending alert.

**Acceptance criteria**

- A stale acknowledgement cannot clear a newer pending alert.
- A failed or interrupted publish remains retryable by the scheduled sweep.
- Tests cover success, failure, timeout/ambiguous result, recovery to `SAFE`, and overlapping evaluations.
- Documentation does not claim exactly-once SNS delivery; the intended guarantee is durable at-least-once retry with deduplication identifiers.

## Priority 1 — improve evidence and reproducibility

### 3. Regenerate calibration artifacts after model changes

The v5 audit addendum says the bundled `calibrated_priors_sep2024.json` predates the asymmetric corridor-shock edit. A separate recalibration run during this review produced the following diagnostic values on the same 1,500 candidate-pair CNB holdout:

| Metric | Recalibrated v5 diagnostic | Naive zero-buffer tracker |
|---|---:|---:|
| Brier score | 0.1310 | 0.2027 |
| Log loss | 0.4218 | 2.7999 |
| ECE | 0.1315 | 0.2027 |

The holdout base-rate Brier score was 0.1738 (base rate 22.4%); the recalibrated model's Brier skill versus that base rate was +0.247. These figures are diagnostic results from the recalibration run, not proof of national or winter-fog performance.

**Recommended work**

1. Re-run `backend/calibrate.py` against the exact source CSVs using the final v5 code.
2. Replace the runtime prior artifact only after validating its schema and provenance.
3. Update `AUDIT_REPORT.md`, `README.md`, and benchmark tables from the same generated JSON; avoid hand-maintained copies of metrics.
4. Record source filenames, row counts, date split, code version/commit, seed, and a SHA-256 hash for each source CSV.
5. Keep the September clear-weather caveat prominent. Do not describe these priors as winter-fog calibrated.

**Acceptance criteria**

- One command regenerates the prior and evaluation report deterministically.
- A clean rerun produces the same result within documented Monte Carlo tolerance.
- Documentation values are generated from, or checked against, the committed report artifact.

### 4. Replace candidate-pair evaluation with route-valid connection labels

The current CNB holdout forms arrival/departure candidate pairs based primarily on station and scheduled time gap. It does not establish that a passenger can actually travel from the arriving train to the departing train on a valid onward route. Candidate pairs can also share trains and dates, so the nominal sample count is not an independent-journey count.

**Recommended work**

1. Join train route/stop sequences and retain only route-compatible onward services.
2. Apply service-date, scheduled stop, transfer station, direction, and minimum transfer constraints.
3. Group confidence intervals or resampling by service date and/or train identity to account for shared-train dependence.
4. Report both the number of candidate pairs and the number of unique trains, dates, and route-compatible connections.
5. Keep CNB results explicitly station-specific until other stations have equivalent data coverage.

**Acceptance criteria**

- Every evaluated connection has a reproducible route-compatibility reason.
- No holdout label leaks into the prior-fitting process.
- Metrics include a grouped uncertainty estimate or clearly state that pairs are dependent.

### 5. Complete deployment and end-to-end verification

Static YAML checks are useful but are not equivalent to CloudFormation validation or a live AWS test.

**Recommended work**

1. Run `sam validate --lint` with a current AWS SAM CLI and fix all errors and material warnings.
2. Deploy to a dedicated non-production stack with alerts disabled by default.
3. Run `scripts/smoke_test.py` against the deployed API.
4. Exercise trip creation, ping ingestion with source timestamps, retrieval, replay, invalid payloads, expired data, and scheduled evaluation.
5. Verify DynamoDB conditional updates and Scheduler dead-letter/retry behavior.
6. Run a browser E2E flow against the deployed frontend and inspect the browser console/network failures.
7. Add API authentication/authorization and rate limits before exposing the endpoint beyond a controlled demo.

**Acceptance criteria**

- Deployment succeeds from a clean checkout using documented commands.
- Smoke test and browser E2E results are recorded with deployment region/stack and timestamp.
- No real SNS address is required unless alerts are explicitly enabled.

## Priority 2 — expand calibration coverage

### 6. Add multi-station and seasonal evidence

- Extend departure-delay priors beyond CNB only where sufficient training observations exist.
- Add route/train-class/day-of-week conditioning only when sample sizes support it; retain pooled fallbacks for sparse groups.
- Collect winter/low-visibility observations before claiming fog-specific calibration.
- Separate weather/visibility covariates from station and train effects; avoid using a generic September prior as evidence for dense fog.
- Evaluate on later months or a future winter period, keeping temporal splits strict.

### 7. Improve the passenger transfer-time model

The nominal eight-minute transfer time is illustrative. Real transfer time depends on station layout, platform pair, mobility needs, vertical circulation, crowding, and service conditions.

- Add a station/platform transfer-time table with provenance and confidence ranges.
- Represent transfer time as a distribution rather than one universal constant where data exists.
- Add conservative fallbacks and explicitly label estimated transfer times.

## What not to do yet

- Do not tune alert thresholds solely to improve a benchmark score.
- Do not claim Fog Mode consistently warns earlier than a naive tracker; the current synthetic results are mixed.
- Do not describe September 2024 data as winter-fog validation.
- Do not describe the 1,500 candidate pairs as 1,500 independent passenger journeys.
- Do not claim live railway data integration: the current application accepts manually submitted observations.
- Do not claim production readiness until live deployment, authentication, browser E2E, and notification retry behavior are verified.

## Recommended order of execution

| Order | Work item | Why now |
|---:|---|---|
| 1 | Prediction-horizon semantics and horizon-stratified evaluation | Central to the risk estimate |
| 2 | Conditional outbox acknowledgement with stable alert IDs | Prevents newer alerts being lost under concurrency |
| 3 | Recalibrate v5 and synchronize all reported metrics | Keeps shipped code and evidence aligned |
| 4 | Route-valid connection labels and grouped evaluation | Makes the real-data benchmark more defensible |
| 5 | SAM deploy, API smoke test, browser E2E | Verifies the actual product path |
| 6 | Multi-station and winter-fog calibration | Supports broader real-world claims |

## Current limitations to disclose in a hackathon submission

Fog Mode is a prototype using manually entered observations, illustrative backup timetables, and a CNB-specific September 2024 clear-weather prior. The real-data evaluation uses candidate connection pairs rather than verified passenger itineraries. Winter fog effects, other stations, live railway feeds, and live AWS/browser deployment remain unverified. The synthetic benchmark is mixed and does not establish consistent early-warning superiority over a naive tracker.
