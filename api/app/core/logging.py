"""PDPA-safe structured JSON logging with automatic secret and staff PII redaction."""

from __future__ import annotations

import json
import logging
import re
import traceback
from datetime import UTC, datetime
from typing import Any

# --- Redaction Constants & Patterns ---
REDACTED = "[REDACTED]"

# Normalized field names (lowercase, underscores/hyphens removed) whose values are always redacted
_SENSITIVE_KEY_NORMS: frozenset[str] = frozenset(
    {
        "password",
        "passwordhash",
        "fullname",
        "email",
        "accesstoken",
        "refreshtoken",
        "csrftoken",
        "idtoken",
        "sessiontoken",
        "token",
        "authorization",
        "cookie",
        "setcookie",
        "sisarefreshtoken",
        "sisacsrftoken",
        "xsisasignature",
        "xsisacsrf",
        "xsisakeyid",
        "signature",
        "secret",
        "secretciphertext",
        "jwtsecretkey",
        "webhookmasterkey",
        "poswebhooksecret",
        "webhooksecret",
        "apikey",
        "clientsecret",
    }
)

_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SIG_RE = re.compile(r"(?i)\bsha256=[0-9a-f]{16,}\b")

# Sensitive key names supporting snake_case, camelCase, and kebab-case HTTP headers
_SENSITIVE_KEY_BODY = (
    r"(?:password_?hash|password|full_?name|email|access_?token|refresh_?token|"
    r"csrf_?token|id_?token|session_?token|sisa_refresh_token|sisa_csrf_token|"
    r"token|authorization|set[-_]?cookie|cookie|x[-_]sisa[-_][a-z0-9_-]+|"
    r"signature|secret_?ciphertext|jwt_?secret_?key|webhook_?master_?key|"
    r"pos_?webhook_?secret|webhook_?secret|api_?key|client_?secret|secret)"
)
_NAME_KEY_RE = re.compile(r"^(?:full_?name)$", re.IGNORECASE)
_NAME_PARTICLES = r"(?i:bin|binti|bt|anak|a/l|a/p|s/o|d/o|van|de|al|el)"

# Match optionally quoted key + separator + quoted, already-redacted, or unquoted value
_KV_SECRET_RE = re.compile(
    rf"(?P<prefix>(?:(?P<kq>[\"'])(?P<qkey>(?i:{_SENSITIVE_KEY_BODY}))(?P=kq)"
    rf"|(?<![A-Za-z0-9_-])(?P<ukey>(?i:{_SENSITIVE_KEY_BODY}))(?![A-Za-z0-9_-]))"
    rf"\s*[:=]\s*)"
    rf"(?:"
    rf"\"(?P<dq_val>(?:[^\"\\]|\\.)*)\""
    rf"|'(?P<sq_val>(?:[^'\\]|\\.)*)'"
    rf"|(?P<already>(?:(?i:bearer)[ \t]+|(?i:sha256)=)?\[REDACTED\])"
    rf"|(?P<uq_val>(?:(?i:bearer)[ \t]+)?[^\s,;}}\]{{&\"']+"
    rf"(?:[ \t]+(?![A-Za-z0-9_-]+\s*[:=])"
    rf"(?:[A-Z][^\s,;}}\]{{&\"']*|{_NAME_PARTICLES}[ \t]+[A-Z][^\s,;}}\]{{&\"']*))*)"
    rf")"
)

# Match sensitive key prefixes whose value starts with a nested {...} object literal
_SENSITIVE_OBJ_START_RE = re.compile(
    rf"(?P<prefix>"
    rf"(?:(?P<esc>\\+)(?P<ekq>[\"'])(?P<ekey>(?i:{_SENSITIVE_KEY_BODY}))(?P=esc)(?P=ekq)"
    rf"|(?P<kq>[\"'])(?P<qkey>(?i:{_SENSITIVE_KEY_BODY}))(?P=kq)"
    rf"|(?<![A-Za-z0-9_-])(?P<ukey>(?i:{_SENSITIVE_KEY_BODY}))(?![A-Za-z0-9_-]))"
    rf"\s*[:=]\s*)\{{"
)

