"""T-ISO-2, T-ISO-3, T-ISO-5 y T-ISO-6 contra PostgreSQL real (sin mocks de RLS)."""

import uuid
from collections.abc import Iterator

import psycopg.errors
import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from marketpilot.db.rls_audit import audit_tenant_tables
from marketpilot.db.tenancy import tenant_transaction

from .pg import PgUrls, app_engine, new_tenant, owner_engine

pytestmark = pytest.mark.integration

INSERT = text("INSERT INTO probe_items (tenant_id, label) VALUES (:t, :l)")


@pytest.fixture
def app(pg: PgUrls, probe: str) -> Iterator[Engine]:
    engine = app_engine(pg.app, pool_size=1)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def two_tenants(app: Engine, pg: PgUrls) -> Iterator[tuple[uuid.UUID, uuid.UUID]]:
    a, b = new_tenant(), new_tenant()
    for tenant, label in ((a, "A"), (b, "B")):
        with tenant_transaction(app, tenant) as conn:
            conn.execute(INSERT, {"t": tenant, "l": f"{label}-1"})
            conn.execute(INSERT, {"t": tenant, "l": f"{label}-2"})
    yield a, b
    admin = create_engine(pg.admin)
    with admin.begin() as conn:
        conn.execute(text("DELETE FROM probe_items WHERE tenant_id IN (:a, :b)"), {"a": a, "b": b})
    admin.dispose()


def _is_rls_denial(exc: DBAPIError) -> bool:
    return isinstance(exc.orig, psycopg.errors.InsufficientPrivilege)


# ---------------------------------------------------------------- T-ISO-2


