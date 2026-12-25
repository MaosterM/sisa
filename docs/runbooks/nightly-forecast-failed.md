# Runbook: Nightly Forecast Failed & Pipeline Degradation

**Primary Alert Links**:
- `docs/runbooks/nightly-forecast-failed.md` (`NightlyForecastFailed`, `NightlyForecastSlaMissed`)
- `docs/runbooks/nightly-forecast-failed.md#api-latency-degradation` (`HighApiP95Latency`)
- `docs/runbooks/nightly-forecast-failed.md#forecast-bias-or-drift-breach` (`ForecastBiasOutOfBounds`, `FeatureDriftPsiHigh`)

**Service Window**: Nightly batch `00:30–04:00 MYT` (`Asia/Kuala_Lumpur`, UTC+8); live kitchen service `05:00–23:00 MYT`.

---

## 1. Alert Triggers & Severity

| Alert Name | Condition | Severity | Target Runbook Anchor |
|---|---|---|---|
| **`NightlyForecastFailed`** | `increase(sisa_nightly_forecast_failures_total[15m]) > 0` for `1m` | `critical` | `docs/runbooks/nightly-forecast-failed.md` |
| **`NightlyForecastSlaMissed`** | `(time() - max by (chain_id) (sisa_nightly_forecast_last_success_timestamp_seconds)) > 93600` (`> 26h`) for `5m` | `warning` | `docs/runbooks/nightly-forecast-failed.md` |
| **`HighApiP95Latency`** | `histogram_quantile(0.95, sum by (le, route) (rate(sisa_api_request_duration_seconds_bucket[5m]))) > 0.3` (`> 300 ms`) for `5m` | `warning` | `#api-latency-degradation` |
| **`ForecastBiasOutOfBounds`** | `abs(avg by (chain_id, outlet_id, model_version_id) (sisa_forecast_bias_by_outlet)) > 0.03` (`> 3%`) for `10m` | `warning` | `#forecast-bias-or-drift-breach` |
| **`FeatureDriftPsiHigh`** | `max by (chain_id, feature_name, model_version_id) (sisa_feature_drift_psi) > 0.25` for `10m` | `warning` | `#forecast-bias-or-drift-breach` |

---

## 2. Immediate Customer Impact (3-Tier Fallback Guarantee)

Kitchen supervisors at `05:00 MYT` are **never blocked** by a failed `04:00 MYT` batch. `api/app/services/forecast_helpers.py` (`fetch_forecasts_with_3tier_fallback`) automatically falls back in order:

1. **Tier 0 (`READY`)**: Exact `run_date == business_date` and `is_active == True`.
2. **Tier 1 (`FALLBACK_PRIOR_HORIZON`)**: Serves today's `target_date` from the most recent prior `run_date < business_date` (yesterday's `D+2` projection, preserving weekday/holiday/Ramadan calibration). Renders an amber warning banner (`isFallback: true`) on `/today` and `/forecasts`.
3. **Tier 2 (`FALLBACK_SHIFTED_DAY`)**: For newly onboarded outlets lacking multi-day horizons, shifts the most recent prior `target_date` forward onto today with a warning banner.
4. **Tier 3 (`CLIENT_OFFLINE_CACHE`)**: If API connectivity drops, the `/web` Service Worker + `IndexedDB` (`sisa:today-prep-state`) serves the last synced prep list and queues checkoffs/waste logs.

---

## 3. 5-Minute Triage Checklist

Run these checks in order to isolate whether the failure is transient infrastructure, MLflow/artifact loading, Pandera schema validation, or worker resource exhaustion:

1. **Check API & Dependency Readiness**:
   ```bash
   curl -fsS -i http://127.0.0.1:8000/healthz
   # Verify HTTP 200, status="ok", mongo="ok", redis="ok", mlflow="ok", timezone="Asia/Kuala_Lumpur"
   ```
2. **Check Grafana Dashboards & Prometheus Targets**:
   - Open Grafana (`http://127.0.0.1:3000`): **Sisa Worker Job Duration & Nightly SLA** (`uid: sisa-job-duration`) and **Sisa API Latency & Throughput** (`uid: sisa-api-latency`).
   - Confirm worker scrape target `worker:9101` is UP in Prometheus (`http://127.0.0.1:9090/targets`).
3. **Inspect Redis Dead-Letter Queue (`sisa:dlq:nightly`) & Freshness Key**:
   ```bash
   docker compose exec -T redis redis-cli LRANGE sisa:dlq:nightly 0 9
   docker compose exec -T redis redis-cli GET "sisa:v1:fc_status:chn_kopi_kawan:$(TZ=Asia/Kuala_Lumpur date +%F)"
   ```
