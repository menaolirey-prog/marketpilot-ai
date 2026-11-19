"""Auditoría de catálogo de RLS (T-ISO-5). Devuelve las violaciones encontradas; vacío = conforme."""

from collections.abc import Collection

from sqlalchemy import Connection, text

# Tablas SIN tenant_id permitidas explícitamente (globales). Cualquier otra tabla sin
# tenant_id es una violación hasta que se añada aquí con una decisión consciente.
DEFAULT_GLOBAL_TABLES: frozenset[str] = frozenset({"alembic_version"})

_TABLES_SQL = text(
    """
    SELECT c.oid AS oid, c.relname AS name, c.relrowsecurity AS rls,
           c.relforcerowsecurity AS forced,
           EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid
                   AND a.attname = 'tenant_id' AND a.attnum > 0 AND NOT a.attisdropped) AS has_tenant,
           (SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a WHERE a.attrelid = c.oid
            AND a.attname = 'tenant_id' AND NOT a.attisdropped) AS tenant_type,
           (SELECT a.attnotnull FROM pg_attribute a WHERE a.attrelid = c.oid
            AND a.attname = 'tenant_id' AND NOT a.attisdropped) AS tenant_notnull
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
    ORDER BY c.relname
    """
)
_POLICIES_SQL = text(
    """
    SELECT polcmd AS cmd, polpermissive AS permissive,
           coalesce(pg_get_expr(polqual, polrelid), '') AS using_expr,
           coalesce(pg_get_expr(polwithcheck, polrelid), '') AS check_expr
    FROM pg_policy WHERE polrelid = :oid
    """
)


def audit_tenant_tables(
    conn: Connection, global_tables: Collection[str] = DEFAULT_GLOBAL_TABLES
) -> list[str]:
    violations: list[str] = []
    for table in conn.execute(_TABLES_SQL).all():
        if not table.has_tenant:
            if table.name not in global_tables:
                violations.append(f"{table.name}: sin tenant_id y no está en la lista de globales")
            continue
        if table.tenant_type != "uuid" or not table.tenant_notnull:
            violations.append(f"{table.name}: tenant_id debe ser uuid NOT NULL")
        if not table.rls:
            violations.append(f"{table.name}: RLS no habilitada")
        if not table.forced:
            violations.append(f"{table.name}: RLS no forzada (FORCE)")
        policies = conn.execute(_POLICIES_SQL, {"oid": table.oid}).all()
        if not policies:
            violations.append(f"{table.name}: sin políticas")
        for pol in policies:
            if "app_current_tenant()" not in pol.using_expr:
                violations.append(f"{table.name}: política sin app_current_tenant() en USING")
            if pol.cmd in ("*", "a", "w") and "app_current_tenant()" not in pol.check_expr:
                violations.append(f"{table.name}: política sin app_current_tenant() en WITH CHECK")
        if not any(p.cmd == "*" and p.permissive for p in policies):
            violations.append(f"{table.name}: falta una política permisiva para todas las órdenes")
    return violations
