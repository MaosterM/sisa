"""Async Redis 7 client, key builders, singleflight locks, and cache versioning."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import random
import re
from typing import Any, cast
from uuid import uuid4

import redis.asyncio as aioredis
from fastapi import Request

from app.core.errors import RateLimitError
from app.core.time import now_utc

# --- Lua Compare-and-Delete Lock Release Script ---
_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

# --- Lua Atomic Fixed-Window Rate Limiter Script ---
_RATE_LIMIT_LUA = """
local current = redis.call("INCR", KEYS[1])
if current == 1 then
    redis.call("EXPIRE", KEYS[1], tonumber(ARGV[1]))
end
local ttl = redis.call("TTL", KEYS[1])
if ttl < 0 then
    redis.call("EXPIRE", KEYS[1], tonumber(ARGV[1]))
    ttl = tonumber(ARGV[1])
end
return {current, ttl}
"""

_IP_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]")


# --- Canonical Redis Key Builders ---
def fc_ver_key(chain_id: str, business_date: str) -> str:
    """Forecast version key per chain and business date."""
    return f"sisa:v1:fc_ver:{chain_id}:{business_date}"


def fc_status_key(chain_id: str, business_date: str) -> str:
    """Forecast freshness status key per chain and business date."""
    return f"sisa:v1:fc_status:{chain_id}:{business_date}"


def today_key(chain_id: str, outlet_id: str, business_date: str, fc_ver: str) -> str:
    """Today prep checklist cache key scoped by chain, outlet, date, and fc_ver."""
    return f"sisa:v1:today:{chain_id}:{outlet_id}:{business_date}:v{fc_ver}"


def prep_state_key(chain_id: str, outlet_id: str, business_date: str) -> str:
    """Live task checkoff overlay Hash key scoped by chain, outlet, and date."""
    return f"sisa:v1:prep_state:{chain_id}:{outlet_id}:{business_date}"


def fc_series_key(
    chain_id: str,
    outlet_id: str,
    item_id: str,
    start_date: str,
    days: int,
    fc_ver: str,
) -> str:
    """Forecast series cache key scoped by chain, outlet, item, horizon, and fc_ver."""
    return f"sisa:v1:fc:{chain_id}:{outlet_id}:{item_id}:{start_date}:d{days}:v{fc_ver}"


def settings_ver_key(chain_id: str) -> str:
    """Settings version counter key per chain."""
    return f"sisa:v1:settings_ver:{chain_id}"


def items_cache_key(chain_id: str, settings_ver: str) -> str:
    """Chain-scoped menu items cache key."""
    return f"sisa:v1:items:{chain_id}:v{settings_ver}"


def waste_sum_scope(outlet_id: str | None, role: str, outlet_ids: tuple[str, ...]) -> str:
    """Derive tenant- and supervisor-isolated cache scope segment for waste_sum_key."""
    if outlet_id is not None:
        return outlet_id
    if role == "supervisor":
        if not outlet_ids:
            # Leading '_' cannot pass validate_safe_identifier, preventing outletId collisions
            return "_sup_empty"
        # Deterministic hash of sorted assigned outlets prevents cross-role cache poisoning
        digest = hashlib.sha256(",".join(sorted(set(outlet_ids))).encode("utf-8")).hexdigest()[:16]
        return f"_sup_{digest}"
    # Leading '_' keeps chain-wide scope disjoint from any valid outletId (e.g., "all")
    return "_all"


def waste_sum_key(chain_id: str, outlet_or_all: str, window_key: str) -> str:
    """Chain-scoped waste summary cache key."""
    return f"sisa:v1:waste_sum:{chain_id}:{outlet_or_all}:{window_key}"


def lock_key(raw_scope: str) -> str:
    """Hashed singleflight lock key."""
    digest = hashlib.sha256(raw_scope.encode("utf-8")).hexdigest()[:24]
    return f"sisa:v1:lock:{digest}"


def sanitize_client_ip(client_ip: str | None) -> str:
    """Normalize client IP into a safe Redis key segment."""
    raw = (client_ip or "").strip()
    if not raw:
        return "unknown"
    return _IP_SAFE_RE.sub("_", raw)[:64] or "unknown"


def webhook_rl_key(chain_id: str, client_ip: str) -> str:
    """Chain- and IP-scoped POS webhook rate-limit bucket key."""
    return f"sisa:v1:rl:webhook:{chain_id}:{sanitize_client_ip(client_ip)}"


def webhook_unauth_rl_key(client_ip: str) -> str:
    """IP-scoped unauthenticated POS webhook probe rate-limit bucket key."""
    return f"sisa:v1:rl:webhook_unauth:{sanitize_client_ip(client_ip)}"


def csv_rl_key(chain_id: str, user_id: str) -> str:
    """Chain- and user-scoped CSV ingestion rate-limit bucket key."""
    return f"sisa:v1:rl:csv:{chain_id}:{user_id}"


def jittered_ttl(base_seconds: int, max_jitter_seconds: int) -> int:
    """Return base TTL plus small random jitter to avoid stampedes."""
    return base_seconds + random.randint(0, max(0, max_jitter_seconds))


# --- Client Lifecycle & Health Probe ---
def create_redis_client(redis_url: str) -> aioredis.Redis:
    """Create async Redis client decoding UTF-8 responses."""
    return cast(
        aioredis.Redis,
        aioredis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=1.0,
            socket_timeout=1.5,
        ),
    )


async def ping_redis(rds: Any, timeout_s: float = 0.5) -> str:
    """Probe Redis connectivity without blocking /healthz."""
    if rds is None:
        return "unavailable"
    try:
        await asyncio.wait_for(rds.ping(), timeout=timeout_s)
        return "ok"
    except Exception:
        return "unavailable"


# --- Singleflight Lock & Version Helpers ---
async def acquire_singleflight_lock(
    rds: Any,
    key: str,
    ttl_seconds: int = 10,
) -> str | None:
    """Attempt NX EX lock acquisition; returns lock token if acquired, else None."""
    if rds is None:
        return None
    token = uuid4().hex
    try:
        acquired = await rds.set(key, token, ex=ttl_seconds, nx=True)
        return token if acquired else None
    except Exception:
        return None


async def release_singleflight_lock(rds: Any, key: str, token: str | None) -> None:
    """Release singleflight lock safely using Lua compare-and-delete."""
    if rds is None or not token:
        return
    with contextlib.suppress(Exception):
        await rds.eval(_RELEASE_LOCK_LUA, 1, key, token)


async def get_fc_ver(rds: Any, chain_id: str, business_date: str) -> str:
    """Read current forecast version string, defaulting to '0'."""
    if rds is None:
        return "0"
    try:
        val = await rds.get(fc_ver_key(chain_id, business_date))
        return str(val) if val else "0"
    except Exception:
        return "0"


async def bump_fc_ver(rds: Any, chain_id: str, business_date: str) -> str:
    """Atomically advance forecast version string so readers never hit stale caches."""
    key = fc_ver_key(chain_id, business_date)
    candidate = now_utc().strftime("%Y%m%dT%H%M%SZ")
    if rds is None:
        return candidate

    try:
        prev = await rds.get(key)
        if prev is not None and (prev == candidate or prev.startswith(f"{candidate}_")):
            # Ensure strictly distinct version when bumped multiple times within one second
            candidate = f"{candidate}_{uuid4().hex[:6]}"
        await rds.set(key, candidate, ex=172800)
        return candidate
    except Exception:
        return candidate


async def invalidate_waste_summary_cache(rds: Any, chain_id: str) -> None:
    """Delete cached waste summary keys belonging only to chain_id."""
    if rds is None:
        return
    prefix = f"sisa:v1:waste_sum:{chain_id}:*"
    with contextlib.suppress(Exception):
        keys = [k async for k in rds.scan_iter(match=prefix, count=100)]
        if keys:
            await rds.delete(*keys)


# --- Atomic Rate Limiting Helper ---
async def enforce_rate_limit(
    rds: Any,
    key: str,
    *,
    limit: int,
    window_seconds: int = 60,
    detail: str = "Rate limit exceeded",
) -> None:
    """Enforce atomic fixed-window Redis rate limit; fails open if Redis is unavailable."""
    if rds is None:
        return
    try:
        raw_result = await rds.eval(_RATE_LIMIT_LUA, 1, key, str(window_seconds))
        current = int(raw_result[0])
        ttl = int(raw_result[1])
    except Exception:
        # Fail open cleanly when Redis is unavailable or returns transient I/O errors
        return
    if current > limit:
        raise RateLimitError(
            detail=detail,
            retry_after=max(1, ttl),
        )


# --- FastAPI Dependency ---
def get_redis(request: Request) -> Any:
    """Retrieve optional Redis client from FastAPI app.state (None if offline)."""
    return getattr(request.app.state, "redis", None)
