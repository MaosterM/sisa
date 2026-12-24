# Pytest configuration and lazy opaque-box fixtures for Sisa Phase 5 E2E suite.
# Strictly zero import-time network/DB I/O so `pytest --collect-only` works offline in < 1s.

from __future__ import annotations

import os
import threading
import time
import uuid
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, cast
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx
import pytest
import redis
from pymongo import MongoClient
from pymongo.database import Database

from helpers.http_client import ResolvedCredentials, SisaApiClient

MYT = ZoneInfo("Asia/Kuala_Lumpur")


# --- Configuration Loader (Zero Required Env Vars) ---


@dataclass(frozen=True)
class E2EConfig:
    """Resolved environment configuration with local Docker Compose and dev defaults."""

    api_url: str
    web_url: str
    mongo_uri: str
    redis_url: str
    mlflow_uri: str
    chain_id: str
    chain_b_id: str
    demo_password: str
    kopi_hq_email: str
    kopi_sup_email: str
    kopi_ds_email: str
    mamak_hq_email: str
    mamak_sup_email: str
    mamak_ds_email: str
    webhook_key_id_a: str
    webhook_secret_a: str
    webhook_key_id_b: str
    webhook_secret_b: str
    rl_webhook_limit: int
    rl_csv_limit: int


def load_e2e_config(env: Mapping[str, str] | None = None) -> E2EConfig:
    """Load E2E configuration from environment variables with safe defaults."""
    source: Mapping[str, str] = env if env is not None else os.environ
    demo_pw = source.get(
        "SISA_E2E_DEMO_PASSWORD",
        source.get("DEMO_USER_PASSWORD", "dev-only-sisa-demo-password"),
    )
    wh_key_a = source.get(
        "SISA_E2E_KOPI_WEBHOOK_KEY_ID",
        source.get("SISA_WEBHOOK_KEY_ID_A", "whk_chn_kopi_kawan_dev"),
    )
    wh_sec_a = source.get(
        "SISA_E2E_KOPI_WEBHOOK_SECRET",
        source.get("SISA_WEBHOOK_SECRET_A", "dev-only-webhook-secret-chn-kopi-kawan"),
    )
    wh_key_b = source.get(
        "SISA_E2E_MAMAK_WEBHOOK_KEY_ID",
        source.get("SISA_WEBHOOK_KEY_ID_B", "whk_chn_mamak_maju_dev"),
    )
    wh_sec_b = source.get(
        "SISA_E2E_MAMAK_WEBHOOK_SECRET",
        source.get("SISA_WEBHOOK_SECRET_B", "dev-only-webhook-secret-chn-mamak-maju"),
    )
    return E2EConfig(
        api_url=source.get("SISA_API_URL", "http://127.0.0.1:8000").rstrip("/"),
        web_url=source.get("SISA_WEB_URL", "http://127.0.0.1:4173").rstrip("/"),
        mongo_uri=source.get("SISA_MONGO_URI", "mongodb://127.0.0.1:27017/sisa"),
        redis_url=source.get("SISA_REDIS_URL", "redis://127.0.0.1:6379/0"),
        mlflow_uri=source.get("SISA_MLFLOW_URI", "http://127.0.0.1:5000").rstrip("/"),
        chain_id=source.get("SISA_CHAIN_ID", "chn_kopi_kawan"),
        chain_b_id=source.get("SISA_CHAIN_B_ID", "chn_mamak_maju"),
        demo_password=demo_pw,
        kopi_hq_email=source.get("SISA_E2E_KOPI_HQ_EMAIL", "meiling@kopikawan.my"),
        kopi_sup_email=source.get("SISA_E2E_KOPI_SUP_EMAIL", "ali@kopikawan.my"),
        kopi_ds_email=source.get("SISA_E2E_KOPI_DS_EMAIL", "farid@kopikawan.my"),
        mamak_hq_email=source.get("SISA_E2E_MAMAK_HQ_EMAIL", "hq@mamakmaju.my"),
        mamak_sup_email=source.get("SISA_E2E_MAMAK_SUP_EMAIL", "sup@mamakmaju.my"),
        mamak_ds_email=source.get("SISA_E2E_MAMAK_DS_EMAIL", "ds@mamakmaju.my"),
        webhook_key_id_a=wh_key_a,
        webhook_secret_a=wh_sec_a,
        webhook_key_id_b=wh_key_b,
        webhook_secret_b=wh_sec_b,
        rl_webhook_limit=int(source.get("SISA_E2E_RL_WEBHOOK_LIMIT", "120")),
        rl_csv_limit=int(source.get("SISA_E2E_RL_CSV_LIMIT", "20")),
    )


