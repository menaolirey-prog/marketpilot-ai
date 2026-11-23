"""Auditoría de catálogo de RLS (T-ISO-5). Devuelve las violaciones encontradas; vacío = conforme."""

from collections.abc import Collection, Mapping
from typing import Any

from sqlalchemy import Connection, Row, text

from marketpilot.db.roles import APP_ROLE

# Tablas SIN tenant_id permitidas explícitamente (globales). Cualquier otra tabla sin
# tenant_id es una violación hasta que se añada aquí con una decisión consciente.
DEFAULT_GLOBAL_TABLES: frozenset[str] = frozenset({"alembic_version"})

# Tablas SIN tenant_id cuyo aislamiento se define por otra vía (RLS obligatoria: ENABLE+FORCE y
# políticas que dependen de app_current_tenant()).
SPECIAL_RLS_TABLES: frozenset[str] = frozenset({"tenants", "users"})

# Tablas con tenant_id y políticas por orden en lugar de una única política FOR ALL.
# Valor = conjunto EXACTO de órdenes con política (r=SELECT, a=INSERT, w=UPDATE, d=DELETE).
SCOPED_POLICY_TABLES: Mapping[str, frozenset[str]] = {
    "memberships": frozenset({"r"}),
    "audit_log": frozenset({"r", "a"}),
}

# Privilegios EXACTOS de mp_app por tabla (mínimo privilegio). Las tablas no listadas no se
# comprueban aquí, salvo la prohibición general de TRUNCATE/REFERENCES/TRIGGER.
EXPECTED_APP_PRIVILEGES: Mapping[str, frozenset[str]] = {
    "tenants": frozenset({"SELECT"}),
    "users": frozenset({"SELECT"}),
    "memberships": frozenset({"SELECT"}),
    "audit_log": frozenset({"SELECT", "INSERT"}),
}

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
    conn: Connection,
    global_tables: Collection[str] = DEFAULT_GLOBAL_TABLES,
    special_tables: Collection[str] = SPECIAL_RLS_TABLES,
    scoped_policies: Mapping[str, frozenset[str]] = SCOPED_POLICY_TABLES,
) -> list[str]:
    violations: list[str] = []
    for table in conn.execute(_TABLES_SQL).all():
        if table.name in special_tables:
            violations.extend(_audit_special(conn, table))
            continue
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
            # Las políticas de INSERT solo tienen WITH CHECK (no USING).
            if pol.cmd != "a" and "app_current_tenant()" not in pol.using_expr:
                violations.append(f"{table.name}: política sin app_current_tenant() en USING")
            if pol.cmd in ("*", "a", "w") and "app_current_tenant()" not in pol.check_expr:
                violations.append(f"{table.name}: política sin app_current_tenant() en WITH CHECK")
        expected = scoped_policies.get(table.name)
        if expected is None:
            if not any(p.cmd == "*" and p.permissive for p in policies):
                violations.append(
                    f"{table.name}: falta una política permisiva para todas las órdenes"
                )
        else:
            actual = frozenset(p.cmd for p in policies if p.permissive)
            if actual != expected:
                violations.append(
                    f"{table.name}: órdenes con política {sorted(actual)}, se esperaban "
                    f"{sorted(expected)}"
                )
    return violations


def _audit_special(conn: Connection, table: Row[Any]) -> list[str]:
    violations: list[str] = []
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
    return violations


_PRIVS = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
_COLUMN_PRIVS = ("SELECT", "INSERT", "UPDATE", "REFERENCES")


def audit_app_privileges(
    conn: Connection, expected: Mapping[str, frozenset[str]] = EXPECTED_APP_PRIVILEGES
) -> list[str]:
    """Privilegios de mp_app por tabla: exactos, sin PUBLIC y sin concesiones por columna."""
    violations: list[str] = []
    for table, allowed in expected.items():
        exists = conn.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table}).scalar_one()
        if not exists:
            violations.append(f"{table}: no existe")
            continue
        granted = {
            p
            for p in _PRIVS
            if conn.execute(
                text("SELECT has_table_privilege(:r, :t, :p)"),
                {"r": APP_ROLE, "t": table, "p": p},
            ).scalar_one()
        }
        if granted != allowed:
            violations.append(
                f"{table}: mp_app tiene {sorted(granted)}, se esperaba {sorted(allowed)}"
            )
        for p in _COLUMN_PRIVS:
            any_col = conn.execute(
                text("SELECT has_any_column_privilege(:r, :t, :p)"),
                {"r": APP_ROLE, "t": table, "p": p},
            ).scalar_one()
            if any_col and p not in allowed:
                violations.append(f"{table}: mp_app tiene {p} por columna")
        public = conn.execute(
            text(
                "SELECT count(*) FROM pg_class c, aclexplode(c.relacl) a "
                "WHERE c.oid = to_regclass(:t) AND a.grantee = 0"
            ),
            {"t": table},
        ).scalar_one()
        if public:
            violations.append(f"{table}: privilegios concedidos a PUBLIC")
    return violations


def audit_privileged_functions(conn: Connection) -> list[str]:
    """Ninguna función SECURITY DEFINER, y solo app_current_tenant() puede leer app.tenant_id."""
    violations: list[str] = []
    rows = conn.execute(
        text(
            "SELECT p.proname AS name, p.prosecdef AS definer, p.prosrc AS src "
            "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'public' ORDER BY p.proname"
        )
    ).all()
    for fn in rows:
        if fn.definer:
            violations.append(f"{fn.name}: es SECURITY DEFINER")
        if "app.tenant_id" in fn.src and fn.name != "app_current_tenant":
            violations.append(f"{fn.name}: referencia app.tenant_id")
    return violations
