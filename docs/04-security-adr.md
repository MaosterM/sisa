# Phase 5: Security Architecture & ADRs — Sisa

**Document Scope**: Authoritative Phase 5 security architecture and Architecture Decision Records (`ADR-004` through `ADR-012`, continuing from `ADR-001`–`ADR-003` in `docs/02-system-design.md` §6) for **Sisa**, a multi-outlet Malaysian F&B demand forecasting and Newsvendor prep-planning platform.  
**Alignment & Conventions**: Aligns with `docs/01-product-brief.md`, `docs/02-system-design.md` (§1.3 `NFR-2`/`NFR-5`/`NFR-6`, §1.4 `< USD 100/mo` Singapore budget, §4.1, §4.2, §4.6, §4.7, §5.2, §6), and `docs/03-frontend-design.md` (§3, §6.2–§6.3). All operational schedules use `Asia/Kuala_Lumpur` (**MYT**, UTC+8), currency uses **MYR / RM**, public `/v1` JSON contracts use `camelCase`, and internal MongoDB/Polars documents use `snake_case`.

---

## 1. Executive Security Architecture & Phase 4 → Phase 5 Gap Remediation

Phase 4 delivered end-to-end vertical slices using showcase scaffolding (header-based caller identity, optional webhook secret, and local demo team fixtures). Phase 5 replaces every showcase shortcut with defense-in-depth authentication, authorization, tenant isolation, rate limiting, secret hygiene, shared-tablet offline clearing, and Malaysia PDPA data minimization while preserving `NFR-2` (`GET /v1/prep/today` p95 `< 300 ms`) and the `< USD 100/mo` launch footprint.

### 1.1 Verified Phase 4 Security Gaps Remediated in Phase 5

| Area | Phase 4 Baseline Gap (Verified in Codebase) | Phase 5 Remediation |
|---|---|---|
| **Caller Identity** | `api/app/core/context.py` accepts unverified `X-Sisa-Chain-Id`, `X-Sisa-Role` (defaulting to `hq_ops`), `X-Sisa-User-Id`, and `Bearer sisa-demo:*`; `web/src/lib/api.ts` injects those headers from `localStorage`. | Remove header/demo-bearer fallback completely; authenticate users via HS256 JWT (`Authorization: Bearer`) + `HttpOnly` refresh token rotation (`sisa_refresh_token`) + double-submit CSRF (`sisa_csrf_token` / `X-Sisa-CSRF`). Gate demo quick-login strictly to `APP_ENV != "production"`. |
| **POS Webhook Auth** | `api/app/routers/ingest.py` uses `Depends(get_caller_context)` or trusts `{chainId}` path/header; `api/app/services/ingest_service.py` skips HMAC verification when `POS_WEBHOOK_SECRET` is unset (`if not secret: return`). | Authenticate exclusively via `X-Sisa-Key-Id` (or transitional alias `X-Sisa-Webhook-Key-Id`) + `X-Sisa-Signature: sha256=<hex>` verified against encrypted per-chain `webhook_credentials` in MongoDB; resolve `chain_id` strictly server-side; return `401` on missing/invalid/mismatched credentials. |
| **RBAC & Outlet Scope** | `api/app/routers/{ingest,prep,forecasts,models,waste,settings}.py` enforce zero role checks and zero `supervisor` `outlet_ids` checks. | Enforce canonical roles (`hq_ops`, `supervisor`, `ds_admin`) at router dependencies; scope `supervisor` to `caller.outlet_ids` (`403` on unassigned intra-chain outlet); preserve `404` for cross-tenant IDs. |
| **Ingestion Abuse** | `POST /v1/ingest/pos-webhook` and `POST /v1/ingest/csv` have no Redis rate limiting. | Enforce Redis-backed sliding/fixed-window rate limits keyed by verified `chain_id` + IP (`pos-webhook`) and `chain_id` + `user_id` (`csv`), returning `429` + `Retry-After`. |
| **Secrets & Startup** | `api/app/config.py` and `api/app/main.py` lack `JWT_SECRET_KEY`, `WEBHOOK_MASTER_KEY`, `.gitignore` key/cert rules, and an `APP_ENV=production` fail-fast guard. | Harden `.gitignore`, `.env.example`, `docker-compose.yml`, and `Settings`/`lifespan` via `validate_production_security(settings)` to fail fast on weak/placeholder prod secrets or `ENABLE_DEMO_LOGIN=true`. |
| **Shared Tablets** | `web/src/lib/storage.ts` `resetAllSisaStorage()` clears `localStorage` and `IndexedDB` (`sisa-offline-db`) only, leaving TanStack `QueryClient` and Service Worker caches (`web/public/sw.js`) intact; `/waste` does not queue offline mutations. | Wipe in-memory `accessToken`, `queryClient.clear()`, `localStorage` `sisa:*` keys, `IndexedDB` (`sisa-offline-db`), and SW caches (`sisa-shell-*`) on logout or unrecoverable `401`; silently refresh and replay queued `pendingMutations[]` on recoverable offline expiry. |
| **PDPA Staff PII** | `web/src/data/fixtures.ts` (`FIXTURE_TEAM_MEMBERS`), `web/src/routes/SettingsPage.tsx`, and `sisa:settings` expose raw staff names/emails across all roles; `api/app/services/model_service.py` accepts client-supplied `promotedBy`. | Confine `full_name`, `email`, and `password_hash` to MongoDB `users`; expose only `user_id` and `displayInitials` in operational payloads/logs; ignore client `promotedBy` (`caller.user_id` only); gate `/v1/users*` to `ds_admin`. |

### 1.2 Three-Zone Route Security Boundary

1. **Public (Unauthenticated)**: `GET /healthz`, `GET /v1/public/sample-forecast`, `GET /v1/public/model-card`, `GET /v1/auth/config`, `POST /v1/auth/login`, `POST /v1/auth/refresh`, `POST /v1/auth/logout`.
2. **POS Machine-Authenticated**: `POST /v1/ingest/pos-webhook`, `POST /v1/ingest/pos-webhook/{chainId}` (per-chain HMAC-SHA256; user JWTs and `X-Sisa-Chain-Id` ignored).
3. **User-Authenticated (`/v1/*`)**: All remaining `/v1/auth/me`, `/v1/users*`, `/v1/ingest/csv`, `/v1/prep/*`, `/v1/forecasts*`, `/v1/waste-logs*`, `/v1/models*`, `/v1/outlets*`, and `/v1/items*` routes (`401` when access token is missing, invalid, expired, or revoked).

