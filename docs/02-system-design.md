# Phase 2: System Design — Sisa

**Document Scope**: Authoritative architecture and engineering specification for **Sisa**, a multi-outlet F&B demand forecasting and newsvendor prep-planning platform for Malaysian chains (5–50 outlets: kopitiams, cafés, and bakeries).  
**Conventions**: All operational schedules and cutoffs use `Asia/Kuala_Lumpur` (**MYT**, UTC+8, zero DST). All financial calculations use Malaysian Ringgit (**MYR / RM**). Public `/v1` JSON contracts serialize in `camelCase` via Pydantic v2 to match `/web/src/types/domain.ts`, while internal MongoDB/Polars storage uses `snake_case`.

---

## 1. Functional & Non-Functional Requirements, Target Stack & Constraints

### 1.1 Target Technology Stack

| Layer | Specification | Notes |
|---|---|---|
| **Backend & API** | **Python 3.12**, **FastAPI**, **Pydantic v2**, **`pymongo.AsyncMongoClient`** | PyMongo >= 4.9 native async driver (replaces `Motor`, which MongoDB deprecated in May 2025 with EOL May 2026). |
| **Primary Data Store** | **MongoDB 7** (`sales` as native Time-Series collection with `metaField`; standard collections for `outlets`, `items`, `forecasts`, `prep_tasks`, `waste_logs`, `model_versions`, `ingestion_dedup`, `ingestion_csv_ranges`, `job_runs`, `job_dlq`) | WiredTiger storage engine with `zstd` block compression. |
| **Cache & Task Broker** | **Redis 7** | Hot `/today` and `/forecasts` read cache + singleflight locks + **ARQ** async job broker & DLQ index. |
| **ML & Feature Pipeline** | **`polars`** (+ `pandas` interop where required), **`statsforecast`**, **`LightGBM`**, **`MLflow`**, **`ARQ`** | Pure-Polars shared `sisa_features` package; `ARQ` chosen over Celery (see ADR-003). |
| **Frontend (`/web`)** | **React 19**, **Vite**, **TypeScript**, **Tailwind CSS v4**, **`shadcn/ui`**, **TanStack Router**, **TanStack Query**, **TanStack Table v8 + TanStack Virtual**, **`visx` v4** | Tablet-first `/today` prep execution with Service Worker + `IndexedDB`/`localStorage` offline persistence. |
| **Infra & CI/CD** | **Docker Compose** (local), **GitHub Actions**, **MongoDB Atlas** (`ap-southeast-1` Singapore), **Hetzner Cloud `CPX22`** (`sin` Singapore; or Fly.io `sin` / Render equivalent), **Cloudflare Pages + R2** | Single-region Singapore deployment keeps Malaysia RTT `< 30 ms`. |

### 1.2 Functional Requirements

- **FR-1 (Sales Ingestion)**: Accept real-time POS webhook pushes (`POST /v1/ingest/pos-webhook` for StoreHub, FeedMe, Qashier, Loyverse) and 90-day onboarding CSV uploads (`POST /v1/ingest/csv`), normalizing SKU aliases and `Asia/Kuala_Lumpur` (`MYT`) timestamps, deduplicating retries/voids, and writing hourly buckets into the MongoDB 7 `sales` time-series collection.
- **FR-2 (Shared Leakage-Free Feature Pipeline)**: Compute identical causal features across offline backtesting and nightly inference via a single shared `sisa_features` Polars module (lags, rolling statistics, cyclical hour/day-of-week encodings, Malaysian federal & state public holidays, KPM school holidays, Ramadan demand shifts, and weather forecasts).
- **FR-3 (Quantile Demand Forecasting)**: Train and serve a three-stage model progression (`seasonal_naive` -> `ets` via `statsforecast` -> global `lgbm_quantile` for `P10`, `P50`, `P90`) over a `7-day` (`168-hour`) rolling horizon per `(chain_id, outlet_id, item_id)` tracked in MLflow.
- **FR-4 (Newsvendor Prep Decision Layer)**: Convert `(P10, P50, P90)` forecasts into station-by-hour `recommendedPrepQty` using each item's critical ratio `CR = Cu / (Cu + Co)` computed from HQ-configured `marginCuMyr` and `wasteCostCoMyr`, rounded to kitchen tray/batch sizes.
- **FR-5 (Supervisor `/today` & `/waste` Workflows)**: Serve `GET /v1/prep/today` grouped by station and hour with 1-tap completion (`PATCH /v1/prep/tasks/{taskId}`) and offline Service Worker + `IndexedDB` resilience, alongside a 10-second `POST /v1/waste-logs` flow tracking `kg` and `myrLoss`.
- **FR-6 (HQ Explorer & DS Model Lab)**: Serve `GET /v1/forecasts` and `GET /v1/forecasts/grid` (P10–P90 bands vs prior week), `GET /v1/waste-logs/summary`, `GET/POST/PATCH /v1/outlets` and `/v1/items`, and `/v1/models` rolling-origin backtests (`WAPE`, `Bias`, `Pinball Loss`) with gated champion promotion (`POST /v1/models/{modelVersionId}/promote`).
- **FR-7 (Graceful Stale-Forecast Fallback)**: Automatically serve the most recent prior 7-day forecast covering today (`D+2` from yesterday, or shifted `D+1`) if tonight's batch fails or misses `04:00 MYT`, exposing explicit `isFallback` and `freshness` banner metadata to `/today` and `/forecasts`.

### 1.3 Non-Functional Requirements (Exact Numeric Targets)

| ID | Metric | Exact Target | Measurement & Operational Window |
|---|---|---|---|
| **NFR-1** | **Nightly Forecast SLA** | 100% of active chains persisted in MongoDB + Redis pre-warmed by **04:00 MYT** (`04:00 Asia/Kuala_Lumpur`) | Batch window `00:30–04:00 MYT` (hard deadline `04:00 MYT`, 60 min ahead of `05:00 MYT` kitchen opening). |
| **NFR-2** | **`Today` Page API Latency** | **p95 < 300 ms** (end-to-end Malaysia RTT + API), p99 < 600 ms | Measured on `GET /v1/prep/today` across `05:00–23:00 MYT` (`~5 ms` Redis hit + `< 30 ms` KL–SG RTT). |
| **NFR-3** | **Service Availability** | **99.5% uptime** during **05:00–23:00 MYT** | `18h/day × 30d = 540h/month` -> at most `2.7 hours` (`162 minutes`) unplanned downtime/month; deploys scheduled `23:00–00:30 MYT`. |
| **NFR-4** | **Ingestion Idempotency** | **0 duplicate sales counts** on webhook retries or overlapping CSV uploads | Deterministic idempotency keys via `ingestion_dedup` (`30d` TTL for POS webhooks; `180d` batch hashes) + `ingestion_csv_ranges` (`180d` TTL) and hourly `sales` bucket reconciliation for overlapping 90d CSV backfills. |
| **NFR-5** | **Offline Resilience** | `/today` renders full prep list and queues checkoffs/waste logs offline | Guaranteed on kitchen tablets after first `05:00 MYT` load via Service Worker + `IndexedDB`. |
| **NFR-6** | **Multi-Tenant Isolation** | Strict `chain_id` scoping across DB queries, Redis keys, and ARQ jobs | Zero cross-chain leakage; `chainId` extracted from verified JWT claims. |

### 1.4 Engineering & Launch Infrastructure Constraints (< USD 100/Month)

- **Team & Delivery Window**: **2 developers, 10 weeks** (Weeks 1–2 schema, ingestion & `sisa_features`; Weeks 3–5 ML pipeline, MLflow & Newsvendor `/v1` API; Weeks 6–8 `/web` 9 routes & offline Service Worker; Weeks 9–10 pilot hardening, load tests & CI/CD).
- **Launch Infrastructure Budget**: Strictly **under USD 100/month** hosted in **Singapore (`ap-southeast-1` / `sin`)**:

| Line Item | Provider & Tier | Specs / Role | Monthly Cost (USD) |
|---|---|---|---|
| **Primary Database** | MongoDB Atlas **M10 Dedicated** (`ap-southeast-1`) | 2 vCPU, 2 GB RAM, 10 GB NVMe, WiredTiger `zstd`, automated daily snapshots | **$57.00** |
| **App + Worker + Redis VM** | Hetzner Cloud **CPX22** (`sin`, Singapore) | 2 vCPU, 4 GB RAM, 80 GB NVMe, 0.5–1 TB egress; Docker Compose (FastAPI, ARQ daily worker `< 1.5 GB`, Redis 7 `512 MB`, Caddy TLS) | **$24.00** |
| **Static Frontend & Artifacts** | Cloudflare Pages + Cloudflare R2 | Static React SPA edge CDN (`$0`) + R2 (`~10 GB` MLflow artifacts & CSV archive, zero egress fee) | **$0.50** |
| **CI/CD Pipelines** | GitHub Actions | Lint, `pytest`, `vitest`, `playwright`, container builds (`< 2,000 min/mo`) | **$0.00** |
| **Observability & Probes** | Sentry Developer + Grafana Cloud Free + UptimeRobot | Error tracking (`5k` events/mo), metrics/logs (`50 GB` free), `5-min` `/healthz` probes | **$0.00** |
| **DNS & SLA Watchdog** | Domain DNS + Telegram/Webhook Alerts | Amortized domain (`$14/yr`) + `03:45 MYT` SLA watchdog alert channel | **$1.50** |
| **Storage / Burst Buffer** | Atlas extra storage (`$0.10/GB`) + Sunday burst retrain | Covers >10 GB storage growth plus weekly Sunday `15M`-row Fly.io `performance-2x` (`4 vCPU, 8 GB RAM`) burst retrain (`~$0.20/run` = `$0.80/mo`) | **$5.00** |
| **Total Launch Infra Spend** | | **Strictly under USD 100/month (`$12.00/mo` headroom)** | **$88.00 / mo** |

> **Cost Alternatives**: Pre-revenue Month 1–2 pilots can substitute **MongoDB Atlas Flex** (`$8–$30/mo`, 5 GB cap) to lower launch spend to **`~$61/mo`** before upgrading to M10 Dedicated for predictable IOPS. A pure PaaS equivalent on **Fly.io `sin`** (`shared-cpu-2x` API `$17/mo` + ephemeral nightly `performance-2x` worker `1.5h/night` `~$5.25/mo`) + managed Redis (`$10/mo`) + Atlas M10 (`$57/mo`) + R2/DNS (`$2.00/mo`) totals **`$91.25/mo`**.