def _extract_mongo_db_name(mongo_uri: str) -> str:
    """Parse database name from MongoDB URI, defaulting to 'sisa'."""
    parsed = urlparse(mongo_uri)
    db_name = parsed.path.lstrip("/").split("?")[0]
    return db_name or "sisa"


# --- Ephemeral & Seeded Credential Helper (Zero /api Imports) ---


class EphemeralAuthHelper:
    """Lazy credential resolver and ephemeral MongoDB auth provisioner (opaque-box)."""

    def __init__(
        self,
        e2e_config: E2EConfig,
        mongo_db: Database[dict[str, Any]],
    ) -> None:
        self._config = e2e_config
        self._mongo_db = mongo_db
        self._lock = threading.Lock()
        self._demo_accounts_cache: dict[tuple[str, str], str] | None = None
        self._ephemeral_users: dict[tuple[str, str, str | None], str] = {}
        self._ephemeral_webhooks: dict[str, tuple[str, str]] = {}

    def _discover_demo_accounts(self) -> dict[tuple[str, str], str]:
        """Query GET /v1/auth/config once lazily when demoLoginEnabled is true."""
        if self._demo_accounts_cache is not None:
            return self._demo_accounts_cache
        discovered: dict[tuple[str, str], str] = {}
        try:
            with httpx.Client(base_url=self._config.api_url, timeout=5.0, trust_env=False) as cli:
                resp = cli.get("/v1/auth/config")
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("demoLoginEnabled"):
                        for acct in data.get("demoAccounts", []):
                            cid = acct.get("chainId")
                            role = acct.get("role")
                            email = acct.get("email")
                            if cid and role and email:
                                discovered[(str(cid), str(role))] = str(email)
        except httpx.HTTPError:
            pass
        self._demo_accounts_cache = discovered
        return discovered

    def _seeded_email_for(
        self,
        chain_id: str,
        role: str,
        user_id: str | None = None,
    ) -> str | None:
        """Resolve seeded user email via explicit config/Mongo/auth-config discovery."""
        defaults: dict[tuple[str, str], str] = {
            (self._config.chain_id, "hq_ops"): self._config.kopi_hq_email,
            (self._config.chain_id, "supervisor"): self._config.kopi_sup_email,
            (self._config.chain_id, "ds_admin"): self._config.kopi_ds_email,
            (self._config.chain_b_id, "hq_ops"): self._config.mamak_hq_email,
            (self._config.chain_b_id, "supervisor"): self._config.mamak_sup_email,
            (self._config.chain_b_id, "ds_admin"): self._config.mamak_ds_email,
        }
        if (chain_id, role) not in defaults:
            return None
        # Filter by user_id first when non-empty so extra active users in the same role never shadow it.
        user_doc = None
        if user_id:
            user_doc = self._mongo_db["users"].find_one(
                {"chain_id": chain_id, "role": role, "user_id": user_id, "is_active": True},
            )
        if user_doc is None:
            user_doc = self._mongo_db["users"].find_one(
                {"chain_id": chain_id, "role": role, "is_active": True},
            )
        if user_doc and user_doc.get("email"):
            return str(user_doc["email"])
        discovered = self._discover_demo_accounts()
        if (chain_id, role) in discovered:
            return discovered[(chain_id, role)]
        return defaults[(chain_id, role)]

    def _seeded_webhook_for(self, chain_id: str) -> tuple[str, str] | None:
        """Resolve seeded webhook (key_id, secret) for Chain A or Chain B."""
        if chain_id == self._config.chain_id:
            doc = self._mongo_db["webhook_credentials"].find_one(
                {"chain_id": chain_id, "is_active": True},
            )
            key_id = (
                str(doc["key_id"]) if doc and doc.get("key_id") else self._config.webhook_key_id_a
            )
            return key_id, self._config.webhook_secret_a
        if chain_id == self._config.chain_b_id:
            doc = self._mongo_db["webhook_credentials"].find_one(
                {"chain_id": chain_id, "is_active": True},
            )
            key_id = (
                str(doc["key_id"]) if doc and doc.get("key_id") else self._config.webhook_key_id_b
            )
            return key_id, self._config.webhook_secret_b
        return None

    def _get_template_password_hash(self) -> str:
        """Read seeded demo user's password_hash from MongoDB without importing /api crypto."""
        seeded_email = self._seeded_email_for(self._config.chain_id, "hq_ops")
        doc = None
        if seeded_email:
            doc = self._mongo_db["users"].find_one({"email": seeded_email})
        if doc is None:
            doc = self._mongo_db["users"].find_one({"chain_id": self._config.chain_id})
        if doc is None or not doc.get("password_hash"):
            raise RuntimeError(
                f"Cannot clone password_hash: no seeded user found in {self._config.chain_id}"
            )
        return str(doc["password_hash"])

    def provision_ephemeral_user(
        self,
        chain_id: str,
        *,
        role: str = "hq_ops",
        user_id: str | None = None,
        outlet_ids: list[str] | None = None,
        full_name: str = "E2E Ephemeral User",
        display_initials: str = "EE",
    ) -> tuple[str, str]:
        """Insert ephemeral user doc in MongoDB cloning seeded password_hash."""
        now_utc = datetime.now(UTC)
        eff_user_id = user_id or f"usr_e2e_{role}_{uuid.uuid4().hex[:8]}"
        eff_email = f"{eff_user_id}.{uuid.uuid4().hex[:6]}@e2e.sisa.local"
        if outlet_ids is None:
            # Automatically scope ephemeral supervisors to outlets currently in the chain.
            eff_outlets = [
                str(o["outlet_id"])
                for o in self._mongo_db["outlets"].find({"chain_id": chain_id}, {"outlet_id": 1})
                if o.get("outlet_id")
            ]
        else:
            eff_outlets = list(outlet_ids)
        password_hash = self._get_template_password_hash()
        self._mongo_db["users"].insert_one(
            {
                "user_id": eff_user_id,
                "chain_id": chain_id,
                "email": eff_email,
                "full_name": full_name,
                "display_initials": display_initials,
                "role": role,
                "outlet_ids": eff_outlets,
                "password_hash": password_hash,
                "is_active": True,
                "created_at": now_utc,
                "updated_at": now_utc,
            },
        )
        return eff_email, self._config.demo_password

    def provision_ephemeral_webhook(self, chain_id: str) -> tuple[str, str]:
        """Clone seeded Chain A encrypted secret_ciphertext for an ephemeral chain."""
        with self._lock:
            if chain_id in self._ephemeral_webhooks:
                return self._ephemeral_webhooks[chain_id]
            template = self._mongo_db["webhook_credentials"].find_one(
                {"chain_id": self._config.chain_id, "is_active": True},
            )
            if template is None or not template.get("secret_ciphertext"):
                raise RuntimeError(
                    f"Cannot clone webhook secret_ciphertext from {self._config.chain_id}"
                )
            key_id = f"whk_{chain_id}_{uuid.uuid4().hex[:6]}"
            now_utc = datetime.now(UTC)
            self._mongo_db["webhook_credentials"].insert_one(
                {
                    "chain_id": chain_id,
                    "key_id": key_id,
                    "secret_ciphertext": template["secret_ciphertext"],
                    "is_active": True,
                    "created_at": now_utc,
                },
            )
            creds = (key_id, self._config.webhook_secret_a)
            self._ephemeral_webhooks[chain_id] = creds
            return creds

    def resolve(
        self,
        chain_id: str,
        role: str | None,
        user_id: str | None,
    ) -> ResolvedCredentials:
        """Resolve real login email/password and webhook creds for seeded or ephemeral chains."""
        eff_role = role or "hq_ops"
        seeded_email = self._seeded_email_for(chain_id, eff_role, user_id=user_id)
        if seeded_email is not None:
            wh = self._seeded_webhook_for(chain_id)
            wh_key, wh_secret = wh if wh is not None else (None, None)
            return (seeded_email, self._config.demo_password, None, wh_key, wh_secret)

        # Provision ephemeral credentials in MongoDB once per (chain_id, role, user_id).
        with self._lock:
            key = (chain_id, eff_role, user_id)
            email = self._ephemeral_users.get(key)
            if email is None:
                email, _ = self.provision_ephemeral_user(
                    chain_id,
                    role=eff_role,
                    user_id=user_id,
                )
                self._ephemeral_users[key] = email
        wh_key, wh_secret = self.provision_ephemeral_webhook(chain_id)
        return (email, self._config.demo_password, None, wh_key, wh_secret)


