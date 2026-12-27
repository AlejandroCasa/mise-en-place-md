"""Unit tests for scripts/backup_db.py online SQLite and PostgreSQL backup CLI."""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.database import create_db_engine
from app.models import Recipe
from app.repository import RecipeRepository
from scripts import backup_db


def test_sqlite_online_backup_and_verify_cli(tmp_path: Path) -> None:
    """Online SQLite backup snapshots a live WAL database and passes PRAGMA integrity_check."""
    src_db = tmp_path / "live_atelier.db"
    eng = create_db_engine(f"sqlite:///{src_db}")
    session_factory = sessionmaker(
        bind=eng, autoflush=False, expire_on_commit=False, class_=Session
    )
    repo = RecipeRepository(session_factory=session_factory)
    repo.init_and_seed(db_engine=eng, import_markdown_files=False)
    repo.save_recipe(
        Recipe(
            id="caldo-wal-test",
            title="Caldo WAL Verificado",
            category="Fondo / Base",
            tested=True,
        )
    )
    eng.dispose()

    out_dir = tmp_path / "snapshots"
    exit_code = backup_db.main(
        ["--database-url", f"sqlite:///{src_db}", "--output", str(out_dir), "--verify"]
    )
    assert exit_code == 0

    backups = list(out_dir.glob("mise_en_place_backup_*.db"))
    assert len(backups) == 1
    backup_file = backups[0]
    assert backup_db.verify_sqlite_backup(backup_file) == "ok"

    conn = sqlite3.connect(str(backup_file))
    try:
        titles = [row[0] for row in conn.execute("SELECT title FROM recipes").fetchall()]
        assert "Caldo WAL Verificado" in titles
    finally:
        conn.close()


def test_sqlite_backup_error_paths(tmp_path: Path) -> None:
    """Rejects in-memory URLs, missing source files, same-path overwrite, and corrupt files."""
    with pytest.raises(backup_db.BackupError):
        backup_db.resolve_sqlite_path("sqlite:///:memory:")

    missing_db = tmp_path / "does_not_exist.db"
    assert backup_db.main(["--database-url", f"sqlite:///{missing_db}"]) == 1

    real_db = tmp_path / "real.db"
    sqlite3.connect(str(real_db)).close()
    with pytest.raises(backup_db.BackupError):
        backup_db.backup_sqlite_online(real_db, real_db)

    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not-a-sqlite-file")
    with pytest.raises(backup_db.BackupError):
        backup_db.verify_sqlite_backup(corrupt)


def test_postgres_backup_uses_pg_dump_without_shell_and_verifies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PostgreSQL backup invokes pg_dump directly (no shell=True) and verifies dump output."""
    recorded: dict[str, Any] = {}

    def _fake_which(name: str) -> str | None:
        return "/usr/bin/pg_dump" if name == "pg_dump" else None

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded["cmd"] = cmd
        recorded["kwargs"] = kwargs
        out_idx = cmd.index("--file") + 1
        Path(cmd[out_idx]).write_text(
            "-- PostgreSQL database dump\nCREATE SCHEMA culinary;\n", encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(shutil, "which", _fake_which)
    monkeypatch.setattr(subprocess, "run", _fake_run)

    out_file = tmp_path / "pg_dump.sql"
    rc = backup_db.main(
        [
            "--database-url",
            "postgresql+psycopg://gastronomy:secret@127.0.0.1:5432/gastronomy",
            "--output",
            str(out_file),
            "--verify",
        ]
    )
    assert rc == 0
    assert recorded["kwargs"].get("shell", False) is False
    assert recorded["cmd"][0] == "/usr/bin/pg_dump"
    assert "postgresql://gastronomy:secret@127.0.0.1:5432/gastronomy" in recorded["cmd"]
    assert "***" in backup_db.redact_database_url(
        "postgresql+psycopg://gastronomy:secret@127.0.0.1:5432/gastronomy"
    )


def test_postgres_backup_handles_missing_binary_and_failed_dump(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Returns non-zero exit code when pg_dump is absent or returns non-zero."""
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    out_file = tmp_path / "missing_pg.sql"
    assert (
        backup_db.main(
            ["--database-url", "postgresql://u:p@localhost/db", "--output", str(out_file)]
        )
        == 1
    )

    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/pg_dump")

    def _fail_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.CalledProcessError(2, cmd, stderr="connection refused")

    monkeypatch.setattr(subprocess, "run", _fail_run)
    assert (
        backup_db.main(
            ["--database-url", "postgresql://u:p@localhost/db", "--output", str(out_file)]
        )
        == 1
    )
