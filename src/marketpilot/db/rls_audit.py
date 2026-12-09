"""Auditoría de catálogo de RLS y privilegios (T-ISO-5/6). Devuelve violaciones; vacío = conforme."""

from collections.abc import Collection, Mapping
from typing import Any

from sqlalchemy import Connection, Row, text

from marketpilot.db.roles import APP_ROLE, AUTH_ROLE, PROVISIONER_ROLE, SCHEDULER_ROLE

# Tablas SIN tenant_id permitidas explícitamente (globales). Cualquier otra tabla sin
# tenant_id es una violación hasta que se añada aquí con una decisión consciente.
DEFAULT_GLOBAL_TABLES: frozenset[str] = frozenset(
    {"alembic_version", "price_book", "campaign_transition_rules", "llm_provider_usage"}
)

# Tablas SIN tenant_id cuyo aislamiento se define por otra vía (RLS obligatoria: ENABLE+FORCE y
# políticas que dependen de app_current_tenant()).
SPECIAL_RLS_TABLES: frozenset[str] = frozenset({"tenants", "users"})

# Tablas con tenant_id y políticas por orden en lugar de una única política FOR ALL.
# Valor = conjunto EXACTO de órdenes con política para mp_app (r=SELECT, a=INSERT, w=UPDATE, d=DELETE).
SCOPED_POLICY_TABLES: Mapping[str, frozenset[str]] = {
    "memberships": frozenset({"r", "a", "w", "d"}),
    "audit_log": frozenset({"r", "a"}),
    "kb_entries": frozenset({"r", "a"}),
    "kb_entry_versions": frozenset({"r", "a", "w"}),
    "kb_evidence": frozenset({"r", "a", "d"}),
    "kb_events": frozenset({"r", "a"}),
    "tenant_llm_settings": frozenset({"r", "a", "w"}),
    "usage_budgets": frozenset({"r", "a", "w"}),
    "llm_runs": frozenset({"r", "a", "w"}),
    "campaigns": frozenset({"r", "a", "w"}),
    "campaign_events": frozenset({"r", "a"}),
    "campaign_kb_refs": frozenset({"r", "a"}),
    "campaign_artifacts": frozenset({"r", "a", "w"}),
    "claim_checks": frozenset({"r", "a"}),
    "agent_runs": frozenset({"r", "a", "w"}),
    "agent_steps": frozenset({"r", "a"}),
    "tool_calls": frozenset({"r", "a"}),
    "sandbox_conversations": frozenset({"r", "a", "w"}),
    "sandbox_messages": frozenset({"r", "a"}),
    "research_sources": frozenset({"r", "a"}),
    "research_reports": frozenset({"r", "a"}),
    "brand_kits": frozenset({"r", "a", "w"}),
    "creative_pieces": frozenset({"r", "a", "w"}),
    "creative_reels": frozenset({"r", "a", "w"}),
    "brand_photos": frozenset({"r", "a", "w"}),
    "publications": frozenset({"r", "a", "w"}),
    "publication_events": frozenset({"r", "a"}),
    "image_generations": frozenset({"r", "a", "w"}),
    "content_version_events": frozenset({"r", "a"}),
    "photo_details": frozenset({"r", "a"}),
    "photo_events": frozenset({"r", "a"}),
    "reel_discards": frozenset({"r", "a"}),
    "trend_feeds": frozenset({"r", "a", "w"}),
    "trend_items": frozenset({"r", "a"}),
    "trend_fetches": frozenset({"r", "a"}),
    "crm_contacts": frozenset({"r", "a", "w"}),
    "crm_opportunities": frozenset({"r", "a", "w"}),
    "crm_activities": frozenset({"r", "a"}),
    "crm_quotes": frozenset({"r", "a", "w"}),
    "crm_appointments": frozenset({"r", "a", "w"}),
    "reel_jobs": frozenset({"r", "a", "w"}),
    "generation_resumes": frozenset({"r", "a", "w"}),
    "social_connections": frozenset({"r", "a", "w"}),
    "oauth_states": frozenset({"r", "a", "w"}),
    "whatsapp_accounts": frozenset({"r", "a", "w"}),
    "automation_settings": frozenset({"r", "a", "w"}),
}

# Roles de confianza con políticas propias (nunca mezcladas con las de mp_app).
TRUSTED_ROLES: frozenset[str] = frozenset({AUTH_ROLE, PROVISIONER_ROLE, SCHEDULER_ROLE})