4. **Inspect MongoDB `job_dlq` & `job_runs`**:
   ```bash
   docker compose exec -T mongo mongosh sisa --quiet --eval \
     'db.job_dlq.find({}, {chain_id:1, business_date:1, stage:1, error_type:1, error_message:1, attempt_count:1, failed_at:1}).sort({failed_at:-1}).limit(5).toArray()'
   docker compose exec -T mongo mongosh sisa --quiet --eval \
     'db.job_runs.find({}, {chain_id:1, business_date:1, status:1, model_version_id:1, started_at:1, finished_at:1}).sort({started_at:-1}).limit(10).toArray()'
   ```
5. **Tail ARQ Worker Logs**:
   ```bash
   docker compose logs --tail=150 worker
   ```

---

## 4. Root Cause & Remediation Playbooks

### A. Transient MongoDB / Redis Failure (`PyMongoError`, `RedisError`, `ConnectionError`, `TimeoutError`)
- **Behavior**: `arq_app.py` automatically retries up to `MAX_TRANSIENT_RETRIES = 5` with bounded exponential jitter (`min(300s, 15 * 2^attempt) * U(0.5, 1.0)`) before writing to `job_dlq` / `sisa:dlq:nightly`.
- **Action**:
  1. Confirm `mongo` and `redis` containers/Atlas nodes are healthy (`docker compose ps`, `/healthz`).
  2. Check Atlas M10 IOPS/connections or Redis `maxmemory` (`512 MB` cap).
  3. Once dependencies recover, run the idempotent replay command in §5.

### B. MLflow Unreachable or Missing Model Artifact
- **Behavior**: `ml_pipeline.py` attempts `SisaMLflowRegistry.load_lgbm_bundle(run_id)`. If MLflow fails or `model_doc` is missing, verify whether `mlflow` container is healthy on `:5000`.
- **Action**:
  1. Check `curl -fsS http://127.0.0.1:5000/health` and `docker compose logs --tail=100 mlflow`.
  2. Verify `model_versions` has an active `champion` document (`db.model_versions.find({status: "champion"})`).
  3. Restart `mlflow` if stuck, verify `/healthz` reports `"mlflow": "ok"`, and replay `infer_chain_forecasts`.

### C. Pandera `SchemaError` / Corrupt Sales or Entity Data
- **Behavior**: `is_transient_error` classifies `SchemaError` / `ValueError` as non-transient (`max_retries = 0`), failing fast straight to `job_dlq` and incrementing `sisa_nightly_forecast_failures_total`.
- **Action**:
  1. Read `error_type` and `error_message` from `job_dlq` / `sisa:dlq:nightly` to identify which boundary failed (`validate_sales_input`, `validate_outlets_normalized`, `validate_items_normalized`, `validate_feature_frame_pandera`, or `validate_forecast_output`).
  2. Inspect recent `sales` (`ingested_at`), `outlets`, or `items` documents for missing required fields, non-finite quantities, or invalid `weekend_pattern`/`school_group` enums.
  3. Repair or quarantine the offending document in MongoDB, then replay `infer_chain_forecasts`.

### D. Worker OOM or `job_timeout = 300s` Breach
- **Behavior**: Large chain batches or accidental full-history training inside the inference worker exceed `WorkerSettings.job_timeout = 300` or container memory limits.
- **Action**:
  1. Check `docker stats` and `docker inspect` (`OOMKilled`) on `worker`.
  2. Confirm `run_chain_backtest` / Sunday full retrain is not competing with nightly `infer_chain_forecasts` on the launch `4 GB` VM (Sunday retrain must run on the burst worker per `docs/02-system-design.md` §2.4).
  3. Replay failed chains one `chain_id` at a time via §5.

---

## 5. Idempotent Replay Commands

All ARQ jobs in `api/app/worker/arq_app.py` are idempotent per `(chain_id, business_date)` using deterministic `job_id = "infer:{chain_id}:{business_date}"` and `UpdateOne(..., upsert=True)` on `forecasts`. Note that `infer_chain_forecasts` skips execution if `job_runs` already has `status == "completed"` for the same `(chain_id, business_date, model_version_id)`.

```bash
# 1. If job_runs is stuck in "running" or needs force-replay of a completed date, reset its status first:
docker compose exec -T mongo mongosh sisa --quiet --eval \
  'db.job_runs.updateOne({chain_id: "chn_kopi_kawan", business_date: "2026-11-26"}, {$set: {status: "failed"}})'

# 2. Enqueue an idempotent ARQ replay from the worker container:
docker compose exec -T worker python -c '
import asyncio, os
from arq import create_pool
from arq.connections import RedisSettings

async def replay():
    pool = await create_pool(RedisSettings.from_dsn(os.environ["REDIS_URL"]))
    job = await pool.enqueue_job(
        "infer_chain_forecasts",
        "chn_kopi_kawan",
        "2026-11-26",
        _job_id="infer:chn_kopi_kawan:2026-11-26:manual-replay",
    )
    print("Enqueued:", job.job_id)
    await pool.aclose()

asyncio.run(replay())
'
```