### 1.3 End-to-End Authentication & Request Flow

```mermaid
sequenceDiagram
    autonumber
    participant Web as Kitchen Tablet / Browser (/web)
    participant API as FastAPI (/v1)
    participant Redis as Redis 7 (Revocation & Rate Limit)
    participant Mongo as MongoDB 7 (users, refresh_tokens, webhook_credentials)
    participant POS as POS Terminal (StoreHub / FeedMe)

    Note over Web,Mongo: 1. Login & Cookie Bootstrap
    Web->>API: POST /v1/auth/login {email, password}
    API->>Mongo: Lookup users by email, verify Argon2/bcrypt hash
    API->>Mongo: Insert SHA-256(refresh_token) + family_id in refresh_tokens
    API-->>Web: 200 {accessToken (in-memory), user} + Set-Cookie sisa_refresh_token (HttpOnly, Path=/v1/auth) + sisa_csrf_token

    Note over Web,Redis: 2. Protected Operational Read/Write
    Web->>API: GET /v1/prep/today (Authorization: Bearer <accessToken>)
    API->>API: Verify HS256 JWT signature, exp, typ="access"
    API->>Redis: Check sisa:v1:auth:revoked_jti:{chain_id}:{jti} & revoked_family
    API->>API: Enforce RBAC (role + supervisor outletIds) & chain_id scope
    API-->>Web: 200 PrepTodayResponse (user_id / displayInitials only; no raw PII)

    Note over Web,Mongo: 3. Silent Refresh Rotation (on 15m JWT Expiry)
    Web->>API: POST /v1/auth/refresh (Cookie: sisa_refresh_token + Header: X-Sisa-CSRF)
    API->>API: Verify X-Sisa-CSRF == sisa_csrf_token cookie
    API->>Mongo: Atomic rotate token_hash; if already rotated -> revoke family_id in Mongo + Redis & 401
    API-->>Web: 200 New accessToken + rotated cookies (else unrecoverable 401 -> full tablet cache wipe)

    Note over POS,Mongo: 4. POS Machine Ingestion
    POS->>API: POST /v1/ingest/pos-webhook (X-Sisa-Key-Id + X-Sisa-Signature: sha256=...)
    API->>Mongo: Lookup active webhook_credentials by key_id -> decrypt secret via WEBHOOK_MASTER_KEY
    API->>API: hmac.compare_digest(raw_body) -> derive verified chain_id server-side
    API->>Redis: Enforce sisa:v1:rl:webhook:{chain_id}:{client_ip} (429 + Retry-After if exceeded)
    API-->>POS: 200 PosWebhookResponse
```

---

## 2. Architecture Decision Records (`ADR-004` through `ADR-012`)

### ADR-004: Short-Lived HS256 JWT Access Tokens + Opaque Refresh Token Rotation vs. Redis-Backed Server Sessions

- **Status**: Accepted
- **Context**: Sisa must serve `GET /v1/prep/today` at `05:00 MYT` with `p95 < 300 ms` (`NFR-2`), support both the `/web` React SPA and non-browser API/CI/E2E clients, immediately revoke sessions on logout or token theft, and run reliably on a single `512 MB` Redis 7 instance on Hetzner `CPX22` (`< USD 100/mo`).
- **Decision**: Issue **short-lived HS256 JWT access tokens (`15 min` default)** carrying `sub` (`user_id`), `chain_id`, `role`, `outlet_ids`, `jti`, `iat`, `exp`, and `typ="access"`, paired with **opaque 256-bit refresh tokens (`7 days` default)** rotated on every `POST /v1/auth/refresh`. Refresh tokens are stored exclusively as SHA-256 `token_hash` records in MongoDB `refresh_tokens` (`chain_id`, `user_id`, `family_id`, `expires_at` TTL, `revoked_at`, `replaced_by_hash`). Logout and refresh-reuse detection write `sisa:v1:auth:revoked_jti:{chain_id}:{jti}` and `sisa:v1:auth:revoked_family:{chain_id}:{family_id}` into Redis 7.
- **Alternatives Considered**:
  - **Pure Redis-Backed Server Sessions**: Simple instant revocation via `DEL`, but turns every authenticated `/v1/*` request into a mandatory stateful Redis lookup, couples all user session durability to `512 MB` Redis RAM/AOF state, and leaves zero graceful degradation if Redis restarts mid-shift.
  - **Long-Lived Stateless JWTs (no refresh store)**: Avoids MongoDB/Redis auth state entirely, but cannot revoke compromised or logged-out tokens on shared kitchen tablets until natural expiry.

| Criterion | HS256 JWT (15m) + Opaque Refresh Rotation (Chosen) | Pure Redis Stateful Sessions | Long-Lived Stateless JWT |
|---|---|---|---|
| **Hot `/today` Verification** | Local HMAC check + fast Redis revocation check (`~1 ms`) | Mandatory Redis session hash lookup (`GET/HGETALL`) | Local HMAC check only |
| **Logout / Theft Revocation** | Immediate (`revoked_jti` + `revoked_family` + MongoDB `revoked_at`) | Immediate (`DEL session:{id}`) | None until `exp` |
| **Refresh Reuse Detection** | Yes — replaying a rotated `token_hash` revokes the entire `family_id` | Requires manual rotating session IDs | N/A |
| **Redis Restart Resilience** | Active JWTs stay verifiable (fail-closed or bounded); refresh state survives in MongoDB | Redis flush logs out every kitchen tablet immediately | Full resilience |
| **Non-Browser / CI Support** | Standard `Authorization: Bearer <jwt>` + optional `{ "refreshToken" }` JSON body | Requires cookie jar or custom session header | Standard `Authorization: Bearer` |

- **Consequences**:
  - *Pros*: Stateless claim extraction (`chain_id`, `role`, `outlet_ids`) eliminates MongoDB `users` queries on hot reads; refresh rotation catches replay theft; durable MongoDB `refresh_tokens` survive Redis restarts.
  - *Cons*: Role or `outlet_ids` edits in `/v1/users/{userId}` take effect immediately upon next refresh or within at most `15 min` (or via family revocation on user deactivation/role downgrade).
