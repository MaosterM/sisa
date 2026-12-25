# Sisa

**Sisa** is a multi-outlet demand forecasting and Newsvendor prep-planning platform built for Malaysian F&B chains (5–50 outlets: kopitiams, cafés, and bakeries). It ingests POS webhook sales and historical CSV exports, engineers leakage-free Malaysian calendar/climate features in Polars, generates hourly quantile forecasts (`P10`, `P50`, `P90`), converts them into kitchen prep quantities via Newsvendor critical ratios (`CR = Cu / (Cu + Co)`), and serves tablet-first prep lists offline-ready by **04:00 MYT**.

All operational schedules and business-day cutoffs use `Asia/Kuala_Lumpur` (**MYT**, UTC+8, zero DST), and all financial metrics use Malaysian Ringgit (**MYR / RM**).

---

## Service Level Targets & Constraints

| Dimension | Target | Operational Window / Notes |
|---|---|---|
| **Nightly Forecast SLA** | **100% chains ready by 04:00 MYT** | Batch window `00:30–04:00 MYT` (60 min ahead of `05:00 MYT` opening); 3-tier stale-forecast fallback if missed |
| **`/today` API Latency** | **p95 < 300 ms** (`p99 < 600 ms`) | `GET /v1/prep/today` over `05:00–23:00 MYT` via Redis pre-warm + singleflight cache |
| **Service Availability** | **99.5% uptime** (`05:00–23:00 MYT`) | Zero-downtime blue-green API cutover & instant rollback (`infra/deploy/blue_green.py`) |
| **Multi-Tenant Isolation** | **Strict `chain_id` scoping** | HS256 JWT + `HttpOnly` refresh rotation + double-submit CSRF + per-chain HMAC webhooks |
| **Launch Budget Target** | **< USD 100/month** (`~$88/mo`) | Single-region Singapore (`MongoDB Atlas M10` + `CPX22` + `Cloudflare Pages/R2`) |

---

## System Architecture

```mermaid
flowchart LR
    %% Clients & External Inputs
    POS["POS Webhooks<br/>StoreHub / FeedMe / Qashier / Loyverse"]
    Browser["Kitchen Tablet & HQ Browser<br/>React 19 PWA (/web + Service Worker)"]

    %% Edge & Routing
    NginxWeb["Nginx Web Proxy (:4173)<br/>Static SPA + /v1 & /healthz Proxy"]
    NginxBG["Nginx Blue-Green Router (:8080)<br/>Directory-Mounted active.conf"]

    %% Compute Services
    API["FastAPI Service (:8000)<br/>api-blue / api-green<br/>Auth, RBAC, /v1/*, /healthz, /metrics"]
    Worker["ARQ Async Worker (:9101)<br/>Nightly Infer, Backtest, Recompute, DLQ"]
    MLMod["Shared Feature & ML Packages<br/>sisa_features (Polars + Pandera)<br/>sisa_ml (SeasonalNaive, AutoETS, LightGBM)"]

    %% Data & Registry Stores
    Mongo[("MongoDB 7 (:27017)<br/>sales TS, outlets, items, forecasts,<br/>prep_tasks, waste_logs, model_versions,<br/>users, refresh_tokens, webhook_credentials")]
    Redis[("Redis 7 (:6379)<br/>Day-1 Cache, Singleflight Locks,<br/>prep_state Hash, ARQ Broker, Rate Limits")]
    MLflow[("MLflow Tracking (:5000)<br/>Champion / Challenger Registry")]

    %% Observability Stack
    OTel["OTel Collector (:4317 / :4318 / :8889)<br/>OTLP Traces & Metrics"]
    Prom["Prometheus (:9090)<br/>Scrape + Alert Rules (sisa-alerts.yml)"]
    Graf["Grafana (:3000)<br/>4 Provisioned Dashboards & Unified Alerts"]

    %% Traffic & Ingestion Flows
    POS -->|"POST /v1/ingest/pos-webhook<br/>(X-Sisa-Key-Id + HMAC-SHA256)"| API
    Browser -->|"HTTPS / HTTP"| NginxWeb
    NginxWeb -->|"Proxy /v1/* & /healthz"| API
    Browser -.->|"Blue-Green Cutover / Verify"| NginxBG
    NginxBG -->|"active.conf -> api-blue | api-green"| API

    %% API & Worker Data Flows
    API <-->|"Read Cache / Locks / Rate Limit"| Redis
    API <-->|"Tenant-Scoped CRUD & Auth"| Mongo
    API -.->|"Enqueue Backtest / Recompute"| Redis
    Redis -.->|"ARQ Job Dispatch & DLQ"| Worker
    Worker -->|"Uses"| MLMod
    API -->|"Sync /backtest & /infer"| MLMod
    Worker <-->|"90d Sales Read / Forecasts Upsert"| Mongo
    Worker <-->|"Pre-Warm Day-1 Cache & fc_ver"| Redis
    MLMod <-->|"Log & Load Champion Bundles"| MLflow

    %% Observability Flows
    API -->|"OTLP HTTP (:4318)"| OTel
    Worker -->|"OTLP HTTP (:4318)"| OTel
    Prom -->|"Scrape /metrics (:8000 / :9101)"| API
    Prom -->|"Scrape :9101/metrics"| Worker
    Prom -->|"Scrape :8889"| OTel
    Graf -->|"PromQL Queries"| Prom
```