For late-arriving historical POS/CSV sales requiring feature/forecast refresh across active horizons, enqueue `recompute_chain_features(chain_id, from_business_date)`.

---

## 6. Post-Incident Verification

1. Confirm `job_runs` shows `status: "completed"` and `finished_at` updated for the affected `(chain_id, business_date)`.
2. Confirm `/v1/prep/today` returns `"isFallback": false` and `freshness.status == "READY"` for affected outlets.
3. Confirm `sisa_nightly_forecast_last_success_timestamp_seconds{chain_id=...}` updated on `worker:9101/metrics` and `NightlyForecastFailed` / `NightlyForecastSlaMissed` alerts resolve in Prometheus/Grafana.

---

## API Latency Degradation

Triggered by **`HighApiP95Latency`** (`histogram_quantile(0.95, sum by (le, route) (rate(sisa_api_request_duration_seconds_bucket[5m]))) > 0.3`), breaching the `NFR-2` `p95 < 300 ms` target.

### Triage & Mitigation
1. **Isolate the Slow Route**: Open Grafana **Sisa API Latency & Throughput** (`uid: sisa-api-latency`) to identify which `route` template (`GET /v1/prep/today`, `GET /v1/forecasts/grid`, `POST /v1/ingest/pos-webhook`) breached `300 ms`, and check the 5xx ratio panel.
2. **Verify Redis Cache & Singleflight**:
   ```bash
   docker compose exec -T redis redis-cli INFO stats | grep -E "keyspace_hits|keyspace_misses|evicted_keys"
   docker compose exec -T redis redis-cli KEYS "sisa:v1:fc_ver:*"
   ```
   A sudden drop in `keyspace_hits` or `evicted_keys > 0` indicates Redis eviction or cold cache stampede at `05:00 MYT`. Confirm `sisa:v1:today:*` keys are pre-warmed.
3. **Check Ingestion Saturation / MongoDB M10 Locks**:
   - Inspect `POST /v1/ingest/pos-webhook` RPS; verify rate limits (`RATE_LIMIT_WEBHOOK_PER_MIN=120`) are active and returning `429` rather than queuing MongoDB writes.
   - Check `db.currentOp()` in MongoDB for unindexed scans on `forecasts` or `sales`.
4. **Immediate Rollback (if regression followed an API deploy)**:
   ```bash
   python infra/deploy/blue_green.py status
   python infra/deploy/blue_green.py rollback
   ```
   Verifies `X-Sisa-Release-Color` flips back to the prior healthy release and restores `p95 < 300 ms`.

---

## Forecast Bias or Drift Breach

Triggered by **`ForecastBiasOutOfBounds`** (`|sisa_forecast_bias_by_outlet| > 0.03`) or **`FeatureDriftPsiHigh`** (`sisa_feature_drift_psi > 0.25`).

### Triage & Mitigation
1. **Localize Affected Outlets & Features**:
   - Open Grafana **Sisa Forecast Bias & WAPE by Outlet** (`uid: sisa-forecast-bias`) to see whether bias is systemic across the chain or isolated to one `outlet_id` (e.g., positive bias = over-forecasting / waste risk; negative bias = under-forecasting / stockouts).
   - Open **Sisa Feature Drift (PSI)** (`uid: sisa-feature-drift-psi`) to identify which feature (`lag_168h`, `roll_mean_7d`, `roll_mean_28d`, `temp_c`, `precip_mm`) exceeded `PSI = 0.25`.
2. **Distinguish Data Pipeline Bugs from Real Malaysian Demand Shifts**:
   - *Pipeline/Ingestion issue*: Check `ingestion_dedup` / `sales` completeness for missing POS days (which deflate `lag_168h` / `roll_mean_7d` to `0` and drive negative bias) or bad weather grid coordinates.
   - *Calendar/Event shift*: Verify whether Ramadan onset, KPM school holidays, or Johor weekend transitions (`FRI_SAT` -> `SAT_SUN`) are shifting baseline distributions legitimately.
   - *Outlet change*: Confirm whether an outlet changed operating hours, relocated, or suffered prolonged closure in `/settings`.
3. **Recalibrate via Challenger Backtest & CI Gate**:
   - Enqueue `run_chain_backtest(chain_id, n_folds=8)` (or trigger retrain from `/model-lab`) once underlying sales data is verified clean.
   - Verify the candidate passes the CI WAPE regression gate (`python -m sisa_ml.backtest.ci_gate`) and all 5 promotion gates in `/model-lab` (`|Bias| <= 0.03`, `Cov80 in [0.74, 0.86]`, `Pinball <= 0.98x`, `WAPE <= champion`, slice guard `<= +0.02`) before `ds_admin` promotes the new champion.
