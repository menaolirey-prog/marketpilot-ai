"""E2.2-b A/B: identidad (issuer, subject) y rol mp_auth. PostgreSQL 17 real, datos sintéticos."""

import inspect
import pathlib
import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

import marketpilot.api as api_package
from marketpilot.core.config import Environment
from marketpilot.db.identity import VerifiedIdentity, identity_transaction, resolve_identity
from marketpilot.db.rls_audit import audit_all
from marketpilot.main import create_app

from .conftest import make_settings
from .e22b import (
    ISSUER_1,
    ISSUER_2,
    Seeder,
    assert_permission_denied,
    message,
    rolled_back,
    sqlstate,
)
from .pg import PgUrls, alembic_config, app_engine

pytestmark = pytest.mark.integration


@pytest.fixture
def admin(pg: PgUrls) -> Iterator[Engine]:
    engine = create_engine(pg.admin)
    yield engine
    engine.dispose()


@pytest.fixture
def auth(pg: PgUrls) -> Iterator[Engine]:
    engine = app_engine(pg.auth, pool_size=1)
    yield engine
    engine.dispose()


@pytest.fixture
def people(seeder: Seeder) -> dict[str, uuid.UUID]:
    """Mismo `sub` bajo dos emisores distintos: son dos personas distintas."""
    t1, t2 = seeder.tenant(), seeder.tenant()
    shared_sub = f"colision-{uuid.uuid4().hex}"
    a = seeder.user(issuer=ISSUER_1, subject=shared_sub, email="misma@example.invalid")
    b = seeder.user(issuer=ISSUER_2, subject=shared_sub, email="misma@example.invalid")
    lone = seeder.user(issuer=ISSUER_1)
    seeder.member(t1, a, "owner")
    seeder.member(t2, a, "viewer")
    seeder.member(t2, b, "owner")
    return {"t1": t1, "t2": t2, "a": a, "b": b, "lone": lone}


def _sub(admin: Engine, user: uuid.UUID) -> str:
    with admin.connect() as conn:
        return str(
            conn.execute(
                text("SELECT idp_subject FROM users WHERE id = :u"), {"u": user}
            ).scalar_one()
        )


# ------------------------------------------------------------------ A: (issuer, subject)
def test_same_subject_under_different_issuers_is_two_identities(
    admin: Engine, people: dict[str, uuid.UUID]
) -> None:
    sub = _sub(admin, people["a"])
    assert sub == _sub(admin, people["b"])
    with admin.connect() as conn:
        n = conn.execute(
            text("SELECT count(*) FROM users WHERE idp_subject = :s"), {"s": sub}
        ).scalar_one()
    assert n == 2  # no colisionan
    with pytest.raises(DBAPIError) as info, admin.begin() as conn:  # mismo par: sí colisiona
        conn.execute(
            text(
                "INSERT INTO users (idp_issuer, idp_subject, email) VALUES (:i, :s, 'x@e.invalid')"
            ),
            {"i": ISSUER_1, "s": sub},
        )
    assert sqlstate(info.value) == "23505"
    assert "users_identity_key" in message(info.value)


def test_email_is_informational_not_an_identifier(
    admin: Engine, people: dict[str, uuid.UUID]
) -> None:
    with admin.connect() as conn:
        n = conn.execute(
            text("SELECT count(*) FROM users WHERE email = 'misma@example.invalid'")
        ).scalar_one()
    assert n == 2  # dos identidades con el mismo correo conviven


@pytest.mark.parametrize(
    ("issuer", "code"),
    [
        ("http://inseguro.example.invalid", "23514"),
        ("https://", "23514"),
        ("https://con espacio.example.invalid", "23514"),
        ("issuer-sin-esquema", "23514"),
        ("https://" + "a" * 600, "23514"),
    ],
)
def test_issuer_format_is_enforced(admin: Engine, issuer: str, code: str) -> None:
    with pytest.raises(DBAPIError) as info, admin.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (idp_issuer, idp_subject, email) VALUES (:i, 's', 'a@e.invalid')"
            ),
            {"i": issuer},
        )
    assert sqlstate(info.value) == code