# Políticas EXACTAS por tabla y rol de confianza (órdenes permitidas).
EXPECTED_ROLE_POLICIES: Mapping[str, Mapping[str, frozenset[str]]] = {
    "tenants": {AUTH_ROLE: frozenset({"r"}), PROVISIONER_ROLE: frozenset({"a"})},
    "users": {AUTH_ROLE: frozenset({"r"}), PROVISIONER_ROLE: frozenset({"a"})},
    "memberships": {AUTH_ROLE: frozenset({"r"}), PROVISIONER_ROLE: frozenset({"a"})},
    "audit_log": {PROVISIONER_ROLE: frozenset({"a"})},
    "publications": {SCHEDULER_ROLE: frozenset({"r"})},
    "whatsapp_accounts": {SCHEDULER_ROLE: frozenset({"r"})},
    "reel_jobs": {SCHEDULER_ROLE: frozenset({"r"})},
    "generation_resumes": {SCHEDULER_ROLE: frozenset({"r"})},
}

# Privilegios EXACTOS por rol y tabla (mínimo privilegio).
EXPECTED_APP_PRIVILEGES: Mapping[str, frozenset[str]] = {
    "tenants": frozenset({"SELECT"}),
    "users": frozenset({"SELECT"}),
    "memberships": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    "audit_log": frozenset({"SELECT", "INSERT"}),
    "kb_entries": frozenset({"SELECT", "INSERT"}),
    "kb_entry_versions": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "kb_evidence": frozenset({"SELECT", "INSERT", "DELETE"}),
    "kb_events": frozenset({"SELECT", "INSERT"}),
    "price_book": frozenset({"SELECT"}),
    "tenant_llm_settings": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "usage_budgets": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "llm_runs": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "campaigns": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "campaign_events": frozenset({"SELECT", "INSERT"}),
    "campaign_kb_refs": frozenset({"SELECT", "INSERT"}),
    "campaign_transition_rules": frozenset({"SELECT"}),
    "llm_provider_usage": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "campaign_artifacts": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "claim_checks": frozenset({"SELECT", "INSERT"}),
    "agent_runs": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "agent_steps": frozenset({"SELECT", "INSERT"}),
    "tool_calls": frozenset({"SELECT", "INSERT"}),
    "sandbox_conversations": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "sandbox_messages": frozenset({"SELECT", "INSERT"}),
    "research_sources": frozenset({"SELECT", "INSERT"}),
    "research_reports": frozenset({"SELECT", "INSERT"}),
    "brand_kits": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "creative_pieces": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "creative_reels": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "brand_photos": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "publications": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "publication_events": frozenset({"SELECT", "INSERT"}),
    "image_generations": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "content_version_events": frozenset({"SELECT", "INSERT"}),
    "photo_details": frozenset({"SELECT", "INSERT"}),
    "photo_events": frozenset({"SELECT", "INSERT"}),
    "reel_discards": frozenset({"SELECT", "INSERT"}),
    "trend_feeds": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "trend_items": frozenset({"SELECT", "INSERT"}),
    "trend_fetches": frozenset({"SELECT", "INSERT"}),
    "crm_contacts": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "crm_opportunities": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "crm_activities": frozenset({"SELECT", "INSERT"}),
    "crm_quotes": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "crm_appointments": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "reel_jobs": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "generation_resumes": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "social_connections": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "oauth_states": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "whatsapp_accounts": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "automation_settings": frozenset({"SELECT", "INSERT", "UPDATE"}),
}
EXPECTED_SCHEDULER_PRIVILEGES: Mapping[str, frozenset[str]] = {
    "publications": frozenset({"SELECT"}),
    "whatsapp_accounts": frozenset({"SELECT"}),
    "reel_jobs": frozenset({"SELECT"}),
    "generation_resumes": frozenset({"SELECT"}),
}
EXPECTED_AUTH_PRIVILEGES: Mapping[str, frozenset[str]] = {
    "tenants": frozenset({"SELECT"}),
    "users": frozenset({"SELECT"}),
    "memberships": frozenset({"SELECT"}),
}
EXPECTED_PROVISIONER_PRIVILEGES: Mapping[str, frozenset[str]] = {
    "tenants": frozenset({"INSERT"}),
    "users": frozenset({"INSERT"}),
    "memberships": frozenset({"INSERT"}),
    "audit_log": frozenset({"INSERT"}),
}

