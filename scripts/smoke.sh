#!/usr/bin/env bash
# Prueba de humo de la plataforma levantada con Docker Compose (db + api + web).
# Requiere que `docker compose up -d --wait` ya se haya ejecutado. No destruye recursos.
set -euo pipefail

API="http://127.0.0.1:${API_HOST_PORT:-8000}"
WEB="http://127.0.0.1:${WEB_HOST_PORT:-5173}"
fail=0

check() { # nombre, comando...
  local name="$1"; shift
  if "$@" >/dev/null 2>&1; then echo "OK    $name"; else echo "FALLA $name"; fail=1; fi
}
json_has() { # url, texto esperado
  curl -fsS --max-time 5 "$1" | grep -q "$2"
}

check "postgres acepta conexiones (pg_isready)" \
  docker compose exec -T db sh -c 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
check "api /health" json_has "$API/health" '"status":"ok"'
check "api /ready (conecta a PostgreSQL)" json_has "$API/ready" '"status":"ready"'
check "web sirve index.html" json_has "$WEB/" '<div id="root">'
check "web -> proxy /api/health" json_has "$WEB/api/health" '"status":"ok"'
check "web -> proxy /api/ready" json_has "$WEB/api/ready" '"status":"ready"'
check "migración baseline aplicada" \
  docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select version_num from alembic_version" | grep -q 0001_baseline'

exit "$fail"