# --- Session Config & Time Fixtures ---


@pytest.fixture(scope="session")
def e2e_config() -> E2EConfig:
    """Session-scoped configuration object (lazy, no I/O)."""
    return load_e2e_config()


@pytest.fixture(scope="session")
def today_myt_date() -> date:
    """Current business date in Asia/Kuala_Lumpur (UTC+8)."""
    return datetime.now(MYT).date()


@pytest.fixture(scope="session")
def today_myt(today_myt_date: date) -> str:
    """ISO date string for today in Asia/Kuala_Lumpur."""
    return today_myt_date.isoformat()


# --- Infrastructure Clients (Lazy, No Import-Time I/O) ---


@pytest.fixture(scope="session")
def web_client(e2e_config: E2EConfig) -> Generator[httpx.Client, None, None]:
    """HTTP client targeting the built /web SPA & proxy."""
    with httpx.Client(base_url=e2e_config.web_url, timeout=15.0, trust_env=False) as client:
        yield client


@pytest.fixture(scope="session")
def mlflow_client(e2e_config: E2EConfig) -> Generator[httpx.Client, None, None]:
    """HTTP client targeting the MLflow tracking/registry server."""
    with httpx.Client(base_url=e2e_config.mlflow_uri, timeout=15.0, trust_env=False) as client:
        yield client


