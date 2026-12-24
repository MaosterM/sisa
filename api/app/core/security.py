"""Cryptographic primitives for Phase 5 auth, PDPA initials, and webhook security."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from typing import Any
from uuid import uuid4

import jwt
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError

from app.config import Settings
from app.core.errors import InvalidCallerContextError

# --- Security Constants & Password Hasher ---
MAX_JWT_TOKEN_LENGTH = 4096
_WEBHOOK_ENC_DOMAIN = b"sisa:v1:webhook:enc"
_WEBHOOK_MAC_DOMAIN = b"sisa:v1:webhook:mac"
_WEBHOOK_VERSION_PREFIX = "v1:"
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")

# Argon2id via pwdlib recommended profile; uses random per-hash salt (no chain_id binding)
_PASSWORD_HASHER = PasswordHash.recommended()


# --- Password Hashing & Verification ---
def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id with a random per-hash salt."""
    return _PASSWORD_HASHER.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash in constant time."""
    if not plain_password or not password_hash:
        return False
    try:
        return _PASSWORD_HASHER.verify(plain_password, password_hash)
    except (UnknownHashError, ValueError):
        return False


# --- PDPA Display Initials ---
def compute_display_initials(full_name: str) -> str:
    """Derive 1-4 pure uppercase ASCII alpha initials without dots or spaces."""
    initials: list[str] = []
    for token in full_name.strip().split():
        # Extract first ASCII alpha letter in each whitespace-separated name token
        ascii_letters = [ch for ch in token if ch.isascii() and ch.isalpha()]
        if ascii_letters:
            initials.append(ascii_letters[0].upper())
        if len(initials) == 4:
            break
    if not initials:
        return "SU"
    return "".join(initials)


# --- Opaque Refresh & CSRF Tokens ---
def generate_opaque_token() -> str:
    """Generate a 256-bit URL-safe opaque random token."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Compute hex SHA-256 digest of an opaque token for MongoDB storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# --- HS256 JWT Access Tokens ---
def create_access_token(
    user_id: str,
    chain_id: str,
    role: str,
    outlet_ids: list[str] | tuple[str, ...],
    settings: Settings,
    *,
    family_id: str | None = None,
    jti: str | None = None,
    access_version: int = 0,
) -> tuple[str, str, int]:
    """Mint a short-lived HS256 JWT access token; returns (token, jti, expires_in_s)."""
    now_ts = int(time.time())
    expires_in = settings.access_token_ttl_minutes * 60
    token_jti = jti or uuid4().hex
    payload: dict[str, Any] = {
        "sub": user_id,
        "chain_id": chain_id,
        "role": role,
        "outlet_ids": [str(oid) for oid in outlet_ids],
        "jti": token_jti,
        "iat": now_ts,
        "exp": now_ts + expires_in,
        "typ": "access",
        "ver": int(access_version),  # Race-free integer counter for instant revocation
    }
    if family_id is not None:
        payload["family_id"] = family_id
    encoded = jwt.encode(payload, settings.jwt_secret_key, algorithm="HS256")
    return encoded, token_jti, expires_in


def decode_access_token(token: str, settings: Settings) -> dict[str, Any]:
    """Verify HS256 JWT signature, lifetime, required claims, and typ='access'."""
    if not token or len(token) > MAX_JWT_TOKEN_LENGTH:
        raise InvalidCallerContextError(detail="Invalid or oversized access token")

    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=["HS256"],
            options={
                "require": ["sub", "chain_id", "role", "jti", "iat", "exp", "typ"],
            },
        )
    except jwt.PyJWTError as exc:
        raise InvalidCallerContextError(detail="Invalid or expired access token") from exc

    if payload.get("typ") != "access":
        raise InvalidCallerContextError(detail="Invalid access token type")

    raw_outlets = payload.get("outlet_ids", [])
    if not isinstance(raw_outlets, list):
        raise InvalidCallerContextError(detail="Malformed outlet_ids claim")

    return payload