- **Reversal Trigger**: Expanding to third-party OAuth/OIDC federation or multi-service microservices requiring zero-coordination asymmetric verification -> migrate signing to `Ed25519`/`RS256` with a JWKS endpoint.

---

### ADR-005: Browser Token Storage (`HttpOnly` Refresh Cookie + Double-Submit CSRF + In-Memory `accessToken`) vs. `localStorage`/`sessionStorage`

- **Status**: Accepted
- **Context**: Storing authentication tokens in `localStorage` or `IndexedDB` makes them trivially exfiltrated by any XSS payload and risks persisting credentials across shifts on shared kitchen tablets. Conversely, pure cookie-authenticated APIs without CSRF controls are vulnerable to cross-site request forgery.
- **Decision**: On `/web`, store `accessToken` **only in JavaScript module memory** (never in `localStorage`, `sessionStorage`, or `IndexedDB`). Deliver the refresh token exclusively in an `HttpOnly`, `SameSite=Lax`, `Path=/v1/auth` cookie (`sisa_refresh_token`, with `Secure=True` enforced by default in `APP_ENV=production`) paired with a readable double-submit CSRF cookie (`sisa_csrf_token`, `SameSite=Lax`, `Path=/`). Browser calls to `POST /v1/auth/refresh` and `POST /v1/auth/logout` using the cookie must include a matching `X-Sisa-CSRF` header (plus `Origin` validation against `CORS_ORIGINS` when `Origin` is present). Non-browser CLI, Playwright setup, and API tests may alternatively pass `{ "refreshToken": "..." }` in the JSON body without cookies.
- **Alternatives Considered**:
  - **Tokens in `localStorage` / `sessionStorage`**: Survives page reload easily, but any third-party script or XSS vector can steal long-lived refresh tokens and mint new sessions indefinitely; also leaves session artifacts on shared tablets if browser closes abruptly.
  - **Access Token in `HttpOnly` Cookie on All `/v1/*` Routes**: Prevents JS from reading the access token, but requires CSRF headers/tokens on every mutating `/v1/*` call and complicates mobile/POS/CI clients using standard `Authorization: Bearer` headers.

| Storage Strategy | XSS Exfiltration Blast Radius | CSRF Risk | Reload / Tab Behavior | Shared-Tablet Hygiene |
|---|---|---|---|---|
| **`localStorage`** | High (persistent access + refresh theft) | None | Persists across reloads & closes | Poor — survives browser close |
| **`sessionStorage`** | Medium (tab-scoped theft while open) | None | Lost on new tab / close | Better, but still script-readable |
| **`HttpOnly` Refresh Cookie + Double-Submit CSRF + In-Memory `accessToken` (Chosen)** | Low (JS can never read `sisa_refresh_token`; `accessToken` is 15m memory-only) | Mitigated (`SameSite=Lax`, `Path=/v1/auth`, `X-Sisa-CSRF` double-submit) | Reload triggers silent `POST /v1/auth/refresh` | Memory cleared on tab close; cookies/caches wiped on logout |

- **Consequences**:
  - *Pros*: Neutralizes refresh-token theft via XSS; confines CSRF surface strictly to `/v1/auth/refresh` and `/v1/auth/logout` where `X-Sisa-CSRF` is verified; clears `accessToken` automatically when a tab closes.
  - *Cons*: Full page reload requires one silent `POST /v1/auth/refresh` round-trip before the SPA re-hydrates `accessToken`.
- **Reversal Trigger**: Hosting `/web` and `/api` on unrelated apex domains where `SameSite=Lax` cookies cannot flow -> move to a same-origin BFF reverse proxy (already standard via Nginx in `infra/nginx/web.conf`).

---

### ADR-006: Per-Chain POS Webhook Machine Authentication (`X-Sisa-Key-Id` + HMAC-SHA256) vs. Shared Secret / Untrusted Path or Header `chainId`

- **Status**: Accepted
- **Context**: `api/app/routers/ingest.py` currently accepts unverified caller headers (`POST /v1/ingest/pos-webhook`) or path-supplied `chainId` (`POST /v1/ingest/pos-webhook/{chainId}`) while `verify_webhook_signature` (`api/app/services/ingest_service.py`) skips verification whenever `POS_WEBHOOK_SECRET` is unset (`if not secret: return`). Any attacker knowing a chain ID could inject forged sales events.
- **Decision**: Store per-chain webhook credentials in MongoDB `webhook_credentials` (`chain_id`, `key_id`, `secret_ciphertext`, `is_active`, `created_at`) with `secret_ciphertext` encrypted at rest using a key derived from `WEBHOOK_MASTER_KEY` (authenticated encryption). Every request to `POST /v1/ingest/pos-webhook` or `POST /v1/ingest/pos-webhook/{chainId}` must supply:
  1. `X-Sisa-Key-Id: <key_id>` (canonical header; `X-Sisa-Webhook-Key-Id` is accepted as an explicit transitional alias when `X-Sisa-Key-Id` is absent, and conflicting values when both are present fail with `401 INVALID_WEBHOOK_SIGNATURE`).
  2. `X-Sisa-Signature: sha256=<hex_digest>` computed as HMAC-SHA256 over the exact raw request body bytes and verified via constant-time `hmac.compare_digest`.
  The server looks up `{ "key_id": key_id, "is_active": True }`, decrypts the per-chain secret, verifies the signature, and derives `chain_id` **exclusively** from the matched `webhook_credentials` record. If `/{chainId}` is present in the URL path and `chainId != verified_chain_id`, return `401 INVALID_WEBHOOK_SIGNATURE`. Unverified `X-Sisa-Chain-Id` headers and user `Authorization` tokens are ignored for webhook auth, and the silent `if not secret: return` bypass is removed permanently.
- **Alternatives Considered**:
  - **Single Global `POS_WEBHOOK_SECRET`**: Compromising one POS tenant's credential compromises every chain on the platform and cannot prove which `chain_id` sent the payload.
  - **Static API Bearer Token per Chain**: Lacks payload integrity verification over raw request bytes and leaves plaintext tokens in proxy/API access logs if misconfigured.
