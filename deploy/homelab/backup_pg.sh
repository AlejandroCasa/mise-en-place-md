#!/usr/bin/env bash
set -euo pipefail

# Deterministic custom-format PostgreSQL 16 backup with retention and count rotation
# for the unified Homelab Gastronomy stack (culinary, enology, pairing).

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

load_env_defaults() {
  local env_file="$1"
  [[ -f "$env_file" ]] || return 0
  while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
    local line="${raw_line%$'\r'}"
    [[ -z "$line" || "$line" =~ ^[[:space:]]*# || "$line" != *=* ]] && continue
    local key="${line%%=*}"
    local val="${line#*=}"
    key="${key//[[:space:]]/}"
    val="${val#\"}"
    val="${val%\"}"
    val="${val#\'}"
    val="${val%\'}"
    if [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] && [[ -z "${!key+x}" ]]; then
      export "${key}=${val}"
    fi
  done < "$env_file"
}

load_env_defaults "${SCRIPT_DIR}/.env"

BACKUP_DIR="${PG_BACKUP_DIR:-${SCRIPT_DIR}/backups}"
RETENTION_DAYS="${PG_BACKUP_RETENTION_DAYS:-14}"
MAX_FILES="${PG_BACKUP_MAX_FILES:-30}"
POSTGRES_DB="${POSTGRES_DB:-gastronomy}"
POSTGRES_USER="${POSTGRES_USER:-gastronomy}"
COMPOSE_FILE="${COMPOSE_FILE:-${SCRIPT_DIR}/docker-compose.yml}"
PG_SERVICE="${PG_SERVICE:-postgres}"

if ! [[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]]; then
  echo "Error: PG_BACKUP_RETENTION_DAYS must be a non-negative integer (got '$RETENTION_DAYS')." >&2
  exit 2
fi
if ! [[ "$MAX_FILES" =~ ^[0-9]+$ ]] || [[ "$MAX_FILES" -lt 1 ]]; then
  echo "Error: PG_BACKUP_MAX_FILES must be a positive integer (got '$MAX_FILES')." >&2
  exit 2
fi

mkdir -p "$BACKUP_DIR"

TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DUMP_FILE="${BACKUP_DIR}/${POSTGRES_DB}_${TIMESTAMP}.dump"
TMP_FILE="${DUMP_FILE}.tmp"

cleanup() {
  rm -f "$TMP_FILE"
}
trap cleanup EXIT

run_pg_dump() {
  if [[ -n "${DATABASE_URL:-}" || -n "${PGHOST:-}" ]]; then
    if ! command -v pg_dump >/dev/null 2>&1; then
      echo "Error: pg_dump not found in PATH for direct PGHOST/DATABASE_URL mode." >&2
      return 1
    fi
    if [[ -n "${DATABASE_URL:-}" ]]; then
      pg_dump --format=custom --no-owner --no-privileges --dbname="$DATABASE_URL" --file="$TMP_FILE"
    else
      pg_dump --format=custom --no-owner --no-privileges -U "$POSTGRES_USER" -d "$POSTGRES_DB" --file="$TMP_FILE"
    fi
    return 0
  fi

  docker compose -f "$COMPOSE_FILE" exec -T "$PG_SERVICE" \
    pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --no-owner --no-privileges > "$TMP_FILE"
}

verify_dump_file() {
  local target_file="$1"
  if [[ ! -s "$target_file" ]]; then
    echo "Error: Backup file is missing or empty: $target_file" >&2
    return 1
  fi
  if command -v pg_restore >/dev/null 2>&1; then
    pg_restore --list "$target_file" >/dev/null
  elif [[ -z "${DATABASE_URL:-}" && -z "${PGHOST:-}" ]] && command -v docker >/dev/null 2>&1; then
    docker compose -f "$COMPOSE_FILE" exec -T "$PG_SERVICE" pg_restore --list < "$target_file" >/dev/null
  fi
}

rotate_backups() {
  local pattern="${POSTGRES_DB}_*.dump"
  # 1. Age-based retention pruning
  find "$BACKUP_DIR" -maxdepth 1 -type f -name "$pattern" -mtime +"$RETENTION_DAYS" -delete

  # 2. Count-based rotation keeping the newest MAX_FILES archives
  mapfile -t dumps < <(
    find "$BACKUP_DIR" -maxdepth 1 -type f -name "$pattern" -printf '%T@ %p\n' \
      | sort -rn \
      | cut -d' ' -f2-
  )
  local total="${#dumps[@]}"
  if [[ "$total" -gt "$MAX_FILES" ]]; then
    local idx
    for ((idx = MAX_FILES; idx < total; idx++)); do
      rm -f "${dumps[$idx]}"
    done
  fi
}

run_pg_dump
verify_dump_file "$TMP_FILE"
mv "$TMP_FILE" "$DUMP_FILE"
rotate_backups

echo "[BACKUP_OK] ${DUMP_FILE}"