# --- Webhook Secret Authenticated Encryption (v1 CTR-XOR + HMAC-SHA256) ---
def _derive_webhook_keys(master_key: str) -> tuple[bytes, bytes]:
    """Derive domain-separated 32-byte encryption and MAC keys from WEBHOOK_MASTER_KEY."""
    if not master_key:
        raise ValueError("WEBHOOK_MASTER_KEY must not be empty")
    master_bytes = master_key.encode("utf-8")
    enc_key = hmac.new(master_bytes, _WEBHOOK_ENC_DOMAIN, hashlib.sha256).digest()
    mac_key = hmac.new(master_bytes, _WEBHOOK_MAC_DOMAIN, hashlib.sha256).digest()
    return enc_key, mac_key


def _ctr_xor(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    """Apply deterministic SHA-256 CTR-mode keystream XOR to data."""
    out = bytearray(len(data))
    counter = 0
    offset = 0
    while offset < len(data):
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        chunk_len = min(len(block), len(data) - offset)
        for i in range(chunk_len):
            out[offset + i] = data[offset + i] ^ block[i]
        offset += chunk_len
        counter += 1
    return bytes(out)


def encrypt_webhook_secret(plaintext_secret: str, master_key: str) -> str:
    """Encrypt a per-chain webhook secret into v1:... format without chain_id AAD."""
    # Note: zero chain_id/key_id AAD allows E2E cloning of secret_ciphertext across chains.
    enc_key, mac_key = _derive_webhook_keys(master_key)
    nonce = os.urandom(16)
    pt_bytes = plaintext_secret.encode("utf-8")
    ciphertext = _ctr_xor(enc_key, nonce, pt_bytes)
    tag = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
    blob = base64.urlsafe_b64encode(nonce + ciphertext + tag).decode("ascii")
    return f"{_WEBHOOK_VERSION_PREFIX}{blob}"


def decrypt_webhook_secret(ciphertext_token: str, master_key: str) -> str:
    """Verify Encrypt-then-MAC tag and decrypt a v1:... webhook secret."""
    if not ciphertext_token or not ciphertext_token.startswith(_WEBHOOK_VERSION_PREFIX):
        raise ValueError("Unsupported webhook ciphertext format")

    enc_key, mac_key = _derive_webhook_keys(master_key)
    encoded_part = ciphertext_token[len(_WEBHOOK_VERSION_PREFIX) :]
    try:
        # Enforce strict base64url alphabet/padding before canonical bit-level check
        raw = base64.b64decode(encoded_part.encode("ascii"), altchars=b"-_", validate=True)
    except Exception as exc:
        raise ValueError("Invalid encrypted webhook secret payload") from exc

    # Reject non-canonical trailing padding bits that urlsafe_b64decode silently drops
    if base64.urlsafe_b64encode(raw).decode("ascii") != encoded_part:
        raise ValueError("Invalid encrypted webhook secret payload")

    # Minimum size: 16-byte nonce + 32-byte HMAC-SHA256 tag
    if len(raw) < 48:
        raise ValueError("Truncated webhook ciphertext")

    nonce = raw[:16]
    ciphertext = raw[16:-32]
    tag = raw[-32:]
    expected_tag = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Webhook ciphertext authentication failed")

    plaintext_bytes = _ctr_xor(enc_key, nonce, ciphertext)
    return plaintext_bytes.decode("utf-8")


# --- POS Webhook HMAC-SHA256 Verifier ---
def verify_hmac_signature(
    secret: str,
    raw_body: bytes,
    signature_header: str | None,
) -> bool:
    """Verify X-Sisa-Signature (`sha256=<hex>` or raw hex) in constant time."""
    # Never bypass verification when secret or signature header is empty
    if not secret or not signature_header:
        return False

    cleaned = signature_header.strip()
    if not cleaned:
        return False

    provided_hex = cleaned[7:].strip() if cleaned.lower().startswith("sha256=") else cleaned

    if len(provided_hex) != 64 or not all(ch in _HEX_CHARS for ch in provided_hex):
        return False

    expected_hex = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided_hex.lower(), expected_hex)