- **Consequences**:
  - *Pros*: Cryptographic per-chain sender authentication and payload integrity; path/header `chain_id` spoofing is impossible; individual chain keys can be rotated or deactivated (`is_active: false`) without touching other chains.
  - *Cons*: Requires seeding/provisioning `webhook_credentials` per chain and keeping `WEBHOOK_MASTER_KEY` consistent across API and bootstrap containers.
- **Reversal Trigger**: POS vendors requiring mTLS client certificates or timestamped anti-replay windows (`X-Sisa-Timestamp` ±5 min) -> layer timestamp enforcement onto `X-Sisa-Signature` (`timestamp + "." + raw_body`) without changing credential lookup.

---

### ADR-007: Canonical Role-Based Access Control (`hq_ops`, `supervisor`, `ds_admin`) with Outlet-Scoped Supervisor Guard

- **Status**: Accepted
- **Context**: `docs/02-system-design.md` §4.6 and `api/app/core/context.py` define three canonical roles (`supervisor`, `hq_ops`, `ds_admin`), yet Phase 4 routers permit any caller to invoke any endpoint—including model promotion (`POST /v1/models/{id}/promote`), CSV backfill, outlet/item edits, and prep checkoffs on any outlet.
- **Decision**: Enforce the **3 canonical roles exclusively** (zero aliases) via FastAPI route dependencies (`require_roles(...)`) and enforce outlet ownership on `supervisor` calls:
  - **`supervisor`**: Restricted to `/today` (`GET /v1/prep/today`, `PATCH /v1/prep/tasks/{taskId}`) and `/waste` (`POST /v1/waste-logs`, `GET /v1/waste-logs`, `GET /v1/waste-logs/summary`). Requests specifying an `outletId` (or targeting a `taskId` whose `outlet_id` is) outside `caller.outlet_ids` fail with **`403 FORBIDDEN`**. On `GET /v1/waste-logs` and `GET /v1/waste-logs/summary` without `outletId`, results are filtered to `{"outlet_id": {"$in": caller.outlet_ids}}`. To avoid granting `supervisor` access to `/v1/outlets` or `/v1/items`, `/web` loads assigned outlets from `GET /v1/auth/me` and active outlet items from `GET /v1/prep/today`.
  - **`hq_ops`**: Full operational and configuration visibility across all outlets in their chain (`/v1/ingest/csv`, `/v1/prep/today`, `/v1/forecasts*`, `/v1/waste-logs*`, `/v1/models` read-only, `/v1/outlets*`, `/v1/items*`). Cannot promote/backtest models (`403`) or manage users (`403`).
  - **`ds_admin`**: Manages ML lifecycle (`/v1/models*` list, backtest, promote), chain settings (`/v1/outlets*`, `/v1/items*`, `/v1/ingest/csv`), forecasts (`GET /v1/forecasts`), and user administration (`/v1/users*`).
  - Mirror all role restrictions in `/web` router guards and navigation menus so unauthorized views are never rendered.
- **Alternatives Considered**:
  - **Coarse Role-Only RBAC (no `outlet_ids` check)**: Allows a Bangsar outlet supervisor to check off prep tasks or forge waste logs for a KLCC outlet in the same chain.
  - **Custom Per-Permission ACL Matrix in MongoDB**: Over-engineered for a 3-persona F&B platform with a fixed 10-week launch window; increases token size and audit complexity.
- **Consequences**:
  - *Pros*: Exact least-privilege separation between kitchen floor execution (`supervisor`), chain operations (`hq_ops`), and ML/user administration (`ds_admin`); prevents lateral tampering across outlets inside large 50-outlet chains.
  - *Cons*: Changing a supervisor's assigned outlets requires updating `users.outlet_ids` (and refreshing their token).
- **Reversal Trigger**: Enterprise chains demanding regional area-manager roles (e.g., `regional_ops` over 5–10 outlets) -> treat `outlet_ids` as a general scope claim applicable to regional roles without changing the guard primitive.

---

### ADR-008: Strict `chain_id` Multi-Tenant Isolation & `404` Cross-Tenant Non-Disclosure

- **Status**: Accepted
- **Context**: `NFR-6` requires zero cross-chain leakage across MongoDB queries, Redis keys, and ARQ jobs. Returning `403 Forbidden` when Chain A requests an existing resource ID owned by Chain B leaks whether that ID exists in the system (existence oracle / ID enumeration).
- **Decision**:
  1. **Trusted Tenant Source**: Derive `chain_id` exclusively from verified JWT claims (user routes) or verified `webhook_credentials` (POS webhook). Never accept `chain_id` from request bodies, query params, or unverified `X-Sisa-Chain-Id` headers.
  2. **`404` Cross-Tenant Non-Disclosure**: Every MongoDB query, update, and direct-ID lookup (`outlets`, `items`, `prep_tasks`, `waste_logs`, `forecasts`, `model_versions`, `users`) includes `chain_id: caller.chain_id` in the filter predicate. Missing or cross-chain resource IDs return **`404 Not Found`** (distinct from **`403 Forbidden`** returned for intra-chain role or unassigned-outlet denials).
  3. **14 Tenant-Scoped MongoDB Collections**: Add `users`, `refresh_tokens`, and `webhook_credentials` alongside the 11 existing collections (`sales`, `outlets`, `items`, `forecasts`, `prep_tasks`, `waste_logs`, `model_versions`, `ingestion_dedup`, `ingestion_csv_ranges`, `job_runs`, `job_dlq`), ensuring every collection carries `chain_id`-leading compound indexes (`{ chain_id: 1, ... }`) in `api/app/db/indexes.py`, `infra/mongo-init.js`, and `ml/sisa_ml/bootstrap.py`.
  4. **13 Tenant-Scoped Redis Key Prefixes**: Add `sisa:v1:auth:revoked_jti:{chain_id}:{jti}`, `sisa:v1:auth:revoked_family:{chain_id}:{family_id}`, `sisa:v1:rl:webhook:{chain_id}:{client_ip}`, and `sisa:v1:rl:csv:{chain_id}:{user_id}` alongside the 9 existing `sisa:v1:*` prefixes in `api/app/db/redis.py`, matching `docs/02-system-design.md` §5.2 sharding alignment.
