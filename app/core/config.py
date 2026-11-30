"""Application configuration.

Every environment-dependent value is declared here and read from variables prefixed with
``CLOUDDOC_`` (or a local ``.env`` file). Application code never reads ``os.environ`` directly,
which keeps tests and deployments explicit.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Refused outside local/test environments: a well-known signing key is equivalent to no auth.
INSECURE_DEFAULT_SECRET_KEY = "insecure-development-key-change-me"
SECRET_KEY_MIN_LENGTH = 32

DEFAULT_ALLOWED_MIME_TYPES: tuple[str, ...] = (
    "application/pdf",
    "image/png",
    "image/jpeg",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "text/csv",
    "text/plain",
)


class Settings(BaseSettings):
    """Runtime settings for the API process."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="CLOUDDOC_",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "CloudDoc API"
    app_version: str = "0.1.0"
    environment: Literal["local", "test", "staging", "production"] = "local"
    debug: bool = False

    api_v1_prefix: str = "/api/v1"
    secret_key: str = INSECURE_DEFAULT_SECRET_KEY
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=86_400)
    refresh_token_ttl_seconds: int = Field(default=604_800, ge=300, le=2_592_000)
    jwt_issuer: str = "clouddoc-api"
    jwt_audience: str = "clouddoc-clients"

    # Sliding-window limits, per client IP, held in process memory (see docs/security.md).
    rate_limit_enabled: bool = True
    rate_limit_requests: int = Field(default=600, ge=1)
    rate_limit_window_seconds: int = Field(default=60, ge=1)
    login_max_failures: int = Field(default=20, ge=1)
    login_failure_window_seconds: int = Field(default=300, ge=1)
    # Redis is the primary limiter store when set; without it, counters are per process.
    redis_url: str | None = None
    rate_limit_redis_prefix: str = "clouddoc:ratelimit"
    celery_broker_url: str = "redis://127.0.0.1:6379/1"
    # Only enable when a trusted reverse proxy sets X-Forwarded-For.
    trust_forwarded_for: bool = False

    database_url: str = "postgresql+psycopg://clouddoc:clouddoc@127.0.0.1:5432/clouddoc"
    database_echo: bool = False
    database_pool_size: int = Field(default=5, ge=1)
    database_max_overflow: int = Field(default=5, ge=0)
    database_pool_pre_ping: bool = True

    max_upload_bytes: int = Field(default=25 * 1024 * 1024, ge=1)
    allowed_mime_types: tuple[str, ...] = DEFAULT_ALLOWED_MIME_TYPES
    default_page_size: int = Field(default=25, ge=1, le=100)
    max_page_size: int = Field(default=100, ge=1, le=1000)

    # ``None`` means "enabled outside production".
    docs_enabled: bool | None = None
    cors_origins: tuple[str, ...] = ()

    @field_validator("api_v1_prefix")
    @classmethod
    def _validate_prefix(cls, value: str) -> str:
        prefix = value.strip()
        if not prefix.startswith("/"):
            raise ValueError("api_v1_prefix must start with '/'")
        return prefix.rstrip("/") or "/"

    @field_validator("allowed_mime_types")
    @classmethod
    def _normalize_mime_types(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(item.strip().lower() for item in value if item.strip())
        if not normalized:
            raise ValueError("allowed_mime_types must contain at least one type")
        return normalized

    @model_validator(mode="after")
    def _reject_unsafe_non_local_settings(self) -> Settings:
        """Fail fast instead of starting a deployment with development-grade auth secrets."""

        if self.environment in ("staging", "production"):
            if self.secret_key == INSECURE_DEFAULT_SECRET_KEY:
                raise ValueError(
                    "CLOUDDOC_SECRET_KEY must be set to a unique random value outside development."
                )
            if len(self.secret_key) < SECRET_KEY_MIN_LENGTH:
                raise ValueError(
                    f"CLOUDDOC_SECRET_KEY must be at least {SECRET_KEY_MIN_LENGTH} characters "
                    "outside development."
                )
            if self.debug:
                raise ValueError("CLOUDDOC_DEBUG must be false outside development.")
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def swagger_enabled(self) -> bool:
        if self.docs_enabled is not None:
            return self.docs_enabled
        return not self.is_production


@lru_cache
def get_settings() -> Settings:
    """Return process settings (cached for the lifetime of the process)."""

    return Settings()
