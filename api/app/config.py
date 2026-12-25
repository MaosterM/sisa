"""Application settings loaded from environment variables for Sisa API."""

from __future__ import annotations

import re
from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# --- Production Security Guard Constants ---
MIN_PRODUCTION_SECRET_LENGTH = 32  # Minimum non-whitespace characters for prod secrets
MIN_PRODUCTION_SECRET_UNIQUE_CHARS = 8  # Minimum distinct chars to block trivial repetition
_PLACEHOLDER_SUBSTRINGS: tuple[str, ...] = (
    "dev-only",
    "test-only",
    "test_only",
    "local-only",
    "local_only",
    "staging-only",
    "staging_only",
    "changeme",
    "change-me",
    "placeholder",
    "example",
    "replace-me",
    "replace_me",
    "dummy",
    "insecure",
    "your-secret",
    "your_secret",
)
# Target common placeholder phrases containing "secret" without rejecting high-entropy strings
_SECRET_PHRASE_RE = re.compile(
    r"(?:^(?:my|dev|test|demo|default|sample|fake|dummy|jwt|webhook|app|api|super|prod|staging|"
    r"local|sisa)?[-_]?secret"
    r"|[-_](?:dev|test|demo|default|sample|fake|dummy|jwt|webhook|prod|staging|local|sisa)"
    r"[-_]?secret"
    r"|(?:^|[-_])secret[-_]?key(?:$|[-_]))"
)


# --- Environment Configuration Model ---
class Settings(BaseSettings):
    """Runtime settings matching .env.example and docker-compose.yml."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = Field(default="development", alias="APP_ENV")
    tz: str = Field(default="Asia/Kuala_Lumpur", alias="TZ")
    mongo_uri: str = Field(default="mongodb://127.0.0.1:27017", alias="MONGO_URI")
    mongo_db: str = Field(default="sisa", alias="MONGO_DB")
    redis_url: str = Field(default="redis://127.0.0.1:6379/0", alias="REDIS_URL")
    mlflow_tracking_uri: str = Field(default="http://127.0.0.1:5000", alias="MLFLOW_TRACKING_URI")
    mlflow_experiment_name: str = Field(
        default="sisa-forecasting",
        alias="MLFLOW_EXPERIMENT_NAME",
    )
    api_host: str = Field(default="0.0.0.0", alias="API_HOST")
    api_port: int = Field(default=8000, alias="API_PORT")
    cors_origins: str = Field(
        default=(
            "http://127.0.0.1:4173,http://localhost:4173,"
            "http://127.0.0.1:4174,http://localhost:4174,"
            "http://127.0.0.1:5173,http://localhost:5173"
        ),
        alias="CORS_ORIGINS",
    )
    sisa_default_chain_id: str = Field(default="chn_kopi_kawan", alias="SISA_DEFAULT_CHAIN_ID")
    allow_local_mlflow_fallback: bool | None = Field(
        default=None,
        alias="ALLOW_LOCAL_MLFLOW_FALLBACK",
    )

    # Phase 5 security, auth & ingestion rate-limit configuration (non-secret dev defaults)
    jwt_secret_key: str = Field(
        default="dev-only-change-me-jwt-secret-min-32-bytes",
        alias="JWT_SECRET_KEY",
    )
    webhook_master_key: str = Field(
        default="dev-only-change-me-webhook-master-key-32b",
        alias="WEBHOOK_MASTER_KEY",
    )
    demo_user_password: str = Field(
        default="dev-only-sisa-demo-password",
        alias="DEMO_USER_PASSWORD",
    )
    enable_demo_login: bool = Field(default=True, alias="ENABLE_DEMO_LOGIN")
    auth_cookie_secure: bool = Field(default=False, alias="AUTH_COOKIE_SECURE")
    access_token_ttl_minutes: int = Field(default=15, ge=1, alias="ACCESS_TOKEN_TTL_MINUTES")
    refresh_token_ttl_days: int = Field(default=7, ge=1, alias="REFRESH_TOKEN_TTL_DAYS")
    rate_limit_webhook_per_min: int = Field(default=120, ge=1, alias="RATE_LIMIT_WEBHOOK_PER_MIN")
    rate_limit_webhook_unauth_per_min: int = Field(
        default=300, ge=1, alias="RATE_LIMIT_WEBHOOK_UNAUTH_PER_MIN"
    )
    rate_limit_csv_per_min: int = Field(default=20, ge=1, alias="RATE_LIMIT_CSV_PER_MIN")

    # Phase 7 observability & blue-green release configuration
    otel_service_name: str = Field(default="sisa-api", alias="OTEL_SERVICE_NAME")
    otel_exporter_otlp_endpoint: str | None = Field(
        default=None,
        alias="OTEL_EXPORTER_OTLP_ENDPOINT",
    )
    metrics_enabled: bool = Field(default=True, alias="SISA_METRICS_ENABLED")
    worker_metrics_port: int = Field(default=9101, alias="WORKER_METRICS_PORT")
    sisa_release_color: str = Field(default="standard", alias="SISA_RELEASE_COLOR")

    @property
    def is_production(self) -> bool:
        """Return True when APP_ENV resolves to production (case/whitespace-insensitive)."""
        return self.app_env.strip().lower() == "production"

    @property
    def cors_origin_list(self) -> list[str]:
        """Split comma-separated CORS origins into a clean list."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def mlflow_local_fallback_enabled(self) -> bool:
        """Enable local MLflow fallback in non-production unless explicitly disabled."""
        if self.allow_local_mlflow_fallback is not None:
            return self.allow_local_mlflow_fallback
        return not self.is_production

    @model_validator(mode="after")
    def _apply_env_defaults_and_validate(self) -> Settings:
        """Harden omitted flags in production and enforce fail-fast secret checks."""
        if self.is_production:
            # Secure-by-default in production when omitted, while rejecting explicit true
            if "enable_demo_login" not in self.model_fields_set:
                self.enable_demo_login = False
            if "auth_cookie_secure" not in self.model_fields_set:
                self.auth_cookie_secure = True
        validate_production_security(self)
        return self


