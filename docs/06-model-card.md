# Sisa Demand Forecasting & Newsvendor Model Card

**Model Family**: `lgbm_q_v2.5.0` (Champion Candidate), `ets_mstl_v1.4.0` (Benchmark), `seasonal_naive_v1.0.0` (Baseline & Cold-Start Fallback)  
**Feature Pipeline**: `sisa_features_v1.3` (`52` model features, pure Polars + Pandera boundary contracts)  
**Decision Layer**: Newsvendor `Q*(CR)` over hourly `(P10, P50, P90)` quantiles with FIFO freshness-wave carry-over  
**Operational Scope**: Multi-outlet Malaysian F&B chains (`Asia/Kuala_Lumpur` MYT, UTC+8; `MYR / RM`), 168-hour (`7-day`) rolling horizon

---

## 1. Model Overview & Intended Use

Sisa forecasts hourly unit demand $y_{c,o,i,t}$ per `(chain_id, outlet_id, item_id, hour)` across a 7-day (`168-hour`) horizon starting `00:00 MYT` after a strict **`00:30 MYT` point-in-time observation cutoff** (`obs_end_utc`). Outputs feed a Newsvendor prep-quantity optimizer that balances contribution margin loss from stockouts ($C_u$) against spoilage waste cost ($C_o$), producing station-by-hour kitchen prep tasks before **04:00 MYT**.

### Intended Users & Decisions
- **Outlet Supervisors (`/today`)**: Execute rounded batch prep quantities per kitchen station and hour.
- **HQ Operations (`/forecasts`, `/waste`)**: Inspect 7-day P10–P90 demand bands and outlet spoilage trends.
- **Data Science Admins (`/model-lab`)**: Audit rolling-origin backtests, slice stability, and drift before promoting challengers.

### Out-of-Scope Uses
- Automated supplier purchase orders, raw-material ERP procurement, or dynamic menu pricing.
- Individual customer profiling or staff performance scoring (prohibited by design and Malaysia PDPA controls).

---

## 2. Feature Pipeline (`sisa_features_v1.3` — 52 Features)

All offline backtesting, training, and nightly batch serving import the identical `ml/sisa_features` package (`build_feature_frame`, `build_training_frame`, `to_lgbm_matrix`), eliminating training-serving skew. Every DataFrame boundary is enforced by Pandera (`ml/sisa_features/contracts.py`).

### Point-in-Time & Leakage-Free Contract
1. **Strict Observation Cutoff**: `sales_hourly` is filtered strictly by `sales.ts < obs_end_utc` before any lag or rolling calculation. Future sales mutations at `ts >= obs_end_utc` leave `build_feature_frame()` identically unchanged (verified via Hypothesis property tests).
2. **Horizon-Consistent Lag Masking**: `lag_1h` is `null` for all `horizon_hours > 1`; `lag_24h` is `null` for all `horizon_hours > 24`. Weekly anchors (`lag_168h`, `lag_336h`, `lag_504h`, `same_hour_roll_mean_4w`, `same_hour_roll_std_4w`) remain observed across the full 168-hour horizon.
3. **Zero-Filled Active Grid**: Closed and zero-sale operating hours between `first_sale_day_start_utc` and `obs_end_utc` are zero-filled before rolling means (`roll_mean_7d`, `roll_mean_28d`), preventing upward bias.

### Feature Groups (`52` Total Features + `4` Meta Columns)