---

## Frontend Routes & Role Access (`/web`)

| Route | Access | Purpose |
|---|---|---|
| `/` | Public | Landing page with live `/v1/public/sample-forecast` `visx` quantile fan chart |
| `/how-it-works` | Public | Plain-language model card backed by `/v1/public/model-card` |
| `/pricing` | Public | Per-outlet MYR tier overview |
| `/login` | Public | Email/password login (plus `APP_ENV != "production"` quick-login demo accounts) |
| `/onboarding` | `hq_ops`, `ds_admin` | POS webhook verification + 90-day CSV upload with interactive column mapping & `DataQualityReport` |
| `/today` | `supervisor`, `hq_ops` | Tablet-first prep checklist grouped by station & hour (`>= 44x44 px` tap targets, offline Service Worker + `IndexedDB` queue) |
| `/forecasts` | `hq_ops`, `ds_admin` | Outlet × item × 7-day horizon `P10–P90` quantile fan chart vs last week actuals |
| `/waste` | `supervisor`, `hq_ops` | 10-second waste entry form + weekly `kg` and `MYR` loss analytics (queues offline) |
| `/model-lab` | `hq_ops` (read), `ds_admin` | Rolling-origin backtest comparison (`SeasonalNaive`, `AutoETS`, `LightGBM`), drift charts, and 5-gate champion promotion |
| `/settings` | `hq_ops`, `ds_admin` | Outlets, SKUs, MYR unit economics (`Cu`/`Co`/`CR`), and POS aliases |
| `/users` | `ds_admin` | Chain-scoped user directory & role/outlet assignment (Malaysia PDPA PII isolation) |

---

## Quickstart (Full Local Docker Compose Stack)

The local Docker Compose stack boots MongoDB 7, Redis 7, MLflow, a one-shot `bootstrap` container (730-day Malaysian synthetic seed + backtest + training), FastAPI (`api`), ARQ (`worker`), Nginx + React SPA (`web`), OpenTelemetry Collector (`otel-collector`), Prometheus (`prometheus`), and Grafana (`grafana`).

```bash
# 1. Start the full stack (using non-secret dev placeholders from .env.example)
docker compose --env-file .env.example up --build -d

# 2. Check container status and API health
docker compose --env-file .env.example ps
curl -s http://127.0.0.1:8000/healthz
```

> **Windows Sandbox Note**: If `~/.docker/config.json` has restricted ACLs in your Windows environment, set `$env:DOCKER_CONFIG = "$env:TEMP\sisa-docker-cfg"` before running `docker compose`.

### Service Endpoints

| Service | Local URL | Purpose |
|---|---|---|
| **Web SPA (`/web`)** | `http://127.0.0.1:4173` | React 19 PWA + Nginx `/v1/` & `/healthz` reverse proxy |
| **FastAPI (`/api`)** | `http://127.0.0.1:8000` | REST API, `/healthz` (with `X-Sisa-Release-Color` header), and `/metrics` |
| **Worker Metrics** | `http://127.0.0.1:9101/metrics` | ARQ worker Prometheus metrics (`sisa_job_duration_seconds`, `sisa_job_runs_total`) |
| **MLflow** | `http://127.0.0.1:5000` | Experiment tracking & model artifact registry |
| **Prometheus** | `http://127.0.0.1:9090` | Time-series scraping & alert evaluation (`infra/observability/alerts/sisa-alerts.yml`) |
| **Grafana** | `http://127.0.0.1:3000` | Provisioned dashboards (`sisa-api-latency`, `sisa-job-duration`, `sisa-forecast-bias`, `sisa-feature-drift-psi`) |
| **OTel Collector** | `127.0.0.1:4317` (gRPC) / `:4318` (HTTP) / `:8889` | OTLP receiver & Prometheus metrics exporter |