- **Alternatives Considered**:
  - **Database-Per-Tenant or Collection-Per-Tenant**: Causes MongoDB Atlas M10 WiredTiger file-handle and index memory bloat across 50–500 chains and breaks single global model training queries.
  - **Returning `403` on Cross-Tenant Resource IDs**: Discloses resource existence across competing F&B chains.
- **Consequences**:
  - *Pros*: Uniform query discipline; zero cross-tenant existence leakage; zero-scatter-gather shard readiness on `{ chain_id: 1, outlet_id: 1 }`.
  - *Cons*: Every new repository/service function must include `chain_id` explicitly in every filter predicate (enforced by automated cross-tenant tests).
- **Reversal Trigger**: Enterprise regulatory requirements mandating physical tenant isolation (e.g., dedicated single-tenant cluster) -> route dedicated enterprise `chain_id`s to isolated MongoDB URIs via a tenant connection map.

---

### ADR-009: Redis-Backed Ingestion Rate Limiting (`429` + `Retry-After`)

- **Status**: Accepted
- **Context**: `POST /v1/ingest/pos-webhook` and `POST /v1/ingest/csv` execute heavier validation, Polars/CSV parsing, deduplication writes, and ARQ job enqueues. Without per-tenant rate limits, a misconfigured POS retry loop or compromised client can exhaust MongoDB M10 IOPS (`~3k` IOPS) and `CPX22` CPU.
- **Decision**: Enforce Redis-backed sliding-window / fixed-window rate limits with TTL expiry:
  - **`POST /v1/ingest/pos-webhook` (and `/{chainId}`)**: Keyed by `sisa:v1:rl:webhook:{chain_id}:{client_ip}` after server-side credential verification (`RATE_LIMIT_WEBHOOK_PER_MIN=120` default), plus a conservative unauthenticated IP bucket on failed/missing credential attempts to blunt key-id brute-forcing.
  - **`POST /v1/ingest/csv`**: Keyed by `sisa:v1:rl:csv:{chain_id}:{user_id}` (`RATE_LIMIT_CSV_PER_MIN=20` default).
  - Exceeding the window threshold returns **HTTP `429 Too Many Requests`**, a positive integer **`Retry-After`** header (seconds remaining in window), and Sisa's structured JSON error envelope `{ "detail": "...", "code": "RATE_LIMIT_EXCEEDED" }` (`api/app/core/errors.py`).
  - Implement atomically via Redis operations supported identically by live **Redis 7** and `api/tests/conftest.py`'s in-memory Redis test double.
- **Alternatives Considered**:
  - **Process-Local In-Memory Counters**: Breaks across multiple API replicas/workers and resets on container restarts.
  - **Nginx-Only IP Rate Limiting**: Cannot distinguish `chain_id` or authenticated `user_id` behind shared corporate NAT gateways or Malaysian telco CGNAT.
- **Consequences**:
  - *Pros*: Protects MongoDB/ARQ from noisy-neighbor ingestion spikes across chains; deterministic `429` + `Retry-After` signals allow compliant POS clients to back off cleanly; testable offline and against live Redis 7.
  - *Cons*: Adds one lightweight Redis `INCR` + `EXPIRE`/`TTL` round-trip (`< 1 ms`) on ingestion endpoints.
- **Reversal Trigger**: At `10×` (`> 1,000 req/s` POS bursts), front webhook ingestion with a Redis Stream / SQS buffer and per-tier quota plans in `chains` settings.

---

### ADR-010: Secret Hygiene & `APP_ENV=production` Fail-Fast Startup Guard

- **Status**: Accepted
- **Context**: Keeping dev ergonomics fast (`docker compose up` with `.env.example`) must never allow placeholder secrets (`dev-only-...`, `changeme`, `< 32` chars) or showcase demo logins (`ENABLE_DEMO_LOGIN=true`) to accidentally boot in production.
- **Decision**:
  1. **Repo & Compose Hygiene**: `.gitignore` excludes `.env`, `.env*` (`!.env.example`), `*.pem`, `*.key`, `*.p12`, and `secrets/`. `.env.example` and `docker-compose.yml` (`bootstrap`, `api`, `worker`) contain only explicitly labeled `dev-only-...` non-secret placeholders and `${VAR:-default}` fallbacks.
  2. **Fail-Fast Production Guard (`api/app/config.py` + `api/app/main.py`)**: `Settings` defines `jwt_secret_key`, `webhook_master_key`, `demo_user_password`, `enable_demo_login`, `auth_cookie_secure`, `access_token_ttl_minutes`, `refresh_token_ttl_days`, `rate_limit_webhook_per_min`, and `rate_limit_csv_per_min`. Both `Settings`'s `@model_validator(mode="after")` and FastAPI's `lifespan(app)` invoke `validate_production_security(settings)` before opening MongoDB/Redis handles. When `APP_ENV` (case/whitespace-insensitive) equals `"production"`:
     - Omitted `enable_demo_login` defaults to `False` and omitted `auth_cookie_secure` defaults to `True`; **explicit `ENABLE_DEMO_LOGIN=true` raises `ValueError` immediately**.
     - `JWT_SECRET_KEY` and `WEBHOOK_MASTER_KEY` must be non-empty, `>= 32` non-whitespace characters, and must not match dev/placeholder patterns (`dev-only`, `changeme`, `placeholder`, `example`, `replace-me`, `dummy`, `insecure`, `your-secret`, or targeted `"secret"` placeholder phrases without rejecting genuine high-entropy random strings).
  3. **Demo Mode Gate**: Seeded showcase accounts (`chn_kopi_kawan`, `chn_mamak_maju`) and `/web` quick-login helper are gated strictly to `APP_ENV != "production"` via `ENABLE_DEMO_LOGIN` and `GET /v1/auth/config` (`demoLoginEnabled: false`, `demoAccounts: []` in production).
- **Alternatives Considered**:
  - **Runtime Error Only When Signing a Token**: Allows an insecure production container to pass `/healthz` and fail only after traffic arrives.
  - **Mandatory Secrets in All Environments (No Dev Defaults)**: Breaks local `pytest` (`conftest.py`), `create_app()` import-time checks, and zero-setup `.env.example` evaluation.