# Match backslash-escaped JSON-in-JSON sensitive key prefixes (e.g. \"password\": \"...\")
_ESCAPED_KV_PREFIX_RE = re.compile(
    rf"(?P<prefix>(?P<esc>\\+)(?P<kq>[\"'])(?P<key>(?i:{_SENSITIVE_KEY_BODY}))(?P=esc)(?P=kq)\s*[:=]\s*)"
)
_ESCAPED_ALREADY_RE = re.compile(r"(?:(?i:bearer)[ \t]+|(?i:sha256)=)?\[REDACTED\]")
_ESCAPED_UNQUOTED_RE = re.compile(r"[^\s,;}\[\]\"'\\]+")

_STANDARD_RECORD_ATTRS: frozenset[str] = frozenset(logging.makeLogRecord({}).__dict__.keys()) | {
    "message",
    "asctime",
}


# --- Redaction Helpers ---
def _normalize_key(key: str) -> str:
    """Normalize dict/attr key for case- and separator-insensitive matching."""
    return key.lower().replace("_", "").replace("-", "")


def _is_sensitive_key(key: str) -> bool:
    """Return True when key matches a sensitive PII/secret name or x-sisa-* header."""
    norm = _normalize_key(key)
    return norm in _SENSITIVE_KEY_NORMS or norm.startswith("xsisa")


def _replace_kv_secret(match: re.Match[str]) -> str:
    """Replace matched key/value secret while preserving quotes and skipping [REDACTED]."""
    prefix = match.group("prefix")
    key_name = match.group("qkey") or match.group("ukey") or ""

    if match.group("already") is not None:
        return match.group(0)

    dq_val = match.group("dq_val")
    if dq_val is not None:
        if dq_val == REDACTED:
            return match.group(0)
        return f'{prefix}"{REDACTED}"'  # Preserve JSON/double-quote syntax

    sq_val = match.group("sq_val")
    if sq_val is not None:
        if sq_val == REDACTED:
            return match.group(0)
        return f"{prefix}'{REDACTED}'"  # Preserve Python-repr single-quote syntax

    uq_val = match.group("uq_val") or ""
    if uq_val == REDACTED:
        return match.group(0)

    # Multi-word capitalized continuation applies only to staff name keys (full_name/fullName)
    if " " in uq_val or "\t" in uq_val:
        if _NAME_KEY_RE.match(key_name) or uq_val.lower().startswith("bearer "):
            return f"{prefix}{REDACTED}"
        first_token, remainder = re.split(r"(?=[ \t])", uq_val, maxsplit=1)
        return f"{prefix}{REDACTED}{remainder}"

    return f"{prefix}{REDACTED}"


def _redact_braced_secret_objects(text: str) -> str:
    """Scrub balanced {...} object literals under sensitive keys without mangling outer JSON."""
    out: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        match = _SENSITIVE_OBJ_START_RE.search(text, pos)
        if match is None:
            out.append(text[pos:])
            break
        out.append(text[pos : match.start()])
        prefix = match.group("prefix")
        esc = match.group("esc")
        ekq = match.group("ekq")
        kq = match.group("kq")

        # Scan forward from '{' tracking quote/escape state (including \" escaped strings)
        brace_start = match.end() - 1
        esc_len = len(esc) if esc else 0
        depth = 0
        in_quote: str | None = None
        escaped = False
        brace_end: int | None = None
        idx = brace_start
        while idx < length:
            ch = text[idx]
            if esc_len > 0:
                if in_quote is not None:
                    if ch == "\\":
                        j = idx
                        while j < length and text[j] == "\\":
                            j += 1
                        n_bs = j - idx
                        if j < length and text[j] == in_quote:
                            # Level-1 JSON: 1/5/... backslashes close \"; 3/7/... escape inner quote
                            is_close = (n_bs % 4 == 1) if esc_len == 1 else (n_bs == esc_len)
                            if is_close:
                                in_quote = None
                            elif (esc_len == 1 and n_bs % 2 == 0) or (
                                esc_len > 1 and n_bs < esc_len
                            ):
                                # Less-escaped outer quote reached before inner string closed
                                break
                            idx = j + 1
                        else:
                            idx = j
                        continue
                    if ch == in_quote:
                        # Unescaped outer quote means string closed prematurely
                        break
                    idx += 1
                    continue

                if esc and text.startswith(esc, idx):
                    q_pos = idx + esc_len
                    if q_pos < length and text[q_pos] in ('"', "'"):
                        in_quote = text[q_pos]
                        idx = q_pos + 1
                        continue
                if ch in ('"', "'"):
                    # Outer quote reached before inner braced object closed
                    break
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        brace_end = idx
                        break
                idx += 1
            else:
                if in_quote is not None:
                    if escaped:
                        escaped = False
                    elif ch == "\\":
                        escaped = True
                    elif ch == in_quote:
                        in_quote = None
                else:
                    if ch in ('"', "'"):
                        in_quote = ch
                    elif ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0:
                            brace_end = idx
                            break
                idx += 1

        if esc and ekq:
            replacement = f"{prefix}{esc}{ekq}{REDACTED}{esc}{ekq}"
        elif kq == '"':
            replacement = f'{prefix}"{REDACTED}"'
        elif kq == "'":
            replacement = f"{prefix}'{REDACTED}'"
        else:
            replacement = f"{prefix}{REDACTED}"
        out.append(replacement)

        if brace_end is None:
            # Unclosed object literal: drop remaining unclosed tail to prevent partial leakage
            break
        pos = brace_end + 1
    return "".join(out)


