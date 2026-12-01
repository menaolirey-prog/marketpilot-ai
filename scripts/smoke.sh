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
check "migraciones al día (0018_reel_engine_versions)"   docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select version_num from alembic_version" | grep -q 0018_reel_engine_versions'
check "la API corre como mp_app (sin superusuario ni BYPASSRLS)"   docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select count(*) from pg_stat_activity a join pg_roles r on r.rolname = a.usename where a.datname = current_database() and a.usename = '"'"'mp_app'"'"' and not r.rolsuper and not r.rolbypassrls" | grep -qv "^0$"'
check "mp_app no puede leer alembic_version"   docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select has_table_privilege('"'"'mp_app'"'"', '"'"'alembic_version'"'"', '"'"'SELECT'"'"')" | grep -q "^f$"'
check "mp_app: tenants/users solo lectura, memberships sin TRUNCATE y audit_log solo anexado"   docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select count(*) from information_schema.role_table_grants where grantee = '"'"'mp_app'"'"' and ((table_name in ('"'"'tenants'"'"','"'"'users'"'"') and privilege_type <> '"'"'SELECT'"'"') or (table_name = '"'"'memberships'"'"' and privilege_type not in ('"'"'SELECT'"'"','"'"'INSERT'"'"','"'"'UPDATE'"'"','"'"'DELETE'"'"')) or (table_name = '"'"'audit_log'"'"' and privilege_type not in ('"'"'SELECT'"'"','"'"'INSERT'"'"')))" | grep -q "^0$"'
check "mp_auth y mp_provisioner: sin superusuario ni BYPASSRLS (2 roles con login)"   docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select count(*) from pg_roles where rolname in ('"'"'mp_auth'"'"','"'"'mp_provisioner'"'"') and not rolsuper and not rolbypassrls and not rolcreaterole and not rolcreatedb and not rolreplication and rolcanlogin" | grep -q "^2$"'
check "mp_auth solo SELECT y mp_provisioner solo INSERT"   docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select count(*) from information_schema.role_table_grants where (grantee = '"'"'mp_auth'"'"' and privilege_type <> '"'"'SELECT'"'"') or (grantee = '"'"'mp_provisioner'"'"' and privilege_type <> '"'"'INSERT'"'"')" | grep -q "^0$"'
check "api /v1/auth/config (login OIDC deshabilitado sin emisor autorizado)" json_has "$API/v1/auth/config" '"enabled":false'
check "api /v1/me exige autenticación (503 sin emisor configurado)" bash -c "[ \"\$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 $API/v1/me)\" = 503 ]"
check "mp_app: historial de la KB solo anexado (sin UPDATE/DELETE donde no corresponde)"   docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select count(*) from information_schema.role_table_grants where grantee = '"'"'mp_app'"'"' and ((table_name in ('"'"'kb_entries'"'"','"'"'kb_events'"'"') and privilege_type not in ('"'"'SELECT'"'"','"'"'INSERT'"'"')) or (table_name = '"'"'kb_entry_versions'"'"' and privilege_type not in ('"'"'SELECT'"'"','"'"'INSERT'"'"','"'"'UPDATE'"'"')) or (table_name = '"'"'kb_evidence'"'"' and privilege_type not in ('"'"'SELECT'"'"','"'"'INSERT'"'"','"'"'DELETE'"'"')))" | grep -q "^0$"'
check "mp_app: registro LLM y campañas sin DELETE/TRUNCATE; tablas globales de solo lectura"   docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select count(*) from information_schema.role_table_grants where grantee = '"'"'mp_app'"'"' and ((table_name in ('"'"'llm_runs'"'"','"'"'usage_budgets'"'"','"'"'tenant_llm_settings'"'"','"'"'campaigns'"'"') and privilege_type not in ('"'"'SELECT'"'"','"'"'INSERT'"'"','"'"'UPDATE'"'"')) or (table_name in ('"'"'campaign_events'"'"','"'"'campaign_kb_refs'"'"') and privilege_type not in ('"'"'SELECT'"'"','"'"'INSERT'"'"')) or (table_name in ('"'"'price_book'"'"','"'"'campaign_transition_rules'"'"','"'"'campaign_stale_refs'"'"') and privilege_type <> '"'"'SELECT'"'"'))" | grep -q "^0$"'
check "mp_app: artefactos sin DELETE, verificaciones solo anexadas, cuota de proveedor sin DELETE"   docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select count(*) from information_schema.role_table_grants where grantee = '"'"'mp_app'"'"' and ((table_name in ('"'"'campaign_artifacts'"'"','"'"'llm_provider_usage'"'"') and privilege_type not in ('"'"'SELECT'"'"','"'"'INSERT'"'"','"'"'UPDATE'"'"')) or (table_name = '"'"'claim_checks'"'"' and privilege_type not in ('"'"'SELECT'"'"','"'"'INSERT'"'"')) or (table_name = '"'"'artifact_stale_refs'"'"' and privilege_type <> '"'"'SELECT'"'"'))" | grep -q "^0$"'
check "RLS forzada en artefactos y verificaciones"   docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select count(*) from pg_class where relname in ('"'"'campaign_artifacts'"'"','"'"'claim_checks'"'"') and relrowsecurity and relforcerowsecurity" | grep -q "^2$"'

check "plantillas: la API exporta un PNG con el sandbox de Chromium activo" bash -c "docker compose exec -T api python - < docker/render_check.py"

exit "$fail"
