"""Tests for W51 P1: Homelab Compose/Caddy/backup, K8s/OPA parity, v1.0.0rc1, and AI quota UI."""

from __future__ import annotations

import os
import stat
import subprocess
import tomllib
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session, sessionmaker

import app.config as app_config
import app.main as main_module
from app import __version__
from app.ai_text import ai_quota_tracker
from app.database import Base, create_db_engine
from app.metrics import metrics_registry
from app.repository import RecipeRepository, _ensure_schema_columns

REPO_ROOT = Path(__file__).resolve().parent.parent


@contextmanager
def _isolated_quota_client(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Generator[TestClient, None, None]:
    """Create an isolated file-backed SQLite TestClient for AI quota API checks."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_file = tmp_path / "w51_p1_quota.db"
    test_engine = create_db_engine(f"sqlite:///{db_file}")
    test_session_local = sessionmaker(
        bind=test_engine,
        autoflush=False,
        expire_on_commit=False,
        class_=Session,
    )
    test_repo = RecipeRepository(session_factory=test_session_local)
    Base.metadata.create_all(bind=test_engine)

    real_init = test_repo.init_and_seed
    monkeypatch.setattr(main_module, "engine", test_engine)
    monkeypatch.setattr(main_module, "SessionLocal", test_session_local)
    monkeypatch.setattr(main_module, "repository", test_repo)
    monkeypatch.setattr(main_module, "ensure_directories", lambda: None)
    monkeypatch.setattr(main_module, "seed_initial_data", lambda: None)
    monkeypatch.setattr(
        test_repo,
        "init_and_seed",
        lambda db_engine, import_markdown_files=True: real_init(
            db_engine,
            import_markdown_files=False,
        ),
    )

    metrics_registry.reset()
    ai_quota_tracker.reset()
    main_module.ai_rate_limiter.reset()
    main_module.upload_rate_limiter.reset()

    with TestClient(main_module.app) as client:
        yield client

    metrics_registry.reset()
    ai_quota_tracker.reset()
    test_engine.dispose()


def test_homelab_compose_caddyfile_env_and_readme_contract() -> None:
    """Verify deploy/homelab unified PG16 + Mise + Vinum + Larder + Caddy artifacts and zero hardcoded secrets."""
    homelab_dir = REPO_ROOT / "deploy" / "homelab"
    compose_path = homelab_dir / "docker-compose.yml"
    caddy_path = homelab_dir / "Caddyfile"
    env_example_path = homelab_dir / ".env.example"
    readme_path = homelab_dir / "README.md"
    backup_path = homelab_dir / "backup_pg.sh"

    for artifact in (compose_path, caddy_path, env_example_path, readme_path, backup_path):
        assert artifact.is_file(), f"Missing Homelab artifact: {artifact}"

    compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    services = compose["services"]
    assert {"postgres", "mise-en-place", "vinum-pulse", "larder-ledger", "caddy"} <= set(services)

    pg = services["postgres"]
    assert pg["image"] == "postgres:16-alpine"
    assert "../../db/init:/docker-entrypoint-initdb.d:ro" in pg["volumes"]
    assert "${POSTGRES_PASSWORD:?" in pg["environment"]["POSTGRES_PASSWORD"]

    mise = services["mise-en-place"]
    assert mise["image"] == "${MISE_IMAGE:-mise-en-place-md:1.0.0}"
    assert "${MISE_PORT:-8001}:8000" in mise["ports"]
    assert "${POSTGRES_PASSWORD:?" in mise["environment"]["MISE_DATABASE_URL"]
    assert (
        mise["environment"]["MISE_LARDER_LEDGER_BASE_URL"]
        == "${MISE_LARDER_LEDGER_BASE_URL:-http://larder-ledger:8002}"
    )
    for cors_origin in (
        "http://127.0.0.1:8002",
        "http://localhost:8002",
        "http://larder.localhost:8080",
    ):
        assert cors_origin in mise["environment"]["MISE_CORS_ORIGINS"]
    assert "no-new-privileges:true" in mise["security_opt"]
    assert "ALL" in mise["cap_drop"]
    assert "/healthz" in " ".join(mise["healthcheck"]["test"])

    vinum = services["vinum-pulse"]
    assert "${VINUM_PORT:-8000}:8000" in vinum["ports"]
    assert "../../../vinum-pulse" in str(vinum["build"]["context"])
    assert "${POSTGRES_PASSWORD:?" in vinum["environment"]["VINUM_GASTRONOMY_PG_URL"]
    assert "no-new-privileges:true" in vinum["security_opt"]
    assert "ALL" in vinum["cap_drop"]

    larder = services["larder-ledger"]
    assert larder["image"] == "${LARDER_IMAGE:-larder-ledger:0.1.0}"
    assert "${LARDER_PORT:-8002}:8002" in larder["ports"]
    assert "../../../larder-ledger" in str(larder["build"]["context"])
    assert larder["build"]["dockerfile"] == "Dockerfile"
    assert larder["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert "${POSTGRES_PASSWORD:?" in larder["environment"]["LARDER_DATABASE_URL"]
    assert (
        larder["environment"]["LARDER_MISE_BASE_URL"]
        == "${LARDER_MISE_BASE_URL:-http://mise-en-place:8000}"
    )
    assert (
        larder["environment"]["LARDER_VINUM_BASE_URL"]
        == "${LARDER_VINUM_BASE_URL:-http://vinum-pulse:8000}"
    )
    assert "no-new-privileges:true" in larder["security_opt"]
    assert "ALL" in larder["cap_drop"]
    assert "http://127.0.0.1:8002/healthz" in " ".join(larder["healthcheck"]["test"])

    caddy = services["caddy"]
    assert "./Caddyfile:/etc/caddy/Caddyfile:ro" in caddy["volumes"]
    assert caddy["depends_on"]["mise-en-place"]["condition"] == "service_healthy"
    assert caddy["depends_on"]["vinum-pulse"]["condition"] == "service_healthy"
    assert caddy["depends_on"]["larder-ledger"]["condition"] == "service_healthy"
    assert (
        caddy["environment"]["LARDER_SITE_ADDRESS"]
        == "${LARDER_SITE_ADDRESS:-http://larder.localhost}"
    )

    caddy_text = caddy_path.read_text(encoding="utf-8")
    assert "reverse_proxy mise-en-place:8000" in caddy_text
    assert "reverse_proxy vinum-pulse:8000" in caddy_text
    assert "reverse_proxy larder-ledger:8002" in caddy_text
    assert "larder.localhost" in caddy_text
    assert "handle_path /larder/*" in caddy_text
    assert "/caddy-healthz" in caddy_text

    env_text = env_example_path.read_text(encoding="utf-8")
    for required_var in (
        "POSTGRES_DB=",
        "POSTGRES_USER=",
        "POSTGRES_PASSWORD=change-me-local-dev-only",
        "MISE_PORT=8001",
        "MISE_IMAGE=mise-en-place-md:1.0.0",
        "MISE_LARDER_LEDGER_BASE_URL=http://larder-ledger:8002",
        "VINUM_PORT=8000",
        "LARDER_PORT=8002",
        "LARDER_IMAGE=larder-ledger:0.1.0",
        "LARDER_BUILD_CONTEXT=../../../larder-ledger",
        "LARDER_SITE_ADDRESS=http://larder.localhost",
        "LARDER_MISE_BASE_URL=http://mise-en-place:8000",
        "LARDER_VINUM_BASE_URL=http://vinum-pulse:8000",
        "http://127.0.0.1:8002",
        "http://localhost:8002",
        "http://larder.localhost:8080",
        "PG_BACKUP_RETENTION_DAYS=",
    ):
        assert required_var in env_text

    readme_text = readme_path.read_text(encoding="utf-8")
    assert "Larder-Ledger" in readme_text
    assert "larder.localhost" in readme_text
    assert "/larder/*" in readme_text
    assert "inventory" in readme_text
    assert "alembic upgrade head" in readme_text
    assert "backup_pg.sh" in readme_text
    assert "pg_restore" in readme_text


def test_init_sql_reserves_inventory_schema_without_cross_schema_fks() -> None:
    """Verify 01_gastronomy_schema.sql creates empty inventory schema with zero cross-schema FKs."""
    init_sql = (REPO_ROOT / "db" / "init" / "01_gastronomy_schema.sql").read_text(encoding="utf-8")
    assert "CREATE SCHEMA IF NOT EXISTS inventory;" in init_sql
    normalized = init_sql.lower()
    assert "create table if not exists inventory." not in normalized
    assert "create table inventory." not in normalized
    assert "references inventory." not in normalized
    assert "on inventory." not in normalized
    assert "create or replace view inventory." not in normalized


def test_homelab_backup_pg_script_invariants_and_rotation(tmp_path: Path) -> None:
    """Verify backup_pg.sh syntax, strict mode, --format=custom, and retention/count rotation."""
    backup_script = REPO_ROOT / "deploy" / "homelab" / "backup_pg.sh"
    script_text = backup_script.read_text(encoding="utf-8")
    assert script_text.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in script_text
    assert "--format=custom" in script_text
    assert "PG_BACKUP_RETENTION_DAYS" in script_text
    assert "PG_BACKUP_MAX_FILES" in script_text

    syntax_proc = subprocess.run(
        ["bash", "-n", str(backup_script)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert syntax_proc.returncode == 0, syntax_proc.stderr

    # Isolated dry-run execution with mock pg_dump & pg_restore
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    args_log = tmp_path / "pg_dump_args.txt"

    mock_pg_dump = bin_dir / "pg_dump"
    mock_pg_dump.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f'printf "%s\\n" "$*" > "{args_log}"\n'
        'out_file=""\n'
        'for arg in "$@"; do\n'
        '  case "$arg" in\n'
        '    --file=*) out_file="${arg#--file=}" ;;\n'
        "  esac\n"
        "done\n"
        'printf "PGDMP-CUSTOM-TEST" > "$out_file"\n',
        encoding="utf-8",
    )
    mock_pg_dump.chmod(mock_pg_dump.stat().st_mode | stat.S_IXUSR)

    mock_pg_restore = bin_dir / "pg_restore"
    mock_pg_restore.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    mock_pg_restore.chmod(mock_pg_restore.stat().st_mode | stat.S_IXUSR)

    backups_dir = tmp_path / "backups"
    backups_dir.mkdir()
    stale_dump = backups_dir / "gastronomy_20250101T000000Z.dump"
    stale_dump.write_bytes(b"old")
    old_ts = 1_700_000_000  # 2023-11-14 -> well beyond 14-day retention
    os.utime(stale_dump, (old_ts, old_ts))

    recent_1 = backups_dir / "gastronomy_20261214T000000Z.dump"
    recent_2 = backups_dir / "gastronomy_20261215T000000Z.dump"
    recent_3 = backups_dir / "gastronomy_20261215T120000Z.dump"
    for idx, fpath in enumerate((recent_1, recent_2, recent_3), start=1):
        fpath.write_bytes(b"recent")
        ts = 4_000_000_000 + idx * 100
        os.utime(fpath, (ts, ts))

    run_env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "PGHOST": "127.0.0.1",
        "POSTGRES_DB": "gastronomy",
        "POSTGRES_USER": "gastronomy",
        "PG_BACKUP_DIR": str(backups_dir),
        "PG_BACKUP_RETENTION_DAYS": "14",
        "PG_BACKUP_MAX_FILES": "3",
    }
    proc = subprocess.run(
        ["bash", str(backup_script)],
        env=run_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "[BACKUP_OK]" in proc.stdout
    assert "--format=custom" in args_log.read_text(encoding="utf-8")
    assert not stale_dump.exists()
    remaining_dumps = sorted(backups_dir.glob("gastronomy_*.dump"))
    assert len(remaining_dumps) == 3

    bad_env = {**run_env, "PG_BACKUP_RETENTION_DAYS": "invalid"}
    bad_proc = subprocess.run(
        ["bash", str(backup_script)],
        env=bad_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_proc.returncode == 2


def test_k8s_manifests_opa_rego_parity_and_changelog() -> None:
    """Verify hardened Kubernetes manifests, OPA/Rego policy parity, CI wiring, and CHANGELOG."""
    deploy_txt = (REPO_ROOT / "k8s" / "deployment.yaml").read_text(encoding="utf-8")
    service_txt = (REPO_ROOT / "k8s" / "service.yaml").read_text(encoding="utf-8")
    netpol_txt = (REPO_ROOT / "k8s" / "networkpolicy.yaml").read_text(encoding="utf-8")
    rego_txt = (REPO_ROOT / "policy" / "k8s.rego").read_text(encoding="utf-8")
    rego_test_txt = (REPO_ROOT / "policy" / "k8s_test.rego").read_text(encoding="utf-8")
    makefile_txt = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    ci_txt = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    changelog_txt = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

    assert "runAsNonRoot: true" in deploy_txt
    assert "runAsUser: 10001" in deploy_txt
    assert "readOnlyRootFilesystem: true" in deploy_txt
    assert "allowPrivilegeEscalation: false" in deploy_txt
    assert "- ALL" in deploy_txt
    assert "automountServiceAccountToken: false" in deploy_txt
    assert "mise-en-place-md:1.0.0" in deploy_txt
    assert "MISE_LARDER_LEDGER_BASE_URL" in deploy_txt
    assert "/healthz" in deploy_txt
    assert "/metrics" in deploy_txt

    assert "type: ClusterIP" in service_txt
    assert "kind: NetworkPolicy" in netpol_txt

    assert "readOnlyRootFilesystem" in rego_txt
    assert "allowPrivilegeEscalation" in rego_txt
    assert "LoadBalancer" in rego_txt
    assert "test_hardened_deployment_passes" in rego_test_txt
    assert "test_insecure_deployment_rejected" in rego_test_txt

    assert "conftest test k8s/ --policy policy/k8s.rego" in makefile_txt
    assert "test /project/k8s --policy /project/policy/k8s.rego" in ci_txt
    assert "openpolicyagent/conftest:" in ci_txt
    assert "## [1.0.0]" in changelog_txt
    assert "## [1.0.0-rc1]" in changelog_txt


def test_version_alignment_and_legacy_scripts_removed() -> None:
    """Verify v1.0.0 GA alignment across app/pyproject and removal of legacy launch wrappers."""
    assert __version__ == "1.0.0"
    assert main_module.app.version == "1.0.0"

    pyproject_data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject_data["project"]["version"] == "1.0.0"
    assert pyproject_data["tool"]["commitizen"]["version"] == "1.0.0"

    assert not (REPO_ROOT / "iniciar.bat").exists()
    assert not (REPO_ROOT / "run.py").exists()
    dockerignore_txt = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert "iniciar.bat" not in dockerignore_txt
    assert "run.py" not in dockerignore_txt


def test_ai_quota_endpoint_and_improve_text_payload_parity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify GET /api/ai/quota and POST /api/ai/improve-text FinOps quota visibility without throttling GET."""

    class _SuccessClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def __enter__(self) -> _SuccessClient:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def post(self, url: str, **_kwargs: Any) -> httpx.Response:
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "Texto refinado."}]}}]},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr("app.ai_text.httpx.Client", _SuccessClient)
    with _isolated_quota_client(monkeypatch, tmp_path) as client:
        monkeypatch.setattr(app_config.settings, "ai_api_key", "")
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.setattr(app_config.settings, "ai_daily_limit", 5)

        unconf = client.get("/api/ai/quota")
        assert unconf.status_code == 200
        assert unconf.json() == {"used": 0, "limit": 5, "remaining": 5, "configured": False}

        monkeypatch.setattr(app_config.settings, "ai_api_key", "test-key")
        monkeypatch.setattr(app_config.settings, "ai_daily_limit", 3)
        initial = client.get("/api/ai/quota")
        assert initial.status_code == 200
        assert initial.json() == {"used": 0, "limit": 3, "remaining": 3, "configured": True}

        improve = client.post(
            "/api/ai/improve-text",
            json={"field": "subtitle", "text": "Texto base"},
        )
        assert improve.status_code == 200
        improve_body = improve.json()
        assert improve_body["quota_used"] == 1
        assert improve_body["quota_limit"] == 3
        assert improve_body["quota_remaining"] == 2

        # Repeated GET /api/ai/quota calls must never be blocked by ai_rate_limiter
        monkeypatch.setattr(main_module.ai_rate_limiter, "capacity", 1)
        for _ in range(5):
            status_resp = client.get("/api/ai/quota")
            assert status_resp.status_code == 200
            assert status_resp.json() == {
                "used": 1,
                "limit": 3,
                "remaining": 2,
                "configured": True,
            }


def test_init_sql_tested_column_and_legacy_sqlite_upgrade(tmp_path: Path) -> None:
    """Verify 01_gastronomy_schema.sql includes tested and _ensure_schema_columns upgrades legacy SQLite."""
    init_sql = (REPO_ROOT / "db" / "init" / "01_gastronomy_schema.sql").read_text(encoding="utf-8")
    assert "tested          boolean NOT NULL DEFAULT false" in init_sql

    legacy_db = tmp_path / "legacy_pre_0005.db"
    eng = create_db_engine(f"sqlite:///{legacy_db}")
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE recipes (id INTEGER PRIMARY KEY, slug TEXT, title TEXT)"))
        conn.execute(
            text(
                "CREATE TABLE recipe_ingredients (id INTEGER PRIMARY KEY, recipe_id INTEGER, name TEXT)"
            )
        )

    _ensure_schema_columns(eng)
    insp = inspect(eng)
    recipe_cols = {c["name"] for c in insp.get_columns("recipes")}
    ing_cols = {c["name"] for c in insp.get_columns("recipe_ingredients")}
    assert {"tested", "allergen_overrides"} <= recipe_cols
    assert "unit_cost_eur" in ing_cols
    assert insp.has_table("ai_daily_quota")
    eng.dispose()