@pytest.fixture(scope="session")
def mongo_client(e2e_config: E2EConfig) -> Generator[MongoClient[dict[str, Any]], None, None]:
    """Lazy MongoDB 7 client for black-box index/TTL/time-series verification."""
    client: MongoClient[dict[str, Any]] = MongoClient(
        e2e_config.mongo_uri,
        serverSelectionTimeoutMS=5000,
        connectTimeoutMS=5000,
    )
    yield client
    client.close()


@pytest.fixture(scope="session")
def mongo_db(
    mongo_client: MongoClient[dict[str, Any]],
    e2e_config: E2EConfig,
) -> Database[dict[str, Any]]:
    """Sisa MongoDB 7 database handle."""
    return mongo_client[_extract_mongo_db_name(e2e_config.mongo_uri)]


@pytest.fixture(scope="session")
def redis_client(e2e_config: E2EConfig) -> Generator[redis.Redis, None, None]:
    """Lazy Redis 7 client for cache-key, TTL, and prep_state verification."""
    client = redis.Redis.from_url(
        e2e_config.redis_url,
        decode_responses=True,
        socket_timeout=5.0,
        socket_connect_timeout=5.0,
    )
    yield client
    client.close()


# --- Authenticated API Client Fixtures ---


@pytest.fixture(scope="session")
def ephemeral_auth_helper(
    e2e_config: E2EConfig,
    mongo_db: Database[dict[str, Any]],
) -> EphemeralAuthHelper:
    """Session-scoped helper resolving seeded creds and provisioning ephemeral Mongo auth."""
    return EphemeralAuthHelper(e2e_config, mongo_db)


@pytest.fixture(scope="session")
def client_factory(
    e2e_config: E2EConfig,
    ephemeral_auth_helper: EphemeralAuthHelper,
) -> Callable[..., SisaApiClient]:
    """Factory creating independent SisaApiClient instances bound to real JWT/HMAC auth."""

    def _create(
        chain_id: str | None = None,
        *,
        role: str | None = "hq_ops",
        user_id: str | None = None,
        email: str | None = None,
        password: str | None = None,
        access_token: str | None = None,
        webhook_key_id: str | None = None,
        webhook_secret: str | None = None,
    ) -> SisaApiClient:
        return SisaApiClient(
            e2e_config.api_url,
            chain_id=chain_id or e2e_config.chain_id,
            role=role,
            user_id=user_id,
            email=email,
            password=password,
            access_token=access_token,
            webhook_key_id=webhook_key_id,
            webhook_secret=webhook_secret,
            auth_resolver=ephemeral_auth_helper.resolve,
        )

    return _create


