# Fog Mode Architecture

Fog Mode estimates the probability of missing a connecting train during Indian Railways winter fog, when live tracking feeds stall or go silent.

## 1. System Architecture

```mermaid
flowchart LR
    subgraph Client["1. Client & Static Hosting"]
        direction TB
        User["Passenger Browser"]
        Pages["GitHub Pages (frontend/)<br/>index.html · app.js<br/>10,758-station autocomplete"]
        User -->|"Opens web app"| Pages
    end

    subgraph API["2. API Layer (AWS)"]
        APIGW["Amazon API Gateway (HTTP API)<br/>HTTPS · CORS locked to GitHub Pages"]
    end

    subgraph Compute["3. Serverless Compute (ap-southeast-2)"]
        direction TB
        Lambda["AWS Lambda<br/>Python 3.12 · 512 MB · 20s timeout"]
        Modules["Core Modules<br/>• handler.py — routes & outbox<br/>• risk.py — Monte Carlo model<br/>• states.py — SAFE/AMBER/RED<br/>• backup.py — hub-specific ranker<br/>• fog.py — 10-min weather cache<br/>• sim.py — blackout replay"]
        Data["Bundled Data (~2.7 MB)<br/>• 5,975 stations (4h IST buckets)<br/>• 6,307 flat winter priors<br/>• 3,271 backup pairs (95 hubs)"]
        Lambda --- Modules
        Lambda --- Data
    end

    subgraph External["4. Storage, Live Weather & Monitoring"]
        direction TB
        DDB_T[("DynamoDB: Trips<br/>Route, state & alert outbox")]
        DDB_P[("DynamoDB: Pings<br/>Delay & visibility history")]
        Meteo["Open-Meteo API<br/>Live fog & visibility (no key)"]
        SNS["Amazon SNS<br/>Optional AMBER/RED alerts"]
        CW["Amazon CloudWatch<br/>Lambda error alarm"]
    end

    Pages -->|"POST /trip, /ping, /replay<br/>GET /trip/{id}, /weather, /stations"| APIGW
    APIGW -->|"Invokes Lambda proxy"| Lambda
    Lambda -->|"Read/write trip state<br/>(conditional writes)"| DDB_T
    Lambda -->|"Store/query pings"| DDB_P
    Lambda -->|"Fetch current visibility<br/>(cached 10 min)"| Meteo
    Lambda -.->|"Publish upward transitions<br/>(when EnableAlerts=true)"| SNS
    Lambda -.->|"Emit error metrics"| CW
```

## 2. How a Connection Check Flows End-to-End

```mermaid
sequenceDiagram
    actor U as Passenger
    participant F as GitHub Pages UI
    participant G as API Gateway
    participant L as AWS Lambda
    participant W as Open-Meteo API
    participant D as DynamoDB
    participant S as SNS (optional)

    U->>F: 1. Pick route, times & platforms
    F->>G: POST /trip
    G->>L: Route request
    L->>D: Save trip in Trips table
    L-->>F: Return trip_id

    U->>F: 2. Click "Fetch Live Fog"
    F->>G: GET /weather?station=CODE
    G->>L: Check 10-min in-memory cache
    alt Cache miss
        L->>W: Fetch current visibility (km), temp & RH
        W-->>L: Weather JSON
    end
    L-->>F: Visibility & fog classification

    U->>F: 3. Submit delay / blackout observation
    F->>G: POST /ping
    G->>L: Validate input
    L->>D: Save observation in Pings table
    L->>L: Run Monte Carlo p_miss() using station 4h IST prior
    L->>L: Apply hysteresis (AMBER >= 55%, RED >= 60%, HYST = 10%)
    opt Risk is AMBER or RED
        L->>L: Rank top 3 backup trains (hub prior + 6h wrap window)
    end
    L->>D: Conditional update (state + pending_alert)
    opt Upward transition & EnableAlerts=true
        L->>S: Publish alert message
        L->>D: Acknowledge matching alert_id
    end
    L-->>F: Risk %, 95% CI, state & ranked backups
```

## 3. Deployment & CI/CD
- **Backend:** Deployed as Infrastructure-as-Code with **AWS SAM** (`template.yaml`) in `ap-southeast-2` (`fog-mode-dev`).
- **Frontend:** Deployed automatically on push to `main` via **GitHub Actions** (`.github/workflows/pages.yml`) to `https://kunalkumar3008.github.io/fog-mode/`.

## 4. API Endpoints
| Endpoint | Purpose |
|---|---|
| `POST /trip` | Create a two-train connection record |
| `GET /trip/{id}` | Recompute risk from the latest saved observation |
| `POST /ping` | Submit delay/visibility ping (supports `live_fog: true`) |
| `POST /replay` | Return a simulated GPS blackout timeline (`normal` / `chaos`) |
| `GET /weather?station=CODE` | Live fog and visibility via Open-Meteo (10-min cache) |
| `GET /stations?q=TERM` | Search all `10,758` Indian Railways stations |
| `OPTIONS` | CORS preflight scoped to `AllowedOrigin` |

## 5. Bundled Data Sources (`backend/data/`)
| File | Size / Scope | Source |
|---|---|---|
| `pan_india_priors.json` | `6,307` stations (`1,640,071` rows, 73 days) | `pjay-in/indian-railways-delays` (Hugging Face, winter 2025–26) |
| `pan_india_tod_priors.json` | `5,975` stations, `23,631` 4-hour IST buckets | `pjay-in/indian-railways-delays` |
| `pan_india_backups.json` | `3,271` hub-to-hub pairs across `95` hubs | `datameet/railways` (`schedules.json`, historical snapshot) |
| `stations_india.json` | `10,758` stations (`8,697` with coordinates) | `IamYVJ/Indian_Railway_Stations_JSON` + `datameet/railways` |
| `calibrated_priors_sep2024.json` | CNB holdout leg-2 delay prior | Benchmark calibration |

## 6. Known Prototype Limitations
- Live train GPS feeds are not integrated; train observations are manual or simulated replay (fog/visibility is live via Open-Meteo).
- Delay drift and stall parameters use a single global fit rather than per-corridor models.
- Backup timetables come from a historical DataMeet snapshot covering `95` major hubs within a 6-hour post-arrival window.
