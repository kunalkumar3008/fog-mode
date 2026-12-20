# Fog Mode

Fog Mode estimates the probability of missing a connecting train when delay
updates are patchy. It combines a Monte Carlo risk estimate, stale-observation
handling, a small risk-state machine, and alternative-service ranking. The
estimate includes a Wilson 95% Monte Carlo sampling interval; this interval
quantifies simulation sampling error, not model accuracy or real-world
uncertainty.

> **Prototype boundary:** The demo timetable is illustrative and the API does
> not connect to a live railway feed. CNB clear-weather leg-1/leg-2 priors are
> calibrated on a September 2024 temporal split; winter-fog and other-station
> behavior remain uncalibrated. The dashboard accepts manually submitted
> observations. Do not use its estimates as the sole basis for travel decisions.

## Run locally

The replay dashboard can run without AWS. From the project root:

```bash
cd backend
python -m pip install -r ../requirements-dev.txt
python -m unittest discover -s tests -v
python backtest.py
```

In a second terminal:

```bash
cd frontend
python -m http.server 8000
```

Open <http://localhost:8000>. Without an API URL, the dashboard uses the
bundled files `sample_replay.json` and `sample_replay_chaos.json`.

## Deploy to AWS

Requirements: AWS CLI credentials, AWS SAM CLI, and permission to create the
resources in `template.yaml`. The `backend/requirements.txt` manifest causes
SAM to package the SDK dependency with the Lambda instead of relying on the
runtime's bundled boto3 version.

```bash
sam validate --lint
sam build
sam deploy --guided
```

During deployment:

- `EnableAlerts` defaults to `false`; with that setting, the template uses a
  reserved non-deliverable `.invalid` email default and does not create an SNS
  subscription. Only when setting `EnableAlerts=true`, override `AlertEmail`
  with a monitored address; the recipient must confirm the SNS subscription.
- Set `EnableAlerts=true` only for a controlled
  demo where the API and shared recipient are monitored; the HTTP API is not
  authenticated, so leaving email delivery disabled avoids accidental alert
  spam. This switch is not a replacement for authentication.
- `AllowedOrigin` defaults to `http://localhost:8000` for local testing. Set it
  to the exact HTTPS origin hosting the deployed frontend. CORS is not API
  authentication.

Copy the `ApiUrl` stack output. Paste it into the **Connect your AWS API** field
in the frontend. No source edit is required.

After deployment, run the API smoke test from the project root:

```bash
python scripts/smoke_test.py "$API_URL"
```

It creates one low-risk synthetic test trip and exercises trip creation,
observation submission, risk retrieval, both replay modes, and invalid-input
handling. The script does not test SNS email delivery; verify that separately
with a confirmed subscription and a deliberately controlled risk escalation.

### Live trip flow

1. Create a trip with the two scheduled times and platform numbers.
2. Submit a manual observation using `POST /ping` (the UI does this for you).
3. The API calculates risk and returns alternative trains only when the entered
   route matches the supported illustrative New Delhi–Kanpur–Lucknow corridor.
4. EventBridge Scheduler re-evaluates stored trips every five minutes. Failed
   schedule deliveries are retried and can be sent to an SQS dead-letter queue.
   When `EnableAlerts=true`, SNS publishes an alert to the single `AlertEmail`
   configured at deployment when the stored risk state moves upward. Email
   alerts are disabled by default. This is a shared demo recipient, not a
   per-passenger notification subscription.

Trip records expire after 48 hours and ping records after 24 hours through
DynamoDB TTL. TTL deletion is asynchronous, so expired records may remain
visible briefly after their expiry timestamp.

Example API requests:

```bash
curl -X POST "$API_URL/trip" \
  -H 'Content-Type: application/json' \
  -d '{"arr1":310,"dep2":340,"arr_pf":3,"dep_pf":4,"origin":"NDLS","transfer":"CNB","dest":"LKO"}'

curl -X POST "$API_URL/ping" \
  -H 'Content-Type: application/json' \
  -d '{"trip_id":"ID_FROM_FIRST_RESPONSE","delay":10,"vis":0.4,"pf":3}'
```

Both timetable values are minutes after midnight. Overnight wrap-around can be
enabled explicitly for supported service dates; the default remains same-day.

## Synthetic evaluation snapshot

The committed seeded benchmark covers two different **synthetic** regimes, 200
scenarios each. It is a stress/regression suite, not a substitute for historical
railway validation. At the current 55% amber threshold:

| Synthetic regime | Fog Mode Brier (pre-reveal) | Base-rate Brier | Naive binary Brier |
|---|---:|---:|---:|
| `bimodal_jump` | 0.3687 | 0.2500 | 0.5050 |
| `heavy_tail_ood` | 0.1565 | 0.1570 | 0.1950 |

In `bimodal_jump`, Fog Mode warns in the same minute as the naive tracker in 96
of 101 missed scenarios; it warns earlier in 0 scenarios in this run. Its rule recall is
99.0%, precision 77.5%, and it produces 14.5 false alarms per 100 trips. Under
the benchmark's assumed 5:1 cost ratio, its expected cost is 0.170 per trip,
versus 0.210 for the naive tracker. In `heavy_tail_ood`, its expected cost is
0.250 versus 0.220 for the naive tracker, but its pre-reveal Brier score is
slightly worse than the constant base-rate predictor. These mixed outcomes are
reported rather than hidden. All scenario results are generator-specific, not
real-world railway accuracy claims. See `backend/data/backtest_results.json`
for the complete report.

## Architecture