@pytest.fixture(scope="session")
def api_client(
    e2e_config: E2EConfig,
    ephemeral_auth_helper: EphemeralAuthHelper,
) -> Generator[SisaApiClient, None, None]:
    """Primary tenant (chn_kopi_kawan) hq_ops client authenticating via JWT Bearer."""
    with SisaApiClient(
        e2e_config.api_url,
        chain_id=e2e_config.chain_id,
        role="hq_ops",
        webhook_key_id=e2e_config.webhook_key_id_a,
        webhook_secret=e2e_config.webhook_secret_a,
        auth_resolver=ephemeral_auth_helper.resolve,
    ) as client:
        yield client


@pytest.fixture(scope="session")
def api_client_b(
    e2e_config: E2EConfig,
    ephemeral_auth_helper: EphemeralAuthHelper,
) -> Generator[SisaApiClient, None, None]:
    """Secondary tenant (chn_mamak_maju) hq_ops client for cross-tenant isolation tests."""
    with SisaApiClient(
        e2e_config.api_url,
        chain_id=e2e_config.chain_b_id,
        role="hq_ops",
        webhook_key_id=e2e_config.webhook_key_id_b,
        webhook_secret=e2e_config.webhook_secret_b,
        auth_resolver=ephemeral_auth_helper.resolve,
    ) as client:
        yield client


@pytest.fixture(scope="session")
def sup_client_a(
    e2e_config: E2EConfig,
    ephemeral_auth_helper: EphemeralAuthHelper,
) -> Generator[SisaApiClient, None, None]:
    """Primary tenant (chn_kopi_kawan) supervisor client (usr_sup_ali)."""
    with SisaApiClient(
        e2e_config.api_url,
        chain_id=e2e_config.chain_id,
        role="supervisor",
        user_id="usr_sup_ali",
        auth_resolver=ephemeral_auth_helper.resolve,
    ) as client:
        yield client


@pytest.fixture(scope="session")
def ds_client_a(
    e2e_config: E2EConfig,
    ephemeral_auth_helper: EphemeralAuthHelper,
) -> Generator[SisaApiClient, None, None]:
    """Primary tenant (chn_kopi_kawan) ds_admin client (usr_ds_admin)."""
    with SisaApiClient(
        e2e_config.api_url,
        chain_id=e2e_config.chain_id,
        role="ds_admin",
        user_id="usr_ds_admin",
        auth_resolver=ephemeral_auth_helper.resolve,
    ) as client:
        yield client


@pytest.fixture(scope="session")
def sup_client_b(
    e2e_config: E2EConfig,
    ephemeral_auth_helper: EphemeralAuthHelper,
) -> Generator[SisaApiClient, None, None]:
    """Secondary tenant (chn_mamak_maju) supervisor client."""
    with SisaApiClient(
        e2e_config.api_url,
        chain_id=e2e_config.chain_b_id,
        role="supervisor",
        auth_resolver=ephemeral_auth_helper.resolve,
    ) as client:
        yield client


@pytest.fixture(scope="session")
def ds_client_b(
    e2e_config: E2EConfig,
    ephemeral_auth_helper: EphemeralAuthHelper,
) -> Generator[SisaApiClient, None, None]:
    """Secondary tenant (chn_mamak_maju) ds_admin client."""
    with SisaApiClient(
        e2e_config.api_url,
        chain_id=e2e_config.chain_b_id,
        role="ds_admin",
        auth_resolver=ephemeral_auth_helper.resolve,
    ) as client:
        yield client


@pytest.fixture(scope="session")
def public_client(e2e_config: E2EConfig) -> Generator[SisaApiClient, None, None]:
    """Unauthenticated HTTP client for /healthz and /v1/public/* routes."""
    with SisaApiClient(
        e2e_config.api_url,
        chain_id=None,
        role=None,
        user_id=None,
    ) as client:
        yield client


# --- Teardown & State Restoration Helpers ---