def test_iso2_cross_tenant_access_denied(
    app: Engine, two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    a, b = two_tenants
    with tenant_transaction(app, a) as conn:
        labels = sorted(conn.execute(text("SELECT label FROM probe_items")).scalars())
    assert labels == ["A-1", "A-2"]

    with tenant_transaction(app, b) as conn:
        assert sorted(conn.execute(text("SELECT label FROM probe_items")).scalars()) == [
            "B-1",
            "B-2",
        ]
        # UPDATE/DELETE sobre filas de A afectan 0 filas.
        upd = conn.execute(text("UPDATE probe_items SET label = 'hack' WHERE label LIKE 'A-%'"))
        assert upd.rowcount == 0
        dele = conn.execute(text("DELETE FROM probe_items WHERE label LIKE 'A-%'"))
        assert dele.rowcount == 0

    with tenant_transaction(app, a) as conn:
        assert conn.execute(text("SELECT count(*) FROM probe_items")).scalar_one() == 2


def test_iso2_writing_rows_for_another_tenant_is_rejected(
    app: Engine, two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    a, b = two_tenants
    with pytest.raises(DBAPIError) as insert_err, tenant_transaction(app, b) as conn:
        conn.execute(INSERT, {"t": a, "l": "intruso"})
    assert _is_rls_denial(insert_err.value)

    with pytest.raises(DBAPIError) as update_err, tenant_transaction(app, b) as conn:
        conn.execute(text("UPDATE probe_items SET tenant_id = :a WHERE label = 'B-1'"), {"a": a})
    assert _is_rls_denial(update_err.value)

    with tenant_transaction(app, b) as conn:
        assert conn.execute(text("SELECT count(*) FROM probe_items")).scalar_one() == 2


def test_iso2_control_a_bypassing_role_would_see_every_tenant(
    pg: PgUrls, two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Mutación de control: el superusuario ignora RLS y VE ambos tenants.

    Demuestra que las comprobaciones anteriores detectarían una conexión con rol privilegiado.
    """
    a, b = two_tenants
    admin = create_engine(pg.admin)
    try:
        with admin.connect() as conn:
            seen = conn.execute(
                text(
                    "SELECT count(DISTINCT tenant_id) FROM probe_items WHERE tenant_id IN (:a, :b)"
                ),
                {"a": a, "b": b},
            ).scalar_one()
    finally:
        admin.dispose()
    assert seen == 2


# ---------------------------------------------------------------- T-ISO-3


def test_iso3_no_tenant_context_denies_access(
    app: Engine, two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    with app.begin() as conn:  # sin contexto de tenant
        assert conn.execute(text("SELECT count(*) FROM probe_items")).scalar_one() == 0
        assert conn.execute(text("SELECT app_current_tenant() IS NULL")).scalar_one() is True

    with pytest.raises(DBAPIError) as err, app.begin() as conn:
        conn.execute(INSERT, {"t": two_tenants[0], "l": "sin-contexto"})
    assert _is_rls_denial(err.value)

    # Contexto vacío también es "sin tenant".
    with app.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', '', true)"))
        assert conn.execute(text("SELECT count(*) FROM probe_items")).scalar_one() == 0


def test_iso3_tenant_does_not_persist_after_transaction(
    app: Engine, two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Pool de 1 conexión: la siguiente transacción reutiliza la MISMA conexión y no hereda tenant."""
    a, _ = two_tenants
    with tenant_transaction(app, a) as conn:
        pid_with_tenant = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
        assert conn.execute(text("SELECT count(*) FROM probe_items")).scalar_one() == 2
    with app.begin() as conn:
        pid_after = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
        leftover = conn.execute(text("SELECT current_setting('app.tenant_id', true)")).scalar_one()
        assert conn.execute(text("SELECT count(*) FROM probe_items")).scalar_one() == 0
    assert pid_after == pid_with_tenant  # misma conexión física reutilizada
    assert leftover in (None, "")


def test_iso3_failed_transaction_does_not_leave_tenant_behind(
    app: Engine, two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    a, _ = two_tenants
    with pytest.raises(RuntimeError), tenant_transaction(app, a) as conn:
        conn.execute(INSERT, {"t": a, "l": "no-debe-persistir"})
        raise RuntimeError("fallo forzado")
    with app.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM probe_items")).scalar_one() == 0
    with tenant_transaction(app, a) as conn:
        labels = set(conn.execute(text("SELECT label FROM probe_items")).scalars())
    assert "no-debe-persistir" not in labels


def test_tenant_transaction_rejects_free_form_strings(app: Engine) -> None:
    with pytest.raises(TypeError), tenant_transaction(app, "1 OR 1=1"):  # type: ignore[arg-type]
        pass


# ---------------------------------------------------------------- T-ISO-5


def test_iso5_catalog_audit_is_clean_for_the_real_schema_and_probe(pg: PgUrls, probe: str) -> None:
    admin = create_engine(pg.admin)
    try:
        with admin.connect() as conn:
            assert audit_tenant_tables(conn) == []
    finally:
        admin.dispose()


@pytest.mark.parametrize(
    ("ddl", "expected"),
    [
        ("CREATE TABLE mut_no_rls (tenant_id uuid NOT NULL)", "RLS no habilitada"),
        (
            "CREATE TABLE mut_not_forced (tenant_id uuid NOT NULL); "
            "ALTER TABLE mut_not_forced ENABLE ROW LEVEL SECURITY; "
            "CREATE POLICY p ON mut_not_forced USING (tenant_id = app_current_tenant()) "
            "WITH CHECK (tenant_id = app_current_tenant())",
            "RLS no forzada",
        ),
        (
            "CREATE TABLE mut_no_policy (tenant_id uuid NOT NULL); "
            "ALTER TABLE mut_no_policy ENABLE ROW LEVEL SECURITY; "
            "ALTER TABLE mut_no_policy FORCE ROW LEVEL SECURITY",
            "sin políticas",
        ),
        (
            "CREATE TABLE mut_open_policy (tenant_id uuid NOT NULL); "
            "ALTER TABLE mut_open_policy ENABLE ROW LEVEL SECURITY; "
            "ALTER TABLE mut_open_policy FORCE ROW LEVEL SECURITY; "
            "CREATE POLICY p ON mut_open_policy USING (true) WITH CHECK (true)",
            "sin app_current_tenant() en USING",
        ),
        ("CREATE TABLE mut_untracked (name text)", "sin tenant_id y no está en la lista"),
        (
            "CREATE TABLE mut_text_tenant (tenant_id text)",
            "tenant_id debe ser uuid NOT NULL",
        ),
    ],
)
def test_iso5_mutation_controls_are_detected(
    pg: PgUrls, probe: str, ddl: str, expected: str
) -> None:
    """Cada tabla mal configurada DEBE hacer fallar la auditoría (si no, la prueba no sirve)."""
    owner = owner_engine(pg.migrator)
    table = ddl.split()[2]
    try:
        with owner.begin() as conn:
            for statement in ddl.split(";"):
                conn.execute(text(statement.strip()))
        admin = create_engine(pg.admin)
        try:
            with admin.connect() as conn:
                violations = audit_tenant_tables(conn)
        finally:
            admin.dispose()
        assert any(table in v and expected in v for v in violations), violations
    finally:
        with owner.begin() as conn:
            conn.execute(text(f"DROP TABLE IF EXISTS {table}"))
        owner.dispose()


def test_iso5_helper_refuses_tables_without_tenant_id(pg: PgUrls, probe: str) -> None:
    owner = owner_engine(pg.migrator)
    try:
        with pytest.raises(DBAPIError), owner.begin() as conn:
            conn.execute(text("CREATE TABLE mut_helper (name text)"))
            conn.execute(text("SELECT mp_enable_tenant_rls('mut_helper')"))
    finally:
        owner.dispose()


# ---------------------------------------------------------------- T-ISO-6


def test_iso6_app_role_attributes_and_membership(pg: PgUrls, probe: str) -> None:
    admin = create_engine(pg.admin)
    try:
        with admin.connect() as conn:
            attrs = conn.execute(
                text(
                    "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, "
                    "rolreplication, rolcanlogin, rolinherit FROM pg_roles "
                    "WHERE rolname IN ('mp_owner','mp_migrator','mp_app') ORDER BY rolname"
                )
            ).all()
            by_name = {r.rolname: r for r in attrs}
            for name in ("mp_owner", "mp_migrator", "mp_app"):
                role = by_name[name]
                assert not (role.rolsuper or role.rolbypassrls or role.rolcreaterole)
                assert not (role.rolcreatedb or role.rolreplication)
            assert by_name["mp_owner"].rolcanlogin is False
            assert by_name["mp_app"].rolcanlogin is True and by_name["mp_app"].rolinherit is False

            # mp_app no es miembro de ningún rol; el migrador solo puede SET ROLE a mp_owner.
            member_of = conn.execute(
                text(
                    "SELECT r.rolname FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid "
                    "JOIN pg_roles u ON u.oid = m.member WHERE u.rolname = 'mp_app'"
                )
            ).all()
            assert member_of == []
            grant = conn.execute(
                text(
                    "SELECT m.inherit_option, m.set_option FROM pg_auth_members m "
                    "JOIN pg_roles r ON r.oid = m.roleid JOIN pg_roles u ON u.oid = m.member "
                    "WHERE r.rolname = 'mp_owner' AND u.rolname = 'mp_migrator'"
                )
            ).one()
            assert grant.inherit_option is False and grant.set_option is True

            # mp_app no es dueño de ningún objeto de esquema.
            owned = conn.execute(
                text(
                    "SELECT count(*) FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner "
                    "WHERE r.rolname = 'mp_app'"
                )
            ).scalar_one()
            assert owned == 0
            tables_not_owned = conn.execute(
                text(
                    "SELECT count(*) FROM pg_tables WHERE schemaname = 'public' "
                    "AND tableowner <> 'mp_owner'"
                )
            ).scalar_one()
            assert tables_not_owned == 0
    finally:
        admin.dispose()


@pytest.mark.parametrize(
    "statement",
    [
        "SET ROLE mp_owner",
        "SET ROLE mp_migrator",
        "SET ROLE pg_read_all_data",
        "CREATE TABLE intruso (id int)",
        "CREATE SCHEMA intruso",
        "CREATE TEMP TABLE intruso (id int)",
        "DROP TABLE probe_items",
        "ALTER TABLE probe_items DISABLE ROW LEVEL SECURITY",
        "ALTER TABLE probe_items NO FORCE ROW LEVEL SECURITY",
        "TRUNCATE probe_items",
        "DROP POLICY tenant_isolation ON probe_items",
        "CREATE POLICY abierta ON probe_items USING (true)",
        "SELECT * FROM alembic_version",
        "SELECT rolpassword FROM pg_authid",
        "CREATE ROLE intruso",
        "DROP FUNCTION app_current_tenant()",
        "SELECT mp_enable_tenant_rls('probe_items')",
    ],
)
def test_iso6_app_role_cannot_escalate_or_change_structure(
    pg: PgUrls, probe: str, statement: str
) -> None:
    engine = app_engine(pg.app)
    try:
        with pytest.raises(DBAPIError) as err, engine.begin() as conn:
            conn.execute(text(statement))
        # Debe ser una denegación de privilegios (42501), no un error de sintaxis u objeto ausente.
        assert _is_rls_denial(err.value), repr(err.value.orig)
    finally:
        engine.dispose()


def test_iso6_app_role_has_only_dml_on_tenant_tables(pg: PgUrls, probe: str) -> None:
    admin = create_engine(pg.admin)
    try:
        with admin.connect() as conn:

            def has(priv: str) -> bool:
                return bool(
                    conn.execute(
                        text("SELECT has_table_privilege('mp_app', 'probe_items', :p)"), {"p": priv}
                    ).scalar_one()
                )

            assert all(has(p) for p in ("SELECT", "INSERT", "UPDATE", "DELETE"))
            assert not any(has(p) for p in ("TRUNCATE", "REFERENCES", "TRIGGER"))
            assert not conn.execute(
                text("SELECT has_table_privilege('mp_app', 'alembic_version', 'SELECT')")
            ).scalar_one()
            assert not conn.execute(
                text("SELECT has_schema_privilege('mp_app', 'public', 'CREATE')")
            ).scalar_one()
            assert not conn.execute(
                text("SELECT has_database_privilege('mp_app', current_database(), 'TEMP')")
            ).scalar_one()
            assert not conn.execute(
                text(
                    "SELECT has_function_privilege('mp_app', 'mp_enable_tenant_rls(regclass)', 'EXECUTE')"
                )
            ).scalar_one()
    finally:
        admin.dispose()
