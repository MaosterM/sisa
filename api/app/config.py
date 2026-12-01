"""Application settings loaded from environment variables for Sisa API."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    pos_webhook_secret: str | None = Field(default=None, alias="POS_WEBHOOK_SECRET")
    allow_local_mlflow_fallback: bool | None = Field(
        default=None,
        alias="ALLOW_LOCAL_MLFLOW_FALLBACK",
    )

    @property
    def cors_origin_list(self) -> list[str]:
        """Split comma-separated CORS origins into a clean list."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def mlflow_local_fallback_enabled(self) -> bool:
        """Enable local MLflow fallback in non-production unless explicitly disabled."""
        if self.allow_local_mlflow_fallback is not None:
            return self.allow_local_mlflow_fallback
        return self.app_env.lower() != "production"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime Settings instance."""
    return Settings()