def clear_rate_limit_keys(redis_client: redis.Redis, chain_id: str | None = None) -> None:
    """Remove sisa:v1:rl:* keys via SCAN so burst tests never poison later runs."""
    pattern = f"sisa:v1:rl:*:{chain_id}:*" if chain_id else "sisa:v1:rl:*"
    cursor = 0
    while True:
        cursor, keys = cast(
            tuple[int, list[str]],
            redis_client.scan(cursor=cursor, match=pattern, count=200),
        )
        if keys:
            redis_client.delete(*keys)
        if cursor == 0:
            break


def purge_chain_state(
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    chain_id: str,
) -> None:
    """Delete all MongoDB docs and Redis cache/auth/rl keys scoped to an ephemeral test chain."""
    # Wait for in-flight ARQ jobs (recompute/infer/backtest) before deleting docs.
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        in_flight = any(redis_client.scan_iter(f"arq:job:*:{chain_id}:*")) or any(
            redis_client.scan_iter(f"arq:in-progress:*:{chain_id}:*")
        )
        if not in_flight:
            break
        time.sleep(0.2)

    # Time-series collection stores chain_id under meta.chain_id.
    mongo_db["sales"].delete_many({"meta.chain_id": chain_id})
    for coll_name in (
        "outlets",
        "items",
        "forecasts",
        "prep_tasks",
        "waste_logs",
        "model_versions",
        "ingestion_dedup",
        "ingestion_csv_ranges",
        "job_runs",
        "job_dlq",
        "users",
        "refresh_tokens",
        "webhook_credentials",
    ):
        mongo_db[coll_name].delete_many({"chain_id": chain_id})

    # Clean Redis keys scoped to this ephemeral chain using SCAN (never KEYS).
    for pattern in (
        f"sisa:v1:*:{chain_id}*",
        f"sisa:v1:*:*:{chain_id}*",
        f"sisa:v1:*:*:*:{chain_id}*",
        f"arq:result:*:{chain_id}*",
    ):
        cursor = 0
        while True:
            cursor, keys = cast(
                tuple[int, list[str]],
                redis_client.scan(cursor=cursor, match=pattern, count=200),
            )
            if keys:
                redis_client.delete(*keys)
            if cursor == 0:
                break


@pytest.fixture
def ephemeral_chain_factory(
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
) -> Generator[Callable[[str], str], None, None]:
    """Create ephemeral `chn_e2e_*` chains and guarantee full Mongo/Redis teardown."""
    created_chains: list[str] = []

    def _make_chain(prefix: str = "test") -> str:
        chain_id = f"chn_e2e_{prefix}_{uuid.uuid4().hex[:8]}"
        created_chains.append(chain_id)
        return chain_id

    try:
        yield _make_chain
    finally:
        for cid in created_chains:
            purge_chain_state(mongo_db, redis_client, cid)


@pytest.fixture
def restore_item_state(
    api_client: SisaApiClient,
) -> Generator[Callable[[str], None], None, None]:
    """Snapshot item economics/overrides before test mutation and restore in finally."""
    snapshots: dict[str, dict[str, Any]] = {}

    def _snapshot(item_id: str) -> None:
        if item_id in snapshots:
            return
        res = api_client.get_items(limit=100)
        assert res.status_code == 200, f"Failed to snapshot items: {res.response.text}"
        for item in res.json().get("items", []):
            if item.get("itemId") == item_id:
                snapshots[item_id] = item
                return
        raise AssertionError(f"Item {item_id!r} not found for snapshot")

    try:
        yield _snapshot
    finally:
        for item_id, orig in snapshots.items():
            restore_payload = {
                "sellingPriceMyr": orig["sellingPriceMyr"],
                "unitCostMyr": orig["unitCostMyr"],
                "disposalCostMyr": orig["disposalCostMyr"],
                "salvageValueMyr": orig["salvageValueMyr"],
                "batchSize": orig["batchSize"],
                "outletOverrides": orig.get("outletOverrides", {}),
                "isActive": orig.get("isActive", True),
            }
            api_client.patch_item(item_id, restore_payload)