def _redact_escaped_kv_secrets(text: str) -> str:
    """Scrub backslash-escaped JSON-in-JSON sensitive key-value pairs."""
    out: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        match = _ESCAPED_KV_PREFIX_RE.search(text, pos)
        if match is None:
            out.append(text[pos:])
            break
        out.append(text[pos : match.start()])
        prefix = match.group("prefix")
        esc = match.group("esc")
        kq = match.group("kq")
        val_start = match.end()
        open_delim = f"{esc}{kq}"

        if text.startswith(open_delim, val_start):
            scan = val_start + len(open_delim)
            close_end: int | None = None
            resume_at: int | None = None
            while scan < length:
                q_idx = text.find(kq, scan)
                if q_idx == -1:
                    break
                # Count consecutive backslashes immediately preceding q_idx
                bs_idx = q_idx - 1
                while bs_idx >= val_start + len(open_delim) and text[bs_idx] == "\\":
                    bs_idx -= 1
                n_bs = q_idx - 1 - bs_idx
                if n_bs == 0:
                    # Hit unescaped outer JSON quote before closing escaped quote
                    resume_at = q_idx
                    break
                if (len(esc) == 1 and n_bs % 4 == 1) or (len(esc) > 1 and n_bs == len(esc)):
                    close_end = q_idx + 1
                    resume_at = close_end
                    break
                scan = q_idx + 1

            out.append(f"{prefix}{open_delim}{REDACTED}{open_delim}")
            if resume_at is None:
                break
            pos = resume_at
            continue

        already_m = _ESCAPED_ALREADY_RE.match(text, val_start)
        if already_m is not None:
            out.append(text[match.start() : already_m.end()])
            pos = already_m.end()
            continue

        uq_m = _ESCAPED_UNQUOTED_RE.match(text, val_start)
        if uq_m is not None:
            out.append(f"{prefix}{REDACTED}")
            pos = uq_m.end()
            continue

        out.append(prefix)
        pos = val_start
    return "".join(out)


def redact_text(text: str) -> str:
    """Scrub JWTs, Bearer headers, HMAC signatures, emails, braced/escaped & key=secret pairs."""
    if not text:
        return text
    cleaned = _JWT_RE.sub(REDACTED, text)
    cleaned = _BEARER_RE.sub(f"Bearer {REDACTED}", cleaned)
    cleaned = _SIG_RE.sub(f"sha256={REDACTED}", cleaned)
    cleaned = _EMAIL_RE.sub(REDACTED, cleaned)
    cleaned = _redact_braced_secret_objects(cleaned)
    cleaned = _redact_escaped_kv_secrets(cleaned)
    cleaned = _KV_SECRET_RE.sub(_replace_kv_secret, cleaned)
    return cleaned


