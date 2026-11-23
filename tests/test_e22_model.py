"""E2.2-a: modelo multiempresa (tenants, users, memberships, audit_log) con PostgreSQL 17 real.

Cada prueba usa sus propios identificadores (fixture `world`) y no depende del orden.
Las denegaciones se distinguen por causa: privilegios, RLS, restricciones (CHECK/UNIQUE/FK) y
triggers. Los datos son sintéticos; las cargas las hace el superusuario de pruebas, nunca mp_app.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from marketpilot.db.rls_audit import (
    audit_all,
    audit_app_privileges,
    audit_privileged_functions,
)
from marketpilot.db.tenancy import Actor, tenant_transaction

from .conftest import ISSUER_A, World
from .pg import PgUrls, app_engine, owner_engine

pytestmark = pytest.mark.integration


def OWNER_A(world: World) -> Actor:
    return Actor(world.owner_a, "owner")


TABLES = ("tenants", "users", "memberships", "audit_log")


# ------------------------------------------------------------------ clasificación de errores
def _code(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


def _msg(exc: DBAPIError) -> str:
    return str(exc.orig)


def assert_permission_denied(exc: DBAPIError) -> None:
    assert _code(exc) == "42501" and "permission denied for table" in _msg(exc), _msg(exc)


def assert_rls_denied(exc: DBAPIError) -> None:
    assert _code(exc) == "42501" and "row-level security" in _msg(exc), _msg(exc)


def assert_trigger(exc: DBAPIError, fragment: str) -> None:
    assert _code(exc) == "P0001" and fragment in _msg(exc), _msg(exc)


# ------------------------------------------------------------------ fixtures
@pytest.fixture
def admin(pg: PgUrls) -> Iterator[Engine]:
    engine = create_engine(pg.admin)
    yield engine
    engine.dispose()


@pytest.fixture
def app(pg: PgUrls) -> Iterator[Engine]:
    engine = app_engine(pg.app)
    yield engine
    engine.dispose()


@pytest.fixture
def owner(pg: PgUrls) -> Iterator[Engine]:
    engine = owner_engine(pg.migrator)
    yield engine
    engine.dispose()


@contextmanager
def rolled_back(engine: Engine) -> Iterator[Connection]:
    """Transacción del superusuario de pruebas que SIEMPRE se revierte (mutaciones de control)."""
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            yield conn
        finally:
            tx.rollback()


def as_app(conn: Connection, tenant: uuid.UUID | None) -> None:
    """Dentro de una transacción de superusuario: actuar como mp_app con (o sin) contexto."""
    conn.execute(text("SET LOCAL ROLE mp_app"))
    if tenant is not None:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)})


def full_audit(conn: Connection) -> list[str]:
    return audit_all(conn)


def run_expect_error(engine: Engine, sql: str, params: dict[str, Any] | None = None) -> DBAPIError:
    with pytest.raises(DBAPIError) as info, engine.begin() as conn:
        conn.execute(text(sql), params or {})
    return info.value


# ------------------------------------------------------------------ restricciones de integridad
@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("INSERT INTO tenants (name, slug) VALUES ('', 'ok-slug')", "23514"),
        ("INSERT INTO tenants (name, slug) VALUES ('x', 'Mayusculas')", "23514"),
        ("INSERT INTO tenants (name, slug) VALUES ('x', '-empieza-con-guion')", "23514"),
        ("INSERT INTO tenants (name, slug) VALUES ('x', 'a b')", "23514"),
        ("INSERT INTO tenants (name, slug, status) VALUES ('x', 'st-ok', 'borrado')", "23514"),
        (
            "INSERT INTO users (idp_issuer, idp_subject, email) VALUES ('https://i.example.invalid', '', 'a@example.invalid')",
            "23514",
        ),
        (
            "INSERT INTO users (idp_issuer, idp_subject, email) VALUES ('https://i.example.invalid', 's-1', 'sin-arroba')",
            "23514",
        ),
        (
            "INSERT INTO users (idp_issuer, idp_subject, email) VALUES ('https://i.example.invalid', 's-2', 'MAYUS@example.invalid')",
            "23514",
        ),
        (
            "INSERT INTO users (idp_issuer, idp_subject, email, status) VALUES ('https://i.example.invalid', 's-3', 'a@b.c', 'x')",
            "23514",
        ),
    ],
)
def test_constraints_reject_invalid_rows(admin: Engine, sql: str, code: str) -> None:
    assert _code(run_expect_error(admin, sql)) == code


def test_constraints_uniqueness_foreign_keys_and_roles(admin: Engine, world: World) -> None:
    slug = f"dup-{uuid.uuid4().hex[:10]}"
    with admin.begin() as conn:
        conn.execute(text("INSERT INTO tenants (name, slug) VALUES ('x', :s)"), {"s": slug})
    try:
        dup_slug = run_expect_error(
            admin, "INSERT INTO tenants (name, slug) VALUES ('y', :s)", {"s": slug}
        )
        assert _code(dup_slug) == "23505"
    finally:
        with admin.begin() as conn:
            conn.execute(text("DELETE FROM tenants WHERE slug = :s"), {"s": slug})

    dup_sub = run_expect_error(
        admin,
        "INSERT INTO users (idp_issuer, idp_subject, email) VALUES (:i, :s, 'otro@example.invalid')",
        {"i": ISSUER_A, "s": f"synthetic|{world.owner_a}"},
    )
    assert _code(dup_sub) == "23505"

    dup_member = run_expect_error(
        admin,
        "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, 'viewer')",
        {"t": world.tenant_a, "u": world.owner_a},
    )
    assert _code(dup_member) == "23505"  # clave primaria (tenant_id, user_id)

    bad_role = run_expect_error(
        admin,
        "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, 'superadmin')",
        {"t": world.tenant_a, "u": world.orphan},
    )
    assert _code(bad_role) == "23514"

    for sql in (
        "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:x, :u, 'viewer')",
        "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :x, 'viewer')",
        "INSERT INTO audit_log (tenant_id, actor, action, entity) VALUES (:x, 's', 'a', 'e')",
    ):
        err = run_expect_error(
            admin, sql, {"x": uuid.uuid4(), "t": world.tenant_a, "u": world.orphan}
        )
        assert _code(err) == "23503", sql  # clave foránea

    # ON DELETE RESTRICT: no se puede borrar un tenant con membresías.
    err = run_expect_error(admin, "DELETE FROM tenants WHERE id = :t", {"t": world.tenant_a})
    assert _code(err) == "23503"


# ------------------------------------------------------------------ is_demo inmutable
def test_is_demo_is_immutable_for_every_privileged_path(
    admin: Engine, owner: Engine, world: World
) -> None:
    # Capa RLS: ni el dueño (FORCE RLS) tiene política de UPDATE sobre tenants: 0 filas afectadas.
    for change in ("is_demo = NOT is_demo", "id = gen_random_uuid()", "name = 'otro'"):
        with owner.begin() as conn:
            conn.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(world.tenant_a)}
            )
            assert conn.execute(text(f"UPDATE tenants SET {change}")).rowcount == 0
    # Capa trigger: si se añadiera una política de UPDATE (futuro flujo administrativo), el
    # trigger sigue impidiendo cambiar is_demo o id, incluso al dueño.
    for change in ("is_demo = NOT is_demo", "id = gen_random_uuid()"):
        with rolled_back(admin) as conn:
            conn.execute(
                text(
                    "CREATE POLICY mut_select ON tenants FOR SELECT USING (id = app_current_tenant())"
                )
            )
            conn.execute(
                text(
                    "CREATE POLICY mut_update ON tenants FOR UPDATE "
                    "USING (id = app_current_tenant()) WITH CHECK (true)"
                )
            )
            conn.execute(text("SET LOCAL ROLE mp_owner"))
            conn.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(world.tenant_a)}
            )
            with pytest.raises(DBAPIError) as info:
                conn.execute(text(f"UPDATE tenants SET {change}"))
            assert_trigger(info.value, "inmutable")
    # Superusuario (ignora RLS y privilegios, pero no los triggers).
    err = run_expect_error(
        admin, "UPDATE tenants SET is_demo = true WHERE id = :t", {"t": world.tenant_a}
    )
    assert_trigger(err, "is_demo es inmutable")
    # Control positivo: otros campos sí se pueden actualizar (el trigger no bloquea todo).
    with rolled_back(admin) as conn:
        assert (
            conn.execute(
                text("UPDATE tenants SET name = 'Nombre nuevo' WHERE id = :t"),
                {"t": world.tenant_a},
            ).rowcount
            == 1
        )

    # Mutación de control: sin el trigger, el cambio de is_demo SÍ prosperaría.
    with rolled_back(admin) as conn:
        conn.execute(text("DROP TRIGGER tenants_guard_immutable ON tenants"))
        conn.execute(text("UPDATE tenants SET is_demo = true WHERE id = :t"), {"t": world.tenant_a})
        assert (
            conn.execute(
                text("SELECT is_demo FROM tenants WHERE id = :t"), {"t": world.tenant_a}
            ).scalar_one()
            is True
        )


# ------------------------------------------------------------------ aislamiento de lectura
def _visible(conn: Connection) -> dict[str, set[str]]:
    return {
        "tenants": {str(r) for r in conn.execute(text("SELECT id FROM tenants")).scalars()},
        "users": {str(r) for r in conn.execute(text("SELECT id FROM users")).scalars()},
        "memberships": {
            f"{t}:{u}" for t, u in conn.execute(text("SELECT tenant_id, user_id FROM memberships"))
        },
        "audit_log": {
            str(r) for r in conn.execute(text("SELECT tenant_id FROM audit_log")).scalars()
        },
    }


def test_each_tenant_sees_only_its_own_rows(app: Engine, world: World) -> None:
    with tenant_transaction(app, world.tenant_a) as conn:
        a = _visible(conn)
    with tenant_transaction(app, world.tenant_b) as conn:
        b = _visible(conn)
    ta, tb = str(world.tenant_a), str(world.tenant_b)
    assert a["tenants"] == {ta} and b["tenants"] == {tb}
    assert a["audit_log"] == {ta} and b["audit_log"] == {tb}
    assert {m.split(":")[0] for m in a["memberships"]} == {ta}
    assert {m.split(":")[0] for m in b["memberships"]} == {tb}
    # Usuarios visibles = solo los que son miembros del tenant actual.
    assert a["users"] == {str(world.owner_a), str(world.viewer_a), str(world.shared)}
    assert b["users"] == {str(world.admin_b), str(world.shared)}
    assert str(world.orphan) not in a["users"] | b["users"]


def test_control_superuser_sees_both_tenants(admin: Engine, world: World) -> None:
    """Control: la prueba anterior sería trivial si no hubiera datos de ambos tenants."""
    with admin.connect() as conn:
        seen = {str(r) for r in conn.execute(text("SELECT id FROM tenants")).scalars()}
        orphan = conn.execute(
            text("SELECT count(*) FROM users WHERE id = :u"), {"u": world.orphan}
        ).scalar_one()
    assert {str(world.tenant_a), str(world.tenant_b)} <= seen
    assert orphan == 1


@pytest.mark.parametrize("context", [None, ""])
def test_no_context_reads_nothing_in_any_table(
    app: Engine, world: World, context: str | None
) -> None:
    with app.begin() as conn:
        if context is not None:
            conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": context})
        for table in TABLES:
            assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0, table


def test_cross_tenant_reads_by_id_find_nothing(app: Engine, world: World) -> None:
    with tenant_transaction(app, world.tenant_a) as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM tenants WHERE id = :b"), {"b": world.tenant_b}
            ).scalar_one()
            == 0
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM users WHERE id = :u"), {"u": world.admin_b}
            ).scalar_one()
            == 0
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM memberships WHERE tenant_id = :b"), {"b": world.tenant_b}
            ).scalar_one()
            == 0
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM audit_log WHERE tenant_id = :b"), {"b": world.tenant_b}
            ).scalar_one()
            == 0
        )


# ------------------------------------------------------------------ escrituras denegadas a mp_app
_WRITES: dict[str, str] = {
    "tenants.insert": "INSERT INTO tenants (name, slug) VALUES ('x', 'x-no')",
    "tenants.update": "UPDATE tenants SET name = 'hack'",
    "tenants.update_demo": "UPDATE tenants SET is_demo = true",
    "tenants.delete": "DELETE FROM tenants",
    "tenants.truncate": "TRUNCATE tenants",
    "users.insert": "INSERT INTO users (idp_issuer, idp_subject, email) VALUES ('https://i.example.invalid', 'x', 'x@example.invalid')",
    "users.update": "UPDATE users SET status = 'disabled'",
    "users.update_subject": "UPDATE users SET idp_subject = 'secuestro'",
    "users.delete": "DELETE FROM users",
    "users.truncate": "TRUNCATE users",
    "memberships.truncate": "TRUNCATE memberships",
    "audit_log.update": "UPDATE audit_log SET action = 'borrado'",
    "audit_log.delete": "DELETE FROM audit_log",
    "audit_log.truncate": "TRUNCATE audit_log",
}


@pytest.mark.parametrize("name", sorted(_WRITES))
def test_app_role_cannot_write_protected_tables(app: Engine, world: World, name: str) -> None:
    params = {
        "a": world.tenant_a,
        "b": world.tenant_b,
        "orphan": world.orphan,
        "viewer": world.viewer_a,
    }
    sql = _WRITES[name]
    used = {k: v for k, v in params.items() if f":{k}" in sql}
    with pytest.raises(DBAPIError) as info, tenant_transaction(app, world.tenant_a) as conn:
        conn.execute(text(sql), used)
    assert_permission_denied(info.value)  # falta el privilegio: falla antes de evaluar RLS
    # El estado real no cambió (rol del viewer sigue siendo viewer).
    with tenant_transaction(app, world.tenant_a) as conn:
        role = conn.execute(
            text("SELECT role FROM memberships WHERE user_id = :u"), {"u": world.viewer_a}
        ).scalar_one()
    assert role == "viewer"


# ------------------------------------------------------------------ audit_log: inserción permitida y rechazada
def test_audit_log_authorized_insert_and_server_side_time(app: Engine, world: World) -> None:
    with tenant_transaction(app, world.tenant_a, OWNER_A(world)) as conn:
        row = conn.execute(
            text(
                "INSERT INTO audit_log (tenant_id, actor, action, entity, entity_id, at, ip) "
                "VALUES (:t, 'user:' || :u, 'prueba.crear', 'campaña', 'c-1', '2000-01-01', '203.0.113.5') "
                "RETURNING id, at, ip::text"
            ),
            {"t": world.tenant_a, "u": str(world.owner_a)},
        ).one()
    assert row.at.year >= 2025  # `at` lo fija el servidor: no se puede falsear la fecha
    assert row.ip.startswith("203.0.113.5")
    with tenant_transaction(app, world.tenant_a) as conn:
        count = conn.execute(text("SELECT count(*) FROM audit_log")).scalar_one()
    assert count == world.audit_a + 1
    with tenant_transaction(app, world.tenant_b) as conn:
        assert conn.execute(text("SELECT count(*) FROM audit_log")).scalar_one() == world.audit_b


def test_audit_log_rejects_cross_tenant_contextless_and_forged_actor_inserts(
    app: Engine, world: World
) -> None:
    insert = (
        "INSERT INTO audit_log (tenant_id, actor, action, entity) VALUES (:t, :actor, 'x', 'e')"
    )
    own = f"user:{world.owner_a}"
    with (
        pytest.raises(DBAPIError) as info,
        tenant_transaction(app, world.tenant_a, OWNER_A(world)) as conn,
    ):
        conn.execute(text(insert), {"t": world.tenant_b, "actor": own})
    assert_rls_denied(info.value)  # otro tenant: WITH CHECK
    with pytest.raises(DBAPIError) as info, app.begin() as conn:
        conn.execute(text(insert), {"t": world.tenant_a, "actor": own})
    assert_rls_denied(info.value)  # sin contexto
    for forged in ("system", f"user:{world.viewer_a}", "", "user:"):
        with (
            pytest.raises(DBAPIError) as info,
            tenant_transaction(app, world.tenant_a, OWNER_A(world)) as conn,
        ):
            conn.execute(text(insert), {"t": world.tenant_a, "actor": forged})
        assert_rls_denied(info.value)  # actor distinto del autenticado: falsificación rechazada
    # Un actor con rol inventado (no coincide con su membresía real) tampoco audita.
    with (
        pytest.raises(DBAPIError) as info,
        tenant_transaction(app, world.tenant_a, Actor(world.viewer_a, "owner")) as conn,
    ):
        conn.execute(text(insert), {"t": world.tenant_a, "actor": f"user:{world.viewer_a}"})
    assert_rls_denied(info.value)
    with admin_conn_count(app, world) as (a, b):
        assert (a, b) == (world.audit_a, world.audit_b)


def test_memberships_writes_need_a_verified_actor(app: Engine, world: World) -> None:
    """Sin actor, o con un actor sin rol suficiente, mp_app no cambia memberships (RLS)."""
    insert = "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, 'viewer')"
    with pytest.raises(DBAPIError) as info, tenant_transaction(app, world.tenant_a) as conn:
        conn.execute(text(insert), {"t": world.tenant_a, "u": world.orphan})
    assert_rls_denied(info.value)
    with (
        pytest.raises(DBAPIError) as info,
        tenant_transaction(app, world.tenant_a, Actor(world.viewer_a, "viewer")) as conn,
    ):
        conn.execute(text(insert), {"t": world.tenant_a, "u": world.orphan})
    assert_rls_denied(info.value)
    with tenant_transaction(app, world.tenant_a, Actor(world.viewer_a, "viewer")) as conn:
        assert conn.execute(text("UPDATE memberships SET role = 'owner'")).rowcount == 0
        assert conn.execute(text("DELETE FROM memberships")).rowcount == 0
    with tenant_transaction(app, world.tenant_a) as conn:
        assert conn.execute(text("UPDATE memberships SET role = 'owner'")).rowcount == 0
        assert conn.execute(text("DELETE FROM memberships")).rowcount == 0
    with tenant_transaction(app, world.tenant_a) as conn:
        roles = {r for r in conn.execute(text("SELECT role FROM memberships")).scalars()}
    assert roles == {"owner", "viewer", "editor"}


@contextmanager
def admin_conn_count(app: Engine, world: World) -> Iterator[tuple[int, int]]:
    counts = []
    for tenant in (world.tenant_a, world.tenant_b):
        with tenant_transaction(app, tenant) as conn:
            counts.append(conn.execute(text("SELECT count(*) FROM audit_log")).scalar_one())
    yield counts[0], counts[1]


# ------------------------------------------------------------------ audit_log append-only (capas)
@pytest.mark.parametrize("kind", ["owner", "superuser"])
def test_audit_log_trigger_blocks_privileged_roles(
    admin: Engine, owner: Engine, world: World, kind: str
) -> None:
    if kind == "owner":
        # Capa RLS: el dueño tampoco tiene política de UPDATE/DELETE (0 filas afectadas).
        with owner.begin() as conn:
            conn.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(world.tenant_a)}
            )
            assert conn.execute(text("UPDATE audit_log SET action = 'x'")).rowcount == 0
            assert conn.execute(text("DELETE FROM audit_log")).rowcount == 0
        # Capa trigger: aunque hubiera políticas de UPDATE/DELETE, el trigger lo impide.
        for sql in ("UPDATE audit_log SET action = 'x'", "DELETE FROM audit_log"):
            with rolled_back(admin) as conn:
                conn.execute(text("CREATE POLICY mut_u ON audit_log FOR UPDATE USING (true)"))
                conn.execute(text("CREATE POLICY mut_d ON audit_log FOR DELETE USING (true)"))
                conn.execute(text("SET LOCAL ROLE mp_owner"))
                with pytest.raises(DBAPIError) as info:
                    conn.execute(text(sql))
                assert_trigger(info.value, "solo anexado")
        with pytest.raises(DBAPIError) as info, owner.begin() as conn:
            conn.execute(text("TRUNCATE audit_log"))  # TRUNCATE ignora RLS: solo el trigger
        assert_trigger(info.value, "solo anexado")
    else:
        for sql in (
            "UPDATE audit_log SET action = 'x'",
            "DELETE FROM audit_log",
            "TRUNCATE audit_log",
        ):
            assert_trigger(run_expect_error(admin, sql), "solo anexado")
    with admin.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM audit_log WHERE tenant_id = :t"), {"t": world.tenant_a}
            ).scalar_one()
            == world.audit_a
        )


def test_audit_log_control_without_triggers_rows_can_be_removed(
    admin: Engine, world: World
) -> None:
    """Mutación de control: si faltaran los triggers, un superusuario sí podría borrar auditoría."""
    with rolled_back(admin) as conn:
        conn.execute(text("DROP TRIGGER audit_log_no_update_delete ON audit_log"))
        conn.execute(text("DROP TRIGGER audit_log_no_truncate ON audit_log"))
        deleted = conn.execute(
            text("DELETE FROM audit_log WHERE tenant_id = :t"), {"t": world.tenant_a}
        ).rowcount
        assert deleted == world.audit_a
        conn.execute(text("TRUNCATE audit_log"))
        assert conn.execute(text("SELECT count(*) FROM audit_log")).scalar_one() == 0


def test_audit_log_defense_in_depth_even_if_privileges_leaked(admin: Engine, world: World) -> None:
    """Mutación de control: aunque se concedieran UPDATE/DELETE/TRUNCATE a mp_app, no hay efecto."""
    with rolled_back(admin) as conn:
        conn.execute(text("GRANT UPDATE, DELETE, TRUNCATE ON audit_log TO mp_app"))
        as_app(conn, world.tenant_a)
        # Sin política de UPDATE/DELETE, RLS deja 0 filas afectadas (no hay error).
        assert conn.execute(text("UPDATE audit_log SET action = 'x'")).rowcount == 0
        assert conn.execute(text("DELETE FROM audit_log")).rowcount == 0
        assert (
            conn.execute(text("SELECT count(*) FROM audit_log WHERE action = 'x'")).scalar_one()
            == 0
        )
        # TRUNCATE ignora RLS: lo detiene el trigger.
        with pytest.raises(DBAPIError) as info:
            conn.execute(text("TRUNCATE audit_log"))
        assert_trigger(info.value, "solo anexado")


# ------------------------------------------------------------------ memberships: sin autoescalamiento
def test_membership_escalation_blocked_by_layers(admin: Engine, world: World) -> None:
    """Capa 1 (privilegios) está cubierta arriba. Aquí se concede el privilegio a propósito
    (mutación de control) y se demuestra que RLS sigue impidiendo la escalada."""
    with rolled_back(admin) as conn:
        conn.execute(text("GRANT INSERT, UPDATE, DELETE ON memberships TO mp_app"))
        as_app(conn, world.tenant_a)
        sp = conn.begin_nested()
        with pytest.raises(
            DBAPIError
        ) as info:  # autoasignación y membresía ajena: sin política INSERT
            conn.execute(
                text("INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, 'owner')"),
                {"t": world.tenant_b, "u": world.viewer_a},
            )
        assert_rls_denied(info.value)
        sp.rollback()
        sp = conn.begin_nested()
        with pytest.raises(DBAPIError) as info:
            conn.execute(
                text("INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, 'admin')"),
                {"t": world.tenant_a, "u": world.orphan},
            )
        assert_rls_denied(info.value)
        sp.rollback()
        assert (
            conn.execute(
                text("UPDATE memberships SET role = 'owner' WHERE user_id = :u"),
                {"u": world.viewer_a},
            ).rowcount
            == 0
        )
        assert conn.execute(text("DELETE FROM memberships")).rowcount == 0
    with admin.connect() as conn:
        role = conn.execute(
            text("SELECT role FROM memberships WHERE user_id = :u AND tenant_id = :t"),
            {"u": world.viewer_a, "t": world.tenant_a},
        ).scalar_one()
    assert role == "viewer"


# ------------------------------------------------------------------ funciones privilegiadas
def test_no_security_definer_and_tenant_context_is_not_settable_by_functions(admin: Engine) -> None:
    with admin.connect() as conn:
        assert audit_privileged_functions(conn) == []
        executable = {
            r
            for r in conn.execute(
                text(
                    "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = 'public' AND has_function_privilege('mp_app', p.oid, 'EXECUTE')"
                )
            ).scalars()
        }
    assert executable == {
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


@pytest.mark.parametrize(
    ("ddl", "expected"),
    [
        (
            "CREATE FUNCTION evil() RETURNS void LANGUAGE sql SECURITY DEFINER "
            "AS $$ SELECT set_config('app.tenant_id', '', false) $$",
            "evil: es SECURITY DEFINER",
        ),
        (
            "CREATE FUNCTION evil() RETURNS void LANGUAGE sql "
            "AS $$ SELECT set_config('app.tenant_id', '', false) $$",
            "evil: referencia app.tenant_id",
        ),
    ],
)
def test_function_audit_mutation_controls(admin: Engine, ddl: str, expected: str) -> None:
    with rolled_back(admin) as conn:
        conn.execute(text(ddl))
        assert expected in audit_privileged_functions(conn)


# ------------------------------------------------------------------ T-ISO-5 y privilegios (auditoría de catálogo)
def test_catalog_audit_is_clean_for_the_real_schema(admin: Engine) -> None:
    with admin.connect() as conn:
        assert full_audit(conn) == []
        names = {
            r
            for r in conn.execute(
                text(
                    "SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind = 'r'"
                )
            ).scalars()
        }
    assert set(TABLES) <= names


_MUTATIONS: list[tuple[str, str]] = [
    ("ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY", "tenants: RLS no forzada"),
    ("ALTER TABLE users DISABLE ROW LEVEL SECURITY", "users: RLS no habilitada"),
    ("DROP POLICY users_select ON users", "users: sin políticas"),
    (
        "DROP POLICY tenants_select ON tenants; "
        "CREATE POLICY tenants_select ON tenants FOR SELECT USING (true)",
        "tenants: política sin app_current_tenant()",
    ),
    ("ALTER TABLE memberships DISABLE ROW LEVEL SECURITY", "memberships: RLS no habilitada"),
    ("ALTER TABLE audit_log NO FORCE ROW LEVEL SECURITY", "audit_log: RLS no forzada"),
    (
        "CREATE POLICY mut ON audit_log FOR UPDATE USING (tenant_id = app_current_tenant())",
        "audit_log: órdenes con política",
    ),
    (
        "CREATE POLICY mut ON memberships FOR INSERT WITH CHECK (tenant_id = app_current_tenant())",
        "memberships: órdenes con política",
    ),
    ("GRANT UPDATE ON audit_log TO mp_app", "audit_log: mp_app tiene"),
    ("GRANT TRUNCATE ON audit_log TO mp_app", "audit_log: mp_app tiene"),
    ("GRANT INSERT ON tenants TO mp_app", "tenants: mp_app tiene"),
    ("GRANT TRUNCATE ON memberships TO mp_app", "memberships: mp_app tiene"),
    ("GRANT SELECT ON users TO PUBLIC", "users: privilegios concedidos a PUBLIC"),
    ("GRANT UPDATE (status) ON users TO mp_app", "users: mp_app tiene UPDATE por columna"),
    ("REVOKE SELECT ON tenants FROM mp_app", "tenants: mp_app tiene"),
]


@pytest.mark.parametrize(("ddl", "expected"), _MUTATIONS)
def test_catalog_audit_mutation_controls_are_detected(
    admin: Engine, ddl: str, expected: str
) -> None:
    with rolled_back(admin) as conn:
        for statement in ddl.split(";"):
            conn.execute(text(statement))
        violations = full_audit(conn)
    assert any(expected in v for v in violations), violations


# ------------------------------------------------------------------ privilegios de rol (T-ISO-6)
def test_app_role_has_exact_minimum_privileges(admin: Engine) -> None:
    with admin.connect() as conn:
        assert audit_app_privileges(conn) == []
        for forbidden in ("CREATE", "USAGE"):
            has = conn.execute(
                text("SELECT has_schema_privilege('mp_app', 'public', :p)"), {"p": forbidden}
            ).scalar_one()
            assert has is (forbidden == "USAGE")
        attrs = conn.execute(
            text(
                "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication FROM pg_roles WHERE rolname = 'mp_app'"
            )
        ).one()
        assert not any(attrs)


def test_app_role_cannot_assume_privileged_roles(app: Engine) -> None:
    for role in ("mp_owner", "mp_migrator", "postgres"):
        with pytest.raises(DBAPIError) as info, app.begin() as conn:
            conn.execute(text(f"SET ROLE {role}"))
        assert _code(info.value) in ("42501", "22023"), _msg(info.value)


# ------------------------------------------------------------------ migraciones
def _audit_clean(url: str) -> None:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            assert full_audit(conn) == []
    finally:
        engine.dispose()


def test_migrations_from_fresh_database_and_downgrade(empty_db: PgUrls) -> None:
    from alembic import command

    from marketpilot.db.bootstrap import bootstrap_roles

    from .pg import alembic_config

    bootstrap_roles(*empty_db.bootstrap_args(), [empty_db.database])
    cfg = alembic_config(empty_db.migrator)
    command.upgrade(cfg, "head")
    _audit_clean(empty_db.admin)
    command.downgrade(cfg, "0002_rls_primitives")
    admin = create_engine(empty_db.admin)
    try:
        with admin.connect() as conn:
            left = conn.execute(
                text(
                    "SELECT count(*) FROM pg_class WHERE relname IN ('tenants','users','memberships','audit_log')"
                )
            ).scalar_one()
            fns = conn.execute(
                text(
                    "SELECT count(*) FROM pg_proc WHERE proname IN ('tenants_guard_immutable','audit_log_reject_change','audit_log_set_server_time')"
                )
            ).scalar_one()
        assert (left, fns) == (0, 0)
    finally:
        admin.dispose()
    command.upgrade(cfg, "head")  # reproducible tras el downgrade
    _audit_clean(empty_db.admin)


def test_migration_from_e21_state_preserves_existing_objects(empty_db: PgUrls) -> None:
    """Parte de una base en el estado E2.1 (0002 + una tabla multiempresa con datos)."""
    from alembic import command

    from marketpilot.db.bootstrap import bootstrap_roles

    from .pg import alembic_config

    bootstrap_roles(*empty_db.bootstrap_args(), [empty_db.database])
    cfg = alembic_config(empty_db.migrator)
    command.upgrade(cfg, "0002_rls_primitives")
    tenant = uuid.uuid4()
    owner = owner_engine(empty_db.migrator)
    with owner.begin() as conn:
        conn.execute(text("CREATE TABLE e21_items (tenant_id uuid NOT NULL, label text NOT NULL)"))
        conn.execute(text("SELECT mp_enable_tenant_rls('e21_items')"))
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)})
        conn.execute(text("INSERT INTO e21_items VALUES (:t, 'dato E2.1')"), {"t": tenant})
    owner.dispose()
    command.upgrade(cfg, "head")
    _audit_clean(empty_db.admin)
    app = app_engine(empty_db.app)
    try:
        with tenant_transaction(app, tenant) as conn:
            assert conn.execute(text("SELECT label FROM e21_items")).scalar_one() == "dato E2.1"
            assert conn.execute(text("SELECT count(*) FROM tenants")).scalar_one() == 0
    finally:
        app.dispose()
