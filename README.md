# Mise en Place MD

![Quality Tier](https://img.shields.io/badge/Quality_Tier-L2-1E40AF)
![Archetype](https://img.shields.io/badge/Archetype-python--service-0F172A)
![Python](https://img.shields.io/badge/Python-3.12-3776AB)

Technical culinary R&D and recipe engineering platform featuring baker's percentage scaling, acyclic sub-recipe dependency graphs (DAG), thermal critical control points, and bidirectional wine-pairing integration with Vinum Pulse over a shared 3-schema PostgreSQL 16 architecture.

## Architecture

```mermaid
flowchart LR
  UI["Modular ES6 Web UI (app/static/js)"] --> API["FastAPI Service (:8001)"]
  API --> Repo["RecipeRepository + DAG Validator"]
  Repo --> PG[("PostgreSQL 16 (culinary / enology / pairing) or SQLite")]
  API <-->|"Pairing Bridge"| Vinum["Vinum Pulse (:8000)"]
  API <-->|"HTTP ACL (FEFO & Consume)"| Larder["Larder-Ledger (:8002)"]
```

- **Dual Persistence Mode**: Starts immediately with local SQLite (`mise_en_place.db`) for zero-dependency evaluation, and upgrades transparently to shared PostgreSQL 16 (`culinary`, `enology`, and `pairing` schemas managed with Alembic) with Spanish `tsvector` + GIN full-text search.
- **Sub-Recipe Integrity**: Enforces cycle-free directed acyclic graphs (`SubrecipeCycleError` -> `422 Unprocessable Entity`) before persisting chained stocks, mother sauces, or dough bases.
- **Zero-Bundler Modular Frontend**: Event-delegated native ES Modules (`app/static/js/*.js`) verified via `node --test`.

## Tech Stack

| Layer | Technology | Role |
| :--- | :--- | :--- |
| Runtime & API | Python 3.12 · `uv` · FastAPI · Pydantic v2 · `pydantic-settings` | Typed REST API, Markdown import/export, and lifecycle seeding |
| Persistence | PostgreSQL 16 + SQLAlchemy 2.0 + `psycopg` v3 + Alembic (SQLite fallback) | Multi-schema storage, FTS ranking, and versioned migrations |
| Frontend | Semantic HTML5 · CSS Tokens · Native ES Modules (`app/static/js/`) | Culinary workspace, scaling engine, and integrated step timers |
| Quality & SecOps | Ruff · Mypy (`--strict`) · Xenon (`B/A/A`) · Bandit · Semgrep · `pip-audit` · Trivy · Conftest · Gitleaks · Zizmor | Level `L2` deterministic verification |

## Quick Start

### Prerequisites
- WSL 2 / Linux with `uv`, `make`, Node.js (`>= 20` for frontend module tests), and Docker (optional, for shared PostgreSQL 16 or full container execution).

### Option A — Instant Local Start (SQLite Default, Zero Containers)
```bash
make install
make dev
```

### Option B — Local Start with Shared PostgreSQL 16
```bash
cp .env.example .env
make dev-pg
```

- **Application Workspace**: `http://127.0.0.1:8001`
- **Interactive OpenAPI Docs**: `http://127.0.0.1:8001/docs`
- **Health Probe**: `http://127.0.0.1:8001/healthz`

### Option C — Full Hardened Docker Compose Stack
```bash
cp .env.example .env
make docker
```

### Option D — Unified Gastronomy Homelab Stack (`PostgreSQL 16 + Mise en Place MD + Vinum Pulse + Caddy`)
```bash
cd deploy/homelab
cp .env.example .env
docker compose up --build -d
```
See [deploy/homelab/README.md](deploy/homelab/README.md) for reverse-proxy routing (`mise.localhost:8080` / `vinum.localhost:8080`) and automated custom-format PostgreSQL backups (`backup_pg.sh`).

## Configuration

Configured via environment variables or `.env` (see `.env.example`):

| Variable | Default | Description |
| :--- | :--- | :--- |
| `MISE_PORT` | `8001` | HTTP bind port (coexists alongside Vinum Pulse on `8000`) |
| `MISE_DATABASE_URL` | `sqlite:///./mise_en_place.db` | SQLAlchemy 2.0 connection URL (`postgresql+psycopg://...` in Docker/Postgres mode) |
| `MISE_VINUM_PULSE_BASE_URL` | `http://127.0.0.1:8000` | Base URL for cross-service Vinum Pulse sommelier integration |
| `MISE_LARDER_LEDGER_BASE_URL` | `http://127.0.0.1:8002` | Base URL for Larder-Ledger HTTP Anti-Corruption Bridge (`http://larder-ledger:8002` in Compose) |
| `MISE_LARDER_TIMEOUT_SECONDS` | `3.0` | Bounded timeout (seconds) for Larder-Ledger HTTP calls before degrading gracefully |
| `MISE_MAX_UPLOAD_BYTES` | `5242880` | Max image upload size in bytes before returning HTTP `413` |
| `MISE_MAX_BUNDLE_UPLOAD_BYTES` | `10485760` | Max `.zip` backup bundle upload size in bytes before returning HTTP `413` |
| `MISE_MAX_REQUEST_BODY_BYTES` | `8388608` | Global HTTP request body size cap in bytes before returning HTTP `413` |
| `MISE_AI_API_KEY` | `""` | Optional Google Gemini API key for culinary prose improvement |
| `MISE_AI_DAILY_LIMIT` | `50` | Daily UTC FinOps quota cap for Gemini calls before returning HTTP `429` |
| `MISE_AI_ALLOWED_HOSTS` | `generativelanguage.googleapis.com` | Comma-separated HTTPS host allowlist (anti-SSRF) for Gemini API requests |
| `MISE_CORS_ORIGINS` | `http://127.0.0.1:8000,http://127.0.0.1:8001,...` | Comma-separated allowed CORS origins |
| `POSTGRES_DB` | `gastronomy` | Shared PostgreSQL database name (`docker-compose.yml`) |
| `POSTGRES_USER` | `gastronomy` | Shared PostgreSQL user (`docker-compose.yml`) |
| `POSTGRES_PASSWORD` | *(required in `.env` for Compose)* | Shared PostgreSQL password |
| `POSTGRES_PORT` | `5432` | Host port mapped to PostgreSQL 16 |

## Verification & Security Gates

Governed at **Level `L2`** under the workspace `L0–L4` Quality & DevSecOps standard:

```bash
make test             # Backend pytest (>=90% coverage, 0 warnings) + Frontend node:test suite
make test-pg          # Live PostgreSQL 16 integration smoke suite (Alembic 0001..0006, Spanish FTS, pairing FK)
make test-e2e          # Headless Chromium Playwright E2E suite (A4 print, allergens filter, pantry reload)
make check            # Full 1:1 L2 local/CI parity gate (standard, lockfile, ruff, mypy --strict, xenon, bandit, semgrep, pip-audit, gitleaks, zizmor, conftest, tests)
make check-container  # Docker build + OPA/Rego Conftest + Trivy CRITICAL/HIGH image scan
```

### Repository Layout
```text
├── alembic/              # Incremental database schema migrations (0001..0006)
├── app/
│   ├── repo/             # Modular repository internals (mappers, search, dag, mutations, pairing, outbox)
│   ├── static/           # Modular native ES6 frontend (js/*.js, index.html, styles.css + A4 print)
│   ├── ai_text.py        # Hardened httpx Gemini client (anti-SSRF allowlist, 429/5xx retries, DB-backed FinOps cap)
│   ├── allergens.py      # Deterministic EU-14 allergen inference across sub-recipe DAGs & chef substitutions
│   ├── bundle.py         # Zip-slip / zip-bomb hardened portable .zip export & topological DAG import
│   ├── capture.py        # Deterministic freeform quick-capture recipe parser
│   ├── config.py         # Pydantic-settings configuration & FinOps/security caps
│   ├── costing.py        # Ingredient food costing & combined wine per-guest economics
│   ├── database.py       # SQLAlchemy 2.0 multi-schema engine (SQLite WAL + FKs / PostgreSQL 16)
│   ├── db_models.py      # ORM entities (culinary, enology, pairing, culinary.outbox_events)
│   ├── jsonld.py         # Deterministic Schema.org Recipe JSON-LD exporter (XSS-escaped)
│   ├── larder_bridge.py  # FEFO (<48h) matching engine & idempotent recipe_cooked stock deduction orchestrator
│   ├── larder_client.py  # Bounded-timeout httpx Anti-Corruption Client for Larder-Ledger API
│   ├── main.py           # FastAPI REST endpoints (/api/*, /metrics, /healthz) & lifespan bootstrap
│   ├── metrics.py        # Deterministic Prometheus 0.0.4 metrics registry (bounded route cardinality)
│   ├── models.py         # Strict Pydantic v2 domain contracts
│   ├── observability.py  # Structured JSON logging, HTTP metrics recording & X-Request-ID middleware
│   ├── pairing_cellar.py # Live enology.cellar_items matching & reverse bottle-to-recipe
│   ├── planner.py        # Multi-course DAG shopping explosion, aisle grouping & reverse decant timeline
│   ├── repository.py     # RecipeRepository facade
│   ├── security.py       # Pure-ASGI CSP/headers, 413 body cap & token-bucket rate limiter
│   ├── shopping.py       # Deterministic unit normalization (g/kg, ml/cl/l) & market aisle classifier
│   ├── storage.py        # Markdown + YAML frontmatter parser & renderer
│   ├── techniques.py     # Canonical culinary techniques catalog & normalizer
│   └── upload_security.py# Magic-byte check, max payload guard, EXIF strip & WebP output
├── db/init/              # PostgreSQL 16 schema & GIN index initialization scripts
├── deploy/homelab/       # Unified Homelab Compose stack (PG16 + Mise + Vinum + Caddy + backup_pg.sh)
├── k8s/                  # Hardened Kubernetes manifests (non-root UID 10001, read-only rootfs, NetworkPolicy)
├── policy/               # OPA/Rego security policies (docker.rego, k8s.rego, k8s_test.rego)
├── scripts/              # Deterministic operational CLIs (backup_db.py, run_pg_tests.py)
├── tests/                # Backend pytest suite & native ES module tests (tests/frontend/)
├── CHANGELOG.md          # Release history aligned to SemVer / PEP 440 (1.0.0 GA)
├── Dockerfile            # Multi-stage non-root container image (UID >= 10001)
├── docker-compose.yml    # PostgreSQL 16 + Mise en Place MD local stack
└── Makefile              # Universal developer entrypoint (install, dev, test, check, docker)
```
