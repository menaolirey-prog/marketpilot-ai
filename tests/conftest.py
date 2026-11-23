import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text

from marketpilot.core.config import Environment, Settings
from marketpilot.db.bootstrap import bootstrap_roles
from marketpilot.main import create_app

from .e22b import seeder  # noqa: F401  (fixture compartida)
from .pg import PgUrls, alembic_config, load_pg_urls, owner_engine, require_test_database_name

# URL sintáctica válida que apunta a un puerto cerrado: sirve para pruebas sin base de datos.
UNREACHABLE_URL = "postgresql+psycopg://user:not-a-real-secret@127.0.0.1:1/none"


def make_settings(env: Environment = Environment.TEST, url: str = UNREACHABLE_URL) -> Settings:
    # _env_file=None evita que un .env local contamine las pruebas.
    return Settings(_env_file=None, env=env, database_url=url)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(make_settings())) as c:
        yield c


@pytest.fixture(scope="session")
def pg() -> PgUrls:
    """Base de pruebas real con roles creados por el bootstrap y migraciones aplicadas."""
    urls = load_pg_urls()
    bootstrap_roles(*urls.bootstrap_args(), [urls.database])
    command.upgrade(alembic_config(urls.migrator), "head")
    return urls


@pytest.fixture(scope="module")
def probe(pg: PgUrls) -> Iterator[str]:
    """Tabla multiempresa SOLO de prueba (no es parte del esquema de negocio)."""
    engine: Engine = owner_engine(pg.migrator)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS probe_items"))
        conn.execute(
            text(
                "CREATE TABLE probe_items (id bigserial PRIMARY KEY, "
                "tenant_id uuid NOT NULL, label text NOT NULL)"
            )
        )
        conn.execute(text("SELECT mp_enable_tenant_rls('probe_items')"))
    try:
        yield "probe_items"
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS probe_items"))
        engine.dispose()


@pytest.fixture
def empty_db(pg: PgUrls) -> Iterator[PgUrls]:
    """Base vacía (despliegue nuevo): primero bootstrap y después migraciones."""
    name = f"{pg.database}_fresh_tmp_test"
    require_test_database_name(name)
    admin = create_engine(pg.admin, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield pg.with_database(name)
    finally:
        with admin.connect() as conn:
            conn.execute(
                text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :n"),
                {"n": name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        admin.dispose()


ISSUER_A = "https://issuer-a.example.invalid"
ISSUER_B = "https://issuer-b.example.invalid"


@dataclass(frozen=True)
class World:
    """Datos sintéticos controlados (cargados por el superusuario de pruebas, no por mp_app)."""

    tenant_a: uuid.UUID
    tenant_b: uuid.UUID
    owner_a: uuid.UUID  # owner de A
    viewer_a: uuid.UUID  # viewer de A
    admin_b: uuid.UUID  # admin de B
    shared: uuid.UUID  # editor en A y viewer en B
    orphan: uuid.UUID  # sin membresías
    audit_a: int = 2
    audit_b: int = 1


def _hex() -> str:
    return uuid.uuid4().hex[:12]


@pytest.fixture
def world(pg: PgUrls) -> Iterator[World]:
    """Dos tenants sintéticos con usuarios y filas de auditoría; se limpia al terminar.

    Cada prueba obtiene identificadores propios (uuid aleatorios): no depende del orden.
    """
    w = World(
        tenant_a=uuid.uuid4(),
        tenant_b=uuid.uuid4(),
        owner_a=uuid.uuid4(),
        viewer_a=uuid.uuid4(),
        admin_b=uuid.uuid4(),
        shared=uuid.uuid4(),
        orphan=uuid.uuid4(),
    )
    admin = create_engine(pg.admin)
    with admin.begin() as conn:
        for tid, label in ((w.tenant_a, "a"), (w.tenant_b, "b")):
            conn.execute(
                text("INSERT INTO tenants (id, name, slug) VALUES (:i, :n, :s)"),
                {"i": tid, "n": f"Empresa sintética {label}", "s": f"t-{label}-{_hex()}"},
            )
        for uid, label in (
            (w.owner_a, "owner-a"),
            (w.viewer_a, "viewer-a"),
            (w.admin_b, "admin-b"),
            (w.shared, "shared"),
            (w.orphan, "orphan"),
        ):
            conn.execute(
                text(
                    "INSERT INTO users (id, idp_issuer, idp_subject, email) VALUES (:i, :iss, :s, :e)"
                ),
                {
                    "i": uid,
                    "iss": ISSUER_A,
                    "s": f"synthetic|{uid}",
                    "e": f"{label}-{_hex()}@example.invalid",
                },
            )
        for tid, uid, role in (
            (w.tenant_a, w.owner_a, "owner"),
            (w.tenant_a, w.viewer_a, "viewer"),
            (w.tenant_a, w.shared, "editor"),
            (w.tenant_b, w.admin_b, "admin"),
            (w.tenant_b, w.shared, "viewer"),
        ):
            conn.execute(
                text("INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, :r)"),
                {"t": tid, "u": uid, "r": role},
            )
        for tid, count in ((w.tenant_a, w.audit_a), (w.tenant_b, w.audit_b)):
            for n in range(count):
                conn.execute(
                    text(
                        "INSERT INTO audit_log (tenant_id, actor, action, entity) "
                        "VALUES (:t, 'system', :a, 'seed')"
                    ),
                    {"t": tid, "a": f"seed.{n}"},
                )
    try:
        yield w
    finally:
        tenants = [w.tenant_a, w.tenant_b]
        users = [w.owner_a, w.viewer_a, w.admin_b, w.shared, w.orphan]
        with admin.begin() as conn:
            # audit_log es de solo anexado: la limpieza de datos sintéticos desactiva triggers
            # (solo posible para un superusuario) en esta transacción.
            conn.execute(text("SET LOCAL session_replication_role = replica"))
            conn.execute(text("DELETE FROM audit_log WHERE tenant_id = ANY(:t)"), {"t": tenants})
            conn.execute(text("DELETE FROM memberships WHERE tenant_id = ANY(:t)"), {"t": tenants})
            conn.execute(text("DELETE FROM users WHERE id = ANY(:u)"), {"u": users})
            conn.execute(text("DELETE FROM tenants WHERE id = ANY(:t)"), {"t": tenants})
        admin.dispose()
