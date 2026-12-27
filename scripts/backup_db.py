"""Deterministic online database backup CLI supporting SQLite and PostgreSQL."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sqlite3
import subprocess  # nosec B404
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote

from app.database import settings

_PG_URL_RE = re.compile(r"^postgresql(?:\+[a-z0-9_]+)?://", re.IGNORECASE)


class BackupError(RuntimeError):
    """Raised when creating or verifying a database backup fails."""


def redact_database_url(database_url: str) -> str:
    """Mask embedded credentials before printing or raising database URLs."""
    return re.sub(r"://([^:@/]+):([^@/]+)@", r"://\1:***@", database_url)


def normalize_postgres_url(database_url: str) -> str:
    """Convert SQLAlchemy postgresql+driver:// URL to standard postgresql:// libpq URI."""
    return _PG_URL_RE.sub("postgresql://", database_url, count=1)


def resolve_sqlite_path(database_url: str) -> Path:
    """Extract filesystem Path from a sqlite:/// URL, rejecting in-memory targets."""
    if ":memory:" in database_url:
        raise BackupError("Cannot create file backup of an in-memory SQLite database.")
    if not database_url.startswith("sqlite:///"):
        raise BackupError(
            f"Unsupported SQLite URL format (expected sqlite:///...): {redact_database_url(database_url)}"
        )
    raw_path = unquote(database_url[len("sqlite:///") :]).split("?", 1)[0]
    if not raw_path:
        raise BackupError("SQLite database path in URL is empty.")
    return Path(raw_path).resolve()


def resolve_output_path(output: str | None, *, is_sqlite: bool) -> Path:
    """Resolve output file path, generating a timestamped filename when target is a directory."""
    ext = ".db" if is_sqlite else ".sql"
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    default_name = f"mise_en_place_backup_{stamp}{ext}"

    if not output:
        target = Path("backups") / default_name
    else:
        candidate = Path(output)
        is_dir_target = (
            (candidate.exists() and candidate.is_dir())
            or output.endswith(("/", "\\"))
            or not candidate.suffix
        )
        target = (candidate / default_name) if is_dir_target else candidate

    target.parent.mkdir(parents=True, exist_ok=True)
    return target.resolve()


def verify_sqlite_backup(backup_path: Path) -> str:
    """Run SQLite PRAGMA integrity_check against backup_path and return status string."""
    if not backup_path.is_file() or backup_path.stat().st_size == 0:
        raise BackupError(f"SQLite backup file is missing or empty: {backup_path}")
    conn = sqlite3.connect(str(backup_path))
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
    except sqlite3.Error as exc:
        raise BackupError(f"SQLite integrity check error ({exc}): {backup_path}") from exc
    finally:
        conn.close()
    result = str(rows[0][0]) if rows else ""
    if result.lower() != "ok":
        raise BackupError(f"SQLite integrity check failed ({result}): {backup_path}")
    return result


def backup_sqlite_online(source_path: Path, dest_path: Path, *, verify: bool = False) -> Path:
    """Snapshot a live SQLite (including WAL) database using sqlite3.Connection.backup()."""
    if not source_path.is_file():
        raise BackupError(f"Source SQLite database does not exist: {source_path}")
    if source_path.resolve() == dest_path.resolve():
        raise BackupError("Backup output path must differ from the source SQLite database.")

    src_conn = sqlite3.connect(str(source_path), timeout=10.0)
    dst_conn = sqlite3.connect(str(dest_path))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    if verify:
        verify_sqlite_backup(dest_path)
    return dest_path


def verify_postgres_backup(backup_path: Path) -> None:
    """Validate that a PostgreSQL SQL dump file exists, is non-empty, and looks readable."""
    if not backup_path.is_file() or backup_path.stat().st_size == 0:
        raise BackupError(f"PostgreSQL backup file is missing or empty: {backup_path}")
    head = backup_path.read_text(encoding="utf-8", errors="replace")[:4096]
    if "PostgreSQL" not in head and "CREATE " not in head and "SET " not in head:
        raise BackupError(f"PostgreSQL backup content verification failed: {backup_path}")


def backup_postgres_online(database_url: str, dest_path: Path, *, verify: bool = False) -> Path:
    """Run pg_dump without shell=True to dump a live PostgreSQL database."""
    pg_dump_bin = shutil.which("pg_dump")
    if not pg_dump_bin:
        raise BackupError("pg_dump executable not found in PATH.")

    pg_uri = normalize_postgres_url(database_url)
    cmd = [
        pg_dump_bin,
        "--no-owner",
        "--no-privileges",
        "--format=plain",
        "--file",
        str(dest_path),
        pg_uri,
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)  # nosec B603
    except subprocess.CalledProcessError as exc:
        err_msg = (exc.stderr or exc.stdout or "").strip()
        raise BackupError(f"pg_dump failed with exit code {exc.returncode}: {err_msg}") from exc

    if verify:
        verify_postgres_backup(dest_path)
    return dest_path


def run_backup(
    *,
    database_url: str,
    output: str | None = None,
    verify: bool = False,
) -> Path:
    """Execute deterministic online backup for SQLite or PostgreSQL."""
    is_sqlite = database_url.startswith("sqlite")
    if not is_sqlite and not _PG_URL_RE.match(database_url):
        raise BackupError(f"Unsupported database backend URL: {redact_database_url(database_url)}")

    dest_path = resolve_output_path(output, is_sqlite=is_sqlite)
    if is_sqlite:
        source_path = resolve_sqlite_path(database_url)
        return backup_sqlite_online(source_path, dest_path, verify=verify)
    return backup_postgres_online(database_url, dest_path, verify=verify)


def build_parser() -> argparse.ArgumentParser:
    """Construct CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Deterministic online backup utility for Mise en Place MD (SQLite & PostgreSQL)."
    )
    parser.add_argument(
        "--database-url",
        default=os.getenv("MISE_DATABASE_URL") or settings.database_url,
        help="Target SQLAlchemy/database URL (defaults to MISE_DATABASE_URL / settings.database_url).",
    )
    parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="Destination file path or directory (defaults to ./backups/).",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify backup integrity immediately after creation.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        dest = run_backup(
            database_url=str(args.database_url),
            output=args.output,
            verify=bool(args.verify),
        )
    except BackupError as exc:
        sys.stderr.write(f"[BACKUP_FAILED] {exc}\n")
        return 1

    status = "verified" if args.verify else "completed"
    sys.stdout.write(f"[BACKUP_OK] {status}: {dest}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
