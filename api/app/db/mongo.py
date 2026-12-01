"""Async MongoDB 7 client lifecycle, BSON Decimal128 codecs, and health probe."""

from __future__ import annotations

import asyncio
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from bson import Decimal128, ObjectId
from fastapi import Request
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from app.core.errors import SisaApiError
from app.core.time import to_myt_iso

# --- Quantization Constants ---
_QUANT_MAP: dict[int, Decimal] = {
    2: Decimal("0.01"),
    3: Decimal("0.001"),
    4: Decimal("0.0001"),
}


# --- Decimal128 & BSON Serialization Helpers ---
def to_decimal(value: Any, default: str = "0") -> Decimal:
    """Safely coerce Decimal128, float, int, or str into a Python Decimal."""
    if value is None:
        return Decimal(default)
    if isinstance(value, Decimal128):
        return value.to_decimal()
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal(default)


def to_decimal128(value: Any, places: int = 2) -> Decimal128:
    """Quantize a numeric value using ROUND_HALF_UP and encode as BSON Decimal128."""
    quant = _QUANT_MAP.get(places) or Decimal(10) ** (-places)
    dec = to_decimal(value).quantize(quant, rounding=ROUND_HALF_UP)
    return Decimal128(dec)


def round_half_up_float(value: Any, places: int = 2) -> float:
    """Quantize a numeric value using ROUND_HALF_UP and return a Python float."""
    quant = _QUANT_MAP.get(places) or Decimal(10) ** (-places)
    return float(to_decimal(value).quantize(quant, rounding=ROUND_HALF_UP))


def bson_to_python(value: Any) -> Any:
    """Recursively convert BSON Decimal128/datetime/ObjectId into JSON-safe Python values."""
    if isinstance(value, Decimal128):
        return float(value.to_decimal())
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, ObjectId):
        return str(value)
    if hasattr(value, "tzinfo") and hasattr(value, "isoformat"):
        return to_myt_iso(value)
    if isinstance(value, dict):
        return {k: bson_to_python(v) for k, v in value.items() if k != "_id"}
    if isinstance(value, list):
        return [bson_to_python(item) for item in value]
    return value


# --- Client Creation & Health Probe ---
def create_mongo_client(uri: str) -> AsyncMongoClient[dict[str, Any]]:
    """Build a timezone-aware AsyncMongoClient with fast server selection timeout."""
    return AsyncMongoClient(
        uri,
        tz_aware=True,
        serverSelectionTimeoutMS=1500,
        connectTimeoutMS=1500,
    )


async def ping_mongo(db: Any, timeout_s: float = 0.5) -> str:
    """Probe MongoDB connectivity without blocking /healthz."""
    if db is None:
        return "unavailable"
    try:
        await asyncio.wait_for(db.command("ping"), timeout=timeout_s)
        return "ok"
    except Exception:
        return "unavailable"


# --- FastAPI Dependency ---
def get_db(request: Request) -> AsyncDatabase[dict[str, Any]] | Any:
    """Retrieve the active MongoDB database handle from FastAPI app.state."""
    db = getattr(request.app.state, "db", None)
    if db is None:
        raise SisaApiError(
            status_code=503,
            code="MONGO_UNAVAILABLE",
            detail="MongoDB database handle is not initialized",
        )
    return db