---

## 2. Back-of-the-Envelope Arithmetic

### 2.1 Scale Parameters

- **Chains**: `50`
- **Outlets per chain**: `20` (`50 × 20 = 1,000` outlets)
- **Active perishable SKUs per outlet**: `150`
- **Time granularity**: `1 hour` (`24` grid slots/day; `~16` active trading hours/day average for Malaysian kopitiams, cafés, and bakeries `06:00–22:00 MYT`)
- **Forecast horizon**: `7 days = 7 × 24 = 168 hours`
- **Quantiles**: `3` (`P10`, `P50`, `P90`)

### 2.2 Series Count & Nightly Forecast Volume

1. **Active Time Series**:
   $$50\text{ chains} \times 20\text{ outlets/chain} \times 150\text{ items/outlet} = \mathbf{150,000\text{ active series}}$$
2. **Hourly Forecast Rows per Night**:
   $$150,000\text{ series} \times 168\text{ hours} = \mathbf{25,200,000\text{ hourly forecast rows/night}\;(25.2\text{M})}$$
3. **Quantile Scalar Predictions per Night**:
   $$25,200,000\text{ rows} \times 3\text{ quantiles (P10, P50, P90)} = \mathbf{75,600,000\text{ quantile values/night}\;(75.6\text{M})}$$
4. **MongoDB Document Write Count (24h-Packed Day-Bucket Design)**:
   - Storing `25.2M` flat 1-hour documents/night causes `24×` write amplification and index bloat.
   - Packing each `(chain_id, outlet_id, item_id, target_date, run_date)` into **1 document embedding its 24 hourly `{hour, p10, p50, p90, recommended_prep_qty}` entries**:
     $$150,000\text{ series} \times 7\text{ target dates} = \mathbf{1,050,000\text{ forecast documents/night}\;(1.05\text{M})}$$

### 2.3 Annual Storage Footprint (Year 1 at 50-Chain Scale vs. Launch)

1. **Raw Hourly Sales (`sales` MongoDB 7 Time-Series Collection)**:
   - Active trading hours (`16h/day`): `150,000 × 16 × 365 = 876,000,000` (`876M`) hourly points/year (`122.6 GB` raw BSON at ~140 B/point).
   - Full 24h grid worst-case (`24h/day`): `150,000 × 24 × 365 = 1,314,000,000` (`1.314B`) points/year (`184.0 GB` raw BSON).
   - With MongoDB 7 time-series bucket packing (`granularity: "hours"`, shared `metaField`, WiredTiger `zstd` columnar compression -> `~18 B/measurement`):
     - **Compressed `sales` storage**: **`15.8 GB/yr`** (16h active) to **`23.7 GB/yr`** (24h grid), plus `~2.0 GB` for `ingestion_dedup` (`30d` POS webhook keys + `180d` CSV batch hashes) and `< 5 MB` (negligible) for `ingestion_csv_ranges` (`180d` TTL range watermarks).
2. **Forecasts (`forecasts` Collection)**:
   - *Naive flat retention* (`25.2M` flat docs/night × 365d = `9.198B` docs/yr): `1.66 TB` raw -> `413.9 GB` `zstd` data + `321.9 GB` indexes = **`~735.8 GB/yr`** (incompatible with `< $100/mo`).
   - *Production retention* (24h-packed day-bucket docs + **30-day TTL on `D+2..D+7`** via `expires_at` + **365-day retention on `D+1`** for WAPE/bias backtesting & "vs last week" UI comparisons):
     - `D+1` retained 365d: `150,000 × 365 = 54,750,000` docs (`1.314B` hourly points).
     - `D+2..D+7` retained 30d: `150,000 × 6 × 30 = 27,000,000` docs (`648M` hourly points).
     - Total retained forecast docs: **`81,750,000` docs/yr** (`1.962B` hourly points).
     - At `~1,100 B` raw / `~360 B` `zstd` + `~80 B` across compound indexes: `89.9 GB` raw -> **`29.4 GB` `zstd` data + `6.5 GB` indexes = `35.9 GB/yr`**.
3. **Metadata, Prep Checkoffs, Waste Logs & Model Artifacts**:
   - `outlets` (`1,000`), `items` (`150,000`), `prep_tasks` (`90d` TTL on supervisor checkoffs -> `~0.5 GB` active), `waste_logs` (`1,000 × 15/day × 365 = 5.48M` docs -> `~0.5 GB` compressed), `model_versions` + MLflow R2 artifacts -> **`~1.5 GB/yr`**.