def test_issuer_is_mandatory_and_subject_has_no_control_characters(admin: Engine) -> None:
    with pytest.raises(DBAPIError) as info, admin.begin() as conn:
        conn.execute(text("INSERT INTO users (idp_subject, email) VALUES ('s', 'a@e.invalid')"))
    assert sqlstate(info.value) == "23502"  # NOT NULL
    with pytest.raises(DBAPIError) as info, admin.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (idp_issuer, idp_subject, email) VALUES (:i, :s, 'a@e.invalid')"
            ),
            {"i": ISSUER_1, "s": "con\nsalto"},
        )
    assert sqlstate(info.value) == "23514"
    with pytest.raises(DBAPIError) as info, admin.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (idp_issuer, idp_subject, email) VALUES (:i, :s, 'a@e.invalid')"
            ),
            {"i": ISSUER_1, "s": "x" * 256},
        )
    assert sqlstate(info.value) == "23514"


def test_verified_identity_validation() -> None:
    VerifiedIdentity(ISSUER_1, "abc")
    for issuer, subject in (
        ("http://x.example", "s"),
        ("https://x y.example", "s"),
        (ISSUER_1, ""),
        (ISSUER_1, "x" * 256),
        (ISSUER_1, "a\x00b"),
    ):
        with pytest.raises(ValueError):
            VerifiedIdentity(issuer, subject)


# ------------------------------------------------------------------ B: mp_auth
def test_resolves_only_the_exact_issuer_and_subject_pair(
    auth: Engine, admin: Engine, people: dict[str, uuid.UUID]
) -> None:
    sub = _sub(admin, people["a"])
    a = resolve_identity(auth, VerifiedIdentity(ISSUER_1, sub))
    b = resolve_identity(auth, VerifiedIdentity(ISSUER_2, sub))
    assert a is not None and b is not None
    assert a.user_id == people["a"] and b.user_id == people["b"]
    assert {(m.tenant_id, m.role) for m in a.memberships} == {
        (people["t1"], "owner"),
        (people["t2"], "viewer"),
    }
    assert {(m.tenant_id, m.role) for m in b.memberships} == {(people["t2"], "owner")}
    assert all(m.tenant_status == "active" for m in a.memberships)
    # Ni el subject con otro emisor, ni el emisor con otro subject, ni nada parecido resuelve.
    assert resolve_identity(auth, VerifiedIdentity("https://issuer-3.example.invalid", sub)) is None
    assert resolve_identity(auth, VerifiedIdentity(ISSUER_1, sub + "x")) is None
    assert resolve_identity(auth, VerifiedIdentity(ISSUER_1, sub.upper())) is None
    # Un usuario sin membresías se resuelve sin tenants.
    lone = resolve_identity(auth, VerifiedIdentity(ISSUER_1, _sub(admin, people["lone"])))
    assert lone is not None and lone.memberships == ()


def test_session_without_identity_gets_no_data(auth: Engine, people: dict[str, uuid.UUID]) -> None:
    for setup in (
        None,  # sin contexto
        {"app.auth_issuer": "", "app.auth_subject": ""},  # vacío
        {"app.auth_issuer": ISSUER_1},  # solo issuer
        {"app.auth_subject": "x"},  # solo subject
    ):
        with auth.begin() as conn:
            for key, value in (setup or {}).items():
                conn.execute(text("SELECT set_config(:k, :v, true)"), {"k": key, "v": value})
            for table in ("users", "memberships", "tenants"):
                n = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                assert n == 0, (setup, table)