# Funciones de public ejecutables por cada rol (todo lo demás: nada).
EXPECTED_EXECUTE: Mapping[str, frozenset[str]] = {
    APP_ROLE: frozenset(
        {
            "app_current_tenant",
            "app_actor_user",
            "app_actor_role",
            "app_actor_verified",
            "app_actor_can_assign",
            "app_actor_can_write_kb",
            "app_actor_can_approve_kb",
            "app_actor_reads_drafts",
            "kb_is_critical",
            "app_actor_is_system",
            "app_actor_has_role",
            "campaign_event_allowed",
        }
    ),
    AUTH_ROLE: frozenset({"app_auth_issuer", "app_auth_subject"}),
    PROVISIONER_ROLE: frozenset(),
    SCHEDULER_ROLE: frozenset(),
}
_AUTH_CONTEXT_FUNCTIONS = frozenset({"app_auth_issuer", "app_auth_subject"})
_ACTOR_CONTEXT_FUNCTIONS = frozenset({"app_actor_user", "app_actor_role"})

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
           coalesce(pg_get_expr(polwithcheck, polrelid), '') AS check_expr,
           ARRAY(SELECT CASE WHEN r = 0 THEN 'public'
                             ELSE (SELECT rolname FROM pg_roles WHERE oid = r) END
                 FROM unnest(polroles) AS r) AS roles
    FROM pg_policy WHERE polrelid = :oid
    """
)


def audit_tenant_tables(
    conn: Connection,
    global_tables: Collection[str] = DEFAULT_GLOBAL_TABLES,
    special_tables: Collection[str] = SPECIAL_RLS_TABLES,
    scoped_policies: Mapping[str, frozenset[str]] = SCOPED_POLICY_TABLES,
    role_policies: Mapping[str, Mapping[str, frozenset[str]]] = EXPECTED_ROLE_POLICIES,
) -> list[str]:
    violations: list[str] = []
    for table in conn.execute(_TABLES_SQL).all():
        all_policies = conn.execute(_POLICIES_SQL, {"oid": table.oid}).all()
        trusted = [p for p in all_policies if TRUSTED_ROLES & set(p.roles)]
        policies = [p for p in all_policies if not TRUSTED_ROLES & set(p.roles)]
        violations.extend(_audit_trusted_policies(table.name, trusted, role_policies))

        if table.name in special_tables:
            violations.extend(_audit_special(table, policies))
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
            # Exactamente UNA política permisiva por orden: una segunda (p. ej. abierta) se suma
            # con OR y anularía el aislamiento sin cambiar el conjunto de órdenes.
            actual = sorted(p.cmd for p in policies if p.permissive)
            if actual != sorted(expected):
                violations.append(
                    f"{table.name}: órdenes con política {actual}, se esperaban {sorted(expected)}"
                )
            violations.extend(_audit_only_app_role(table.name, policies))
    return violations


def _audit_only_app_role(name: str, policies: list[Row[Any]]) -> list[str]:
    return [
        f"{name}: política de aislamiento no restringida a {APP_ROLE}"
        for p in policies
        if list(p.roles) != [APP_ROLE]
    ]


def _audit_special(table: Row[Any], policies: list[Row[Any]]) -> list[str]:
    violations: list[str] = []
    if not table.rls:
        violations.append(f"{table.name}: RLS no habilitada")
    if not table.forced:
        violations.append(f"{table.name}: RLS no forzada (FORCE)")
    if not policies:
        violations.append(f"{table.name}: sin políticas")
    for pol in policies:
        if pol.cmd != "a" and "app_current_tenant()" not in pol.using_expr:
            violations.append(f"{table.name}: política sin app_current_tenant() en USING")
    violations.extend(_audit_only_app_role(table.name, policies))
    return violations


def _audit_trusted_policies(
    table: str,
    trusted: list[Row[Any]],
    expected: Mapping[str, Mapping[str, frozenset[str]]],
) -> list[str]:
    violations: list[str] = []
    actual: dict[str, list[str]] = {}
    for pol in trusted:
        roles = set(pol.roles)
        if roles - TRUSTED_ROLES or len(roles) != 1:
            violations.append(f"{table}: política mezcla roles de confianza con otros roles")
            continue
        (role,) = roles
        actual.setdefault(role, []).append(pol.cmd)
        if not pol.permissive:
            violations.append(f"{table}: política restrictiva inesperada para {role}")
    wanted = expected.get(table, {})
    for role in TRUSTED_ROLES | set(wanted):
        have = sorted(actual.get(role, []))  # una única política por orden (con multiplicidad)
        need = sorted(wanted.get(role, frozenset()))
        if have != need:
            violations.append(f"{table}: políticas de {role} {have}, se esperaban {need}")
    return violations


_PRIVS = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
_COLUMN_PRIVS = ("SELECT", "INSERT", "UPDATE", "REFERENCES")


def audit_role_privileges(
    conn: Connection,
    role: str,
    expected: Mapping[str, frozenset[str]],
    *,
    strict: bool = False,
    check_public: bool = False,
) -> list[str]:
    """Privilegios de `role` por tabla: exactos y sin concesiones por columna.

    strict=True revisa TODAS las tablas de public (las no listadas deben quedar sin privilegios).
    """
    tables = [r.name for r in conn.execute(_TABLES_SQL).all()] if strict else list(expected)
    violations: list[str] = []
    for table in tables:
        allowed = expected.get(table, frozenset())
        exists = conn.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table}).scalar_one()
        if not exists:
            violations.append(f"{table}: no existe")
            continue
        granted = {
            p
            for p in _PRIVS
            if conn.execute(
                text("SELECT has_table_privilege(:r, :t, :p)"), {"r": role, "t": table, "p": p}
            ).scalar_one()
        }
        if granted != allowed:
            violations.append(
                f"{table}: {role} tiene {sorted(granted)}, se esperaba {sorted(allowed)}"
            )
        for p in _COLUMN_PRIVS:
            any_col = conn.execute(
                text("SELECT has_any_column_privilege(:r, :t, :p)"), {"r": role, "t": table, "p": p}
            ).scalar_one()
            if any_col and p not in allowed:
                violations.append(f"{table}: {role} tiene {p} por columna")
        if check_public:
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


def audit_app_privileges(
    conn: Connection, expected: Mapping[str, frozenset[str]] = EXPECTED_APP_PRIVILEGES
) -> list[str]:
    """Privilegios de mp_app por tabla: exactos, sin PUBLIC y sin concesiones por columna."""
    return audit_role_privileges(conn, APP_ROLE, expected, check_public=True)


def audit_trusted_role_privileges(conn: Connection) -> list[str]:
    """mp_auth (solo lectura) y mp_provisioner (solo INSERT): exactos en TODAS las tablas."""
    return (
        audit_role_privileges(conn, AUTH_ROLE, EXPECTED_AUTH_PRIVILEGES, strict=True)
        + audit_role_privileges(
            conn, PROVISIONER_ROLE, EXPECTED_PROVISIONER_PRIVILEGES, strict=True
        )
        + audit_role_privileges(conn, SCHEDULER_ROLE, EXPECTED_SCHEDULER_PRIVILEGES, strict=True)
    )


def audit_privileged_functions(conn: Connection) -> list[str]:
    """Sin SECURITY DEFINER; solo app_current_tenant() lee app.tenant_id y solo app_auth_* app.auth_*;
    cada rol ejecuta únicamente las funciones previstas."""
    violations: list[str] = []
    rows = conn.execute(
        text(
            "SELECT p.oid AS oid, p.proname AS name, p.prosecdef AS definer, p.prosrc AS src "
            "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'public' ORDER BY p.proname"
        )
    ).all()
    for fn in rows:
        if fn.definer:
            violations.append(f"{fn.name}: es SECURITY DEFINER")
        if "app.tenant_id" in fn.src and fn.name != "app_current_tenant":
            violations.append(f"{fn.name}: referencia app.tenant_id")
        if "app.auth_" in fn.src and fn.name not in _AUTH_CONTEXT_FUNCTIONS:
            violations.append(f"{fn.name}: referencia app.auth_*")
        if "app.actor_" in fn.src and fn.name not in _ACTOR_CONTEXT_FUNCTIONS:
            violations.append(f"{fn.name}: referencia app.actor_*")
        for role, allowed in EXPECTED_EXECUTE.items():
            can = conn.execute(
                text("SELECT has_function_privilege(:r, :o, 'EXECUTE')"), {"r": role, "o": fn.oid}
            ).scalar_one()
            if can and fn.name not in allowed:
                violations.append(f"{fn.name}: {role} puede ejecutarla")
            if not can and fn.name in allowed:
                violations.append(f"{fn.name}: {role} no puede ejecutarla")
    return violations


def audit_all(conn: Connection) -> list[str]:
    """Todas las auditorías de catálogo juntas."""
    return (
        audit_tenant_tables(conn)
        + audit_app_privileges(conn)
        + audit_trusted_role_privileges(conn)
        + audit_privileged_functions(conn)
    )
