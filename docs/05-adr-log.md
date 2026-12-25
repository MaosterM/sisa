# Architecture Decision Record (ADR) Log — Sisa

This log provides a unified index of all Architecture Decision Records across Phases 2–7 of **Sisa**. Detailed trade-off tables for `ADR-001`–`ADR-003` live in [`docs/02-system-design.md`](02-system-design.md#6-architecture-decision-records-adrs--what-id-revisit-at-10) and for `ADR-004`–`ADR-012` in [`docs/04-security-adr.md`](04-security-adr.md#2-architecture-decision-records-adr-004-through-adr-012); Phase 6 and Phase 7 decisions (`ADR-013`–`ADR-015`) are documented in full below.

---

## 1. Master ADR Index (`ADR-001` through `ADR-015`)

| ID | Title | Status | Phase | Authoritative Reference |
|---|---|---|---|---|
| **ADR-001** | MongoDB 7 (Time-Series + Document Model) vs. PostgreSQL + TimescaleDB | Accepted | Phase 2 | [`docs/02-system-design.md`](02-system-design.md#adr-001-mongodb-7-time-series--document-model-vs-postgresql--timescaledb) |
| **ADR-002** | One Global LightGBM Quantile Model vs. Per-Series Statistical Models | Accepted | Phase 2 | [`docs/02-system-design.md`](02-system-design.md#adr-002-one-global-lightgbm-quantile-model-vs-per-series-statistical-models) |
| **ADR-003** | ARQ (`asyncio` + Redis) vs. Celery | Accepted | Phase 2 | [`docs/02-system-design.md`](02-system-design.md#adr-003-arq-asyncio--redis-vs-celery) |
| **ADR-004** | Short-Lived HS256 JWT Access Tokens + Opaque Refresh Token Rotation vs. Redis-Backed Server Sessions | Accepted | Phase 5 | [`docs/04-security-adr.md`](04-security-adr.md#adr-004-short-lived-hs256-jwt-access-tokens--opaque-refresh-token-rotation-vs-redis-backed-server-sessions) |
| **ADR-005** | Browser Token Storage (`HttpOnly` Refresh Cookie + Double-Submit CSRF + In-Memory `accessToken`) vs. `localStorage`/`sessionStorage` | Accepted | Phase 5 | [`docs/04-security-adr.md`](04-security-adr.md#adr-005-browser-token-storage-httponly-refresh-cookie--double-submit-csrf--in-memory-accesstoken-vs-localstoragesessionstorage) |
| **ADR-006** | Per-Chain POS Webhook Machine Authentication (`X-Sisa-Key-Id` + HMAC-SHA256) vs. Shared Secret / Untrusted Path or Header `chainId` | Accepted | Phase 5 | [`docs/04-security-adr.md`](04-security-adr.md#adr-006-per-chain-pos-webhook-machine-authentication-x-sisa-key-id--hmac-sha256-vs-shared-secret--untrusted-path-or-header-chainid) |
| **ADR-007** | Canonical Role-Based Access Control (`hq_ops`, `supervisor`, `ds_admin`) with Outlet-Scoped Supervisor Guard | Accepted | Phase 5 | [`docs/04-security-adr.md`](04-security-adr.md#adr-007-canonical-role-based-access-control-hq_ops-supervisor-ds_admin-with-outlet-scoped-supervisor-guard) |
| **ADR-008** | Strict `chain_id` Multi-Tenant Isolation & `404` Cross-Tenant Non-Disclosure | Accepted | Phase 5 | [`docs/04-security-adr.md`](04-security-adr.md#adr-008-strict-chain_id-multi-tenant-isolation--404-cross-tenant-non-disclosure) |
| **ADR-009** | Redis-Backed Ingestion Rate Limiting (`429` + `Retry-After`) | Accepted | Phase 5 | [`docs/04-security-adr.md`](04-security-adr.md#adr-009-redis-backed-ingestion-rate-limiting-429--retry-after) |
| **ADR-010** | Secret Hygiene & `APP_ENV=production` Fail-Fast Startup Guard | Accepted | Phase 5 | [`docs/04-security-adr.md`](04-security-adr.md#adr-010-secret-hygiene--app_envproduction-fail-fast-startup-guard) |
| **ADR-011** | Shared-Tablet Offline Security, Cache Wipe & Queued Mutation Re-Auth | Accepted | Phase 5 | [`docs/04-security-adr.md`](04-security-adr.md#adr-011-shared-tablet-offline-security-cache-wipe--queued-mutation-re-auth) |
| **ADR-012** | Malaysia PDPA Staff-Name Minimization & Role-Gated PII Access | Accepted | Phase 5 | [`docs/04-security-adr.md`](04-security-adr.md#adr-012-malaysia-pdpa-staff-name-minimization--role-gated-pii-access) |
| **ADR-013** | Pandera Boundary Contracts + Hypothesis Property Tests + CI Backtest Gate (`<= +2.0 pp` WAPE) | Accepted | Phase 6 | [Section 2 (`ADR-013`)](#adr-013-pandera-boundary-contracts--hypothesis-property-tests--ci-backtest-gate--20-pp-wape) |
| **ADR-014** | OpenTelemetry Tracing + Prometheus Metrics + Provisioned Grafana Dashboards & Runbook-Linked Alerts | Accepted | Phase 7 | [Section 2 (`ADR-014`)](#adr-014-opentelemetry-tracing--prometheus-metrics--provisioned-grafana-dashboards--runbook-linked-alerts) |
| **ADR-015** | Blue-Green API Deployment via Directory-Mounted Nginx Upstream Reload & Instant Rollback | Accepted | Phase 7 | [Section 2 (`ADR-015`)](#adr-015-blue-green-api-deployment-via-directory-mounted-nginx-upstream-reload--instant-rollback) |

---

## 2. Phase 6–7 Architecture Decision Records (`ADR-013` through `ADR-015`)

### ADR-013: Pandera Boundary Contracts + Hypothesis Property Tests + CI Backtest Gate (`<= +2.0 pp` WAPE)

- **Status**: Accepted
- **Context**: `sisa_features` and `sisa_ml` process Polars and Pandas DataFrames across MongoDB extraction (`api/app/services/ml_pipeline.py`), synthetic generation, feature engineering (`52` columns), model training/inference (`LightGBM`, `SeasonalNaive`, `AutoETS`), and multi-fold backtesting. Silent schema drift (wrong UTC timezone, `NaN`/`Inf` demand, crossed quantiles `P10 > P50`, or subtle feature leakage across `cutoff_ts`) can degrade forecast quality without raising runtime exceptions.
- **Decision**:
  1. **Pandera at Every DataFrame Boundary**: Define typed `pandera.polars` and `pandera.pandas` schemas in `ml/sisa_features/contracts.py` (`validate_sales_input`, `validate_sales_hourly`, `validate_outlets_input`, `validate_outlets_normalized`, `validate_items_input`, `validate_items_normalized`, `validate_weather_input`, `validate_feature_frame_pandera`, `validate_lgbm_matrix`) and `ml/sisa_ml/contracts.py` (`validate_forecast_output`, `validate_backtest_eval_frame`), enforced in `sisa_features`, `sisa_ml`, and `api/app/services/ml_pipeline.py`.
  2. **Hypothesis Property-Based Invariants (`ml/tests/test_features_property.py`)**: Verify algebraic/domain invariants over randomized inputs: Johor Jan/Feb 2025 weekend/school-group transitions, cyclical trigonometry (`sin^2 + cos^2 == 1`), astronomical *Maghrib* bounds (`17:30–20:00 MYT`), disjoint Ramadan hour flags, void clamping to `>= 0`, future-sales mutation invariance (`ts >= obs_end_utc` causes zero change), and strict training/serving feature parity.
  3. **Repository-Anchored CI Backtest Gate (`ml/benchmarks/champion_baseline.json` + `ml/sisa_ml/backtest/ci_gate.py`)**: Store deterministic champion metrics (`champion_wape = 0.209365`, `max_wape_regression_pp = 0.02`) in the repo and execute `python -m sisa_ml.backtest.ci_gate` on every CI run (`.github/workflows/ci.yml`), failing the build with exit code `1` whenever candidate `WAPE - baseline_wape > +0.02` (`+2.0 pp`).
- **Alternatives Considered**:
  - *Ad-hoc `assert` helpers only*: Already caught column presence in `schema.py`, but lacked declarative dtype/domain bounds, unique-key checks, and Pandas `CategoricalDtype` validation at the LightGBM boundary.
  - *Fetching the baseline from a live MLflow server in CI*: Introduces external network state and nondeterminism into GitHub Actions `ml` unit jobs; storing `champion_baseline.json` in Git keeps CI deterministic and offline-reproducible.
- **Consequences**:
  - *Pros*: Corrupt DataFrames fail immediately with `SchemaError` at the boundary; causal leakage and quantile crossing are caught automatically before merge; model regressions `> +2.0 pp` WAPE block CI.
  - *Cons*: Adding or renaming a feature column requires bumping `FEATURE_SCHEMA_VERSION` and updating both `schema.py`/`contracts.py` and `champion_baseline.json`.
- **Reversal Trigger**: When production datasets reach multi-million-row daily batches where eager Pandera checks on intermediate frames add measurable CPU overhead, keep Pandera on ingress/egress boundaries and sample intermediate frames.

---

### ADR-014: OpenTelemetry Tracing + Prometheus Metrics + Provisioned Grafana Dashboards & Runbook-Linked Alerts

- **Status**: Accepted
- **Context**: Sisa enforces strict operational SLAs (`04:00 MYT` nightly completion, `/today` `p95 < 300 ms` NFR-2) and ML health bounds (`|Bias| <= 3%`, `PSI < 0.25`). Without end-to-end tracing and metric scraping across FastAPI, the ARQ worker, and `sisa_ml`, diagnosing latency spikes, stalled jobs, or outlet-specific forecast drift requires inspecting raw container logs.
- **Decision**:
  1. **Unified Instrumentation (`api/app/core/observability.py` + `ml/sisa_ml/observability.py`)**: Instrument HTTP routes with OpenTelemetry (`OTel` HTTP spans using low-cardinality matched route templates `request.scope["route"].path` and zero PII) and Prometheus counters/histograms (`sisa_api_requests_total`, `sisa_api_request_duration_seconds` exposed at `GET /metrics`). Instrument ARQ tasks (`sisa_job_runs_total`, `sisa_job_duration_seconds`, `sisa_nightly_forecast_failures_total`, `sisa_nightly_forecast_last_success_timestamp_seconds` on worker `:9101/metrics`) and `sisa_ml` gauges (`sisa_forecast_bias_by_outlet`, `sisa_forecast_wape_by_outlet`, `sisa_feature_drift_psi`, `sisa_model_drift_psi`).
  2. **MongoDB Startup Metric Hydration**: On API and worker startup, `hydrate_ml_metrics_from_db()` populates ML accuracy/drift and last-success gauges from `model_versions` and `job_runs` so dashboards show current model state immediately after container restarts or one-shot `bootstrap` exit.
  3. **Self-Hosted Observability Compose Stack + Provisioned Artifacts**: Run `otel-collector` (`:4317/:4318/:8889`), `prometheus` (`:9090`), and `grafana` (`:3000`) locally in `docker-compose.yml` with 4 provisioned dashboards (`sisa-api-latency`, `sisa-job-duration`, `sisa-forecast-bias`, `sisa-feature-drift-psi`) and 5 `promtool`-validated alert rules (`infra/observability/alerts/sisa-alerts.yml` + `infra/observability/grafana/provisioning/alerting/alerts.yml`) linking directly to `docs/runbooks/nightly-forecast-failed.md`.
- **Alternatives Considered**:
  - *SaaS-only APM (Datadog / New Relic)*: Violates the `< USD 100/mo` launch budget and prevents zero-account local Docker Compose verification.
  - *Calling `TracerProvider.shutdown()` in FastAPI `lifespan` teardown*: Permanently disables the global OTel provider across repeated in-process `TestClient`/`AsyncClient` test runs; instead, FastAPI teardown calls `flush_telemetry()` (`force_flush`) and only worker exit invokes `shutdown_telemetry()`.
- **Consequences**:
  - *Pros*: Full local observability parity with production; zero PII in trace attributes or Prometheus labels; alerts jump directly to tested triage playbooks.
  - *Cons*: Adds ~250–350 MB container RAM for OTel Collector + Prometheus + Grafana in local Compose (production Hetzner `CPX22` ships OTLP/metrics to Grafana Cloud Free or a dedicated monitoring node to stay within `$88/mo`).
- **Reversal Trigger**: Moving above 50 chains -> forward OTel traces/metrics to Grafana Cloud or a separate observability VM with Prometheus remote-write and tail-based trace sampling.

---

### ADR-015: Blue-Green API Deployment via Directory-Mounted Nginx Upstream Reload & Instant Rollback

- **Status**: Accepted
- **Context**: `NFR-3` requires `99.5%` uptime across `05:00–23:00 MYT`. Rebuilding or restarting a single `api` container in place drops active connections during rollouts and slows rollback if a release introduces a bug or latency regression. At `< USD 100/mo` on Docker Compose, introducing Kubernetes or an external cloud ALB adds unnecessary cost and operational complexity.
- **Decision**:
  1. **Dual Color Services + Nginx Router (`docker-compose.bluegreen.yml`)**: Run `api-blue` (`SISA_RELEASE_COLOR=blue`) and `api-green` (`SISA_RELEASE_COLOR=green`) behind `api-router` (`nginx:1.27-alpine` on `:8080`).
  2. **Directory-Mounted Upstream Include**: Mount `./infra/nginx/upstreams:/etc/nginx/upstreams:ro` (never a single-file bind mount on `active.conf`) and include `/etc/nginx/upstreams/active.conf` inside `infra/nginx/bluegreen.conf`. Rewriting `active.conf` atomically via temp file + `os.replace` followed by `nginx -t && nginx -s reload` prevents stale inode references inside the running Nginx container.
  3. **Verifiable Cutover & One-Command Rollback (`infra/deploy/blue_green.py` / `blue-green.sh`)**: Every `/healthz` response returns header `X-Sisa-Release-Color: <blue|green>` (preserving the strict `HealthResponse` JSON body) and `/metrics` exposes `sisa_build_info{color=...}`. Switching waits for the target container's `/healthz`, reloads Nginx, verifies zero 5xx and matching color headers/metrics, and records the prior color in `.sisa-last-bluegreen-color` for instant `rollback`. `prometheus.bluegreen.yml` scrapes both `api-blue:8000` and `api-green:8000` simultaneously.
- **Alternatives Considered**:
  - *Single-file Docker bind mount on `active.conf`*: Atomically replacing `active.conf` on the host creates a new inode while the container keeps reading the unlinked old inode, silently breaking Nginx reloads.
  - *Cloud Load Balancer / Kubernetes Blue-Green Ingress*: Exceeds the `< USD 100/mo` single-VM budget and cannot be verified self-contained inside local Docker Compose.
- **Consequences**:
  - *Pros*: Zero-downtime API switching and sub-second rollback verified in CI (`.github/workflows/deploy-bluegreen.yml`); works identically on Linux bash and Windows Python 3.12.
  - *Cons*: Requires stateful session/cache parity between `blue` and `green` (already satisfied because JWTs are stateless, refresh tokens live in MongoDB, and caches/rate limits live in Redis 7).
- **Reversal Trigger**: Multi-host horizontal scaling (`> 3` API nodes) -> replace single-VM Nginx router with managed multi-region health-checked load balancing or Traefik/Envoy service discovery.