def test_auth_role_cannot_borrow_the_app_tenant_context(
    auth: Engine, people: dict[str, uuid.UUID]
) -> None:
    """Fijar app.tenant_id no concede a mp_auth lo que ve mp_app (políticas solo TO mp_app)."""
    with auth.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(people["t1"])})
        for table in ("users", "memberships", "tenants"):
            assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO users (idp_issuer, idp_subject, email) VALUES ('https://a.invalid', 's', 'a@e.invalid')",
        "UPDATE users SET status = 'disabled'",
        "DELETE FROM users",
        "INSERT INTO memberships (tenant_id, user_id, role) VALUES (gen_random_uuid(), gen_random_uuid(), 'owner')",
        "UPDATE memberships SET role = 'owner'",
        "DELETE FROM memberships",
        "UPDATE tenants SET status = 'archived'",
        "DELETE FROM tenants",
        "SELECT * FROM audit_log",
        "INSERT INTO audit_log (tenant_id, actor, action, entity) VALUES (gen_random_uuid(), 'a', 'b', 'c')",
        "TRUNCATE users",
        "SELECT app_current_tenant()",
        "SELECT * FROM alembic_version",
    ],
)
def test_auth_role_is_read_only_and_limited(
    auth: Engine, people: dict[str, uuid.UUID], sql: str
) -> None:
    with pytest.raises(DBAPIError) as info, auth.begin() as conn:
        conn.execute(text(sql))
    assert_permission_denied(info.value)


@pytest.mark.parametrize("role", ["auth", "provisioner"])
def test_trusted_roles_have_no_administrative_power(pg: PgUrls, role: str) -> None:
    engine = app_engine(pg.auth if role == "auth" else pg.provisioner, pool_size=1)
    name = f"mp_{role}"
    try:
        with engine.connect() as conn:
            attrs = conn.execute(
                text(
                    "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication, "
                    "rolinherit FROM pg_roles WHERE rolname = current_user"
                )
            ).one()
            assert not any(attrs)
            assert conn.execute(text("SELECT current_user")).scalar_one() == name
            members = conn.execute(
                text(
                    "SELECT count(*) FROM pg_auth_members m JOIN pg_roles u ON u.oid = m.member "
                    "WHERE u.rolname = current_user"
                )
            ).scalar_one()
            assert members == 0
            assert not conn.execute(
                text("SELECT has_schema_privilege(current_user, 'public', 'CREATE')")
            ).scalar_one()
            assert not conn.execute(
                text("SELECT has_database_privilege(current_user, current_database(), 'TEMP')")
            ).scalar_one()
        for target in (
            "mp_owner",
            "mp_migrator",
            "mp_app",
            "postgres",
            "mp_auth",
            "mp_provisioner",
        ):
            if target == name:
                continue
            with pytest.raises(DBAPIError) as info, engine.begin() as conn:
                conn.execute(text(f"SET ROLE {target}"))
            assert sqlstate(info.value) in ("42501", "22023"), message(info.value)
        for ddl in ("CREATE TABLE evil (i int)", "CREATE ROLE evil", "ALTER ROLE mp_app SUPERUSER"):
            with pytest.raises(DBAPIError) as info, engine.begin() as conn:
                conn.execute(text(ddl))
            assert sqlstate(info.value) == "42501", ddl
    finally:
        engine.dispose()


