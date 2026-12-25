# Sisa: Hourly Demand Forecasting & Newsvendor Prep Planning for Malaysian F&B

*One-Page Data Science & ML Systems Case Study (5-Minute Walkthrough)*

---

## 1. Business Problem & Unit Economics (~45s)

Multi-outlet Malaysian F&B chains (5–50 kopitiams, cafés, and bakeries) decide hourly prep volumes before **05:00 MYT** using static rules of thumb. Point-estimate averages fail because perishables have **asymmetric economics**: running out of a hot pastry loses full contribution margin ($C_u$), while over-prepping loses unit ingredient cost plus disposal ($C_o$).

- **Scale**: 50 chains × 20 outlets × 150 SKUs = **150,000 active hourly series** (`25.2M` hourly predictions/night across a 168-hour horizon).
- **SLAs**: Nightly forecasts persisted & cached before **04:00 MYT**, `/today` read **p95 < 300 ms**, **99.5% uptime**, and **< USD 100/month** launch infrastructure (`$88/mo` in Singapore).

---

## 2. Malaysian Domain Feature Engineering & Leakage Controls (~60s)

Offline training and nightly batch inference share a single pure-Polars package (**`sisa_features_v1.3`**, `52` model features) enforced at every DataFrame boundary with **Pandera** and verified by **Hypothesis** property tests:

- **Strict Causality**: Every query filters `sales.ts < obs_end_utc` (`00:30 MYT`), masking future lags (`lag_1h` for `h > 1`, `lag_24h` for `h > 24`) while preserving weekly anchors (`lag_168h`, `lag_336h`, `lag_504h`, `same_hour_roll_mean_4w`). Property tests prove mutating future sales leaves `build_feature_frame()` invariant.
- **Malaysian Localization**:
  - *State Calendars*: Federal + state public holidays, KPM School Groups A vs B, and `FRI_SAT` vs `SAT_SUN` weekends (including Johor's Jan/Feb 2025 transitions).
  - *Ramadan & Astronomical Maghrib*: Computes local *Maghrib* sunset (`17:30–20:00 MYT` from `lat/lon`) interacted with `halal_status` to model daytime dine-in contraction (`07–16 MYT`) and steep *tapau* / *buka puasa* surges (`17–20 MYT`).
  - *Weather Alignment*: Joins `weather_grid_id` precipitation (`is_rain >= 0.5 mm`, `is_heavy_rain >= 5.0 mm`) matching `01:00 MYT` forecast availability.

---

## 3. Model Hierarchy & Quantile Calibration (~60s)

| Stage | Model | Purpose |
|---|---|---|
| **Baseline** | `SeasonalNaive(168h)` | Same outlet-item-weekday-hour anchor + `< 14-day` cold-start fallback |
| **Benchmark** | `AutoETS(24h)` | Per-series exponential smoothing benchmark with 80% intervals |
| **Champion** | Global `LightGBM Quantile` (`0.10 / 0.50 / 0.90`) | Pools cross-outlet holiday, Ramadan, and weather signals across `8` native categoricals; clamps `>= 0` and sorts `P10 <= P50 <= P90` to eliminate quantile crossing |

- **Repository Baseline (`ml/benchmarks/champion_baseline.json`)**: On the deterministic 4-fold `chn_kopi_kawan` benchmark, `lgbm_q_v2.5.0` achieves **`WAPE = 0.2094`**, **`Pinball Loss = 1.8646`**, and **`Cov80 = 0.7576`** (open hours), evaluated across 8 weekly rolling folds in full bootstrap training (`ml/sisa_ml/bootstrap.py`).
- **Champion Promotion**: Requires passing **all 5 quantitative gates** (`Pinball <= 0.98x`, `WAPE <= champion`, `|Bias| <= 3%`, `Cov80 in [0.74, 0.86]`, and `<= +2.0 pp` slice regression on top-20% SKUs, weekends, and Ramadan) plus `ds_admin` approval.

---

## 4. Newsvendor Economic Decision Layer (~45s)

Predicted `(P10, P50, P90)` distributions map directly to profit-maximizing prep quantities via critical ratio $CR = \frac{C_u}{C_u + C_o}$ (clamped `[0.01, 0.99]`):
- **Worked Anchor (Karipap, `08:00–09:00 MYT`)**: Selling price `RM 3.50`, unit cost `RM 1.10` $\implies C_u = \text{RM } 2.40$, $C_o = \text{RM } 1.10$, **$CR = 0.6857$**.
- Piecewise-linear quantile interpolation over `(28, 40, 56)` selects **`47 pcs`** (vs. naive `P50 = 40 pcs`), generating **+RM 16.80/hour** net margin gain on a `48-pc` rush. Multi-hour pastries (`shelf_life_hours > 1`) run a FIFO carry-over wave simulation before batch rounding.

---

## 5. `< USD 100/mo` Production, Testing & Observability (~60s)

- **Lean Singapore Architecture (`$88/mo`)**: MongoDB 7 (`zstd` Time-Series `sales` + `24h`-packed `forecasts` cutting document writes `24×`) + Hetzner `CPX22` (FastAPI, ARQ chain-streamed worker `< 1.5 GB` RAM, Redis 7 pre-warm + singleflight cache) + weekly Fly.io `performance-2x` burst retrain (`~$0.20/run`).
- **Zero-Downtime Reliability**: 3-tier forecast fallback (`READY` -> `FALLBACK_PRIOR_HORIZON` -> `FALLBACK_SHIFTED_DAY` -> offline Service Worker + `IndexedDB`) plus directory-mounted Nginx blue-green API cutover & instant rollback (`infra/deploy/blue_green.py`).
- **Automated Quality & Drift Gates**:
  - **CI Backtest Gate**: `python -m sisa_ml.backtest.ci_gate` fails CI if candidate WAPE regresses `> +2.0 pp` vs `champion_baseline.json`.
  - **Observability**: OpenTelemetry traces + Prometheus metrics (`/metrics`) feeding 4 provisioned Grafana dashboards (`API Latency`, `Job Duration`, `Forecast Bias by Outlet`, `Feature Drift PSI > 0.25`) and runbook-linked alerts.

---

## 6. Key Takeaways & What I'd Revisit at `10×`

1. **Decision-centric ML beats pure point accuracy**: Modeling `P10/P50/P90` + Newsvendor `CR` turns a `~21%` WAPE model into direct MYR margin protection.
2. **Contract-first pipelines prevent silent ML decay**: Sharing `sisa_features` with Pandera contracts, Hypothesis invariants, and a repo-anchored CI WAPE gate catches leakage and regressions before deploy.
3. **At `10×` (`500` chains / `1.5M` series)**: Offload 90-day ML scans from OLTP MongoDB to R2 Parquet + DuckDB, shard MongoDB on `{chain_id, outlet_id}`, and fan out `10–15` stateless ARQ workers over `chain_id` queues.
