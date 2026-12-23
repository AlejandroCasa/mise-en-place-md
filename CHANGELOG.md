# Changelog

All notable changes to **Mise en Place MD** are documented in this file.

## [1.0.0] - 2026-12-23

### Added
- **Larder-Ledger HTTP Anti-Corruption Bridge (`app/larder_client.py`, `app/larder_bridge.py`)**: Bounded-timeout `httpx` client with configurable offline transport and zero cross-schema FKs connecting to `Larder-Ledger` (`GET /api/v1/items`, `GET /api/v1/lots/radar?urgency=critical`, and idempotent `POST /api/v1/movements/consume`).
- **Live FEFO `<48h` "¿Qué cocino hoy?" Filter**: Added `GET /api/larder/fefo-suggestions` (`min_coverage_pct=80`, `expiry_hours=48`, `require_expiring=true`, `limit=20`) with normalized Spanish/English token matching and graceful offline degradation, wired into the modular ES pantry bar (`Despensa FEFO (<48h)`) and recipe list coverage badges.
- **`culinary.recipe_cooked` Outbox & Stock Deduction**: Added Alembic migration `0006_recipe_cooked_outbox.py` (`culinary.outbox_events` with parity in `db/init/01_gastronomy_schema.sql` and zero cross-schema FKs), `POST /api/recipes/{recipe_id}/cook` with DAG ingredient explosion, idempotent event persistence, and idempotent `Larder-Ledger` consumption (`mise-cook-{event_id}-{item_slug}`), plus `"Marcar Cocinada"` action button in the recipe detail view.
- **Homelab Gastronomic Triad Integration (`deploy/homelab/`)**: Added `Larder-Ledger` (`:8002`) alongside `PostgreSQL 16`, `Mise en Place MD`, `Vinum Pulse`, and `Caddy`, reserving the empty `inventory` schema in `db/init/01_gastronomy_schema.sql`.

### Changed
- Aligned package, FastAPI OpenAPI, `uv.lock`, Kubernetes (`k8s/deployment.yaml`), OPA test fixtures, Homelab Compose (`MISE_IMAGE`), and documentation metadata to `1.0.0` GA.

## [1.0.0-rc1] - 2026-12-16

### Added
- **Unified Homelab Compose Stack (`deploy/homelab/`)**: Added single-node `docker-compose.yml` orchestrating shared `postgres:16-alpine` (`culinary`, `enology`, `pairing`), `mise-en-place-md` (`:8001`), sibling `vinum-pulse` (`:8000`), and `Caddy` reverse proxy (`Caddyfile`), alongside `.env.example`, `README.md`, and custom-format PostgreSQL backup/retention script (`backup_pg.sh`).
- **Hardened Kubernetes Manifests & OPA/Rego Policies**: Added `k8s/deployment.yaml`, `k8s/service.yaml`, and `k8s/networkpolicy.yaml` (`runAsNonRoot: true`, `UID 10001`, `readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false`, dropped capabilities, `/healthz` probes, and zero-trust `NetworkPolicy`) validated via `conftest` (`policy/k8s.rego`, `policy/k8s_test.rego`).
- **Live PostgreSQL 16 Smoke & Playwright E2E Suites**: Added live PostgreSQL 16 integration tests (`make test-pg`, CI `postgres-integration`) covering Alembic `0001..0005`, Spanish `tsvector`/GIN FTS + latency smoke, and cross-schema `pairing.dish_recipe_links` FKs, plus headless Chromium Playwright E2E tests (`make test-e2e`, CI `playwright-e2e`).
- **Schema.org JSON-LD Export & Persistent Multi-Worker AI FinOps Quota**: Added deterministic XSS-safe `GET /api/recipes/{id}/jsonld`, database-persisted `culinary.ai_daily_quota` (`Alembic 0005`), `GET /api/ai/quota`, and live remaining daily AI quota indicator + tooltips in the recipe editor.

### Changed
- Aligned package, FastAPI OpenAPI, and Kubernetes artifact versions to `1.0.0rc1` / `1.0.0-rc1`.
- Added `tested` column parity to `db/init/01_gastronomy_schema.sql` and `app/repository.py` schema guards.

### Removed
- Removed legacy local wrapper scripts (`iniciar.bat`, `run.py`) superseded by `Makefile` (`make dev`, `make dev-pg`, `make docker`).

## [0.4.0] - 2026-12-09

### Added
- **EU-14 Allergen DAG Inference & Substitution Guide (`app/allergens.py`)**: Recursive allergen propagation across sub-recipe DAGs, manual chef overrides (`Alembic 0004`), `exclude_allergen` API/UI filtering, and per-ingredient culinary substitutions.
- **Aisle-Grouped Smart Shopping & Portable `.zip` Backup**: Unit normalization (`g`/`kg`, `ml`/`cl`/`l`), market aisle grouping, `localStorage` pantry persistence, Markdown/WhatsApp exports, and zip-slip/zip-bomb hardened `GET /api/export/bundle` + `POST /api/import/bundle`.
- **Prometheus Observability & Hardened Gemini Client**: Exposed `GET /metrics` (`app/metrics.py`), migrated `app/ai_text.py` to `httpx` with HTTPS allowlist anti-SSRF and bounded retries, and enforced `>= 90%` test coverage with `hypothesis` + `schemathesis`.

## [0.3.0] - 2026-12-06

### Added
- **Pure-ASGI Perimeter Security & L2 Parity**: Implemented `app/security.py` (strict CSP, security headers, `413` streamed body cap, `429` token-bucket rate limiter), `policy/docker.rego`, SQLite `WAL` + `foreign_keys=ON` + `scripts/backup_db.py`, modularized `app/repo/*` and split ES modules, and `@media print` A4 recipe & *Mise en Place* service cards.

## [0.2.0] - 2026-11-25

### Added
- **PostgreSQL 16 Shared Ecosystem & Bidirectional Vinum Pulse Pairing**: Configured Alembic migrations (`0001..0002`), sub-recipe DAG cycle detection (`422`), Spanish `tsvector` GIN full-text search, hardened multi-stage non-root `Dockerfile`, reverse cellar bottle matching, multi-course dinner planner, food costing, Hands-Free Kitchen Mode, WebP EXIF-stripped uploads, and zero-inline-handler ES modules.

## [0.1.0] - 2026-11-19

### Added
- Initial FastAPI Atelier Culinario workspace with Obsidian-compatible Markdown/YAML persistence and Vinum Pulse pairing bridge foundation.
