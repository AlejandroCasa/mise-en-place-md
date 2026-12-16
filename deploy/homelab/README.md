# Gastronomy Homelab Deployment (`PostgreSQL 16 + Mise en Place MD + Vinum Pulse + Caddy`)

Single-node unified Docker Compose stack running both culinary (`Mise en Place MD`) and enological (`Vinum Pulse`) bounded contexts over a shared `postgres:16-alpine` instance, fronted by a `Caddy` reverse proxy.

## Architecture

```mermaid
flowchart LR
  Client["Browser / LAN Client"] --> Caddy["Caddy Reverse Proxy (:8080 / :8443)"]
  Caddy -->|"mise.localhost"| Mise["Mise en Place MD (:8001 -> :8000)"]
  Caddy -->|"vinum.localhost"| Vinum["Vinum Pulse (:8000 -> :8000)"]
  Mise --> PG[("PostgreSQL 16 (culinary / enology / pairing)")]
  Vinum --> PG
```

- **Shared Database**: `postgres:16-alpine` initializes `culinary`, `enology`, and `pairing` schemas from `../../db/init/01_gastronomy_schema.sql`.
- **Direct Ports & Virtual Hosts**: Services remain reachable on `:8001` (`Mise en Place MD`) and `:8000` (`Vinum Pulse`), as well as through Caddy (`http://mise.localhost:8080` and `http://vinum.localhost:8080`).
- **Security Hardening**: Non-root application containers (`UID 10001`), `no-new-privileges:true`, dropped Linux capabilities (`cap_drop: [ALL]`), localhost-bound PostgreSQL port by default, and fail-closed `${POSTGRES_PASSWORD:?...}` requirement.

## Quick Start

1. Prepare environment configuration from the template:
   ```bash
   cd deploy/homelab
   cp .env.example .env
   # Edit .env and replace POSTGRES_PASSWORD with a strong secret
   ```
2. Validate and start the unified stack:
   ```bash
   docker compose config
   docker compose up --build -d
   ```
3. Verify health and cross-service deep linking:
   ```bash
   curl -fsS http://127.0.0.1:8001/healthz
   curl -fsS http://127.0.0.1:8000/healthz
   curl -fsS http://127.0.0.1:8080/caddy-healthz
   curl -fsS http://127.0.0.1:8001/api/pairing/links
   ```

## Backups & Restore (`backup_pg.sh`)

Run automated custom-format (`--format=custom`) PostgreSQL 16 backups with age and file-count retention:

```bash
chmod +x deploy/homelab/backup_pg.sh
./deploy/homelab/backup_pg.sh
```

Configure retention via `.env`:
- `PG_BACKUP_DIR`: Destination directory (default `./backups`)
- `PG_BACKUP_RETENTION_DAYS`: Age limit in days before pruning (default `14`)
- `PG_BACKUP_MAX_FILES`: Maximum retained `.dump` archives (default `30`)

Restore from a `.dump` archive into a running stack:

```bash
docker compose -f deploy/homelab/docker-compose.yml exec -T postgres \
  pg_restore -U gastronomy -d gastronomy --clean --if-exists --no-owner --no-privileges \
  < deploy/homelab/backups/gastronomy_<TIMESTAMP>.dump
```