| Group | Count | Features (`FEATURE_COLUMNS`) | Malaysian Domain Controls |
|---|---|---|---|
| **Entity Categoricals** | 7 | `chain_id`, `outlet_id`, `item_id`, `category`, `station`, `state`, `halal_status` | Native LightGBM categoricals (`CategoricalDtype` validated by Pandera) |
| **Calendar & Cyclical** | 10 | `hour_of_day`, `hour_sin`, `hour_cos`, `day_of_week`, `dow_sin`, `dow_cos`, `is_weekend`, `is_payday_window`, `horizon_hours`, `horizon_day` | Resolves `FRI_SAT` vs `SAT_SUN` weekends (including Johor's Jan 2025 shift) and MY payday window (`25..31, 1..5`) |
| **Lags & Rolling Stats** | 11 | `lag_1h`, `lag_24h`, `lag_168h`, `lag_336h`, `lag_504h`, `same_hour_roll_mean_4w`, `same_hour_roll_std_4w`, `roll_mean_7d`, `roll_std_7d`, `roll_mean_28d`, `zero_sales_rate_28d` | Strict causal `sales.ts < obs_end_utc`; non-negative float bounds |
| **Public Holidays** | 6 | `is_national_holiday`, `is_state_holiday`, `is_holiday_eve`, `is_post_holiday`, `is_long_weekend`, `holiday_type` | Federal + state-scoped holidays (Thaipusam, Kaamatan, Gawai, Sultan birthdays, Hari Raya, CNY, Deepavali) |
| **KPM School Holidays** | 3 | `is_school_holiday`, `school_holiday_day_num`, `is_school_holiday_weekend` | Group A (`Kedah`, `Kelantan`, `Terengganu`) vs Group B (including Johor's Feb 2025 switch) |
| **Ramadan & Maghrib** | 10 | `is_ramadan`, `ramadan_day_index`, `is_first_week_ramadan`, `is_last_10_nights`, `minutes_to_maghrib_myt`, `is_sahur_window`, `is_ramadan_daytime_fast`, `is_pre_buka_tapau_surge`, `is_buka_puasa_peak`, `is_moreh_supper` | Astronomical *Maghrib* sunset time (`17:30–20:00 MYT`) by `(lat, lon)`; disjoint shift flags capturing halal daytime contraction & `17–20 MYT` *buka puasa* surge |
| **Weather** | 5 | `temp_c`, `precip_mm`, `is_rain`, `is_heavy_rain`, `precip_roll_3h_mm` | Joined by `weather_grid_id`; `is_rain >= 0.5 mm`, `is_heavy_rain >= 5.0 mm` |

*(Meta columns excluded from model inputs: `ts`, `business_date`, `is_open_hour`, `cutoff_ts`.)*

---

## 3. Model Hierarchy & Training Details

| Stage | Version ID | Algorithm | Role |
|---|---|---|---|
| **Stage 1** | `seasonal_naive_v1.0.0` | `statsforecast.models.SeasonalNaive(season_length=168)` | Baseline + `< 14-day` cold-start fallback; `P10/P90` from trailing 4-week empirical residual quantiles |
| **Stage 2** | `ets_mstl_v1.4.0` | `statsforecast.models.AutoETS(season_length=24)` | Per-series exponential smoothing benchmark with native 80% intervals |
| **Stage 3** | `lgbm_q_v2.5.0` | 3 global `LGBMRegressor(objective="quantile", alpha in {0.10, 0.50, 0.90})` | Global cross-outlet/item champion candidate trained on open hours (`is_open_hour == True`) |

- **Monotonicity & Closed-Hour Guard**: Closed hours (`is_open_hour == False`) are zero-masked, and every prediction row is clamped `>= 0` and sorted monotonically (`P10 <= P50 <= P90`), enforced at output by `validate_forecast_output()` (`ml/sisa_ml/contracts.py`).
- **Artifacts**: Logged to MLflow (`ml/sisa_ml/mlflow_registry.py`) and tracked in MongoDB `model_versions` (partial unique index ensuring at most one `champion` per scope).

---

## 4. Economic Decision Layer (Newsvendor `Q*(CR)`)

Forecast quantiles feed `ml/sisa_ml/newsvendor.py` and `api/app/services/forecast_helpers.py`:
- **Underage Cost**: $C_u = \text{sellingPriceMyr} - \text{unitCostMyr}$
- **Overage Cost**: $C_o = \max(\text{RM } 0.01,\; \text{unitCostMyr} + \text{disposalCostMyr} - \text{salvageValueMyr})$
- **Critical Ratio**: $CR = \text{clamp}(C_u / (C_u + C_o),\; 0.01,\; 0.99)$ (or `0.50` when $C_u \le 0$)
- **Piecewise-Linear Quantile Interpolation**: Interpolates `Q*(CR)` across `(0, P10, P50, P90)` and rounds to `batch_size`. Items with `shelf_life_hours > 1` run a FIFO freshness-wave simulation subtracting expected carry-over inventory.

**Verified Unit-Economics Anchor — Curry Puff (Karipap), `08:00–09:00 MYT`**:
- `sellingPriceMyr = RM 3.50`, `unitCostMyr = RM 1.10` $\implies C_u = \text{RM } 2.40$, $C_o = \text{RM } 1.10$, **$CR = 0.6857$**.
- With `(P10, P50, P90) = (28, 40, 56)`, `Q*(0.6857) = 47 pcs` vs. naive median `40 pcs`, delivering **+RM 16.80/hour** net margin gain on a `48-pc` morning rush hour.

---

## 5. Quantitative Evaluation, Champion Baseline & Gates

### Repository Champion Baseline (`ml/benchmarks/champion_baseline.json`)
Evaluated deterministically across 4 weekly rolling-origin folds (`stride = 7 days`, `horizon = 168 hours`, `chn_kopi_kawan`, `90 days`, `seed = 42`, `end_date = 2026-11-26`, `ets_model = ANA`, `lgbm_max_train_days = 42`, `lgbm_n_estimators = 50`):

| Metric | Value | Notes |
|---|---|---|
| **`champion_wape`** | **`0.209365`** (`20.94%`) | $\sum |y - \hat{P}_{50}| / \sum y$ |
| **`champion_pinball_loss`** | **`1.864627`** | Mean pinball loss across `P10`, `P50`, `P90` on open hours |
| **`champion_bias`** | **`-0.039688`** (`-3.97%`) | $\sum (\hat{P}_{50} - y) / \sum y$ on compact 42d CI window |
| **`champion_coverage_80`** | **`0.757589`** (`75.76%`) | Empirical `[P10, P90]` interval coverage on open hours |
| **`max_wape_regression_pp`** | **`0.02`** (`+2.0 pp`) | CI regression ceiling (`ml/sisa_ml/backtest/ci_gate.py`) |

Full bootstrap training (`ml/sisa_ml/bootstrap.py`) runs 8 weekly folds over the 730-day dataset (`n_estimators = 75` for final multi-chain bundle).

### Promotion & CI Regression Gates
1. **5-Gate Champion Promotion (`ml/sisa_ml/backtest/engine.py`)**:
   - `pinball`: Challenger `pinball_loss <= 0.98 * champion.pinball_loss` ($\ge 2\%$ reduction)
   - `wape`: Challenger `wape <= champion.wape`
   - `bias`: `|challenger.bias| <= 0.03` ($\pm 3\%$)
   - `coverage_80`: `0.74 <= challenger.coverage_80 <= 0.86`
   - `slice_guard`: No slice WAPE regression `> +0.02` across `top_20_pct_skus`, `weekend`, and `ramadan` folds
   - Plus explicit `ds_admin` confirmation via `POST /v1/models/{modelVersionId}/promote`
2. **CI Backtest Gate (`python -m sisa_ml.backtest.ci_gate`)**: Fails GitHub Actions (`exit 1`) if `candidate_wape - baseline_wape > 0.02`.

---

## 6. Drift Monitoring & Observability

`ml/sisa_ml/observability.py` computes Population Stability Index (PSI, 10 quantile bins) and exports Prometheus gauges hydrated on API/worker boot:
- **`sisa_feature_drift_psi`**: Continuous feature PSI (`lag_168h`, `roll_mean_7d`, `roll_mean_28d`, `temp_c`, `precip_mm`) comparing earliest vs latest window (`FeatureDriftPsiHigh` alerts at **`PSI > 0.25`**).
- **`sisa_forecast_bias_by_outlet` & `sisa_forecast_wape_by_outlet`**: Per-outlet accuracy/bias (`ForecastBiasOutOfBounds` alerts at **`|Bias| > 0.03`**).
- **`sisa_model_drift_psi`**: Per-fold `P50` target distribution PSI across rolling backtest folds.

---

## 7. Ethical Considerations, PDPA & Known Limitations

- **Malaysia PDPA Compliance**: `sisa_features` and `sisa_ml` process strictly anonymized SKU/outlet demand aggregates (`chain_id`, `outlet_id`, `item_id`). Staff `full_name` and `email` never enter training data, MLflow runs, OpenTelemetry attributes, or Prometheus labels.
- **Cold-Start Series (`< 14 days`)**: Newly launched SKUs/outlets lack sufficient `lag_168h`/`roll_mean_28d` history and fall back to `seasonal_naive` / empirical residual quantiles with wider intervals until 14+ days of history accumulate.
- **3-Tier Operational Fallback**: If the `04:00 MYT` batch fails, serving degrades gracefully via `FALLBACK_PRIOR_HORIZON` (yesterday's `D+2..D+7` projection) -> `FALLBACK_SHIFTED_DAY` -> `CLIENT_OFFLINE_CACHE` with an explicit amber warning banner on `/today` and `/forecasts`.
- **Structural Shocks**: Unscheduled mall closures, flash floods, or sudden menu price shocks outside historical patterns require manual supervisor batch overrides on `/today` until lags adapt over 7–14 days.