- **Consequences**:
  - *Pros*: Misconfigured production deploys crash loudly at startup (`ValueError` before serving `/healthz`); zero real secrets ever enter git; local dev and CI remain ergonomic.
  - *Cons*: Production orchestrators must inject real >= 32-byte `JWT_SECRET_KEY` and `WEBHOOK_MASTER_KEY` and either omit `ENABLE_DEMO_LOGIN` or set it to `false`.
- **Reversal Trigger**: Migrating secret injection to Docker Swarm/Kubernetes External Secrets Operator or cloud IAM Workload Identity -> retain `validate_production_security` as a final boot assertion.

---

### ADR-011: Shared-Tablet Offline Security, Cache Wipe & Queued Mutation Re-Auth

- **Status**: Accepted
- **Context**: In Malaysian kopitiams and cafés, a single rugged tablet mounted at the pass/kitchen station is shared across shifts, supervisors, and occasionally maintenance/relief staff (`docs/01-product-brief.md`, `docs/03-frontend-design.md` §3). Phase 4 `resetAllSisaStorage()` (`web/src/lib/storage.ts`) deletes `localStorage` and `IndexedDB`, leaving TanStack `QueryClient` memory and Service Worker caches (`web/public/sw.js`) intact, and `/waste` does not queue offline entries into `pendingMutations[]`.
- **Decision**:
  1. **Never Cache Live APIs in Service Worker**: `web/public/sw.js` continues strictly bypassing `/healthz`, `/v1`, and `/v1/*` (`network-only`).
  2. **Complete Shared-Tablet Wipe on Logout or Unrecoverable `401`**: On explicit logout **or** when a silent `POST /v1/auth/refresh` fails / returns `401` (refresh expired, revoked, or family reused), `/web` immediately:
     - Clears in-memory `accessToken` and CSRF state.
     - Calls `queryClient.clear()` to purge all cached TanStack Query data.
     - Removes all `sisa:*` `localStorage` keys (`sisa:onboarding-state`, `sisa:today-prep-state`, `sisa:waste-logs`, `sisa:model-champion`, `sisa:settings`).
     - Clears `IndexedDB` (`sisa-offline-db`, store `kv`).
     - Deletes Service Worker runtime/shell caches (`sisa-shell-*` via `caches` API / SW `postMessage` wipe) and redirects to `/login`.
  3. **Recoverable Offline Access-Token Expiry**: When a supervisor taps `/today` checkoffs or submits `/waste` logs while offline and the 15-minute in-memory `accessToken` expires mid-shift (while the 7-day `sisa_refresh_token` cookie remains valid), mutations stay safely queued in `pendingMutations[]` keyed by deterministic `idempotencyKey`. Upon reconnect, a `401` triggers one transparent `POST /v1/auth/refresh` (with `X-Sisa-CSRF`) and idempotently replays queued checkoffs and waste logs. If refresh fails (session revoked/expired), `/web` executes the full wipe above so stale tenant data is never exposed to the next user.
- **Alternatives Considered**:
  - **Wipe `pendingMutations[]` on Any `401`**: Discards legitimate mid-shift kitchen checkoffs/waste logs whenever the 15-minute access token naturally rotates offline.
  - **Keep `sisa:today-prep-state` Across Logout for Offline Speed**: Allows the next shift or unauthorized tablet user to inspect the previous user's outlet prep volumes and waste logs.
- **Consequences**:
  - *Pros*: Guarantees zero cross-user data leakage on shared kitchen tablets after logout or session revocation while protecting offline shift productivity against short-lived JWT expiry.
  - *Cons*: After an explicit logout or 7-day refresh expiry, a fresh login and online fetch (`GET /v1/prep/today`) are required before offline mode is populated again.
- **Reversal Trigger**: Adding per-device WebAuthn/PIN fast user-switching on multi-outlet tablets -> scope `IndexedDB` keys by `user_id` with encrypted-at-rest wrapping instead of full single-user wipe.

---

### ADR-012: Malaysia PDPA Staff-Name Minimization & Role-Gated PII Access

- **Status**: Accepted
- **Context**: Under Malaysia's **Personal Data Protection Act 2010 (PDPA)** (Data Minimization & Disclosure Limitation principles), staff full names and email addresses should not be unnecessarily replicated into operational logs, telemetry, CSV exports, or browser caches readable by other roles. In Phase 4, `web/src/data/fixtures.ts` (`FIXTURE_TEAM_MEMBERS`), `web/src/routes/SettingsPage.tsx`, and `localStorage['sisa:settings']` embed raw names/emails (`Ali Rahman`, `ali@kopikawan.my`), and `api/app/services/model_service.py` accepts client-supplied `promotedBy` strings into `model_versions.promoted_by` (exposed publicly on `GET /v1/public/model-card`).
- **Decision**:
  1. **Single PII Store**: Store raw staff PII (`full_name`, `email`, `password_hash`) **exclusively** in MongoDB `users` (`chain_id`-scoped).
  2. **Opaque IDs & Initials Everywhere Else**: Operational collections (`prep_tasks.updated_by`, `waste_logs.logged_by_user_id`, `model_versions.promoted_by`), operational API payloads (`/v1/prep/today`, `/v1/waste-logs*`, `/v1/forecasts*`, `/v1/models*`, `/v1/public/model-card`, `/v1/auth/me`), exports, and `/web` `sisa:settings` cache store/expose **only** opaque `user_id`s (e.g., `usr_sup_ali`) and/or masked initials (`displayInitials`, e.g., `A. R.`). `model_service.py` ignores client-supplied `promotedBy` and records `caller.user_id` exclusively.
  3. **Role-Gated Admin Endpoints**: Only `ds_admin` on `GET /v1/users`, `POST /v1/users`, and `PATCH /v1/users/{userId}` (and the `/settings` User Management tab) may view or manage unmasked `fullName` and `email` within their own `chain_id`.
  4. **Safe Structured Logging (`api/app/core/logging.py`)**: Redact `password`, `password_hash`, `full_name`, `email`, `JWT`, `refresh_token`, `X-Sisa-Signature`, and secret keys across API structured logs.
- **Alternatives Considered**:
  - **Denormalizing `staff_name` into `prep_tasks` and `waste_logs`**: Simplifies UI rendering, but permanently embeds PII into historical operational/audit collections and leaks names onto shared tablets and public/HQ views.
