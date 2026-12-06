"""Database configuration, SQLAlchemy 2.0 engine, SQLite WAL pragmas, and session factory."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

SCHEMA_TRANSLATE_SQLITE: dict[str, str | None] = {
    "culinary": None,
    "enology": None,
    "pairing": None,
}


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
    max_upload_bytes: int = 5 * 1024 * 1024
    max_request_body_bytes: int = 8 * 1024 * 1024
    ai_rate_limit_capacity: int = 20
    ai_rate_limit_refill_per_sec: float = 0.5
    upload_rate_limit_capacity: int = 20
    upload_rate_limit_refill_per_sec: float = 0.5
    ai_api_key: str = ""
    ai_model: str = "gemini-2.5-flash"
    ai_api_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    cors_origins: str = (
        "http://127.0.0.1:8000,http://127.0.0.1:8001,http://localhost:8000,http://localhost:8001"
    )

    @property
    def cors_origins_list(self) -> list[str]:
        """Return sanitized list of allowed CORS origins."""
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


class Base(DeclarativeBase):
    """Declarative base for culinary, enology, and pairing ORM models."""


def _configure_sqlite_connection(dbapi_connection: Any, _connection_record: Any) -> None:
    """Enable WAL journaling, foreign keys, and busy timeout on SQLite connections."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


def create_db_engine(database_url: str) -> Engine:
    """Create a SQLAlchemy 2.0 engine for PostgreSQL 16 or SQLite (with WAL + FKs)."""
    kwargs: dict[str, Any] = {}
    if database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in database_url:
            kwargs["poolclass"] = StaticPool
        created = create_engine(database_url, **kwargs)
        event.listen(created, "connect", _configure_sqlite_connection)
        return created.execution_options(schema_translate_map=SCHEMA_TRANSLATE_SQLITE)

    kwargs["pool_pre_ping"] = True
    return create_engine(database_url, **kwargs)


settings = Settings()
engine = create_db_engine(settings.database_url)
SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    expire_on_commit=False,
    class_=Session,
)


def get_db() -> Generator[Session, None, None]:
    """Provide a transactional SQLAlchemy session dependency."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