def test_connection_reuse_does_not_keep_the_identity(
    auth: Engine, admin: Engine, people: dict[str, uuid.UUID]
) -> None:
    """Pool de 1 conexión física: la identidad de una transacción no sobrevive a la siguiente."""
    sub = _sub(admin, people["a"])
    pids = set()
    for _ in range(10):
        with identity_transaction(auth, VerifiedIdentity(ISSUER_1, sub)) as conn:
            pids.add(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
            assert conn.execute(text("SELECT count(*) FROM users")).scalar_one() == 1
        with auth.begin() as conn:  # siguiente transacción, misma conexión, sin identidad
            pids.add(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
            assert conn.execute(text("SELECT count(*) FROM users")).scalar_one() == 0
            assert conn.execute(
                text("SELECT current_setting('app.auth_subject', true)")
            ).scalar_one() in (
                None,
                "",
            )
    assert len(pids) == 1
    # También tras un error dentro de la transacción con identidad.
    with pytest.raises(RuntimeError), identity_transaction(auth, VerifiedIdentity(ISSUER_1, sub)):
        raise RuntimeError("fallo")
    with auth.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM users")).scalar_one() == 0


def test_control_session_level_identity_would_leak(
    auth: Engine, admin: Engine, people: dict[str, uuid.UUID]
) -> None:
    """Mutación de control: fijar la identidad a nivel de sesión (sin LOCAL) SÍ filtra, y se detecta."""
    sub = _sub(admin, people["a"])
    try:
        with auth.begin() as conn:
            conn.execute(
                text(
                    "SELECT set_config('app.auth_issuer', :i, false), set_config('app.auth_subject', :s, false)"
                ),
                {"i": ISSUER_1, "s": sub},
            )
        with auth.begin() as conn:
            leaked = conn.execute(text("SELECT count(*) FROM users")).scalar_one()
        assert leaked == 1  # la comprobación de arriba (== 0) habría fallado
    finally:
        with auth.begin() as conn:
            conn.execute(
                text(
                    "SELECT set_config('app.auth_issuer', '', false), set_config('app.auth_subject', '', false)"
                )
            )


def test_identity_transaction_only_accepts_verified_identity(auth: Engine) -> None:
    with pytest.raises(TypeError), identity_transaction(auth, ("https://x.invalid", "s")):  # type: ignore[arg-type]
        pass


def test_http_surface_never_builds_a_verified_identity_from_client_input(pg: PgUrls) -> None:
    app = create_app(make_settings(Environment.TEST, pg.app))
    spec = app.openapi()
    names = {
        p["name"].lower()
        for path in spec["paths"].values()
        for op in path.values()
        for p in op.get("parameters", [])
    }
    # Ningún parámetro (consulta, cabecera, ruta) puede aportar la identidad.
    assert not names & {"issuer", "subject", "sub", "iss", "idp_issuer", "idp_subject", "claims"}
    # Solo el verificador de tokens construye VerifiedIdentity.
    src_dir = pathlib.Path(inspect.getfile(api_package)).parent.parent
    for source in src_dir.rglob("*.py"):
        if source.name in ("tokens.py", "identity.py"):
            continue
        assert "VerifiedIdentity(" not in source.read_text(encoding="utf-8"), source
    with TestClient(app) as client:
        for path in ("/auth", "/identity", "/login", "/users/me"):
            assert (
                client.get(path, headers={"X-Issuer": ISSUER_1, "X-Subject": "s"}).status_code
                == 404
            )
        # Sin proveedor configurado, las rutas protegidas no aceptan nada.
        assert (
            client.get("/v1/me", headers={"X-Issuer": ISSUER_1, "X-Subject": "s"}).status_code
            == 503
        )


def test_ready_rejects_trusted_role_credentials(pg: PgUrls) -> None:
    for url in (pg.auth, pg.provisioner):
        with TestClient(create_app(make_settings(Environment.TEST, url))) as client:
            response = client.get("/ready")
        assert response.status_code == 503


# ------------------------------------------------------------------ migración 0004
def test_migration_0004_refuses_to_run_with_existing_users(empty_db: PgUrls) -> None:
    from marketpilot.db.bootstrap import bootstrap_roles

    bootstrap_roles(*empty_db.bootstrap_args(), [empty_db.database])
    cfg = alembic_config(empty_db.migrator)
    command.upgrade(cfg, "0003_tenants_memberships")
    admin = create_engine(empty_db.admin)
    try:
        with admin.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (idp_subject, email) VALUES ('legacy', 'l@example.invalid')"
                )
            )
        with pytest.raises(Exception, match="users no está vacía"):
            command.upgrade(cfg, "head")
        with admin.connect() as conn:  # DDL transaccional: nada quedó a medias
            version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            cols = conn.execute(
                text(
                    "SELECT count(*) FROM information_schema.columns "
                    "WHERE table_name = 'users' AND column_name = 'idp_issuer'"
                )
            ).scalar_one()
            assert (version, cols) == ("0003_tenants_memberships", 0)
    finally:
        admin.dispose()