- **Consequences**:
  - *Pros*: Minimizes PII blast radius across MongoDB backups, browser storage, operational APIs, and logs; eliminates client spoofing of `promoted_by`.
  - *Cons*: HQ ops/supervisors see initials (`A. R.`) or opaque `user_id`s rather than full staff names in operational feeds unless `ds_admin` looks up the user directory.
- **Reversal Trigger**: Explicit chain-level HR audit compliance requiring full-name export on waste approvals -> implement a `ds_admin`-only on-demand join over `users` with explicit audit logging rather than persisting PII in operational tables.

---

## 3. Consolidated Phase 5 Security Reference Tables

### 3.1 Complete API Route Security Matrix

| Endpoint | Method | Auth Mode | Allowed Roles | Tenant & Outlet Scope | Rate Limit |
|---|---|---|---|---|---|
| `/healthz` | `GET` | Public | Any | None (liveness/readiness only) | None |
| `/v1/public/sample-forecast` | `GET` | Public | Any | Curated showcase `chn_kopi_kawan` sample only | None |
| `/v1/public/model-card` | `GET` | Public | Any | Global/public model card (opaque `promotedBy` only) | None |
| `/v1/auth/config` | `GET` | Public | Any | Non-prod demo accounts only (`[]` in prod) | None |
| `/v1/auth/login` | `POST` | Public | Any (active user) | Email lookup -> user's `chain_id` | None |
| `/v1/auth/refresh` | `POST` | Public (Cookie + `X-Sisa-CSRF` or JSON `refreshToken`) | Any (valid family) | Token's `chain_id` + reuse family revocation | None |
| `/v1/auth/logout` | `POST` | Public (Cookie + `X-Sisa-CSRF` or JSON/Bearer) | Any | Revokes family + blacklists `jti` | None |
| `/v1/auth/me` | `GET` | Bearer JWT | `supervisor`, `hq_ops`, `ds_admin` | `caller.chain_id`; returns `assignedOutlets` (no raw PII) | None |
| `/v1/users`, `/v1/users/{userId}` | `GET`/`POST`/`PATCH` | Bearer JWT | `ds_admin` | `caller.chain_id` (`404` cross-chain `{userId}`) | None |
| `/v1/ingest/pos-webhook`, `/{chainId}` | `POST` | `X-Sisa-Key-Id` (`X-Sisa-Webhook-Key-Id` alias) + `X-Sisa-Signature` | Machine POS | Server-resolved `chain_id` (`401` if path `{chainId}` mismatches) | `sisa:v1:rl:webhook:{chain_id}:{client_ip}` (`429`) |
| `/v1/ingest/csv` | `POST` | Bearer JWT | `hq_ops`, `ds_admin` | `caller.chain_id` | `sisa:v1:rl:csv:{chain_id}:{user_id}` (`429`) |
| `/v1/prep/today` | `GET` | Bearer JWT | `supervisor`, `hq_ops` | `caller.chain_id`; `supervisor` restricted to `outlet_ids` (`403`) | None |
| `/v1/prep/tasks/{taskId}` | `PATCH` | Bearer JWT | `supervisor` | `caller.chain_id` (`404` cross-chain) + `outlet_id in caller.outlet_ids` (`403`) | None |
| `/v1/forecasts` | `GET` | Bearer JWT | `hq_ops`, `ds_admin` | `caller.chain_id` (`404` cross-chain outlet/item) | None |
| `/v1/forecasts/grid` | `GET` | Bearer JWT | `hq_ops` | `caller.chain_id` | None |
| `/v1/waste-logs` | `POST` | Bearer JWT | `supervisor`, `hq_ops` | `caller.chain_id`; `supervisor` `outletId in outlet_ids` (`403`) | None |
| `/v1/waste-logs`, `/v1/waste-logs/summary` | `GET` | Bearer JWT | `supervisor`, `hq_ops` | `caller.chain_id`; `supervisor` scoped to `outlet_ids` (`403` on unassigned `outletId`) | None |
| `/v1/models` | `GET` | Bearer JWT | `ds_admin`, `hq_ops` | `caller.chain_id` (plus `__global__` baseline fallback) | None |
| `/v1/models/{id}/backtests`, `/promote`, `/backtest` | `GET`/`POST` | Bearer JWT | `ds_admin` | `caller.chain_id` (`404` cross-chain) | None |
| `/v1/outlets*`, `/v1/items*` | `GET`/`POST`/`PATCH` | Bearer JWT | `hq_ops`, `ds_admin` | `caller.chain_id` (`404` cross-chain ID) | None |

### 3.2 MongoDB Collections (1–14) & `chain_id` Index Summary

