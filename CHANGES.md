# Improvement pass 13

- Added Wilson 95% intervals for synthetic precision, recall and false alarms
  per 100 trips, including each threshold-sweep point and the separate
  calibration/holdout evaluation. The report now records the calibration
  metrics as well as holdout metrics.
- Extended the report regression test to verify interval bounds contain the
  corresponding point estimates. Documented that these intervals cover
  scenario-sampling uncertainty only, not model or real-world uncertainty.

# Improvement pass 12

- Added `backend/requirements.txt` so SAM packages boto3 with the Lambda rather
  than depending on the SDK version bundled with the runtime.
- Updated `requirements-dev.txt` to include backend runtime dependencies, so a
  fresh developer install can import and test the handler consistently.
- Added a static packaging check and documented the dependency behavior.

# Improvement pass 11

- Added an application-level expiry check for the latest ping, matching the
  existing trip expiry guard. DynamoDB TTL deletion is asynchronous, so an
  expired ping can remain queryable after its TTL; it is now ignored before
  model evaluation and notification. Added a regression test.
- Made `AlertEmail` optional for the default alerts-off deployment by using a
  reserved `.invalid` default address. A real recipient is required only when
  operators explicitly enable SNS email alerts. Updated the SAM structural
  checker and deployment documentation.

# Improvement pass 10

- Fixed backup ranking for a candidate that departs after the current time but
  before the first train's scheduled arrival. Such a candidate is now skipped
  before the probability model is called, rather than causing an invalid
  same-day connection error. Added a regression test.
- Stress-tested stale-age behavior across ten representative trip profiles.
  Nine profiles were monotonic over the sampled ages; one near-certain-miss
  profile showed a small probability reduction as uncertainty widened. A
  100,000-sample check confirmed the effect is real but very small (about
  0.15 percentage point, with risk remaining above 99.7%). The model's
  two-sided uncertainty is retained rather than forcing artificial monotonicity.
- Added a regression guard that this high-risk case remains above 99% as the
  observation ages.

# Improvement pass 9

- Aligned the synthetic backtest generator with the model/API input contract:
  bounded negative jitter is now clamped at zero rather than emitting an
  impossible negative train delay. The rule lives in a small import-safe helper
  and has a 100-seed regression test.
- Regenerated the seeded 200-scenario report. The selected amber threshold
  remains 55%; the full synthetic set remains 99% recall / 79% precision for
  Fog Mode versus 99% / 81% for the naive baseline. Fog warned earlier in 17
  of 105 synthetic misses (5-minute median lead overall, 6 minutes for
  blackouts of at least 20 minutes), and later in 2.
- The benchmark remains synthetic and does not establish real railway accuracy.

# Improvement pass 8

- Updated the demo script with exact, reproducible replay timestamps and
  probability/state values for the blackout scenario. The script now describes
  the demonstrated benefit as an illustrative early warning, not a generalized
  performance claim.
- Attempted a headless Chromium interaction test with Playwright, but the
  execution environment blocks both localhost and `file://` navigation with
  `ERR_BLOCKED_BY_ADMINISTRATOR`; browser-level verification remains unverified.
- Current test count: 44 passing regression tests; all static checks pass.

# Improvement pass 7

- Aligned the mathematical model's direct-call validation with the API
  contract: timetable minutes must be in the supported same-day range, the
  connecting departure must follow the first arrival, and train delays cannot
  be negative. This prevents local simulation callers from bypassing API
  validation assumptions.
- Added regression tests for invalid model-level times and delays.

# Improvement pass 6

- Added an explicit `EnableAlerts` SAM parameter, defaulting to false, and
  gated both SNS email-subscription creation and message publication so a
  public, unauthenticated hackathon endpoint cannot accidentally send or
  subscribe shared-recipient emails unless the deployer opts in.
- Changed the API CORS default from wildcard to the local development origin;
  deployment instructions now require the exact hosted frontend origin.
- Expanded the template checker to enforce the alert opt-in wiring and safe
  default. Updated deployment and demo instructions accordingly.

# Improvement pass 5

- Enforced trip TTL in `evaluate()` and filtered expired trips from the
  five-minute scheduled sweep, avoiding evaluations/alerts while DynamoDB's
  asynchronous TTL deletion is pending.
- Hardened numeric validation against huge JSON integers and Decimal values;
  platform identifiers are constrained to the supported 1–500 range and
  submitted delays are bounded to seven days to avoid nonsensical/overflowing
  model inputs.
- Corrected live alternative-train filtering to use current IST evaluation time
  rather than the timestamp of a stale observation. Replay continues to use
  deterministic simulated time.
