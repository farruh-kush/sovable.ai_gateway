"""Environment-driven configuration for the Gateway service."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class GatewaySettings(BaseSettings):
    """Operational settings with safe defaults for local development."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = Field(default="development", alias="APP_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    cors_origins: list[str] = Field(default_factory=lambda: ["*"], alias="CORS_ORIGINS")
    max_body_bytes: int = Field(default=2_000_000, alias="MAX_BODY_BYTES", gt=0)
    docs_enabled: bool = Field(default=True, alias="DOCS_ENABLED")

    auth_service_url: str = Field(default="http://auth:8001", alias="AUTH_SERVICE_URL")
    router_service_url: str = Field(default="http://router:8002", alias="ROUTER_SERVICE_URL")
    billing_service_url: str = Field(default="http://billing:8004", alias="BILLING_SERVICE_URL")
    provider_service_url: str = Field(default="http://provider:8003", alias="PROVIDER_SERVICE_URL")

    redis_url: str = Field(default="redis://redis:6379/0", alias="REDIS_URL")
    redis_required: bool = Field(default=True, alias="REDIS_REQUIRED")

    admin_api_key: str = Field(default="change-me-in-production", alias="ADMIN_API_KEY")

    downstream_max_retries: int = Field(default=2, alias="DOWNSTREAM_MAX_RETRIES", ge=0, le=5)
    downstream_retry_backoff_seconds: float = Field(default=0.05, alias="DOWNSTREAM_RETRY_BACKOFF_SECONDS", gt=0, le=5)
    downstream_max_connections: int = Field(default=200, alias="DOWNSTREAM_MAX_CONNECTIONS", gt=0)
    downstream_max_keepalive_connections: int = Field(default=50, alias="DOWNSTREAM_MAX_KEEPALIVE_CONNECTIONS", gt=0)

    auth_connect_timeout: float = Field(default=1.0, alias="AUTH_CONNECT_TIMEOUT", gt=0)
    auth_read_timeout: float = Field(default=5.0, alias="AUTH_READ_TIMEOUT", gt=0)
    auth_write_timeout: float = Field(default=2.0, alias="AUTH_WRITE_TIMEOUT", gt=0)
    auth_pool_timeout: float = Field(default=1.0, alias="AUTH_POOL_TIMEOUT", gt=0)
    router_connect_timeout: float = Field(default=1.0, alias="ROUTER_CONNECT_TIMEOUT", gt=0)
    router_read_timeout: float = Field(default=120.0, alias="ROUTER_READ_TIMEOUT", gt=0)
    router_write_timeout: float = Field(default=10.0, alias="ROUTER_WRITE_TIMEOUT", gt=0)
    router_pool_timeout: float = Field(default=1.0, alias="ROUTER_POOL_TIMEOUT", gt=0)
    billing_connect_timeout: float = Field(default=1.0, alias="BILLING_CONNECT_TIMEOUT", gt=0)
    billing_read_timeout: float = Field(default=10.0, alias="BILLING_READ_TIMEOUT", gt=0)
    billing_write_timeout: float = Field(default=2.0, alias="BILLING_WRITE_TIMEOUT", gt=0)
    billing_pool_timeout: float = Field(default=1.0, alias="BILLING_POOL_TIMEOUT", gt=0)
    provider_connect_timeout: float = Field(default=1.0, alias="PROVIDER_CONNECT_TIMEOUT", gt=0)
    provider_read_timeout: float = Field(default=10.0, alias="PROVIDER_READ_TIMEOUT", gt=0)
    provider_write_timeout: float = Field(default=2.0, alias="PROVIDER_WRITE_TIMEOUT", gt=0)
    provider_pool_timeout: float = Field(default=1.0, alias="PROVIDER_POOL_TIMEOUT", gt=0)

    cache_enabled: bool = Field(default=True, alias="CACHE_ENABLED")
    cache_ttl_seconds: int = Field(default=3600, alias="CACHE_TTL_SECONDS", gt=0, le=86_400)
    cache_lock_ttl_seconds: int = Field(default=30, alias="CACHE_LOCK_TTL_SECONDS", gt=0, le=300)
    cache_lock_wait_seconds: float = Field(default=1.0, alias="CACHE_LOCK_WAIT_SECONDS", ge=0, le=10)
    cache_lock_poll_seconds: float = Field(default=0.025, alias="CACHE_LOCK_POLL_SECONDS", gt=0, le=1)

    @field_validator("app_env", mode="before")
    @classmethod
    def normalize_app_env(cls, value: str) -> str:
        return str(value).strip().lower()

    @model_validator(mode="after")
    def validate_production_safety(self) -> GatewaySettings:
        if self.app_env == "production" and self.admin_api_key == "change-me-in-production":
            raise ValueError("ADMIN_API_KEY must be replaced in production")
        if self.app_env == "production" and "*" in self.cors_origins:
            raise ValueError("CORS_ORIGINS must not contain '*' in production")
        return self


@lru_cache
def get_settings() -> GatewaySettings:
    """Return a cached settings instance."""

    return GatewaySettings()