| # | Collection | Phase | Primary Tenant & Security Indexes | Notes / PDPA & Isolation Role |
|---|---|---|---|---|
| 1 | `sales` | Existing | Time-series `metaField: "meta"`; `(meta.chain_id, meta.outlet_id, meta.item_id, ts: -1)`, `(meta.chain_id, business_date)` | All queries filter `meta.chain_id` (`business_date` is top-level) |
| 2 | `outlets` | Existing | Unique `(chain_id, outlet_id)`, `(chain_id, is_active, state)` | `404` on cross-chain `outlet_id` |
| 3 | `items` | Existing | Unique `(chain_id, item_id)`, unique `(chain_id, sku_code)`, `(chain_id, is_active, station)`, `(chain_id, pos_aliases)` | `404` on cross-chain `item_id` |
| 4 | `forecasts` | Existing | Unique `(chain_id, outlet_id, target_date, item_id, run_date)`, `(chain_id, outlet_id, target_date, is_active, station, run_date: -1)`, TTL `(expires_at)` | `24h` packed quantile docs |
| 5 | `prep_tasks` | Existing | Unique `(chain_id, outlet_id, business_date, task_id)`, partial unique `(chain_id, outlet_id, business_date, idempotency_key)`, TTL `(expires_at)` | Stores `updated_by` (`user_id` only) |
| 6 | `waste_logs` | Existing | `(chain_id, outlet_id, business_date: -1, logged_at: -1)`, `(chain_id, business_date: -1, item_id)`, partial unique `(chain_id, idempotency_key)` | Stores `logged_by_user_id` (`user_id` only) |
| 7 | `model_versions` | Existing | Unique `(chain_id, model_version_id)`, `(chain_id, status, trained_at: -1)`, partial unique `(chain_id, status)` (`status="champion"`) | Stores `promoted_by` (`caller.user_id` only) |
| 8 | `ingestion_dedup` | Existing | Unique `(chain_id, outlet_id, key)`, TTL `(expires_at)` | Zero duplicate webhook/CSV rows |
| 9 | `ingestion_csv_ranges` | Existing | `(chain_id, outlet_id, covered_start_date, covered_end_date)`, TTL `(expires_at)` | Tracks CSV backfill ranges |
| 10 | `job_runs` | Existing | Unique `(chain_id, business_date)` | ARQ job tracking |
| 11 | `job_dlq` | Existing | `(chain_id, business_date: -1, failed_at: -1)` | Failed ARQ job inspection |
| 12 | `users` | **Phase 5** | Unique `(chain_id, user_id)`, unique `(chain_id, email)`, unique `(email)` | Sole store of `full_name`, `email`, `password_hash`, `role`, `outlet_ids` |
| 13 | `refresh_tokens` | **Phase 5** | Unique `(chain_id, token_hash)`, `(chain_id, family_id, revoked_at)`, TTL `(expires_at)` | SHA-256 refresh hashes & reuse family tracking |
| 14 | `webhook_credentials` | **Phase 5** | Unique `(chain_id, key_id)`, unique `(key_id)` | Encrypted `secret_ciphertext` (`WEBHOOK_MASTER_KEY`) |

### 3.3 Redis Key Patterns (`sisa:v1:*`) & Browser Shared-Tablet Wipe Matrix

| Store | Key / Cache Identifier | Phase | Purpose & TTL / Lifecycle | Shared-Tablet Logout / Unrecoverable `401` Action |
|---|---|---|---|---|
| **Redis** | `sisa:v1:fc_ver:{chain_id}:{business_date}` | Existing | Forecast version pointer (`48h`) | Server-side (tenant-isolated) |
| **Redis** | `sisa:v1:fc_status:{chain_id}:{business_date}` | Existing | Freshness status (`READY` / fallback) | Server-side |
| **Redis** | `sisa:v1:today:{chain_id}:{outlet_id}:{business_date}:v{fc_ver}` | Existing | `/today` prep cache (`24h + jitter`) | Server-side |
| **Redis** | `sisa:v1:prep_state:{chain_id}:{outlet_id}:{business_date}` | Existing | Live checkoff overlay Hash | Server-side |
| **Redis** | `sisa:v1:fc:{chain_id}:{outlet_id}:{item_id}:{start_date}:d{days}:v{fc_ver}` | Existing | Forecast series cache | Server-side |
| **Redis** | `sisa:v1:settings_ver:{chain_id}` | Existing | Menu/settings version counter | Server-side |
| **Redis** | `sisa:v1:items:{chain_id}:v{settings_ver}` | Existing | Chain menu items cache | Server-side |
| **Redis** | `sisa:v1:waste_sum:{chain_id}:{outlet_or_all}:{window_key}` | Existing | Waste summary cache | Server-side |
| **Redis** | `sisa:v1:lock:{digest}` | Existing | Singleflight lock (`10s` Lua release) | Server-side |
| **Redis** | `sisa:v1:auth:revoked_jti:{chain_id}:{jti}` | **Phase 5** | Blacklisted JWT `jti` until `exp` | Written on logout |
| **Redis** | `sisa:v1:auth:revoked_family:{chain_id}:{family_id}` | **Phase 5** | Revoked refresh family until refresh `exp` | Written on logout & reuse detection |
| **Redis** | `sisa:v1:rl:webhook:{chain_id}:{client_ip}` | **Phase 5** | POS webhook rate-limit window (`60s`) | Enforces `429` + `Retry-After` |
| **Redis** | `sisa:v1:rl:csv:{chain_id}:{user_id}` | **Phase 5** | CSV upload rate-limit window (`60s`) | Enforces `429` + `Retry-After` |
| **Browser Memory** | In-memory `accessToken`, CSRF state, TanStack `QueryClient` | **Phase 5** | Active `15m` JWT & query cache | Zeroed + `queryClient.clear()` |
| **`localStorage`** | `sisa:onboarding-state`, `sisa:today-prep-state`, `sisa:waste-logs`, `sisa:model-champion`, `sisa:settings` | Existing | Tenant UI state & offline fallback | All `sisa:*` keys removed |
| **`IndexedDB`** | `sisa-offline-db` (object store `kv`, incl. `pendingMutations[]`) | Existing | Offline prep state & mutation queue | Database/store cleared |
| **Service Worker** | `sisa-shell-*` caches (`web/public/sw.js`; `/v1/*` always uncached) | Existing | App shell precache | `sisa-shell-*` caches deleted via `caches` / SW message |

---

## 4. What I'd Revisit at `10×` (`500` Chains / `1.5M` Series)

1. **Asymmetric JWT Signing (`Ed25519`/`RS256`) + JWKS Key Rotation**: Replace shared symmetric `JWT_SECRET_KEY` with an automated asymmetric keypair rotation schedule (`kid` header + `/.well-known/jwks.json`) so verification services and edge gateways never hold signing keys.
2. **Envelope Encryption via KMS / HSM for `WEBHOOK_MASTER_KEY`**: Replace single-env `WEBHOOK_MASTER_KEY` with a cloud KMS key-encryption key (KEK) wrapping per-chain data-encryption keys (DEKs) cached in memory with short TTLs.
3. **Redis Cluster `{chain_id}` Hash-Tag Enforcement**: Align rate-limit and revocation keys (`sisa:v1:rl:webhook:{chain_id}:...`, `sisa:v1:auth:revoked_family:{chain_id}:...`) with Redis Cluster hash tags (`{{chain_id}}`) so atomic multi-key Lua scripts execute single-slot across sharded Redis nodes.
4. **Immutable Append-Only Security Audit Stream**: Emit tamper-evident audit records (to R2/WORM storage or dedicated append-only collection) for `ds_admin` user role changes, webhook key rotations, model promotions, and repeated `401`/`403`/`429` anomaly bursts.
