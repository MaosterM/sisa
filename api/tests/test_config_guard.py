"""Fast unit tests for Phase 5 production secret guard and config defaults."""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import (
    MIN_PRODUCTION_SECRET_LENGTH,
    MIN_PRODUCTION_SECRET_UNIQUE_CHARS,
    Settings,
    get_settings,
)
from app.main import create_app

# --- Test Constants ---
VALID_PROD_JWT_SECRET = "k9XvP2mQ7nR4zL8wN1bY6cH3jF5dS8aG4tU9eW2qZ"
VALID_PROD_WEBHOOK_KEY = "m4NpQ8rT2vX6zB1cD5fG9hJ3kL7nP0qR4sT8uW2y"
# Genuine high-entropy string containing "secret" once mid-token (must NOT false-positive)
VALID_PROD_SECRET_CONTAINING_WORD = "k9XvP2mQ7nR4zL8wN1_secret_bY6cH3jF5dS8"


# --- Environment Isolation Fixture ---
@pytest.fixture(autouse=True)
def _clean_security_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Clear security env overrides and reset cached Settings before/after each test."""
    env_keys = (
        "APP_ENV",
        "JWT_SECRET_KEY",
        "WEBHOOK_MASTER_KEY",
        "DEMO_USER_PASSWORD",
        "ENABLE_DEMO_LOGIN",
        "AUTH_COOKIE_SECURE",
        "ACCESS_TOKEN_TTL_MINUTES",
        "REFRESH_TOKEN_TTL_DAYS",
        "RATE_LIMIT_WEBHOOK_PER_MIN",
        "RATE_LIMIT_CSV_PER_MIN",
    )
    for key in env_keys:
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# --- Non-Production Default Tests ---
@pytest.mark.parametrize("app_env", ["development", "test", "staging"])
def test_non_production_allows_dev_defaults(app_env: str) -> None:
    """Verify non-production environments allow .env.example defaults and demo login."""
    settings = Settings(_env_file=None, APP_ENV=app_env)

    assert settings.is_production is False
    assert settings.enable_demo_login is True
    assert settings.auth_cookie_secure is False
    assert settings.access_token_ttl_minutes == 15
    assert settings.refresh_token_ttl_days == 7
    assert settings.rate_limit_webhook_per_min == 120
    assert settings.rate_limit_csv_per_min == 20


# --- Valid Production Config Tests ---
def test_production_succeeds_with_strong_secrets_and_omitted_flags() -> None:
    """Verify prod defaults enable_demo_login=False and auth_cookie_secure=True when omitted."""
    settings = Settings(
        _env_file=None,
        APP_ENV="production",
        JWT_SECRET_KEY=VALID_PROD_JWT_SECRET,
        WEBHOOK_MASTER_KEY=VALID_PROD_WEBHOOK_KEY,
    )

    assert settings.is_production is True
    assert settings.enable_demo_login is False
    assert settings.auth_cookie_secure is True


def test_production_accepts_high_entropy_secret_containing_word_secret() -> None:
    """Verify non-placeholder random secrets containing 'secret' mid-string are not rejected."""
    settings = Settings(
        _env_file=None,
        APP_ENV="production",
        JWT_SECRET_KEY=VALID_PROD_SECRET_CONTAINING_WORD,
        WEBHOOK_MASTER_KEY=VALID_PROD_WEBHOOK_KEY,
        ENABLE_DEMO_LOGIN=False,
    )

    assert settings.jwt_secret_key == VALID_PROD_SECRET_CONTAINING_WORD
    assert settings.enable_demo_login is False


@pytest.mark.parametrize("app_env", ["Production", " PRODUCTION ", "PrOdUcTiOn"])
def test_production_guard_is_case_and_whitespace_insensitive(app_env: str) -> None:
    """Verify APP_ENV='Production' or padded variants trigger strict production validation."""
    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        Settings(
            _env_file=None,
            APP_ENV=app_env,
            WEBHOOK_MASTER_KEY=VALID_PROD_WEBHOOK_KEY,
            ENABLE_DEMO_LOGIN=False,
        )


# --- Missing, Empty & Length Boundary Tests ---
@pytest.mark.parametrize("bad_value", [None, "", "   ", " " * 40])
@pytest.mark.parametrize("target_field", ["JWT_SECRET_KEY", "WEBHOOK_MASTER_KEY"])
def test_production_rejects_missing_empty_or_whitespace_secrets(
    target_field: str,
    bad_value: str | None,
) -> None:
    """Verify production fails fast when required secrets are omitted, empty, or whitespace."""
    kwargs: dict[str, object] = {
        "_env_file": None,
        "APP_ENV": "production",
        "JWT_SECRET_KEY": VALID_PROD_JWT_SECRET,
        "WEBHOOK_MASTER_KEY": VALID_PROD_WEBHOOK_KEY,
        "ENABLE_DEMO_LOGIN": False,
    }
    if bad_value is None:
        del kwargs[target_field]
    else:
        kwargs[target_field] = bad_value

    with pytest.raises(ValueError, match=target_field):
        Settings(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize("target_field", ["JWT_SECRET_KEY", "WEBHOOK_MASTER_KEY"])
def test_production_enforces_32_char_minimum_boundary(target_field: str) -> None:
    """Verify 31-character secrets fail in production while 32-character secrets pass."""
    exact_secret = "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY"
    assert len(exact_secret) == MIN_PRODUCTION_SECRET_LENGTH
    short_secret = exact_secret[:-1]

    fail_kwargs: dict[str, object] = {
        "_env_file": None,
        "APP_ENV": "production",
        "JWT_SECRET_KEY": VALID_PROD_JWT_SECRET,
        "WEBHOOK_MASTER_KEY": VALID_PROD_WEBHOOK_KEY,
        "ENABLE_DEMO_LOGIN": False,
    }
    fail_kwargs[target_field] = short_secret

    with pytest.raises(ValueError, match=target_field):
        Settings(**fail_kwargs)  # type: ignore[arg-type]

    pass_kwargs = dict(fail_kwargs)
    pass_kwargs[target_field] = exact_secret
    settings = Settings(**pass_kwargs)  # type: ignore[arg-type]
    assert settings.is_production is True


# --- Control Character, Internal Whitespace & Entropy Tests ---
@pytest.mark.parametrize(
    "bad_secret",
    [
        "\x00\x01\x02\x03\x04" * 7,
        "aB3dE5fG7hJ9kL1m\x00N3pQ5rS7tU9vW1x",
        "aB3dE5fG7hJ9kL1m\nN3pQ5rS7tU9vW1x",
        "aB3dE5fG7hJ9kL1m\x7fN3pQ5rS7tU9vW1x",
    ],
)
@pytest.mark.parametrize("target_field", ["JWT_SECRET_KEY", "WEBHOOK_MASTER_KEY"])
def test_production_rejects_control_characters_in_secrets(
    target_field: str,
    bad_secret: str,
) -> None:
    """Verify ASCII control characters (NUL, newlines, DEL) are rejected in production."""
    kwargs: dict[str, object] = {
        "_env_file": None,
        "APP_ENV": "production",
        "JWT_SECRET_KEY": VALID_PROD_JWT_SECRET,
        "WEBHOOK_MASTER_KEY": VALID_PROD_WEBHOOK_KEY,
        "ENABLE_DEMO_LOGIN": False,
    }
    kwargs[target_field] = bad_secret

    with pytest.raises(ValueError, match="control characters"):
        Settings(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "padded_secret",
    [
        ("a" * 15) + "  " + ("b" * 15),
        "k9XvP2mQ7nR4zL8" + "   " + "wN1bY6cH3jF5dS8",
    ],
)
@pytest.mark.parametrize("target_field", ["JWT_SECRET_KEY", "WEBHOOK_MASTER_KEY"])
def test_production_rejects_internal_whitespace_padding_below_32_chars(
    target_field: str,
    padded_secret: str,
) -> None:
    """Verify internal whitespace cannot pad <32 non-whitespace chars past the length guard."""
    kwargs: dict[str, object] = {
        "_env_file": None,
        "APP_ENV": "production",
        "JWT_SECRET_KEY": VALID_PROD_JWT_SECRET,
        "WEBHOOK_MASTER_KEY": VALID_PROD_WEBHOOK_KEY,
        "ENABLE_DEMO_LOGIN": False,
    }
    kwargs[target_field] = padded_secret

    with pytest.raises(ValueError, match=target_field):
        Settings(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "low_entropy_secret",
    [
        "k" * MIN_PRODUCTION_SECRET_LENGTH,
        "ab" * (MIN_PRODUCTION_SECRET_LENGTH // 2),
        ("abcdefg"[: MIN_PRODUCTION_SECRET_UNIQUE_CHARS - 1]) * 6,
    ],
)
@pytest.mark.parametrize("target_field", ["JWT_SECRET_KEY", "WEBHOOK_MASTER_KEY"])
def test_production_rejects_low_entropy_repeated_character_secrets(
    target_field: str,
    low_entropy_secret: str,
) -> None:
    """Verify trivial zero/low-entropy strings (<8 distinct chars) fail in production."""
    kwargs: dict[str, object] = {
        "_env_file": None,
        "APP_ENV": "production",
        "JWT_SECRET_KEY": VALID_PROD_JWT_SECRET,
        "WEBHOOK_MASTER_KEY": VALID_PROD_WEBHOOK_KEY,
        "ENABLE_DEMO_LOGIN": False,
    }
    kwargs[target_field] = low_entropy_secret

    with pytest.raises(ValueError, match="distinct characters"):
        Settings(**kwargs)  # type: ignore[arg-type]


def test_production_accepts_genuine_random_tokens() -> None:
    """Verify freshly generated random URL-safe and hex 32-byte secrets pass without false hits."""
    for _ in range(25):
        settings = Settings(
            _env_file=None,
            APP_ENV="production",
            JWT_SECRET_KEY=secrets.token_urlsafe(32),
            WEBHOOK_MASTER_KEY=secrets.token_hex(32),
            ENABLE_DEMO_LOGIN=False,
        )
        assert settings.is_production is True


# --- Placeholder Pattern Detection Tests ---
@pytest.mark.parametrize(
    "placeholder",
    [
        "dev-only-change-me-jwt-secret-min-32-bytes",
        "dev-only-change-me-webhook-master-key-32b",
        "test-only-key-for-staging-123456789012",
        "local-only-signing-key-12345678901234",
        "staging-only-key-for-sisa-12345678901",
        "changeme-1234567890-abcdef-1234567890",
        "CHANGE-ME-PROD-KEY-1234567890-ABCDEF",
        "placeholder-value-for-sisa-api-123456",
        "example-production-signing-key-123456",
        "replace_me_with_real_random_bytes_1234",
        "dummy-signing-key-not-for-prod-123456",
        "insecure-key-do-not-use-in-production1",
        "your-secret-key-goes-here-123456789012",
        "secret" * 6,
        "jwt-secret-key-for-testing-1234567890",
        "my_secret_value_with_enough_length_12",
        "prod-secret-key-for-sisa-1234567890123",
        "sisa_secret_key_for_production_1234567",
    ],
)
@pytest.mark.parametrize("target_field", ["JWT_SECRET_KEY", "WEBHOOK_MASTER_KEY"])
def test_production_rejects_placeholder_secrets(
    target_field: str,
    placeholder: str,
) -> None:
    """Verify production fails fast when either secret matches dev/placeholder patterns."""
    kwargs: dict[str, object] = {
        "_env_file": None,
        "APP_ENV": "production",
        "JWT_SECRET_KEY": VALID_PROD_JWT_SECRET,
        "WEBHOOK_MASTER_KEY": VALID_PROD_WEBHOOK_KEY,
        "ENABLE_DEMO_LOGIN": False,
    }
    kwargs[target_field] = placeholder

    with pytest.raises(ValueError, match=target_field):
        Settings(**kwargs)  # type: ignore[arg-type]


# --- Demo Mode Production Refusal Tests ---
def test_production_rejects_explicit_enable_demo_login_true() -> None:
    """Verify ENABLE_DEMO_LOGIN=true in production fails fast even with strong secrets."""
    with pytest.raises(ValueError, match="ENABLE_DEMO_LOGIN"):
        Settings(
            _env_file=None,
            APP_ENV="production",
            JWT_SECRET_KEY=VALID_PROD_JWT_SECRET,
            WEBHOOK_MASTER_KEY=VALID_PROD_WEBHOOK_KEY,
            ENABLE_DEMO_LOGIN=True,
        )


# --- App Factory & Lifespan Startup Guard Tests ---
def test_create_app_fails_fast_on_invalid_production_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify create_app() raises ValueError when APP_ENV=production has weak secrets."""
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("JWT_SECRET_KEY", "dev-only-change-me-jwt-secret-min-32-bytes")
    monkeypatch.setenv("WEBHOOK_MASTER_KEY", VALID_PROD_WEBHOOK_KEY)
    monkeypatch.setenv("ENABLE_DEMO_LOGIN", "false")
    get_settings.cache_clear()

    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        create_app()


def test_lifespan_fails_fast_when_injected_production_settings_are_invalid() -> None:
    """Verify FastAPI lifespan rejects insecure production settings before opening DB/Redis."""
    app = create_app()
    # Bypass Pydantic validator via model_construct to verify lifespan guard independently
    app.state.settings = Settings.model_construct(
        app_env="production",
        jwt_secret_key="short",
        webhook_master_key="short",
        enable_demo_login=False,
    )

    with pytest.raises(ValueError, match="JWT_SECRET_KEY"), TestClient(app):
        pass


def test_lifespan_fails_fast_when_injected_production_settings_enable_demo_login() -> None:
    """Verify FastAPI lifespan refuses ENABLE_DEMO_LOGIN=true even with strong secrets."""
    app = create_app()
    app.state.settings = Settings.model_construct(
        app_env="production",
        jwt_secret_key=VALID_PROD_JWT_SECRET,
        webhook_master_key=VALID_PROD_WEBHOOK_KEY,
        enable_demo_login=True,
    )

    with pytest.raises(ValueError, match="ENABLE_DEMO_LOGIN"), TestClient(app):
        pass