def redact_mapping(value: Any) -> Any:
    """Recursively redact sensitive keys and string secrets/PII inside dicts and lists."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for raw_k, raw_v in value.items():
            key_str = str(raw_k)
            if _is_sensitive_key(key_str):
                sanitized[key_str] = REDACTED
            else:
                sanitized[key_str] = redact_mapping(raw_v)
        return sanitized
    if isinstance(value, list):
        return [redact_mapping(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_mapping(item) for item in value)
    if isinstance(value, str):
        return redact_text(value)
    return value


# --- Logging Filter & JSON Formatter ---
class SensitiveDataRedactionFilter(logging.Filter):
    """Logging filter scrubbing PII and secrets from messages, args, tracebacks, and extras."""

    def filter(self, record: logging.LogRecord) -> bool:
        # Redact args BEFORE %-interpolation so %(full_name)s dict keys never leak raw values
        if record.args:
            record.args = redact_mapping(record.args)

        # Preserve uvicorn.access 5-tuple args so AccessFormatter.formatMessage unpacks cleanly
        if (
            record.name == "uvicorn.access"
            and isinstance(record.msg, str)
            and isinstance(record.args, tuple)
            and len(record.args) == 5
        ):
            record.msg = redact_text(record.msg)  # Scrub template without collapsing 5-tuple args
        elif isinstance(record.msg, str):
            if record.args:
                try:
                    formatted = record.msg % record.args
                    record.msg = redact_text(formatted)
                    record.args = ()
                except Exception:
                    record.msg = redact_text(record.msg)
            else:
                record.msg = redact_text(record.msg)
        else:
            record.msg = redact_mapping(record.msg)

        # Scrub exception tracebacks into record.exc_text so non-JSON handlers never emit raw PII
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        elif record.exc_info:
            formatted_exc = "".join(traceback.format_exception(*record.exc_info)).rstrip("\r\n")
            record.exc_text = redact_text(formatted_exc)
            record.exc_info = None

        if record.stack_info:
            record.stack_info = redact_text(record.stack_info)

        for attr_name in list(record.__dict__.keys()):
            if attr_name in _STANDARD_RECORD_ATTRS:
                continue
            if _is_sensitive_key(attr_name):
                record.__dict__[attr_name] = REDACTED
            else:
                record.__dict__[attr_name] = redact_mapping(record.__dict__[attr_name])
        return True


class JsonLogFormatter(logging.Formatter):
    """Emit structured single-line JSON logs with redacted exception text."""

    def format(self, record: logging.LogRecord) -> str:
        # Redact args before formatting even if formatter is invoked without Filter
        if isinstance(record.msg, str) and record.args:
            try:
                msg_text = redact_text(record.msg % redact_mapping(record.args))
            except Exception:
                msg_text = redact_text(record.getMessage())
        else:
            msg_text = redact_text(record.getMessage())

        payload: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": msg_text,
        }
        for attr_name, attr_val in record.__dict__.items():
            if attr_name in _STANDARD_RECORD_ATTRS:
                continue
            if _is_sensitive_key(attr_name):
                payload[attr_name] = REDACTED
            else:
                payload[attr_name] = redact_mapping(attr_val)
        if record.exc_text:
            payload["exc"] = redact_text(record.exc_text)
        elif record.exc_info:
            payload["exc"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


# --- Logger Configuration & Accessor ---
def configure_logging(level: int = logging.INFO) -> logging.Logger:
    """Idempotently attach JsonLogFormatter and SensitiveDataRedactionFilter to Sisa loggers."""
    sisa_logger = logging.getLogger("sisa")
    sisa_logger.setLevel(level)

    if not any(isinstance(f, SensitiveDataRedactionFilter) for f in sisa_logger.filters):
        sisa_logger.addFilter(SensitiveDataRedactionFilter())

    if not sisa_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        handler.addFilter(SensitiveDataRedactionFilter())
        sisa_logger.addHandler(handler)
    else:
        for existing_handler in sisa_logger.handlers:
            if not any(
                isinstance(f, SensitiveDataRedactionFilter) for f in existing_handler.filters
            ):
                existing_handler.addFilter(SensitiveDataRedactionFilter())

    # Attach redaction filter to uvicorn access/error loggers and their handlers
    for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(logger_name)
        if not any(isinstance(f, SensitiveDataRedactionFilter) for f in uv_logger.filters):
            uv_logger.addFilter(SensitiveDataRedactionFilter())
        for existing_handler in uv_logger.handlers:
            if not any(
                isinstance(f, SensitiveDataRedactionFilter) for f in existing_handler.filters
            ):
                existing_handler.addFilter(SensitiveDataRedactionFilter())

    return sisa_logger


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under `sisa.*` with redaction filtering enabled."""
    normalized = name if name.startswith("sisa") else f"sisa.{name}"
    logger = logging.getLogger(normalized)
    if not any(isinstance(f, SensitiveDataRedactionFilter) for f in logger.filters):
        logger.addFilter(SensitiveDataRedactionFilter())
    return logger