---

## Development, Testing & CI Backtest Gate

### ML (`ml/sisa_features` & `ml/sisa_ml`)

```bash
# Lint, format, and strict typecheck
ruff check --config ml/pyproject.toml ml
ruff format --check --config ml/pyproject.toml ml
mypy --config-file ml/pyproject.toml ml/sisa_features ml/sisa_ml

# Unit, Pandera boundary, Hypothesis property, observability & CI gate tests
pytest -c ml/pyproject.toml ml/tests

# CI backtest regression gate (fails build if LightGBM WAPE worsens > +2.0 pp vs ml/benchmarks/champion_baseline.json)
python -m sisa_ml.backtest.ci_gate
```

### API & Worker (`api/`)

```bash
ruff check --config api/pyproject.toml api
ruff format --check --config api/pyproject.toml api
mypy --config-file api/pyproject.toml api/app
pytest -c api/pyproject.toml api/tests
```

### Frontend (`web/`)

```bash
cd web
npm ci
npm run typecheck
npm run test          # Vitest component & offline storage/RBAC suite
npm run build
npm run test:e2e      # Offline Playwright E2E suite (incl. Onboarding -> Today flow)

# Live Playwright E2E against running Docker Compose stack (http://127.0.0.1:4173)
LIVE_BASE_URL=http://127.0.0.1:4173 npx playwright test -c playwright.live.config.ts
```

### Full-Stack Infrastructure E2E (`infra/e2e/`)

```bash
# Requires Docker Compose stack up on :8000 / :4173 / :27017 / :6379 / :5000
pytest -c infra/e2e/pyproject.toml infra/e2e/tests -v
```

---

## Observability & Alerting

- **Tracing (`OpenTelemetry`)**: `api` (`OTEL_SERVICE_NAME=sisa-api`) and `worker` (`OTEL_SERVICE_NAME=sisa-worker`) plus `sisa_ml` emit spans (`sisa.api.http`, `sisa.worker.infer_chain_forecasts`, `sisa.ml.infer_chain_forecasts`) over OTLP HTTP to `http://otel-collector:4318/v1/traces` using low-cardinality route templates and zero PII.
- **Prometheus Metrics (`/metrics` on API `:8000` & Worker `:9101`)**:
  - API & Job SLOs: `sisa_api_requests_total`, `sisa_api_request_duration_seconds`, `sisa_job_runs_total`, `sisa_job_duration_seconds`, `sisa_nightly_forecast_failures_total`, `sisa_nightly_forecast_last_success_timestamp_seconds`, `sisa_build_info{service, color, version}`.
  - ML Quality & Drift: `sisa_forecast_bias_by_outlet`, `sisa_forecast_wape_by_outlet`, `sisa_feature_drift_psi`, `sisa_model_drift_psi`.
- **Provisioned Grafana Dashboards** (`infra/observability/grafana/dashboards/`):
  - `sisa-api-latency` (`api-latency.json`) — p50/p95/p99 latency vs `300 ms` NFR-2 line, RPS, 5xx ratio
  - `sisa-job-duration` (`job-duration.json`) — ARQ job durations, completion/failure bars, time since last nightly success
  - `sisa-forecast-bias` (`forecast-bias-by-outlet.json`) — signed outlet bias (`±3%` bounds) and outlet WAPE
  - `sisa-feature-drift-psi` (`feature-drift-psi.json`) — feature PSI (`> 0.25` alert threshold) and fold PSI
- **Runbook-Linked Alerts** (`infra/observability/alerts/sisa-alerts.yml` & `infra/observability/grafana/provisioning/alerting/alerts.yml`): `NightlyForecastFailed`, `NightlyForecastSlaMissed`, `HighApiP95Latency`, `ForecastBiasOutOfBounds`, and `FeatureDriftPsiHigh` all link directly to [`docs/runbooks/nightly-forecast-failed.md`](docs/runbooks/nightly-forecast-failed.md).

---

## Blue-Green API Deployment & Instant Rollback