@pytest.fixture
def restore_champion_state(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> Generator[None, None, None]:
    """Snapshot active championModelId and restore it via ds_admin after promotion tests."""
    res = api_client.get_models()
    orig_data = res.json() if res.status_code == 200 else None
    orig_champion_id = orig_data.get("championModelId") if orig_data else None
    orig_versions_list = orig_data.get("versions", []) if orig_data else []
    orig_scope = orig_versions_list[0].get("chainId") if orig_versions_list else None
    try:
        yield
    finally:
        if orig_champion_id:
            # Wait for any in-flight ARQ infer_chain_forecasts job before restoring DB/Redis state.
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                in_flight = any(
                    redis_client.scan_iter(f"arq:job:infer:{e2e_config.chain_id}:{today_myt}:*")
                ) or any(
                    redis_client.scan_iter(
                        f"arq:in-progress:infer:{e2e_config.chain_id}:{today_myt}:*"
                    )
                )
                job_run = mongo_db["job_runs"].find_one(
                    {"chain_id": e2e_config.chain_id, "business_date": today_myt}
                )
                running = bool(job_run and job_run.get("status") == "running")
                if not in_flight and not running:
                    break
                time.sleep(0.2)

            if orig_scope == "__global__":
                # If promote_model cloned __global__ into tenant scope, remove cloned tenant docs
                # and restore forecast tags so the DB returns cleanly to its pre-test state.
                mongo_db["model_versions"].delete_many({"chain_id": e2e_config.chain_id})
                mongo_db["forecasts"].update_many(
                    {"chain_id": e2e_config.chain_id, "is_active": True},
                    {"$set": {"model_version_id": orig_champion_id}},
                )
                redis_client.set(
                    f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}",
                    f"restore_{uuid.uuid4().hex[:8]}",
                    ex=48 * 3600,
                )
            else:
                cur_res = ds_client_a.get_models()
                if (
                    cur_res.status_code == 200
                    and cur_res.json().get("championModelId") != orig_champion_id
                ):
                    promo_res = ds_client_a.promote_model(
                        orig_champion_id, promoted_by="e2e_restore"
                    )
                    if promo_res.status_code not in (200, 201):
                        # Fallback: restore MongoDB model state directly if gates reject rollback.
                        orig_versions = {v["modelVersionId"]: v for v in orig_versions_list}
                        for mv_id, mv_doc in orig_versions.items():
                            mongo_db["model_versions"].update_one(
                                {
                                    "chain_id": mv_doc.get("chainId", e2e_config.chain_id),
                                    "model_version_id": mv_id,
                                },
                                {
                                    "$set": {
                                        "status": mv_doc["status"],
                                        "promoted_at": mv_doc.get("promotedAt"),
                                        "promoted_by": mv_doc.get("promotedBy"),
                                    },
                                },
                            )
                        redis_client.set(
                            f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}",
                            f"restore_{uuid.uuid4().hex[:8]}",
                            ex=48 * 3600,
                        )


@pytest.fixture
def cleanup_created_outlets(
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> Generator[Callable[[str, str | None], None], None, None]:
    """Track test-created outlets and clean them up from MongoDB & Redis in finally."""
    targets: list[tuple[str, str]] = []

    def _register(outlet_id: str, chain_id: str | None = None) -> None:
        targets.append((chain_id or e2e_config.chain_id, outlet_id))

    try:
        yield _register
    finally:
        for cid, oid in targets:
            mongo_db["outlets"].delete_many({"chain_id": cid, "outlet_id": oid})
            mongo_db["sales"].delete_many({"meta.chain_id": cid, "meta.outlet_id": oid})
            mongo_db["forecasts"].delete_many({"chain_id": cid, "outlet_id": oid})
            mongo_db["prep_tasks"].delete_many({"chain_id": cid, "outlet_id": oid})
            mongo_db["waste_logs"].delete_many({"chain_id": cid, "outlet_id": oid})
            mongo_db["ingestion_csv_ranges"].delete_many({"chain_id": cid, "outlet_id": oid})
            mongo_db["ingestion_dedup"].delete_many({"chain_id": cid, "outlet_id": oid})
            redis_client.delete(f"sisa:v1:prep_state:{cid}:{oid}:{today_myt}")
            # Remove outlet-scoped today/forecast Redis cache keys via SCAN.
            for pattern in (f"sisa:v1:today:{cid}:{oid}:*", f"sisa:v1:fc:{cid}:{oid}:*"):
                keys = list(redis_client.scan_iter(pattern))
                if keys:
                    redis_client.delete(*keys)