# --- Production Secret & Demo-Mode Validation ---
def _is_placeholder_secret(value: str) -> bool:
    """Detect known dev/example placeholder secret patterns without false positives."""
    lowered = value.lower()
    if any(sub in lowered for sub in _PLACEHOLDER_SUBSTRINGS):
        return True
    if _SECRET_PHRASE_RE.search(lowered) is not None:
        return True
    return lowered.count("secret") >= 2


def validate_production_security(settings: Settings) -> None:
    """Fail fast when APP_ENV=production lacks strong secrets or enables demo login."""
    if not settings.is_production:
        return

    if settings.enable_demo_login:
        raise ValueError("ENABLE_DEMO_LOGIN must be false when APP_ENV=production")

    for field_name, raw_value in (
        ("JWT_SECRET_KEY", settings.jwt_secret_key),
        ("WEBHOOK_MASTER_KEY", settings.webhook_master_key),
    ):
        raw_str = raw_value or ""
        # Reject ASCII control characters (NUL, newlines, tabs, DEL) before stripping
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_str):
            raise ValueError(
                f"{field_name} must not contain control characters when APP_ENV=production"
            )
        cleaned = raw_str.strip()
        # Strip internal whitespace so spaces cannot pad <32 chars past the minimum length
        non_whitespace = re.sub(r"\s+", "", cleaned)
        if not non_whitespace or len(non_whitespace) < MIN_PRODUCTION_SECRET_LENGTH:
            raise ValueError(
                f"{field_name} must be at least {MIN_PRODUCTION_SECRET_LENGTH} "
                "non-whitespace characters when APP_ENV=production"
            )
        # Reject trivial zero/low-entropy strings (e.g., "k" * 32 or "ab" * 16)
        if len(set(non_whitespace)) < MIN_PRODUCTION_SECRET_UNIQUE_CHARS:
            raise ValueError(
                f"{field_name} must contain at least {MIN_PRODUCTION_SECRET_UNIQUE_CHARS} "
                "distinct characters when APP_ENV=production"
            )
        if _is_placeholder_secret(cleaned) or _is_placeholder_secret(non_whitespace):
            raise ValueError(
                f"{field_name} must not use a dev/example placeholder value when APP_ENV=production"
            )


# --- Cached Settings Accessor ---
@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime Settings instance."""
    return Settings()