4. **Total Year-1 Storage Summary**:
   - **Full 50-chain scale**: `15.8–23.7 GB` (`sales`) + `35.9 GB` (`forecasts`) + `~3.5 GB` (dedup/prep_tasks/waste/metadata) = **`~55–63 GB` compressed on disk**.
   - **Initial launch cohort** (`5 chains × 15 outlets × 100 items = 7,500` series): `0.79 GB` (`sales`) + `1.47 GB` (`forecasts`) + `~0.84 GB` (metadata/prep_tasks/waste/indexes) = **`~3.1 GB` compressed** (fits cleanly inside Atlas M10's `10 GB` NVMe baseline).

### 2.4 Nightly Training-Time & Inference Budget (Before `04:00 MYT`)

- **Batch Window**: `00:30 MYT` ingestion cutoff -> `00:45 MYT` feature build -> `01:00 MYT` train/infer -> `03:30 MYT` Redis pre-warm -> `03:45 MYT` health/fallback check -> **`04:00 MYT` hard SLA** (`210 min` total from cutoff, `180 min` from `01:00 MYT`).
- **Architectural Decoupling (RAM Safety on `CPX22`)**: Nightly runs on `CPX22` perform **feature build + inference + baseline scoring** (`< 1.5 GB` peak RAM, safely inside the `~2.85 GB` free RAM remaining after OS/Caddy/Redis/FastAPI/ARQ on the `4 GB` VM). **Full global LightGBM retraining runs weekly on Sunday at `01:00 MYT`** (or on-demand from `/model-lab`) on a stratified **`15M`-row** 90-day sample (`~3.2–3.8 GB` peak RAM) and is **offloaded exclusively to an ephemeral `4 vCPU / 8 GB RAM` burst container** (`Fly.io performance-2x`, `~12–18 min`, `~$0.20/run` = `$0.80/mo` inside the `$5.00/mo` burst buffer) — never executed on the `4 GB` `CPX22` VM. Nightly `lag_*` and `rolling_*` features absorb daily demand shifts without daily model refits.

| Stage (50 Chains = `150k` Series, Streamed in `50` Chain Batches of `3,000` Series) | 4 vCPU / 8 GB Node | 2 vCPU / 4 GB Launch VM (`CPX22`) | Peak RAM |
|---|---|---|---|
| **1. MongoDB 90d Extract** (`50` projected reads, `~4.3M–6.5M` pts/chain) | `3–5 min` | `4–6 min` | `< 250 MB` |
| **2. Polars Feature Build (`sisa_features`)** (`6.48M` rows/chain, `float32/int32`) | `4–6 min` | `7–10 min` | `< 1.2 GB` |
| **3. LightGBM P10/P50/P90 Inference** (`25.2M` points + recursive lag step) | `5–8 min` | `9–14 min` | `< 1.0 GB` |
| **4. `statsforecast` Baselines** (`SeasonalNaive` + `AutoETS` scoring) | `6–8 min` | `11–14 min` | `< 1.2 GB` |
| **5. Newsvendor + MongoDB Bulk Upsert** (`1.05M` 24h-packed `ordered=False` docs) | `3–5 min` | `6–8 min` | `< 300 MB` |
| **6. Redis Day-1 Cache Pre-Warm** (`1,000` `/today` payloads, `~20–30 MB` Redis) | `0–1 min` (`< 1 min`) | `1–2 min` | `< 100 MB` |
| **Total Nightly Inference Run** | **`21–33 min`** | **`38–54 min`** | **`< 1.5 GB`** |

- **Buffer Margin**: Even on the launch 2-vCPU `CPX22` VM at full 50-chain volume, nightly inference finishes around **`01:38–01:54 MYT`**, leaving a **`126+ minute` recovery buffer** before `04:00 MYT` (`Mon–Sun`), while Sunday's offloaded `4 vCPU / 8 GB` Fly.io burst retrain finishes in parallel by `~01:20 MYT`.

### 2.5 Verdict: Is One Worker Enough?

**Yes — one worker is quantitatively enough for launch (`5–20` chains) AND for nightly inference at full `50`-chain scale (`150,000` series)**, *provided three architectural rules are enforced*:
1. **Chain-by-chain streaming (`3,000` series/batch)**: Prevents loading `90d × 150,000` series (`216M–324M` rows = `~28–35 GB` RAM) into memory at once, capping peak RAM at `< 1.5 GB`.
2. **24h day-bucket packing (`1.05M` docs/night vs `25.2M`)**: Keeps MongoDB bulk upsert time at `3–8 min` instead of saturating Atlas M10 IOPS for `~40+ min`.
3. **Offloaded weekly stratified retraining (`15M` rows, `~3.2–3.8 GB` RAM)**: Avoids `4 GB` `CPX22` OOM collisions by always running Sunday retraining on the ephemeral `4 vCPU / 8 GB` Fly.io `performance-2x` burst container (`~$0.20/run`, `$0.80/mo`).

**Operational Caveat**: A single worker *container* is still a process-level Single Point of Failure if an unhandled OOM or crash occurs at `02:00 MYT`. We mitigate this within the `$88/mo` budget via systemd/Docker auto-restart, `ARQ` job checkpointing keyed by `(chain_id, business_date)` so already-completed chains are never recomputed, and the `03:45 MYT` fallback gate.

---

## 3. High-Level Component Diagram

```mermaid
flowchart LR
    %% External Sources & Clients
    POS["POS Webhooks<br/>StoreHub / FeedMe / Qashier / Loyverse"]
    CSV["90-Day Historical CSV<br/>Onboarding Upload"]
    UI["React 19 SPA (/web)<br/>Today / Forecasts / Waste / Model Lab"]

    %% API & Cache/Broker Layer
    API["FastAPI API (Python 3.12 + Pydantic v2)<br/>Auth, Validation, /v1 Endpoints"]
    Cache[("Redis 7 Cache<br/>Day-1 /today, prep_state Hash &<br/>Singleflight Locks")]
    Broker[("Redis 7 Broker<br/>ARQ Job Queue &<br/>DLQ Index")]

    %% Data & Model Stores
    Dedup[("MongoDB 7<br/>ingestion_dedup (30d/180d)<br/>+ ingestion_csv_ranges (180d)")]
    SalesTS[("MongoDB 7 Time-Series<br/>sales (metaField: chain, outlet, item)")]
    MetaDB[("MongoDB 7 Collections<br/>outlets, items, prep_tasks, waste_logs,<br/>model_versions, job_runs, job_dlq")]
    ForecastDB[("MongoDB 7 Collection<br/>forecasts (24h-packed + TTL)")]
    MLflow[("MLflow Registry + R2<br/>Champion / Challenger Artifacts")]

    %% Shared Feature & Worker Layer
    FeatMod["Shared Feature Module (sisa_features)<br/>Polars: Lags, MY Holidays, School, Ramadan, Weather"]
    Worker["ARQ Train / Infer Workers<br/>SeasonalNaive, AutoETS, LightGBM P10/P50/P90<br/>+ Newsvendor Q*(CR)"]

    %% Ingestion Flow
    POS -->|"SYNC: POST /v1/ingest/pos-webhook<br/>(HMAC + <150ms Ack)"| API
    CSV -->|"SYNC: POST /v1/ingest/csv<br/>(Quality Report)"| API
    API -->|"SYNC: Two-Phase Dedup Claim"| Dedup
    API -->|"SYNC: Bulk Insert Hourly Buckets"| SalesTS
    API -.->|"ASYNC: Enqueue Late Backfill /<br/>Feature Rebuild Job"| Broker

    %% Nightly ML Pipeline (00:30 - 04:00 MYT)
    Broker -.->|"ASYNC: Cron Dispatch (chain_id, business_date)<br/>@ 00:45 / 01:00 MYT"| Worker
    SalesTS -->|"SYNC: Projected 90d Read<br/>(sales.ts < cutoff_ts)"| FeatMod
    MetaDB -->|"SYNC: Outlet TZ/State &<br/>Item Costs (Cu/Co)"| FeatMod
    FeatMod -->|"SYNC: Leakage-Free Polars Matrix"| Worker
    MLflow <-->|"SYNC: Load Champion /<br/>Log Weekly Backtests"| Worker
    Worker -->|"SYNC: Bulk Upsert 1.05M<br/>24h-Packed Docs"| ForecastDB
    Worker -.->|"ASYNC: Pre-Warm Day-1 Cache @ 03:30 MYT<br/>& Atomic fc_ver Flip"| Cache

    %% Serving Flow (05:00 - 23:00 MYT)
    UI -->|"SYNC: HTTPS GET /v1/prep/today, /v1/forecasts<br/>POST /v1/waste-logs (p95 < 300ms)"| API
    API <-->|"SYNC: Cache Lookup /<br/>Singleflight Lock + SWR"| Cache
    API -->|"SYNC: Cache-Miss / Fallback Read<br/>(Tier 1 D+2 / Tier 2 Shifted)"| ForecastDB
    API <-->|"SYNC: CRUD /v1/outlets, /v1/items,<br/>/v1/prep/tasks, /v1/waste-logs, /v1/models"| MetaDB
```

- **Edge Semantics**:
  - **Solid arrows (`-->` / `<-->`) = `[SYNC]`**: Blocking request-response HTTP calls, in-process Polars transformations, or synchronous MongoDB/Redis round-trips on the active path.
  - **Dashed arrows (`-.->`) = `[ASYNC]`**: Decoupled Redis/ARQ background dispatch (nightly per-chain feature/inference jobs, late-event feature rebuilds, and `03:30 MYT` cache pre-warming/invalidation).

---

## 4. Deep Dive

### 4.1 Data Model (MongoDB 7 Documents & Indexes)

All MongoDB BSON documents store `snake_case` keys and BSON `Decimal128` for monetary MYR amounts (preventing IEEE-754 rounding drift), while Pydantic v2 (`alias_generator=to_camel`) exposes `camelCase` JSON aligned with `PROJECT.md § Domain Data Contract`.

#### 1. `outlets` (Standard Collection — `Outlet`)
```json
{
  "_id": "ObjectId('6745a1...')",
  "outlet_id": "out_bangsar_01",
  "chain_id": "chn_kopi_kawan",
  "code": "BGS-01",
  "name": "Bangsar Kopitiam",
  "state": "WPKL",
  "weekend_pattern": "SAT_SUN",
  "school_group": "B",
  "timezone": "Asia/Kuala_Lumpur",
  "business_day_cutoff_hour": 0,
  "halal_status": "halal_certified",
  "operating_hours": { "open_hour": 6, "close_hour": 22, "is_24h": false },
  "location": { "lat": 3.1304, "lon": 101.6712, "weather_grid_id": "my_kl_03" },
  "stations": ["Kopi Bar", "Toast & Egg", "Hot Kitchen", "Pastry Counter"],
  "pos_provider": "storehub",
  "is_active": true,
  "created_at": "ISODate('2026-09-01T02:00:00Z')",
  "updated_at": "ISODate('2026-11-26T01:00:00Z')"
}
```
- **Indexes**:
  - `{ chain_id: 1, outlet_id: 1 }` (`unique: true`) — tenant-scoped lookup & onboarding uniqueness.
  - `{ chain_id: 1, is_active: 1, state: 1 }` — nightly active outlet enumeration & state holiday/weather grouping.

#### 2. `items` (Standard Collection — `MenuItem`)
```json
{
  "_id": "ObjectId('6745a2...')",
  "item_id": "itm_curry_puff",
  "chain_id": "chn_kopi_kawan",
  "sku_code": "PST-KRP-01",
  "name": "Curry Puff (Karipap)",
  "category": "pastry",
  "station": "Pastry Counter",
  "unit": "pcs",
  "unit_weight_kg": "Decimal128('0.085')",
  "batch_size": 1,
  "shelf_life_hours": 1,
  "unit_cost_myr": "Decimal128('1.10')",
  "selling_price_myr": "Decimal128('3.50')",
  "disposal_cost_myr": "Decimal128('0.00')",
  "salvage_value_myr": "Decimal128('0.00')",
  "margin_cu_myr": "Decimal128('2.40')",
  "waste_cost_co_myr": "Decimal128('1.10')",
  "critical_ratio": 0.6857,
  "pos_aliases": ["Karipap Ayam", "Curry Puff Ala Carte"],
  "outlet_overrides": {
    "out_klcc_02": {
      "selling_price_myr": "Decimal128('4.20')",
      "margin_cu_myr": "Decimal128('3.10')",
      "critical_ratio": 0.7381,
      "batch_size": 6,
      "is_active": true
    }
  },
  "is_active": true,
  "updated_at": "ISODate('2026-11-26T01:00:00Z')"
}
```
- **Indexes**:
  - `{ chain_id: 1, item_id: 1 }` (`unique: true`)
  - `{ chain_id: 1, sku_code: 1 }` (`unique: true`)
  - `{ chain_id: 1, is_active: 1, station: 1 }` — `/today` station grouping & `/settings` grid.
  - `{ chain_id: 1, pos_aliases: 1 }` — multikey index for POS webhook/CSV SKU mapping.

#### 3. `sales` (MongoDB 7 Time-Series Collection)
```js
db.createCollection("sales", {
  timeseries: {
    timeField: "ts",
    metaField: "meta",
    granularity: "hours"
  }
});
```
```json
{
  "ts": "ISODate('2026-11-26T00:00:00Z')",
  "meta": {
    "chain_id": "chn_kopi_kawan",
    "outlet_id": "out_bangsar_01",
    "item_id": "itm_curry_puff"
  },
  "business_date": "2026-11-26",
  "hour_myt": 8,
  "units_sold": 39,
  "gross_revenue_myr": "Decimal128('136.50')",
  "event_type": "sale",
  "source": "pos_webhook",
  "pos_tx_id": "sh_tx_994812",
  "ingested_at": "ISODate('2026-11-26T00:15:03Z')"
}
```
- **Design Notes**:
  - `meta` stores **strictly immutable identifiers** (`chain_id`, `outlet_id`, `item_id`) so mutable attributes (`selling_price_myr`, `item_name`) never fragment time-series buckets.
  - `granularity: "hours"` configures a 30-day (`720h`) bucket span (fitting hourly-aggregated sales comfortably under MongoDB's 1,000-doc bucket cap; switchable to `"minutes"` if raw per-receipt lines exceed ~30 events/day/item).
  - **Limitation**: MongoDB 7 time-series collections **cannot** enforce `unique` indexes or participate in multi-document ACID transactions; deduplication is handled by `ingestion_dedup` (§4.2).
- **Indexes**:
  - Auto-clustered internal bucket index on `(meta, ts)`.
  - `{ "meta.chain_id": 1, "meta.outlet_id": 1, "meta.item_id": 1, "ts": -1 }` — 90-day feature extraction scans.
  - `{ "meta.chain_id": 1, "business_date": 1 }` — nightly completeness watermark checks.

#### 4. `forecasts` (Standard Collection — `HourlyForecastPoint` & `PrepTask`)
```json
{
  "_id": "ObjectId('6745a4...')",
  "chain_id": "chn_kopi_kawan",
  "outlet_id": "out_bangsar_01",
  "item_id": "itm_curry_puff",
  "station": "Pastry Counter",
  "target_date": "2026-11-26",
  "run_date": "2026-11-26",
  "horizon_day": 1,
  "is_active": true,
  "model_version_id": "lgbm_q_v2.4.0",
  "critical_ratio_used": 0.6857,
  "generated_at": "ISODate('2026-11-25T17:38:10Z')",
  "expires_at": "ISODate('2027-11-26T00:00:00Z')",
  "hours": [
    {
      "hour": 8,
      "ts_myt": "2026-11-26T08:00:00+08:00",
      "p10": 28.0,
      "p50": 40.0,
      "p90": 56.0,
      "actual": null,
      "last_week_actual": 38.0,
      "recommended_prep_qty": 47,
      "drivers": ["Morning Rush", "Light Rain"]
    }
  ]
}
```
- **Indexes**:
  - `{ chain_id: 1, outlet_id: 1, target_date: 1, item_id: 1, run_date: 1 }` (`unique: true`) — idempotent upserts per `(chain_id, run_date)` and exact `O(1)` Day-1 lookup (`run_date == target_date`).
  - `{ chain_id: 1, outlet_id: 1, target_date: 1, is_active: 1, station: 1, run_date: -1 }` — `/v1/prep/today` & `/v1/forecasts` read path queries `run_date == business_date` explicitly first, falling back to `run_date < business_date` (`$sort: { run_date: -1 }`, `$group` `$first` per `item_id`) only on miss (`fc_status != READY`).
  - `{ expires_at: 1 }` (`expireAfterSeconds: 0`) — variable TTL: `target_date + 30 days` for `horizon_day >= 2` (`D+2..D+7`) and `target_date + 365 days` for `horizon_day == 1` (`D+1` Day-1 backtest & "vs last week" baseline), matching the `35.9 GB/yr` BoE budget in §2.3.

#### 5. `prep_tasks` (Standard Collection — `PrepTask` Checkoff State)
```json
{
  "_id": "ObjectId('6745a4b...')",
  "task_id": "tsk_out_bangsar_01_itm_curry_puff_08",
  "chain_id": "chn_kopi_kawan",
  "outlet_id": "out_bangsar_01",
  "business_date": "2026-11-26",
  "item_id": "itm_curry_puff",
  "station": "Pastry Counter",
  "hour": 8,
  "status": "completed",
  "actual_prepped_qty": 48,
  "updated_by": "usr_sup_ali",
  "updated_at": "ISODate('2026-11-26T00:02:15Z')",
  "idempotency_key": "cli_tsk_9f12a03c",
  "expires_at": "ISODate('2027-02-24T00:00:00Z')"
}
```
- **Indexes**:
  - `{ chain_id: 1, outlet_id: 1, business_date: 1, task_id: 1 }` (`unique: true`) — idempotent upsert & checkoff hydration for `PATCH /v1/prep/tasks/{taskId}` and `GET /v1/prep/today`.
  - `{ chain_id: 1, outlet_id: 1, business_date: 1, idempotency_key: 1 }` (`unique: true, sparse: true`) — deduplicates offline tablet replay mutations.
  - `{ expires_at: 1 }` (`expireAfterSeconds: 0`) — `90-day` TTL (`business_date + 90 days`).

#### 6. `waste_logs` (Standard Collection — `WasteLogEntry`)
```json
{
  "_id": "ObjectId('6745a5...')",
  "waste_log_id": "wst_01JDF92K",
  "chain_id": "chn_kopi_kawan",
  "outlet_id": "out_bangsar_01",
  "item_id": "itm_curry_puff",
  "station": "Pastry Counter",
  "business_date": "2026-11-26",
  "logged_at": "ISODate('2026-11-26T14:05:12Z')",
  "logged_by_user_id": "usr_sup_ali",
  "qty_units": 12,
  "kg": 1.02,
  "unit_cost_myr_snapshot": "Decimal128('1.10')",
  "myr_loss": "Decimal128('13.20')",
  "reason": "end_of_day_unsold",
  "notes": "Afternoon rain slowed walk-ins",
  "idempotency_key": "cli_uuid_8b21f01a",
  "is_deleted": false
}
```
- **Indexes**:
  - `{ chain_id: 1, outlet_id: 1, business_date: -1, logged_at: -1 }` — outlet waste feed & weekly rollups.
  - `{ chain_id: 1, business_date: -1, item_id: 1 }` — HQ cross-outlet analytics.
  - `{ chain_id: 1, idempotency_key: 1 }` (`unique: true, sparse: true`) — prevents duplicate writes on offline tablet sync retries.

#### 7. `model_versions` (Standard Collection — `ModelVersion`)
```json
{
  "_id": "ObjectId('6745a6...')",
  "model_version_id": "lgbm_q_v2.4.0",
  "chain_id": "__global__",
  "name": "LightGBM Quantile v2.4",
  "algorithm": "lgbm_quantile",
  "mlflow_run_id": "9f82c1e...",
  "artifact_uri": "s3://sisa-mlflow/models/lgbm_q_v2.4.0",
  "feature_schema_version": "sisa_features_v1.2",
  "trained_at": "ISODate('2026-11-23T17:35:00Z')",
  "backtest_window": { "start_date": "2026-09-28", "end_date": "2026-11-22", "folds": 8 },
  "wape": 0.168,
  "bias": 0.014,
  "pinball_loss": 1.42,
  "metrics_detail": { "pinball_p10": 0.89, "pinball_p50": 1.98, "pinball_p90": 1.39, "coverage_80": 0.804 },
  "status": "champion",
  "promoted_at": "ISODate('2026-11-24T02:10:00Z')",
  "promoted_by": "usr_ds_admin"
}
```
- **Indexes**:
  - `{ chain_id: 1, status: 1, trained_at: -1 }`
  - `{ chain_id: 1, status: 1 }` (`unique: true, partialFilterExpression: { status: "champion" }`) — database-enforced invariant that at most **one** `champion` exists per scope.

#### Embed-vs-Reference Justification Matrix

| Relationship | Design Choice | Justification |
|---|---|---|
| `chain -> outlets` | **Reference** (`chain_id` on `outlets`) | Chains scale from 5–50 outlets (500 at 10×); outlets have independent schedules, states, POS keys, and query scopes. |
| `chain -> items` & `outlet_overrides` | **Chain-level `items` doc + sparse embedded `outlet_overrides` map** | Eliminates 20×–50× duplication of 150 SKU configs while supporting mall-specific pricing or tray sizes inside a `< 20 KB` document. |
| `forecasts -> hours[24]` | **Embed 24-hour array** inside `(outlet, item, target_date, run_date)` doc | Cuts doc/index volume **24×** (`1.05M` vs `25.2M` docs/night), keeps docs `~1.1 KB`, and serves `/today` & `/forecasts` without joins. |
| `prep_tasks` vs `forecasts` | **Separate referenced collection (`prep_tasks`) + Redis hash overlay** | Isolates mutable supervisor checkoffs (`PATCH /v1/prep/tasks/{taskId}`) from immutable nightly `forecasts` projections and avoids rewriting `~20–30 KB` cached `/today` payloads on every kitchen tap. |
| `waste_logs` | **Separate referenced collection** | Unbounded append-only write stream (`~15–50` entries/outlet/day); embedding risks document bloat and lock contention. |
| `model_versions` | **Separate referenced collection** | Independent backtest/promotion lifecycle governed by partial unique `champion` index; `forecasts` stores `model_version_id` string. |
| `sales` | **Separate MongoDB 7 time-series collection** | High-volume chronological telemetry; bucketed `zstd` storage saves `~85%` disk vs raw BSON and accelerates 90d range scans. |

---

### 4.2 Ingestion (Idempotency, Late/Duplicate/Void Events, MYT Normalization)

1. **Dual Ingestion Channels**:
   - **POS Webhook (`POST /v1/ingest/pos-webhook`)**: Vendor adapters normalize StoreHub, FeedMe, Qashier, and Loyverse payloads; authenticated via HMAC-SHA256 (`X-Sisa-Signature`) per `chain_id`.
   - **90-Day CSV Upload (`POST /v1/ingest/csv`)**: Used during `/onboarding` and offline backfill; validates mapped columns (`timestamp`, `outlet`, `sku`, `units_sold`, `price`) and returns a `DataQualityReport` (`totalRows`, `validRows`, `invalidRows`, `duplicateRows`, `dateSpanDays`, `timezoneAssumed`, `unmappedSkus`).
2. **Idempotency Keys, Two-Phase `ingestion_dedup` & 180-Day CSV Overlap Guard**:
   - Because MongoDB 7 time-series collections disallow `unique` indexes and multi-doc transactions, Sisa separates high-frequency POS webhook deduplication from 90-day CSV backfill deduplication:
     - **POS Webhook Gate (`ingestion_dedup`, `30-day` TTL)**: Indexed on `{ chain_id: 1, outlet_id: 1, key: 1 }` (`unique: true`) and `{ expires_at: 1 }` (`expireAfterSeconds: 0`). Key format: `"{chain_id}:{outlet_id}:{pos_tx_id}:{line_seq}"` (fallback `SHA-256(chain_id + outlet_id + tx_ts_utc + item_id + qty)` when `line_seq` is absent), with `expires_at = now + 30d`.
     - **CSV Onboarding & Backfill Gate (`180-day` TTL via `ingestion_dedup` batch hash + `ingestion_csv_ranges`)**:
       - *Exact File Re-Upload*: Claims `"csv_batch:{chain_id}:{file_sha256}"` in `ingestion_dedup` with `expires_at = now + 180d`, short-circuiting identical retries in `O(1)`.
       - *Modified / Overlapping 90-Day CSV Re-Upload (Day 31+)*: `ingestion_csv_ranges` stores `{ chain_id, outlet_id, covered_start_date, covered_end_date, file_sha256, expires_at: now + 180d }`. Whenever a CSV covers dates intersecting an active range, the ingestion worker reads existing `sales` hourly totals grouped by `(meta.chain_id, meta.outlet_id, meta.item_id, ts)` over the overlapping `[start_ts, end_ts]` window: identical hourly quantities are skipped (`deduplicated++`, zero double-count), and corrected historical hours emit only the compensating net delta (`new_units - existing_units`, `event_type: "csv_adjustment"`). Storage overhead for `180d` CSV batch/range docs is `< 5 MB` across 50 chains (negligible in §2.3).
   - **Execution Protocol (POS Webhooks & New CSV Windows)**:
     1. `bulkWrite(ordered=False)` inserts `{ key, status: "pending", lease_until: now + 60s, expires_at: now + 30d }` (`180d` for `csv_batch` keys). Duplicate keys raise `E11000`, increment `deduplicated`, and are skipped.
     2. Newly claimed keys are written to `sales` via `insert_many(ordered=False)`.
     3. Claimed `ingestion_dedup` docs update to `status: "committed"` (and CSV commits upsert `ingestion_csv_ranges`).
     4. *Crash Recovery*: Any retry arriving after `lease_until` checks `sales` for `(meta, ts, pos_tx_id)` before inserting and transitions `status` to `"committed"`.
3. **Late-Arriving Events & Voids/Refunds**:
   - **Late Arrivals**: Offline mall/highway POS terminals flush queued receipts up to 48h later. Events arriving before the `00:30 MYT` cutoff enter tonight's run directly. Events for `business_date < today_myt - 1` insert at their true historical `ts` and enqueue `(chain_id, outlet_id, business_date)` into Redis/ARQ so rolling 7d/28d baselines self-heal before the next run.
   - **Voids / Refunds**: Historical time-series buckets are never mutated or deleted. Voids insert a compensating measurement with negative `units_sold` (`event_type: "void"`, `ref_pos_tx_id`) at the voided transaction timestamp; Polars hourly aggregation applies `max(0, sum(units_sold))` per `(outlet_id, item_id, hour)`.
4. **Timezone Normalization (`Asia/Kuala_Lumpur`, UTC+8) & Business-Day Boundaries**:
   - Malaysia observes **`Asia/Kuala_Lumpur` (`UTC+08:00`) year-round with zero DST**.
   - Explicit ISO offsets (`+08:00`, `Z`) convert cleanly to UTC `ts` in BSON. **Naive timestamps** (common in POS CSV exports) are localized with `ZoneInfo("Asia/Kuala_Lumpur")` — never server local/UTC — and flagged `"naive_tz_assumed_myt"` in the onboarding quality report.
   - **Business-Day Boundary**:
     $$\text{business\_date} = \big(\text{ts\_myt} - \text{timedelta}(\text{hours}=\text{outlet.business\_day\_cutoff\_hour})\big).\text{date}()$$
     - Standard kopitiams/cafés/bakeries (`06:00–22:00 MYT`): `cutoff_hour = 0` (`00:00–23:59 MYT`).
     - Late-night / 24h mamak outlets: `cutoff_hour = 4` (`04:00–03:59 MYT`), ensuring a `01:30 MYT` supper order maps to the active evening service day and aligns with the `04:00 MYT` forecast boundary.

---

### 4.3 Shared Training / Serving Feature Module (`sisa_features`)

A single pure-Python + **Polars** package (`packages/sisa_features`) is imported identically by offline training/backtesting (`ml/`) and nightly batch inference (`workers/`), eliminating training-serving skew.

- **Point-in-Time / Leakage-Free Contract**:
  - Every public function accepts an explicit UTC `cutoff_ts` (`00:30 MYT` on run date during serving, or fold origin `T_k` during backtesting) and filters `sales.ts < cutoff_ts` before any lag or rolling computation.
  - **Horizon Alignment**: Across a 7-day (`168h`) horizon, `lag_168h` (1w same hour), `lag_336h` (2w), `lag_504h` (3w), and `same_hour_roll_mean_4w` are **always observed** ($t - 168\text{h} < \text{cutoff\_ts}$). `lag_24h` is observed for all of Day 1 (`04:00–23:59 MYT`); for Days 2–7 (`h > 24`) and `lag_1h`, `sisa_features` masks unobserved future lags (`null`, handled natively by LightGBM) or steps recursively using predicted `P50` identically across backtest and serving.

| Feature Group | Features Produced | Malaysian Domain & Leakage Controls |
|---|---|---|
| **Calendar & Cyclical** | `hour_of_day`, `hour_sin`, `hour_cos`, `day_of_week`, `dow_sin`, `dow_cos`, `is_weekend`, `is_payday_window`, `horizon_hours`, `horizon_day` | `is_weekend` reads `outlet.weekend_pattern` (`FRI_SAT` for Kelantan/Terengganu/Kedah vs `SAT_SUN` for KL/Selangor/Penang/Johor, handling Johor's Jan 2025 switch cleanly); `is_payday_window` flags days `25..31, 1..5`. |
| **Lags & Rolling Stats** | `lag_1h`, `lag_24h`, `lag_168h`, `lag_336h`, `lag_504h`, `same_hour_roll_mean_4w`, `same_hour_roll_std_4w`, `roll_mean_7d`, `roll_std_7d`, `roll_mean_28d`, `zero_sales_rate_28d` | Computed strictly on `sales.ts < cutoff_ts` via Polars `group_by_dynamic`; zero-filled across closed/missing operating hours so rolling averages are not upward-biased. |
| **National & State Public Holidays** | `is_national_holiday`, `is_state_holiday`, `is_holiday_eve`, `is_post_holiday`, `is_long_weekend`, `holiday_type` | Scoped by `outlet.state`: Federal Territory Day (WPKL/Putrajaya/Labuan), Thaipusam (KL/Selangor/Penang/Johor/Perak/NS), Kaamatan (Sabah), Gawai (Sarawak), Sultan birthdays, CNY, Hari Raya Aidilfitri/Aidiladha, Deepavali, Merdeka, Malaysia Day. |
| **School Holidays (KPM)** | `is_school_holiday`, `school_holiday_day_num`, `is_school_holiday_weekend` | Scoped by `outlet.school_group`: **Kumpulan A** (Kedah, Kelantan, Terengganu) vs **Kumpulan B** (all other states/FTs), capturing urban *balik kampung* dips vs suburban family surges. |
| **Ramadan Demand Shift** | `is_ramadan`, `ramadan_day_index` (`0..30`), `is_first_week_ramadan`, `is_last_10_nights`, `minutes_to_maghrib_myt`, `is_sahur_window` (`04–05`), `is_ramadan_daytime_fast` (`07–16`), `is_pre_buka_tapau_surge` (`17–18`), `is_buka_puasa_peak` (`19–20`), `is_moreh_supper` (`21–23`) | Interacted with `outlet.halal_status`: halal-certified outlets see sharp daytime dine-in contraction (`07:00–16:59`), steep `17:00–18:59` takeaway (*tapau*) surge, and `19:00–20:59` *buka puasa* peak anchored to state-adjusted *maghrib* sunset time. |
| **Weather** | `temp_c`, `precip_mm`, `is_rain` (`>=0.5mm`), `is_heavy_rain` (`>=5.0mm`), `precip_roll_3h_mm` | Joined by `outlet.location.weather_grid_id`. **Alignment rule**: training uses archived prior-day NWP forecast snapshots (not oracle actuals) when available to match `01:00 MYT` serving inputs. |

---

### 4.4 Models (Progression, Backtest Protocol, Metrics & Promotion Gates)

1. **Three-Stage Model Progression**:
   - **Stage 1 — `seasonal_naive` (seasonal-naive baseline)**: `statsforecast.models.SeasonalNaive(season_length=168)` (same outlet, item, weekday, and hour 7 days prior). Quantiles `P10/P50/P90` are derived from trailing 4-week empirical same-hour residuals. Also acts as the cold-start fallback when SKU history `< 14` days.
   - **Stage 2 — `ets` (Exponential Smoothing Benchmark)**: `statsforecast.models.AutoETS(season_length=24)` (with native 80% prediction intervals yielding `P10/P50/P90`; or `MSTL(season_length=[24, 168]) + AutoETS` for high-volume hero items), benchmarking per-series level/trend adaptation without cross-series pooling.
   - **Stage 3 — `lgbm_quantile` (Global Champion Candidate)**: One global LightGBM model per quantile $\alpha \in \{0.10, 0.50, 0.90\}$ (`objective="quantile"`, `alpha=alpha`) trained on `sisa_features` with `chain_id`, `outlet_id`, `item_id`, `category`, `station`, `state`, and `halal_status` as native categorical features.
   - **Quantile Crossing Fix**: Independent quantile trees can occasionally cross ($\hat{P}_{10} > \hat{P}_{50}$); every prediction vector is clamped non-negative and sorted monotonically per `(outlet, item, hour)`:
     $$[\tilde{P}_{10}, \tilde{P}_{50}, \tilde{P}_{90}] = \text{sort}\big(\max(0, \hat{P}_{10}),\; \max(0, \hat{P}_{50}),\; \max(0, \hat{P}_{90})\big)$$

2. **Rolling-Origin Backtest Protocol**:
   - **4–8 weekly folds** (4 for fast weekly checks, 8 for champion promotion audits), stride = **7 days**, horizon = **168 hours**, point-in-time cutoff = **`00:30 MYT`** on each fold origin.
   - All three stages (`seasonal_naive`, `ets`, `lgbm_quantile`) are scored on identical `(fold, outlet, item, hour)` evaluation slices with `sales.ts < cutoff_ts`.

3. **Evaluation Metrics (Exact Formulas)** — aligned with `ModelVersion` (`wape`, `bias`, `pinballLoss`):
   Let $y_{i,t} \ge 0$ be actual units sold, $\hat{y}_{i,t} = \tilde{P}_{50,i,t}$ be the median forecast, and $\hat{y}^{(q)}_{i,t} = \tilde{P}_{q,i,t}$ for $q \in \{0.10, 0.50, 0.90\}$:
   - **WAPE (Weighted Absolute Percentage Error)** — well-defined despite zero-demand overnight hours:
     $$\text{WAPE} = \frac{\sum_{i,t} |y_{i,t} - \hat{y}_{i,t}|}{\sum_{i,t} y_{i,t}}$$
   - **Bias (Normalized Signed Error)** — positive indicates over-forecasting (waste risk), negative indicates under-forecasting (stockout risk):
     $$\text{Bias} = \frac{\sum_{i,t} (\hat{y}_{i,t} - y_{i,t})}{\sum_{i,t} y_{i,t}}$$
   - **Pinball Loss (Mean Quantile Loss)**:
     $$L_q(y, \hat{y}^{(q)}) = \max\big(q(y - \hat{y}^{(q)}),\; (q - 1)(y - \hat{y}^{(q)})\big)$$
     $$\text{pinballLoss} = \frac{1}{3N} \sum_{q \in \{0.10, 0.50, 0.90\}} \sum_{i,t} L_q(y_{i,t}, \hat{y}^{(q)}_{i,t})$$

4. **Champion Promotion Gates** (`/model-lab` promote workflow):
   1. `challenger.pinball_loss <= 0.98 * champion.pinball_loss` ($\ge 2\%$ relative Pinball Loss improvement).
   2. `challenger.wape <= champion.wape` (no point-accuracy regression).
   3. `abs(challenger.bias) <= 0.03` (overall bias within $\pm 3\%$).
   4. Empirical 80% prediction interval coverage $\text{Cov}_{80} \in [0.74, 0.86]$.
   5. No slice WAPE regression $> +0.02$ on top-20% revenue SKUs or weekend/Ramadan folds.
   6. Explicit `ds_admin` confirmation via `POST /v1/models/{modelVersionId}/promote`.

---

### 4.5 Decision Layer (Newsvendor Prep Formula & Worked MYR Example)

1. **Economic Cost & Critical Ratio Formulas**:
   - **Underage Cost (lost unit contribution margin)**: $C_u = \text{sellingPriceMyr} - \text{unitCostMyr}$ (`marginCuMyr`)
   - **Overage Cost (net unit waste cost)**: $C_o = \text{unitCostMyr} + \text{disposalCostMyr} - \text{salvageValueMyr}$ (`wasteCostCoMyr`)
   - **Critical Ratio**:
     $$CR = \frac{C_u}{C_u + C_o}$$
     *(Guardrails: if $C_u \le 0$, flag negative-margin SKU in `/settings` and clamp $CR = 0.50$; if $C_o \le 0$ — e.g. `salvageValueMyr >= unitCostMyr + disposalCostMyr` — floor $C_o = \max(\text{RM } 0.01,\; C_o)$ and clamp $CR \in [0.01, 0.99]$ to prevent $0/0$ or unbounded extrapolation.)*

2. **Piecewise-Linear Quantile Interpolation & Batch Rounding**:
   $$Q^*(CR) = \begin{cases}
   \frac{CR}{0.10} \cdot P_{10} & 0 < CR < 0.10 \\
   P_{10} + \frac{CR - 0.10}{0.40} \cdot (P_{50} - P_{10}) & 0.10 \le CR \le 0.50 \\
   P_{50} + \frac{CR - 0.50}{0.40} \cdot (P_{90} - P_{50}) & 0.50 < CR \le 0.90 \\
   P_{90} + \frac{CR - 0.90}{0.40} \cdot (P_{90} - P_{50}) & 0.90 < CR \le 1.00
   \end{cases}$$
   - **Batch & Shelf-Life Handling**: When `batch_size == 1`, `recommendedPrepQty = round(Q*)`. When `batch_size > 1` (e.g., 12-pc croissant tray), if $Q^* \le 0.5$, `recommendedPrepQty = 0`; for positive demand ($Q^* > 0.5$), `recommendedPrepQty = max(batch_size, round_nearest_batch(Q*, batch_size))` (rounding up when fractional remainder $\ge 0.5 \cdot \text{batch\_size}$, or `ceil` for hero items), ensuring non-zero demand never collapses to `0` trays. Items with `shelf_life_hours == 1` (hot hourly-fried counter batches such as Karipap) evaluate single-hour $(P_{10}, P_{50}, P_{90})$ directly; multi-hour `shelf_life_hours > 1` pastries (e.g., `4h` croissants) aggregate demand across their freshness wave minus projected unsold carry-over buffer.

3. **Verified Worked Example — Curry Puff (Karipap), `08:00–09:00 MYT`**:
   - **Inputs**: `sellingPriceMyr = RM 3.50`, `unitCostMyr = RM 1.10`, `disposalCostMyr = RM 0.00`, `salvageValueMyr = RM 0.00`, `batch_size = 1`, `shelf_life_hours = 1` (freshly fried hourly batch).
   - **Step 1 — Marginal Costs**:
     - $C_u = 3.50 - 1.10 = \mathbf{RM\ 2.40}$ (`marginCuMyr`)
     - $C_o = 1.10 + 0.00 - 0.00 = \mathbf{RM\ 1.10}$ (`wasteCostCoMyr`)
   - **Step 2 — Critical Ratio**:
     - $CR = \frac{2.40}{2.40 + 1.10} = \frac{2.40}{3.50} = \frac{24}{35} \approx \mathbf{0.6857}$
   - **Step 3 — Hourly Forecast Distribution** (`08:00–09:00 MYT`):
     - $P_{10} = 28\text{ pcs}$, $P_{50} = 40\text{ pcs}$, $P_{90} = 56\text{ pcs}$
   - **Step 4 — Piecewise Interpolation** ($0.50 < 0.6857 \le 0.90$):
     $$w = \frac{\frac{24}{35} - 0.50}{0.90 - 0.50} = \frac{\frac{13}{70}}{\frac{2}{5}} = \frac{13}{28} \approx 0.464286$$
     $$Q^* = 40 + \frac{13}{28} \times (56 - 40) = 40 + \frac{208}{28} = 40 + 7.4286 = \mathbf{47.43\text{ pcs}} \implies \mathbf{47\text{ pcs}}$$
   - **Step 5 — Economic Gain vs. Naive $P_{50}$ (`40 pcs`)**:
     - Because $C_u / C_o = 2.18$, holding +7 safety units maximizes expected profit. On a busy morning hitting `48 pcs`, naive `40 pcs` suffers 8 stockouts ($8 \times \text{RM } 2.40 = \text{RM } 19.20$ lost margin) whereas Newsvendor `47 pcs` loses only 1 sale ($\text{RM } 2.40$) — a **+RM 16.80 net margin gain** in a single hour. Conversely, low-margin/high-waste items ($C_u < C_o \implies CR < 0.50$) automatically interpolate below $P_{50}$ toward $P_{10}$.

---

### 4.6 `/v1` REST API Endpoints (FastAPI + Pydantic v2)

All authenticated routes require Bearer JWT (`chainId`, `role`, `outletIds[]`), enforce `chainId` tenant isolation from token claims, and serialize timestamps in `Asia/Kuala_Lumpur` (`+08:00`) and money in 2-decimal `MYR`.

| Endpoint | Method | Role | Pagination | Purpose |
|---|---|---|---|---|
| `/v1/ingest/pos-webhook` | `POST` | Webhook HMAC | Batch (`<= 500` lines) | Idempotent POS sales ingestion |
| `/v1/ingest/csv` | `POST` | `hq_ops`, `ds_admin` | Multipart upload | 90-day CSV onboarding + `DataQualityReport` |
| `/v1/prep/today` | `GET` | `supervisor`, `hq_ops` | Bounded by outlet (`<= 200` items) | Tablet `/today` prep list (`run_date == business_date` first, fallback on miss) merged with `prep_state` / `prep_tasks` + `freshness` banner |
| `/v1/prep/tasks/{taskId}` | `PATCH` | `supervisor` | — | 1-tap prep checkoff / override (`status`, `actualPreppedQty`, `idempotencyKey`) persisted to `prep_tasks` + Redis `prep_state` `HSET` |
| `/v1/forecasts` | `GET` | `hq_ops`, `ds_admin` | Bounded 168h series | Outlet × item × 7-day `HourlyForecastPoint[]` (`lastWeekActual`, `p10/p50/p90`) + `freshness` |
| `/v1/forecasts/grid` | `GET` | `hq_ops` | Cursor (`cursor`, `limit <= 200`) | Virtualized `TanStack Table` cross-item grid |
| `/v1/waste-logs` | `POST` | `supervisor`, `hq_ops` | — | 10-second waste log entry (computes `myrLoss` server-side) |
| `/v1/waste-logs` | `GET` | `supervisor`, `hq_ops` | Cursor (`cursor`, `limit <= 200`) | Paginated waste history |
| `/v1/waste-logs/summary` | `GET` | `supervisor`, `hq_ops` | — | Weekly kg, MYR loss, savings & reason breakdown |
| `/v1/models` | `GET` | `ds_admin`, `hq_ops` | Bounded (`<= 50`) | Champion & challenger `ModelVersion[]` |
| `/v1/models/{modelVersionId}/backtests` | `GET` | `ds_admin` | Bounded folds | Rolling-origin WAPE/Bias/Pinball & drift series |
| `/v1/models/{modelVersionId}/promote` | `POST` | `ds_admin` | — | Confirmed challenger -> champion atomic promotion |
| `/v1/outlets`, `/v1/outlets/{outletId}` | `GET`/`POST`/`PATCH` | `hq_ops`, `ds_admin` | Bounded (`<= 100`) | Outlet CRUD (`state`, `weekendPattern`, `schoolGroup`, `halalStatus`) |
| `/v1/items`, `/v1/items/{itemId}` | `GET`/`PATCH` | `hq_ops`, `ds_admin` | Cursor (`limit <= 200`) | `MenuItem` economics (`Cu`, `Co`, `CR`, `batchSize`) + `forecasts` Newsvendor re-projection & cache `fc_ver` bump |

#### Representative Pydantic v2 JSON Schemas

- **`GET /v1/prep/today?outletId=out_bangsar_01&businessDate=2026-11-26`** (`200 OK`):
  ```json
  {
    "outletId": "out_bangsar_01",
    "businessDate": "2026-11-26",
    "timezone": "Asia/Kuala_Lumpur",
    "modelVersionId": "lgbm_q_v2.4.0",
    "isFallback": false,
    "freshness": {
      "status": "READY",
      "sourceRunDate": "2026-11-26",
      "generatedAtMyt": "2026-11-26T01:38:10+08:00",
      "banner": null
    },
    "tasks": [
      {
        "taskId": "tsk_out_bangsar_01_itm_curry_puff_08",
        "outletId": "out_bangsar_01",
        "itemId": "itm_curry_puff",
        "itemName": "Curry Puff (Karipap)",
        "station": "Pastry Counter",
        "hour": 8,
        "recommendedPrepQty": 47,
        "p10": 28.0,
        "p50": 40.0,
        "p90": 56.0,
        "criticalRatio": 0.6857,
        "drivers": ["Morning Rush", "Light Rain"],
        "status": "pending",
        "actualPreppedQty": null
      }
    ]
  }
  ```
- **`GET /v1/forecasts?outletId=out_bangsar_01&itemId=itm_curry_puff&startDate=2026-11-26&days=7`** (`200 OK` — `HourlyForecastPoint[]`):
  ```json
  {
    "outletId": "out_bangsar_01",
    "itemId": "itm_curry_puff",
    "timezone": "Asia/Kuala_Lumpur",
    "modelVersionId": "lgbm_q_v2.4.0",
    "criticalRatio": 0.6857,
    "isFallback": false,
    "freshness": {
      "status": "READY",
      "sourceRunDate": "2026-11-26",
      "generatedAtMyt": "2026-11-26T01:38:10+08:00",
      "banner": null
    },
    "points": [
      {
        "hour": 8,
        "tsMyt": "2026-11-26T08:00:00+08:00",
        "p10": 28.0,
        "p50": 40.0,
        "p90": 56.0,
        "actual": null,
        "lastWeekActual": 38.0,
        "recommendedPrepQty": 47
      }
    ]
  }
  ```

- **`POST /v1/waste-logs`** Request:
  ```json
  {
    "outletId": "out_bangsar_01",
    "itemId": "itm_curry_puff",
    "kg": 1.02,
    "qtyUnits": 12,
    "reason": "end_of_day_unsold",
    "idempotencyKey": "cli_uuid_8b21f01a"
  }
  ```
- **`POST /v1/waste-logs`** Response (`201 Created` — `WasteLogEntry`):
  ```json
  {
    "wasteLogId": "wst_01JDF92K",
    "outletId": "out_bangsar_01",
    "itemId": "itm_curry_puff",
    "businessDate": "2026-11-26",
    "kg": 1.02,
    "qtyUnits": 12,
    "myrLoss": 13.20,
    "reason": "end_of_day_unsold",
    "loggedAt": "2026-11-26T22:05:12+08:00"
  }
  ```

- **Cursor Pagination Envelope (`GET /v1/forecasts/grid`, `GET /v1/waste-logs`, `GET /v1/items`)**:
  ```json
  {
    "items": [],
    "pageInfo": {
      "nextCursor": "eyJsYXN0SWQiOiJ3c3RfMDFKRE...In0=",
      "hasMore": true,
      "limit": 100
    }
  }
  ```

---

### 4.7 Redis Caching (Keys, TTLs, Version-Bump Invalidation & 5–6 AM MYT Stampede Protection)

1. **Key Schema & TTLs** (`ver` = monotonic version token stored in `sisa:v1:fc_ver:{chain_id}:{business_date}`):

   | Key Pattern | Value | Base TTL (+Jitter) | Invalidation / Mutation Trigger |
   |---|---|---|---|
   | `sisa:v1:fc_ver:{chain}:{date}` | Version string (`"20261126T0332Z"`) | `48h` | Atomic `SET` after `03:30 MYT` pre-warm, `/model-lab` promote, or `PATCH /v1/items/{itemId}` (post Newsvendor re-projection) |
   | `sisa:v1:fc_status:{chain}:{date}` | JSON `{ status, sourceRunDate, generatedAtMyt, banner }` | `48h` | Nightly completion (`READY`) or `03:45 MYT` fallback gate (`FALLBACK_*`) |
   | `sisa:v1:today:{chain}:{outlet}:{date}:v{ver}` | Immutable base `GET /v1/prep/today` schedule (`~20–30 KB`, default `pending`) | `24h + rand(0..1800s)` | Version bump (`v{ver}`) — zero `KEYS`/`SCAN` wildcard deletes; read path overlays `prep_state` |
   | `sisa:v1:prep_state:{chain}:{outlet}:{date}` | Redis hash `{ task_id -> {status, actualPreppedQty, updatedAt}, _hydrated: "1" }` | `48h` | Atomic `HSET` on `PATCH /v1/prep/tasks/{taskId}` (after MongoDB `prep_tasks` upsert); hydrated from `prep_tasks` on cold miss |
   | `sisa:v1:fc:{chain}:{outlet}:{item}:{start}:d{days}:v{ver}` | `GET /v1/forecasts` 7d JSON (`~8 KB`) | `12h + rand(0..900s)` | Version bump (`v{ver}`) |
   | `sisa:v1:items:{chain}:v{settings_ver}` | Active `MenuItem[]` economics map | `6h + rand(0..600s)` | `INCR sisa:v1:settings_ver:{chain}` on `PATCH /v1/items/{itemId}` |
   | `sisa:v1:waste_sum:{chain}:{outlet_or_all}:{week}` | Weekly waste kg/MYR aggregates | `300s + rand(0..30s)` | Explicit `DEL` on `POST /v1/waste-logs` |
   | `sisa:v1:lock:{resource_hash}` | Singleflight lock (`SET NX EX 10`) | `10s` | Lua compare-and-delete after MongoDB fill |

   - **Checkoff Merge & Economics Re-Projection Rules**:
     - **`GET /v1/prep/today` & `PATCH /v1/prep/tasks/{taskId}`**: `GET /v1/prep/today` issues a 2-command Redis pipeline (`GET today` + `HGETALL prep_state`) in 1 RTT and merges live `status` and `actualPreppedQty` onto each task in `< 0.5 ms` (if `prep_state` lacks `_hydrated`, it reads `prep_tasks` in MongoDB once and populates the hash). `PATCH /v1/prep/tasks/{taskId}` upserts `prep_tasks` in MongoDB first, then issues `HSET sisa:v1:prep_state:{chain}:{outlet}:{date} {taskId} ...` without touching `fc_ver`.
     - **`PATCH /v1/items/{itemId}`**: When `unitCostMyr`, `sellingPriceMyr`, `disposalCostMyr`, `salvageValueMyr`, or `batchSize` changes, the API updates `items`, bumps `INCR sisa:v1:settings_ver:{chain}`, recomputes `critical_ratio_used` and `recommended_prep_qty` across active `target_date >= today_myt` `forecasts` docs for that `item_id` (and dynamically recomputes `Q*(CR)` on `/v1/prep/today` & `/v1/forecasts` cache-fill from the latest `sisa:v1:items:{chain}:v{settings_ver}` economics + `(p10, p50, p90)` quantiles) **before** atomically bumping `fc_ver` — ensuring bumped cache reads never serve stale pre-edit prep quantities.
     - **Explicit `run_date == business_date` Lookup**: Both `03:30 MYT` pre-warm and `/v1/prep/today` cache-miss fills query `{ chain_id, outlet_id, target_date: business_date, run_date: business_date, is_active: true }` explicitly first (`O(1)` per item), falling back to `run_date < business_date` (`$sort: { run_date: -1 }`, `$first` per `item_id`) only when `fc_status != READY` or item coverage is incomplete.

2. **5:00–6:00 AM MYT Stampede Protection (4 Layers)**:
   - **Layer 1 — `03:30 MYT` Pre-Warm Before Atomic Flip**: The worker pre-populates `sisa:v1:today:...` for all active outlets under a new `:v{ver}` *before* flipping `fc_ver`, yielding `> 99%` Redis cache hits when 1,000 supervisors open `/today` at `05:00 MYT`.
   - **Layer 2 — Distributed Singleflight Lock**: On any cache miss, one API coroutine acquires `SET sisa:v1:lock:{key} {token} NX EX 10`; concurrent callers back off `50–150 ms` (jittered, max 3 retries) and read the newly filled key instead of querying MongoDB simultaneously.
   - **Layer 3 — Jittered TTLs**: Random `5–10%` TTL jitter prevents synchronized key expirations across outlets.
   - **Layer 4 — Stale-While-Revalidate (SWR)**: Cached payloads embed `softExpireAt` (`6h`) inside a `24h` Redis hard TTL; requests after `softExpireAt` return immediately while triggering one singleflight-guarded background refresh.

---

### 4.8 Jobs (Nightly Schedule < 04:00 MYT, Retries, DLQ & Idempotent Re-Runs)

1. **Nightly Pipeline Schedule (MYT, UTC+8 — ARQ + Redis Broker)**:

   | Time (MYT) | Stage | Action & Timing Budget |
   |---|---|---|
   | **00:30** | **Ingestion Cutoff & Snapshot** | Fix `cutoff_ts = 00:30 MYT`; drain queued webhook/CSV batches; record outlet completeness watermark (`~5 min`). |
   | **00:45** | **Shared Feature Build** | Run `sisa_features` chain-by-chain (`50` batches of `3,000` series) over `sales.ts < cutoff_ts` + MY holidays/school/Ramadan/weather (`4–10 min`). |
   | **01:00** | **Train (Weekly Sun Burst) / Infer (Daily)** | *Weekly Sun*: Offload global `lgbm_quantile` retrain on stratified `15M`-row sample + 8-fold backtest to ephemeral `4 vCPU / 8 GB` Fly.io `performance-2x` burst container (`~12–18 min`, `~$0.20/run`), keeping `CPX22` free of `3.2–3.8 GB` retrain RAM spikes. *Daily (`Mon–Sun` on `CPX22`)*: Load Champion LightGBM + `statsforecast` baselines, score `150k` series × `168h` (`25.2M` pts), apply Newsvendor `Q*(CR)`, bulk upsert `1.05M` `forecasts` docs (`21–33 min` total on `4 vCPU`, `38–54 min` total on `CPX22` at `< 1.5 GB` RAM). |
   | **02:00–03:30** | **90-Minute Recovery Buffer** | Absorbs transient Atlas throttling or automated per-chain retries with `126+ min` safety margin before `04:00 MYT`. |
   | **03:30** | **Redis Pre-Warm & Atomic Flip** | Batch-write `sisa:v1:today:...` for all `1,000` outlets under new `:v{ver}`, then atomically set `fc_ver` and `fc_status = "READY"` (`~1–5 min`). |
   | **03:45** | **Health Check & Fallback Gate** | Verify expected `(outlet, item)` count per chain. Any incomplete chain flips `fc_status` to `FALLBACK_PRIOR_HORIZON` (or `FALLBACK_SHIFTED_DAY`) and alerts on-call ops. |
   | **04:00** | **Hard SLA Deadline** | 100% of outlets ready ahead of `05:00 MYT` kitchen opening. |

2. **Retry Policy**:
   - **Transient errors** (MongoDB transient write/network error, weather API 5xx, Redis timeout): **Exponential backoff + jitter**, `max_retries = 5`:
     $$\text{delay}_k = \min(300\text{s},\; 15\text{s} \cdot 2^k) \times \mathcal{U}(0.5, 1.0),\quad k \in \{0..4\}$$
   - **Deterministic errors** (Pydantic validation failure, corrupt artifact, missing SKU economics): **Fail fast** (`max_retries = 0`) straight to DLQ.

3. **Dead-Letter Queue (DLQ) & Alerting**:
   - Exhausted/non-retryable tasks persist a record in MongoDB `job_dlq` + Redis `sisa:dlq:nightly` (`{ task_id, chain_id, business_date, stage, error_type, traceback, attempt_count, failed_at }`) and emit an immediate Telegram/Slack/PagerDuty alert with replay instructions.

4. **Idempotent Re-Runs Keyed by `(chain_id, business_date)`**:
   - Each chain run claims `{ chain_id, business_date }` in `job_runs` (`unique` index) with deterministic `cutoff_ts = business_date 00:30 MYT` and ARQ deterministic `job_id = "infer:{chain_id}:{business_date}"`.
   - `forecasts` writes use `UpdateOne({ chain_id, outlet_id, target_date, item_id, run_date }, { $set: ... }, upsert=True)`.
   - Re-running a failed chain produces identical forecasts and zero duplicate documents or tasks.

---

## 5. Scale & Reliability

### 5.1 What Breaks First at `10×` Chains (`500` Chains / `10,000` Outlets / `1,500,000` Series)

| Bottleneck | Failure Mode at `10×` (`1.5M` Series, `252M` Forecast Rows/Night) | Threshold Where Launch Arch Breaks |
|---|---|---|
| **1. Nightly Compute SLA (`04:00 MYT`)** | Single-worker sequential inference + ETS grows `10×` to **`~220–500 min`**, missing `04:00 MYT`. | `> ~180–220 chains` on 1 worker |
| **2. MongoDB Atlas M10 (`2 GB` RAM / IOPS)** | Compound indexes + active 90d buckets exceed `2 GB` WiredTiger cache -> eviction storms; `10.5M` forecast upserts saturate M10 IOPS (`~3k` IOPS), spiking `/v1/prep/today` p95 past `300 ms`. | `> ~50–80 chains` on M10 |
| **3. Training RAM Ceiling** | Weekly stratified sample (`~100M+` rows at 10×) exceeds `4–8 GB` VM RAM and OOMs. | `> ~30 chains` if un-batched; `> ~100 chains` on 8 GB VM |
| **4. Redis Memory & `05:00 MYT` Surge** | `10,000` outlets (`~300 MB` Day-1 keys + `/forecasts` slices) overflows `512 MB` Redis and risks connection-pool saturation. | `> ~250 chains` on `512 MB` Redis |
| **5. POS Webhook Rush Bursts** | `10×` lunch/dinner rush (`100–200 req/s` sustained, `1,000+ req/s` burst) saturates synchronous webhook handlers. | `> ~150 chains` without buffered ingestion |

### 5.2 Partitioning & Sharding Strategy

- **Tenant-First MongoDB Shard Key**: Shard `sales` and `forecasts` on **`{ chain_id: 1, outlet_id: 1 }`**. Leading with `chain_id` routes 100% of API reads and per-chain ML batches to **1 shard** (zero scatter-gather), while `outlet_id` prevents jumbo chunks for large 50-outlet chains.
- **ARQ Worker Fan-Out**: Enqueue `N` independent `infer:{chain_id}:{business_date}` jobs (`500` at 10×) consumed by **`10–15` stateless worker replicas**, restoring total nightly wall-clock time to **`< 35 minutes`** with `< 1.5 GB` RAM per replica.
- **Redis Key Prefixing**: Use `{chain_id}` hash tags (`sisa:v1:today:{chain_id}:{outlet_id}:...`) so multi-key pipelines per chain stay single-slot in Redis Cluster.

### 5.3 Graceful Degradation — Fallback to Yesterday's Forecast + Visible Banner

Because every nightly batch materializes a **7-day rolling horizon (`D+1..D+7`)**, Sisa degrades across three non-blocking tiers if the `04:00 MYT` SLA is missed:

1. **Tier 1 Fallback (`FALLBACK_PRIOR_HORIZON` — preferred)**:
   - If `run_date = T` is missing for `target_date = T`, `GET /v1/prep/today` and `GET /v1/forecasts` query `forecasts` for `target_date = T` with the latest prior `run_date < T` (yesterday's `D+2` projection, or `D+3..D+7`).
   - *Why it stays accurate*: Yesterday's `D+2` forecast was *already computed specifically for today's exact weekday, Malaysian holiday/Ramadan flags, and hourly profile* — losing only the last 24h of sales lags.
2. **Tier 2 Fallback (`FALLBACK_SHIFTED_DAY` — cold-start/emergency)**:
   - For newly onboarded outlets lacking multi-day priors, shift yesterday's `D+1` curve forward `+24 hours` and highlight higher uncertainty in the banner.
3. **Tier 3 Fallback (`CLIENT_OFFLINE_CACHE`)**:
   - If the API itself is unreachable, `/web` Service Worker + `IndexedDB` (`sisa:today-prep-state`) serves the last synced prep list offline.
4. **Unified API & UI Banner Contract**:
   ```json
   {
     "isFallback": true,
     "freshness": {
       "status": "FALLBACK_PRIOR_HORIZON",
       "sourceRunDate": "2026-11-25",
       "generatedAtMyt": "2026-11-25T01:42:10+08:00",
       "banner": {
         "severity": "warning",
         "title": "Using yesterday's 7-day forecast for today",
         "message": "Last night's 04:00 MYT forecast refresh did not complete. Prep targets below come from 25 Nov's Day+2 projection — double-check hero items before peak rush."
       }
     }
   }
   ```
   - **UI Requirement**: `/today` and `/forecasts` render a persistent, high-contrast amber warning banner (`role="status"`) whenever `isFallback === true`, while keeping all `>= 44×44 px` prep tap targets and `/waste` logging fully operational.

---

## 6. Architecture Decision Records (ADRs) & "What I'd Revisit at 10×"

### ADR-001: MongoDB 7 (Time-Series + Document Model) vs. PostgreSQL + TimescaleDB
- **Status**: Accepted
- **Context**: Sisa ingests heterogeneous POS webhook/CSV sales payloads, stores `150k–1.5M` hourly SKU-outlet series, serves 24h-packed P10/P50/P90 prep lists at `p95 < 300 ms`, and must ship with **2 devs in 10 weeks** under `< USD 100/mo`.
- **Decision**: Use **MongoDB 7** (`sales` native Time-Series collection with `metaField`, `forecasts` as 24h-packed day-bucket documents with `expires_at` TTL, and `pymongo.AsyncMongoClient`).
- **Alternatives Considered**: **PostgreSQL 16 + TimescaleDB** (strong relational ACID, SQL window functions, hypertable compression; requires relational migrations, rigid schemas across POS adapters, and wide joins or JSONB workarounds for nested 24h prep payloads, with higher managed Singapore hosting cost).
- **Consequences**:
  - *Pros*: Single operational database; `~85%` time-series `zstd` compression (`~18 B/point`); 1-doc read per `(outlet, item, date)` without `24×` row joins; native TTL expiration for `D+2..D+7` forecasts.
  - *Cons*: No `unique` constraints on time-series collections (requires `ingestion_dedup`); no SQL joins for ad-hoc cross-chain BI; Atlas M10 `2 GB` RAM ceiling requires strict index discipline.
- **Reversal Trigger**: Expanding scope into multi-entity procurement/inventory ledgers requiring cross-table ACID transactions (POs, GRNs, invoices) or heavy SQL BI directly on OLTP data.

### ADR-002: One Global LightGBM Quantile Model vs. Per-Series Statistical Models
- **Status**: Accepted
- **Context**: `150,000` Malaysian F&B series share strong calendar/climate drivers (federal/state holidays, KPM school holidays, Ramadan *buka puasa* shifts, rain) alongside cold-start SKUs and sparse hourly counts.
- **Decision**: Train **one global LightGBM model per quantile** (`alpha = 0.10, 0.50, 0.90`) across all chains/outlets/items, using `statsforecast` (`SeasonalNaive`, `AutoETS`) as rolling-origin baselines and `< 14`-day cold-start fallbacks.
- **Alternatives Considered**: **Per-series `AutoETS` / `ARIMA` / `Prophet` (`150,000` independent models)** (cannot pool cross-outlet Ramadan/holiday/weather effects, performs poorly on new SKUs/outlets, and costs `3–10×` more CPU).
- **Consequences**:
  - *Pros*: Cross-learning boosts accuracy on sparse items and rare calendar events; single MLflow model trio (`P10/P50/P90`); vectorized `25.2M`-point inference finishes in `~5–14 min`.
  - *Cons*: Risk of over-smoothing idiosyncratic outlets without hierarchical categorical features; weekly global training needs a stratified `15M`-row matrix.
- **Reversal Trigger**: If `/model-lab` backtests show global WAPE trailing per-chain tuned models by `> 2%` -> partition into per-vertical (`kopitiam` / `cafe` / `bakery`) or per-chain fine-tuned LightGBM models.

### ADR-003: ARQ (`asyncio` + Redis) vs. Celery
- **Status**: Accepted
- **Context**: Nightly inference, CSV backfill normalization, and Redis pre-warming are `asyncio` I/O workflows (`pymongo.AsyncMongoClient`, HTTP weather fetches, Redis) interleaved with Polars/LightGBM bursts, operated by 2 devs on a `4 GB` RAM VM.
- **Decision**: Use **ARQ** (async Redis job queue) for scheduled nightly dispatch and background tasks.
- **Alternatives Considered**: **Celery** (mature ecosystem and Canvas DAGs, but sync-first requiring event-loop bridges for `AsyncMongoClient`, `~200–400 MB` higher worker pool RAM overhead, and RabbitMQ operational pressure for reliable ack/DLQ).
- **Consequences**:
  - *Pros*: Native `async/await` sharing FastAPI + Pydantic v2 code; `~80 MB` idle footprint; reuses Redis 7; native job deduplication (`infer:{chain_id}:{business_date}`) and exponential backoff retries.
  - *Cons*: Lacks a built-in DAG lineage UI (Flower/Dagster) and relies on Redis `AOF` durability for queued jobs.
- **Reversal Trigger**: Multi-stage ML DAGs requiring visual lineage, GPU/CPU heterogeneous pools, and multi-step backfill orchestration -> migrate scheduling to **Dagster** or **Temporal**.

### 6.4 What I'd Revisit at `10×` (`500` Chains / `1.5M` Series)

1. **Offload 90-Day ML Reads from OLTP MongoDB to R2 Parquet + DuckDB**: Stream daily closed `sales` to partitioned Parquet (`chain_id/date`) in Cloudflare R2 so nightly `sisa_features` extraction reads columnar Parquet instead of scanning operational MongoDB.
2. **Sharded MongoDB Cluster (M30/M40+) with Dedicated Analytics Read Replica**: Shard `sales` and `forecasts` on `{ chain_id: 1, outlet_id: 1 }` and isolate HQ `/forecasts/grid` scans onto secondaries.
3. **Ephemeral Fan-Out Workers (Fly Machines / Kubernetes Spot Jobs)**: Scale `10–15` stateless workers over `chain_id` queues (`< 35 min` SLA at 10×) plus a `64 GB` spot worker for weekly global LightGBM training.
4. **Buffered POS Webhook Ingestion**: Front `POST /v1/ingest/pos-webhook` with a Redis Stream / SQS buffer so lunch-rush spikes ack in `< 20 ms` and flush in 5-second micro-batches.
5. **Multi-AZ Managed Redis (`4+ GB`)**: Separate cache and broker instances with probabilistic early expiration (`PER`) to absorb `10,000`-outlet `05:00 MYT` openings.
6. **Workflow Orchestrator Upgrade**: Replace ARQ cron triggers with **Dagster** (or **Temporal**) for DAG observability, SLA alerting, and automated challenger canary rollouts.