- Replaced discontinuous feed-health steps with a continuous interpolation
  through the existing heuristic anchors (1.0 at 10 min, 0.7 at 30 min, 0.4 at
  60 min). Added a fixed-seed stress test across stale-age boundaries.
- Regenerated both replay fixtures from the canonical simulation engine and
  regenerated the seeded backtest report after the model change.
- Latest local checks: 41 regression tests, Python compilation, JavaScript
  syntax, JSON parsing, SAM-template structural checks, and frontend wiring
  checks pass. AWS SAM CLI/deployment is not available in this environment.

# Improvement pass 4

- Migrated periodic evaluation from the legacy EventBridge scheduled-rule
  trigger to AWS SAM `ScheduleV2` (EventBridge Scheduler), with a five-minute
  cadence, explicit payload, retry policy and generated SQS dead-letter queue.
- Hardened Wilson interval argument validation and recorded benchmark seed and
  sample-count metadata for reproducibility. Added regression coverage.
- Updated the Lambda handler to recognize Scheduler invocations and added a
  regression test for the scheduled sweep event.

# Improvement pass 3

- Fixed the API Gateway CORS configuration by adding the inline OpenAPI
  `DefinitionBody` required by AWS SAM to apply `CorsConfiguration`.
- Aligned the replay chart's amber threshold guide with the calibrated operating
  point (the chart previously still marked 25%). Expanded threshold candidates
  to 50%, 55% and 60%; the synthetic split selected 55%, retaining 98.7%
  holdout recall and improving holdout precision to 81.1%.
- Restricted sample backup recommendations to the supported New Delhi–Kanpur–
  Lucknow corridor, so arbitrary trip entries are not shown misleading sample
  trains. The API now explains why alternatives are unavailable.
- Filtered backup departures using the source observation's local time rather
  than the Lambda host's current wall-clock time.
- Added a 16 KB request-body limit and automated structural checks for key SAM
  template wiring.
- Added regression tests for route scoping, observation-relative alternatives,
  request-size validation, and consistency between the saved calibration report
  and the active threshold. Added static checks for HTML/JavaScript ID wiring,
  chart/model threshold consistency, replay fixtures, and SAM template wiring.

# Improvement pass 2

- Added an AWS-backed trip-entry flow to the dashboard: enter a two-leg
  connection, create it through `POST /trip`, submit a manual observation via
  `POST /ping`, inspect the resulting risk, and refresh with `GET /trip/{id}`.
- Kept the fixed replay as a clearly labelled simulated demonstration; its
  local and AWS API modes remain separate from the manual-observation flow.
- Added a Wilson 95% Monte Carlo sampling interval and sample count to every
  probability estimate; the UI labels it explicitly as sampling error, not a
  model-accuracy guarantee.
- Added Brier score, a base-rate comparator, reliability bins, threshold
  sensitivity, and an interleaved calibration/holdout threshold-selection check
  to the seeded synthetic backtest. Initially set the amber state threshold to 45%; improvement pass 3 supersedes
  this with the expanded 55% synthetic-only calibration operating point.
- Made live Monte Carlo estimates repeatable for the same observation by
  deriving a stable random seed from the trip and observation timestamp. A new
  observation gets a new seed; staleness changes can then be inspected without
  random-run jitter.
- Gave each backup candidate its own child random stream to avoid sharing one
  sample stream across every alternative.
- Added API Gateway base64 JSON-body support and stricter validation for
  timetable day bounds, delay, visibility, identifiers, labels and metadata.
- Preserved source observation time separately from ingestion time, validated
  clock skew and timestamp age, and sorted DynamoDB pings by source time so a
  late-arriving stale update cannot supersede a newer observation.
- Added an optional observation-time field to the live dashboard.
- Removed caller-triggered SNS notifications from the replay endpoint so the
  public demo route cannot be used to repeatedly email the alert subscription.
- Added 48-hour trip TTL and 24-hour ping TTL to limit retention in the demo.
- Added API Gateway route throttling and a configurable CORS origin in the SAM
  template. These are abuse-reduction measures, not a substitute for auth.
- Rebuilt the frontend with safer text rendering for server-provided strings,
  clearer simulated/live labels, accessible status feedback, and separated
  browser logic into `frontend/app.js` for repeatable syntax checks.
- Added a root `Makefile`, `.gitignore`, developer check instructions, a
  deployed-API smoke-test script, and a sub-three-minute demo outline aligned
  with the hackathon submission format.
- Added regression tests for input validation, API Gateway body decoding,
  deterministic Monte Carlo seeds, conditional alert deduplication, and
  DynamoDB scan pagination.

The underlying model assumptions and synthetic timetable are still not
calibrated against real railway data. Deployment, SNS subscription confirmation
and live AWS integration still need to be verified in the user's AWS account.