def test_migration_from_e22a_state_and_back(empty_db: PgUrls) -> None:
    from marketpilot.db.bootstrap import bootstrap_roles

    bootstrap_roles(*empty_db.bootstrap_args(), [empty_db.database])
    cfg = alembic_config(empty_db.migrator)
    command.upgrade(cfg, "0003_tenants_memberships")
    command.upgrade(cfg, "head")
    admin = create_engine(empty_db.admin)
    try:
        with admin.connect() as conn:
            assert audit_all(conn) == []
        command.downgrade(cfg, "0003_tenants_memberships")
        with admin.connect() as conn:
            gone = conn.execute(
                text(
                    "SELECT count(*) FROM pg_proc WHERE proname IN "
                    "('app_auth_issuer','app_auth_subject','memberships_guard_last_owner')"
                )
            ).scalar_one()
            col = conn.execute(
                text(
                    "SELECT count(*) FROM information_schema.columns "
                    "WHERE table_name = 'users' AND column_name = 'idp_issuer'"
                )
            ).scalar_one()
            trusted = conn.execute(
                text(
                    "SELECT count(*) FROM pg_policy WHERE polroles::oid[] && "
                    "ARRAY(SELECT oid FROM pg_roles WHERE rolname IN ('mp_auth','mp_provisioner'))"
                )
            ).scalar_one()
        assert (gone, col, trusted) == (0, 0, 0)
        command.upgrade(cfg, "head")  # reproducible
        with admin.connect() as conn:
            assert audit_all(conn) == []
    finally:
        admin.dispose()


# ------------------------------------------------------------------ mutaciones de control de la auditoría
_MUTATIONS: list[tuple[str, str]] = [
    ("GRANT INSERT ON users TO mp_auth", "users: mp_auth tiene"),
    ("GRANT SELECT ON audit_log TO mp_auth", "audit_log: mp_auth tiene"),
    ("GRANT SELECT ON users TO mp_provisioner", "users: mp_provisioner tiene"),
    ("GRANT UPDATE ON tenants TO mp_provisioner", "tenants: mp_provisioner tiene"),
    ("GRANT SELECT ON alembic_version TO mp_auth", "alembic_version: mp_auth tiene"),
    ("GRANT SELECT (email) ON users TO mp_provisioner", "mp_provisioner tiene SELECT por columna"),
    (
        "CREATE POLICY mut ON users FOR SELECT TO mp_auth USING (true)",
        "users: políticas de mp_auth ['r'",
    ),
    (
        "CREATE POLICY mut ON users FOR UPDATE TO mp_provisioner USING (true)",
        "users: políticas de mp_provisioner",
    ),
    (
        "DROP POLICY users_auth_select ON users",
        "users: políticas de mp_auth [], se esperaban ['r']",
    ),
    ("DROP POLICY audit_log_prov_insert ON audit_log", "audit_log: políticas de mp_provisioner"),
    (
        "CREATE POLICY mut ON users FOR SELECT TO mp_auth, mp_app USING (true)",
        "users: política mezcla roles",
    ),
    (
        "ALTER POLICY users_select ON users TO PUBLIC",
        "users: política de aislamiento no restringida a mp_app",
    ),
    (
        "ALTER POLICY memberships_select ON memberships TO PUBLIC",
        "memberships: política de aislamiento no restringida",
    ),
    (
        "GRANT EXECUTE ON FUNCTION app_current_tenant() TO mp_auth",
        "app_current_tenant: mp_auth puede ejecutarla",
    ),
    (
        "REVOKE EXECUTE ON FUNCTION app_auth_issuer() FROM mp_auth",
        "app_auth_issuer: mp_auth no puede ejecutarla",
    ),
    (
        "CREATE FUNCTION evil_auth() RETURNS text LANGUAGE sql SECURITY DEFINER "
        "AS $$ SELECT current_setting('app.auth_subject', true) $$",
        "evil_auth: es SECURITY DEFINER",
    ),
    (
        "CREATE FUNCTION evil_auth() RETURNS text LANGUAGE sql "
        "AS $$ SELECT set_config('app.auth_subject', 'x', false) $$",
        "evil_auth: referencia app.auth_*",
    ),
]


@pytest.mark.parametrize(("ddl", "expected"), _MUTATIONS)
def test_audit_detects_unsafe_trusted_role_configuration(
    admin: Engine, ddl: str, expected: str
) -> None:
    with rolled_back(admin) as conn:
        conn.execute(text(ddl))
        violations = audit_all(conn)
    assert any(expected in v for v in violations), violations


def test_audit_is_clean_for_the_real_schema(admin: Engine) -> None:
    with admin.connect() as conn:
        assert audit_all(conn) == []
