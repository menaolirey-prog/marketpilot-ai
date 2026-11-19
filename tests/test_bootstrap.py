"""Bootstrap de roles: validaciones puras y comportamiento sobre bases ya inicializadas."""

from collections.abc import Iterator

import psycopg
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from marketpilot.db.bootstrap import bootstrap_roles

from .pg import PgUrls, require_test_database_name

GOOD_A = "a" * 24
GOOD_B = "b" * 24
URL = "postgresql+psycopg://admin:x@127.0.0.1:1/some_test"


@pytest.mark.parametrize(
    ("app_pw", "migrator_pw"),
    [
        ("short", GOOD_B),
        (GOOD_A, "short"),
        ("REPLACE_ME" + "x" * 20, GOOD_B),
        ("my-password-" + "x" * 20, GOOD_B),
        (GOOD_A, GOOD_A),
    ],
)
def test_bootstrap_rejects_weak_or_reused_passwords(app_pw: str, migrator_pw: str) -> None:
    with pytest.raises(ValueError):
        bootstrap_roles(URL, app_pw, migrator_pw)


@pytest.mark.integration
def test_bootstrap_is_idempotent(pg: PgUrls) -> None:
    for _ in range(2):
        bootstrap_roles(pg.admin, pg.app_password, pg.migrator_password, [pg.database])
    admin = create_engine(pg.admin)
    try:
        with admin.connect() as conn:
            count = conn.execute(
                text(
                    "SELECT count(*) FROM pg_roles WHERE rolname IN ('mp_owner','mp_migrator','mp_app')"
                )
            ).scalar_one()
        assert count == 3
    finally:
        admin.dispose()


@pytest.fixture
def legacy_db(pg: PgUrls) -> Iterator[PgUrls]:
    """Base temporal que imita un volumen ya inicializado por E1: objetos del superusuario."""
    name = f"{pg.database}_legacy_tmp_test"
    require_test_database_name(name)
    admin = create_engine(pg.admin, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    legacy = pg.with_database(name)
    legacy_admin = create_engine(legacy.admin)
    with legacy_admin.begin() as conn:
        conn.execute(text("CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)"))
        conn.execute(text("INSERT INTO alembic_version VALUES ('0001_baseline')"))
        conn.execute(text("CREATE TABLE legacy_items (id serial PRIMARY KEY, note text)"))
        conn.execute(text("CREATE FUNCTION legacy_fn() RETURNS int LANGUAGE sql AS 'SELECT 1'"))
        # Antes de bootstrap, PUBLIC puede hacerlo casi todo (valores por defecto de PG).
    legacy_admin.dispose()
    try:
        yield legacy
    finally:
        with admin.connect() as conn:
            conn.execute(
                text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :n"),
                {"n": name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        admin.dispose()


@pytest.mark.integration
def test_bootstrap_adopts_an_already_initialized_database(legacy_db: PgUrls) -> None:
    bootstrap_roles(
        legacy_db.admin, legacy_db.app_password, legacy_db.migrator_password, [legacy_db.database]
    )
    admin = create_engine(legacy_db.admin)
    try:
        with admin.connect() as conn:
            owners = {
                r.relname: r.owner
                for r in conn.execute(
                    text(
                        "SELECT c.relname, pg_get_userbyid(c.relowner) AS owner FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relkind IN ('r','S')"
                    )
                )
            }
            assert set(owners.values()) == {"mp_owner"}, owners
            fn_owner = conn.execute(
                text("SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE proname = 'legacy_fn'")
            ).scalar_one()
            assert fn_owner == "mp_owner"
            assert not conn.execute(
                text("SELECT has_table_privilege('mp_app', 'alembic_version', 'SELECT')")
            ).scalar_one()
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "0001_baseline"
            )  # los datos existentes se conservan
    finally:
        admin.dispose()

    # mp_app se conecta, ve la tabla heredada solo con los privilegios mínimos, y nada más.
    url = make_url(legacy_db.app)
    with psycopg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False)
    ) as conn:
        conn.execute("SELECT 1")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE TABLE x (i int)")