`docker-compose.bluegreen.yml` adds `api-blue`, `api-green`, and `api-router` (`nginx:1.27-alpine` on port `8080`), mounting the `./infra/nginx/upstreams/` directory so atomic updates to `active.conf` survive `nginx -s reload` cleanly.

```bash
# 1. Start the base + blue-green stack
docker compose -f docker-compose.yml -f docker-compose.bluegreen.yml --env-file .env.example up --build -d

# 2. Inspect active upstream color, /healthz header, and container status
python infra/deploy/blue_green.py status   # or: bash infra/deploy/blue-green.sh status

# 3. Deploy/switch traffic to green (validates container /healthz, reloads Nginx, verifies X-Sisa-Release-Color & sisa_build_info)
python infra/deploy/blue_green.py deploy green
python infra/deploy/blue_green.py switch green

# 4. Instant rollback to previous color
python infra/deploy/blue_green.py rollback

# 5. Automated end-to-end verification (blue -> green -> blue rollback)
python infra/deploy/blue_green.py verify
```

---

## Documentation Index (`docs/`)

| Document | Description |
|---|---|
| [`docs/01-product-brief.md`](docs/01-product-brief.md) | Phase 1 Product Brief: problem statement, personas, out-of-scope boundaries, riskiest assumptions |
| [`docs/02-system-design.md`](docs/02-system-design.md) | Phase 2 System Design: NFRs, back-of-the-envelope math, MongoDB/Redis/Newsvendor architecture, `ADR-001`–`ADR-003` |
| [`docs/03-frontend-design.md`](docs/03-frontend-design.md) | Phase 3 Frontend Design Plan: visual language, kitchen tablet UX, route wireframes |
| [`docs/04-security-adr.md`](docs/04-security-adr.md) | Phase 5 Security Architecture: JWT/CSRF, HMAC webhooks, RBAC, tenant isolation, PDPA, `ADR-004`–`ADR-012` |
| [`docs/05-adr-log.md`](docs/05-adr-log.md) | Unified ADR Index (`ADR-001`–`ADR-012`) + Phase 6–7 ADRs (`ADR-013`–`ADR-015`) |
| [`docs/06-model-card.md`](docs/06-model-card.md) | Forecasting & Newsvendor Model Card (`sisa_features_v1.3`, `lgbm_q_v2.5.0`, baseline metrics, promotion & CI gates, PSI drift) |
| [`docs/runbooks/nightly-forecast-failed.md`](docs/runbooks/nightly-forecast-failed.md) | On-call Runbook for nightly forecast failures, API p95 latency degradation, and bias/drift breaches |
| [`docs/07-interview-case-study.md`](docs/07-interview-case-study.md) | One-page Data Science & ML Systems interview walkthrough |

---

## Repository Layout

```text
sisa/
├── .github/workflows/                # CI (ml, api, web, compose) & blue-green verify workflow
├── api/                              # FastAPI /v1 REST service, ARQ worker, PyMongo/Redis layers, pytest suite
├── docs/                             # Product brief, system/frontend/security design, ADR log, model card, runbook, case study
├── infra/
│   ├── deploy/                       # blue-green.sh & cross-platform blue_green.py CLI
│   ├── e2e/                          # Full-stack Docker Compose pytest suite (Tiers 1–4 + Phase 5 security)
│   ├── nginx/                        # SPA proxy (web.conf) & directory-mounted blue-green upstreams
│   └── observability/                # OTel collector, Prometheus, promtool-validated alerts, 4 Grafana dashboards
├── ml/
│   ├── benchmarks/                   # Repository-anchored champion_baseline.json for CI WAPE gate
│   ├── sisa_features/                # Pure-Polars 52-feature Malaysian domain pipeline + Pandera contracts
│   ├── sisa_ml/                      # SeasonalNaive, AutoETS, LightGBM quantile, Newsvendor, backtest & ci_gate
│   └── tests/                        # Unit, Pandera boundary, Hypothesis property, observability & CI gate tests
├── web/                              # React 19 + TypeScript + Tailwind v4 + TanStack + visx PWA, Vitest & Playwright
├── docker-compose.yml                # Local full-stack stack (Mongo, Redis, MLflow, Bootstrap, API, Worker, Web, OTel, Prom, Grafana)
└── docker-compose.bluegreen.yml      # Blue-green overlay (api-blue, api-green, api-router, prometheus.bluegreen.yml)
```
