from collections.abc import Iterator

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from marketpilot.core.config import Environment, Settings
from marketpilot.db.bootstrap import bootstrap_roles
from marketpilot.main import create_app

from .pg import PgUrls, alembic_config, load_pg_urls, owner_engine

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
    bootstrap_roles(urls.admin, urls.app_password, urls.migrator_password, [urls.database])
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
