"""Deterministic runner for live PostgreSQL 16 integration tests via Docker Compose."""

from __future__ import annotations

import os
import subprocess  # nosec B404
import sys
import time
from pathlib import Path
from urllib.parse import quote_plus

CONTAINER_NAME = "gastronomy-postgres"
TEST_DB_NAME = "mise_test_pg16"


def _load_dotenv(dotenv_path: Path) -> dict[str, str]:
    """Parse simple KEY=VALUE lines from .env without modifying process defaults."""
    loaded: dict[str, str] = {}
    if not dotenv_path.is_file():
        return loaded
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        cleaned_key = key.strip()
        cleaned_val = value.strip().strip("'\"")
        if cleaned_key:
            loaded[cleaned_key] = cleaned_val
    return loaded


def _is_container_running() -> bool:
    """Return True when gastronomy-postgres is currently running."""
    proc = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Running}}", CONTAINER_NAME],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0 and proc.stdout.strip().lower() == "true"


def _wait_for_pg_ready(pg_user: str, timeout_seconds: int = 30) -> None:
    """Poll pg_isready inside gastronomy-postgres until healthy or timeout."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        probe = subprocess.run(
            ["docker", "exec", CONTAINER_NAME, "pg_isready", "-U", pg_user, "-d", "postgres"],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode == 0:
            return
        time.sleep(1.0)
    raise RuntimeError(f"{CONTAINER_NAME} did not become ready within {timeout_seconds}s")


def _exec_psql(pg_user: str, sql: str, *, check: bool = True) -> None:
    """Execute a SQL statement against the postgres maintenance database."""
    subprocess.run(
        [
            "docker",
            "exec",
            CONTAINER_NAME,
            "psql",
            "-U",
            pg_user,
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            sql,
        ],
        capture_output=True,
        text=True,
        check=check,
    )


def main() -> int:
    """Run tests/test_postgres16_integration.py against MISE_TEST_PG_DSN or ephemeral PG16 DB."""
    if os.getenv("MISE_TEST_PG_DSN", "").strip():
        res = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/test_postgres16_integration.py", "--no-cov"],
            check=False,
        )
        return int(res.returncode)

    dotenv = _load_dotenv(Path(".env"))
    pg_user = os.getenv("POSTGRES_USER") or dotenv.get("POSTGRES_USER") or "gastronomy"
    pg_pass = os.getenv("POSTGRES_PASSWORD") or dotenv.get("POSTGRES_PASSWORD") or ""
    pg_port = os.getenv("POSTGRES_PORT") or dotenv.get("POSTGRES_PORT") or "5432"
    if not pg_pass:
        print(
            "Error: Set POSTGRES_PASSWORD in .env or MISE_TEST_PG_DSN in environment.",
            file=sys.stderr,
        )
        return 1

    was_running = _is_container_running()
    compose_env = {**os.environ, "POSTGRES_USER": pg_user, "POSTGRES_PASSWORD": pg_pass}
    if not was_running:
        subprocess.run(["docker", "compose", "up", "-d", "postgres"], env=compose_env, check=True)

    try:
        _wait_for_pg_ready(pg_user)
        _exec_psql(pg_user, f"DROP DATABASE IF EXISTS {TEST_DB_NAME} WITH (FORCE);")
        _exec_psql(pg_user, f"CREATE DATABASE {TEST_DB_NAME};")

        dsn = (
            f"postgresql+psycopg://{quote_plus(pg_user)}:{quote_plus(pg_pass)}"
            f"@127.0.0.1:{pg_port}/{TEST_DB_NAME}"
        )
        run_env = {**os.environ, "MISE_TEST_PG_DSN": dsn}
        res = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/test_postgres16_integration.py", "--no-cov"],
            env=run_env,
            check=False,
        )
        return int(res.returncode)
    finally:
        _exec_psql(pg_user, f"DROP DATABASE IF EXISTS {TEST_DB_NAME} WITH (FORCE);", check=False)
        if not was_running:
            subprocess.run(
                ["docker", "compose", "stop", "postgres"],
                env=compose_env,
                capture_output=True,
                check=False,
            )


if __name__ == "__main__":
    raise SystemExit(main())