- `backend/risk.py` — Monte Carlo estimate of connection-miss probability.
- `backend/states.py` — SAFE / AT_RISK / LIKELY_MISS classification and
  hysteresis. The current prototype thresholds are 55% and 60%; they are fixed
  product choices, not thresholds validated on a representative railway sample.
- `backend/sim.py` — deterministic, seeded replay of observations and blackouts.
- `backend/backup.py` — estimates and ranks alternative services.
- `backend/handler.py` — API Gateway Lambda handler, DynamoDB persistence,
  scheduled evaluation, and SNS notification.
- `backend/backtest.py` — seeded synthetic evaluation against a simple tracker.
- `frontend/index.html` and `frontend/app.js` — replay dashboard plus
  AWS-backed trip/observation UI.
- `template.yaml` — SAM resources for Lambda, API Gateway, DynamoDB, SNS, and
  EventBridge Scheduler with retry/dead-letter configuration.

## Model and evaluation limitations

The current clear-weather model uses September 2024 Indian Railways delay logs
from the RSTGCN dataset. The runtime loads fitted leg-1 drift, diffusion and
stall parameters from `backend/data/calibrated_priors_sep2024.json`. For trips
transferring at Kanpur Central (CNB), it also samples the connecting train's
departure delay from a training-only empirical distribution, stratified into
four-hour scheduled-departure buckets (101 quantiles per bucket). The raw CSVs
are not bundled. To reproduce the calibration from the original dataset archive,
run this from the project root (routes CSV first, delay CSV second):

```bash
python backend/calibrate.py \
  /path/to/train_routes_Sep2024.csv \
  /path/to/train_routes_delays_Sep2024.csv
```

The script writes `backend/data/calibrated_priors_sep2024.json` by default.

The CNB leg-2 prior is station-specific and is applied only when the trip's
transfer station is `CNB` or `Kanpur Central`. It represents an unconditional
historical departure-delay prior for that scheduled time window, not a
train-specific live estimate. When no empirical prior is available, the model
falls back to its Gaussian leg-2 residual. September 2024 is non-winter data,
so visibility-dependent winter-fog multipliers remain uncalibrated heuristics.

### Real-data temporal holdout (CNB)

The current calibration uses dates through **2024-09-20** for fitting and
**2024-09-21 through 2024-09-30** for holdout evaluation. The holdout builder
forms 8,062 possible connection pairs and evaluates a seeded sample of 1,500
across all 10 holdout dates. Leg 1 uses its previous-stop departure delay as
the last observation. The connecting train's holdout delay is used only for
the outcome; its forecast distribution comes exclusively from training-period
CNB departures.

| Holdout metric | Fitted leg-1 model, `d2=0` | Fitted leg-1 + empirical leg-2 | Naive binary tracker |
|---|---:|---:|---:|
| Brier score | 0.2182 | **0.1310** | 0.2027 |
| Log loss | 1.4752 | **0.4218** | 2.7999 |
| ECE | 0.2606 | **0.1315** | 0.2027 |
| Brier skill vs. holdout base rate | -0.255 | **+0.247** | -0.166 |

On these same 1,500 connection cases, the empirical leg-2 model reduces Brier
score by **0.0729 (35.37%)** versus the naive binary tracker. This is a useful
within-dataset result, not independent national validation: multiple
connection pairs can share the same train and date, only one transfer station
is evaluated, and no winter-fog holdout is available. The comparison must not
be presented as 1,500 independent train journeys.

The synthetic backtest disables UI-only backup ranking and sensitivity/slack
diagnostics while scoring, but keeps the same 500 Monte Carlo draws, scenario
seeds, thresholds, and central probability calculation. This makes
`make backtest` practical to run without changing its scoring method. The
reported metrics remain synthetic simulation results. The Monte Carlo interval
measures finite-sample simulation error only; it does not include model
misspecification or calibration error.

Before public or production use, add authentication/authorization, stronger
rate limits and abuse controls, per-passenger alert subscriptions, real railway
timetable/position feeds, service-date and overnight handling, representative
calibration data, robust notification retry/outbox handling, and operational
monitoring. Restrict CORS to the actual frontend origin.

## Developer checks

From the project root:

```bash
make check
make backtest
```

`make check` runs the Python regression suite, compiles Python modules, checks
JavaScript syntax, and parses all bundled JSON fixtures. It does not need AWS
credentials. `sam validate --lint` and a deployment smoke test should also be
run in an AWS/SAM-enabled environment before submission.

## Next engineering recommendations

See [`RECOMMENDATIONS.md`](RECOMMENDATIONS.md) for the prioritized next steps, acceptance criteria, and remaining limitations. The highest priorities are aligning the calibration and runtime prediction horizons, making outbox acknowledgements conditional on an immutable alert ID, regenerating calibration artifacts after model changes, and validating route-compatible connections.

## Outbox & horizon semantics (v6)

- **At-least-once SNS alerts with `pending_alert_id`:** state transitions commit `pending_alert=True`, `pending_alert_id`, `pending_alert_state`, and `pending_alert_created_at_ms` atomically in DynamoDB. Acknowledgements clear the outbox only with `ConditionExpression=Attr("pending_alert_id").eq(alert_id)` so a delayed older publisher cannot clear a newer pending alert. Notifications include `[alert_id=...]` for deduplication.
- **Horizon semantics:** fitted drift/diffusion priors in `backend/calibrate.py` come from scheduled stop-to-stop segment durations (`dt`), while runtime applies them over wall-clock observation age (`stale`). `components.horizon_extrapolated` flags `stale > 60 min`.
- **Automated metric sync:** `make check` now runs `scripts/check_metrics.py` to verify `README.md` matches `backend/data/calibrated_priors_sep2024.json`.
