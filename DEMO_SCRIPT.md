# Fog Mode — 2 minute 50 second demo outline

The hackathon requires a recorded demo of less than three minutes. Keep this
recording focused on one journey and show the working interface, not slides.

## 0:00–0:20 — The problem

"A passenger is travelling through Kanpur with a tight train connection. The
first train is delayed, and then its location updates stop. A conventional
tracker can show the last reported delay, but that number gets less useful as
the observation gets older. Fog Mode estimates the chance of missing the
connection and helps the passenger decide what to do next."

## 0:20–0:55 — Create a trip

Show the deployed dashboard with the AWS API connected. Enter origin, transfer,
destination, arrival time, connecting departure and platform numbers. Create
the trip. Point out the returned trip ID.

## 0:55–1:25 — Submit an observation

Submit a delay, visibility and current platform. Show the risk state, miss
probability and its 95% Monte Carlo sampling interval. Explain that the
interval reflects finite simulation sampling error, not guaranteed real-world
accuracy. Show the alternative services returned by the backend.

## 1:25–2:10 — Replay the blackout and recovery of information

Switch to the bundled replay and enable the feed-failure scenario. At 05:00,
the last observation is 20 minutes old and the estimate is about 14.9%. Advance
to 05:20: after 40 minutes without an update, the estimate rises to about
23.4%, but stays SAFE. Explain why: the model now includes the empirical
historical departure-delay distribution for the connecting CNB service, so it
does not assume that the second train leaves exactly on schedule. This avoids
turning every stale observation into an alarm. Then switch to the normal-feed
replay: at 05:05 a fresh report shows a 45-minute delay and the model moves to
LIKELY_MISS (about 77.1%). The simple tracker also flags the connection at that
point; do not claim an earlier warning in this fixture.

Point out the displayed leg-2 departure prior (four-hour time bucket: median
about 6 minutes and P90 about 64 minutes for the 04:00–07:59 window). Be
accurate: these are historical clear-weather CNB statistics from September
2024; the winter fog multiplier and the replay timetable are still illustrative.

## 2:10–2:35 — Show the AWS architecture

Briefly show the SAM template: API Gateway routes to Lambda; trips and pings
are persisted in DynamoDB; EventBridge re-evaluates trips; SNS publishes
upward-transition alerts. Show the confirmed SNS subscription only if it has
actually been deployed and verified.

## 2:35–2:50 — Close honestly

"The prototype demonstrates probabilistic connection-risk estimation when
observations go stale. The clear-weather delay priors are calibrated on a
time-separated September 2024 CNB dataset, but the timetable is illustrative,
observations are manually entered, and winter-fog behavior is not yet calibrated.
The next step is real feed integration and winter-season validation."

## Recording checklist

- Record at 1080p if available; keep browser zoom readable.
- Use a deployed API for the trip-entry segment; configure its exact frontend
  origin in the SAM `AllowedOrigin` parameter.
- If demonstrating email, deploy with `EnableAlerts=true`, confirm the SNS
  subscription, and test one upward-transition alert before showing it. Keep
  `EnableAlerts=false` for an unauthenticated public demo that does not need
  email delivery.
- Do not describe bundled replay data as live data.
- Keep the final cut below 3:00, including the opening and closing.
