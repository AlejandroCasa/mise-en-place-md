"""Database configuration, SQLAlchemy 2.0 engine, SQLite WAL pragmas, and session factory."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings, settings

__all__ = [
    "SCHEMA_TRANSLATE_SQLITE",
    "Base",
    "Settings",
    "create_db_engine",
    "get_db",
    "settings",
]

SCHEMA_TRANSLATE_SQLITE: dict[str, str | None] = {
    "culinary": None,
    "enology": None,
    "pairing": None,
}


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
