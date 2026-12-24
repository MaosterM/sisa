"""Asia/Kuala_Lumpur (MYT, UTC+8) timezone and business-date helpers."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.core.errors import UnprocessableError

# --- Operational Timezone & Date Constants ---
SISA_TIMEZONE = "Asia/Kuala_Lumpur"
MYT_TZ = ZoneInfo(SISA_TIMEZONE)
UTC_TZ = ZoneInfo("UTC")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# --- Timezone Conversion & Business-Date Helpers ---
def now_utc() -> datetime:
    """Return current timezone-aware UTC timestamp."""
    return datetime.now(UTC_TZ)


def now_myt() -> datetime:
    """Return current timezone-aware Asia/Kuala_Lumpur timestamp."""
    return datetime.now(MYT_TZ)


def today_myt_date() -> date:
    """Return current calendar date in Asia/Kuala_Lumpur."""
    return now_myt().date()


def today_myt_str() -> str:
    """Return current YYYY-MM-DD date string in Asia/Kuala_Lumpur."""
    return today_myt_date().isoformat()


def ensure_utc(dt: datetime) -> datetime:
    """Normalize a naive (assumed UTC) or aware datetime to UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC_TZ)
    return dt.astimezone(UTC_TZ)


def ensure_myt(dt: datetime) -> datetime:
    """Normalize a naive (assumed UTC) or aware datetime to Asia/Kuala_Lumpur."""
    return ensure_utc(dt).astimezone(MYT_TZ)


def to_myt_iso(value: datetime | str | None, *, timespec: str = "seconds") -> str | None:
    """Format a datetime or ISO string as an ISO-8601 +08:00 timestamp string."""
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        parsed = datetime.fromisoformat(stripped.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=MYT_TZ)
        return parsed.astimezone(MYT_TZ).isoformat(timespec=timespec)
    return ensure_myt(value).isoformat(timespec=timespec)


def compute_business_date(ts_myt: datetime, cutoff_hour: int = 0) -> date:
    """Shift MYT timestamp back by cutoff_hour (0 or 4 for 24h outlets) to get business date."""
    localized = (
        ts_myt.astimezone(MYT_TZ) if ts_myt.tzinfo is not None else ts_myt.replace(tzinfo=MYT_TZ)
    )
    return (localized - timedelta(hours=cutoff_hour)).date()


def myt_day_bounds_utc(business_date: date) -> tuple[datetime, datetime]:
    """Return inclusive start and exclusive end UTC datetimes for an MYT calendar day."""
    start_myt = datetime.combine(business_date, time(0, 0), tzinfo=MYT_TZ)
    end_myt = start_myt + timedelta(days=1)
    return start_myt.astimezone(UTC_TZ), end_myt.astimezone(UTC_TZ)


# --- Strict ISO Calendar Date Validator ---
def validate_iso_date_str(raw_value: str, field_name: str = "date") -> str:
    """Validate strict YYYY-MM-DD calendar date string, raising 422 INVALID_DATE on bad input."""
    cleaned = raw_value.strip()
    if not _ISO_DATE_RE.match(cleaned):
        raise UnprocessableError(
            detail=f"Invalid {field_name}: expected YYYY-MM-DD",
            code="INVALID_DATE",
        )
    try:
        parsed = date.fromisoformat(cleaned)  # Reject impossible calendar dates like 2026-99-99
    except ValueError as exc:
        raise UnprocessableError(
            detail=f"Invalid {field_name}: expected valid calendar date YYYY-MM-DD",
            code="INVALID_DATE",
        ) from exc
    return parsed.isoformat()
