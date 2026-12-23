"""Application settings loaded from MISE_* environment variables and .env."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration injected via MISE_* environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="MISE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "sqlite:///./mise_en_place.db"
    vinum_pulse_base_url: str = "http://127.0.0.1:8000"
    larder_ledger_base_url: str = "http://127.0.0.1:8002"
    larder_timeout_seconds: float = Field(default=3.0, gt=0.0, le=30.0)
    max_upload_bytes: int = 5 * 1024 * 1024
    max_bundle_upload_bytes: int = 10 * 1024 * 1024
    max_request_body_bytes: int = 8 * 1024 * 1024
    ai_rate_limit_capacity: int = 20
    ai_rate_limit_refill_per_sec: float = 0.5
    upload_rate_limit_capacity: int = 20
    upload_rate_limit_refill_per_sec: float = 0.5
    ai_api_key: str = ""
    ai_model: str = "gemini-2.5-flash"
    ai_api_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    ai_allowed_hosts: str = "generativelanguage.googleapis.com"
    ai_daily_limit: int = Field(default=50, ge=0)
    ai_timeout_seconds: float = Field(default=20.0, gt=0.0, le=120.0)
    ai_max_retries: int = Field(default=2, ge=0, le=5)
    cors_origins: str = (
        "http://127.0.0.1:8000,http://127.0.0.1:8001,http://localhost:8000,http://localhost:8001"
    )

    @property
    def cors_origins_list(self) -> list[str]:
        """Return sanitized list of allowed CORS origins."""
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def ai_allowed_hosts_set(self) -> frozenset[str]:
        """Return lowercase set of explicitly allowlisted HTTPS hosts for AI calls."""
        return frozenset(h.strip().lower() for h in self.ai_allowed_hosts.split(",") if h.strip())


settings = Settings()
