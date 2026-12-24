# Sisa Phase 5 — Opaque-Box Python Full-Stack E2E Suite (`infra/e2e/`)

Standalone `pytest` suite verifying Sisa's live 5 vertical slices and Phase 5 Security controls across FastAPI (`/api`), MongoDB 7, Redis 7, MLflow, ARQ workers, and the `/web` proxy without importing any `/api` or `/ml` source modules.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate  # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e infra/e2e
```

## Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `SISA_API_URL` | `http://127.0.0.1:8000` | FastAPI `/v1/*` and `/healthz` base URL |
| `SISA_WEB_URL` | `http://127.0.0.1:4173` | Built `/web` SPA / proxy base URL |
| `SISA_MONGO_URI` | `mongodb://127.0.0.1:27017/sisa` | MongoDB 7 URI for black-box state/index/TTL checks |
| `SISA_REDIS_URL` | `redis://127.0.0.1:6379/0` | Redis 7 URI for cache-key, TTL, and `prep_state` checks |
| `SISA_MLFLOW_URI` | `http://127.0.0.1:5000` | MLflow tracking & registry URI |
| `SISA_CHAIN_ID` | `chn_kopi_kawan` | Primary seeded tenant chain ID |
| `SISA_CHAIN_B_ID` | `chn_mamak_maju` | Secondary seeded isolation tenant chain ID |
| `SISA_E2E_DEMO_PASSWORD` | `dev-only-sisa-demo-password` | Non-prod demo password for seeded E2E logins (`DEMO_USER_PASSWORD` fallback) |
| `SISA_E2E_KOPI_HQ_EMAIL` | `meiling@kopikawan.my` | Seeded Chain A `hq_ops` login email |
| `SISA_E2E_KOPI_SUP_EMAIL` | `ali@kopikawan.my` | Seeded Chain A `supervisor` login email |
| `SISA_E2E_KOPI_DS_EMAIL` | `farid@kopikawan.my` | Seeded Chain A `ds_admin` login email |
| `SISA_E2E_MAMAK_HQ_EMAIL` | `hq@mamakmaju.my` | Seeded Chain B `hq_ops` login email |
| `SISA_E2E_MAMAK_SUP_EMAIL` | `sup@mamakmaju.my` | Seeded Chain B `supervisor` login email |
| `SISA_E2E_MAMAK_DS_EMAIL` | `ds@mamakmaju.my` | Seeded Chain B `ds_admin` login email |
| `SISA_E2E_KOPI_WEBHOOK_KEY_ID` | `whk_chn_kopi_kawan_dev` | Chain A POS webhook HMAC key ID (`SISA_WEBHOOK_KEY_ID_A` fallback) |
| `SISA_E2E_KOPI_WEBHOOK_SECRET` | `dev-only-webhook-secret-chn-kopi-kawan` | Chain A POS webhook HMAC secret (`SISA_WEBHOOK_SECRET_A` fallback) |
| `SISA_E2E_MAMAK_WEBHOOK_KEY_ID` | `whk_chn_mamak_maju_dev` | Chain B POS webhook HMAC key ID (`SISA_WEBHOOK_KEY_ID_B` fallback) |
| `SISA_E2E_MAMAK_WEBHOOK_SECRET` | `dev-only-webhook-secret-chn-mamak-maju` | Chain B POS webhook HMAC secret (`SISA_WEBHOOK_SECRET_B` fallback) |
| `SISA_E2E_RL_WEBHOOK_LIMIT` | `120` | Expected per-window POS webhook rate-limit threshold |
| `SISA_E2E_RL_CSV_LIMIT` | `20` | Expected per-window CSV ingestion rate-limit threshold |

## Execution Commands

- **Offline collection check** (zero network/DB I/O at collection time):
  ```bash
  pytest -c infra/e2e/pyproject.toml infra/e2e --collect-only -q --strict-markers
  ```
- **Fast smoke gate**:
  ```bash
  pytest -c infra/e2e/pyproject.toml infra/e2e -m smoke -v
  ```
- **Phase 5 Security suite**:
  ```bash
  pytest -c infra/e2e/pyproject.toml infra/e2e -m security -v
  ```
- **Tier 1 baselines**:
  ```bash
  pytest -c infra/e2e/pyproject.toml infra/e2e -m tier1 -v
  ```
- **Full 4-tier E2E suite**:
  ```bash
  pytest -c infra/e2e/pyproject.toml infra/e2e -v
  ```

## Test Tiers

- **Tier 1 (`tests/test_tier1_*.py`)**: Core feature & infrastructure checks (`T1-F01`..`T1-F14`).
- **Tier 2 (`tests/test_tier2_boundaries.py`)**: Boundary, invalid-input, concurrency, and corner cases (`T2-F01`..`T2-F14`).
- **Tier 3 (`tests/test_tier3_pairwise.py`)**: Cross-feature pairwise integration workflows (`T3-E2E-01`..`10`).
- **Tier 4 (`tests/test_tier4_scenarios.py`)**: Real-world Malaysian F&B operational workflows (`T4-E2E-01`..`06`).
- **Phase 5 Security (`tests/test_security_phase5.py`)**: 96-test 4-tier opaque-box security suite (`T1-SEC-F01`..`T4-SEC-06`).
