"""Pruebas de integración con PostgreSQL real. Se omiten sin MARKETPILOT_TEST_ADMIN_DATABASE_URL."""

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from marketpilot.core.config import Environment
from marketpilot.main import create_app

from .conftest import make_settings
from .pg import PgUrls, alembic_config, app_engine

pytestmark = pytest.mark.integration


def test_app_role_connects_and_ready_is_200(pg: PgUrls) -> None:
    engine = app_engine(pg.app)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT 1")).scalar_one() == 1
            assert conn.execute(text("SELECT current_user")).scalar_one() == "mp_app"
    finally:
        engine.dispose()

    with TestClient(create_app(make_settings(Environment.TEST, pg.app))) as client:
        response = client.get("/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


@pytest.mark.parametrize("which", ["admin", "migrator"])
def test_ready_rejects_privileged_or_migrator_credentials(pg: PgUrls, which: str) -> None:
    """La API se declara no lista si corre con un rol que puede saltarse RLS o asumir al dueño."""
    url = pg.admin if which == "admin" else pg.migrator
    with TestClient(create_app(make_settings(Environment.TEST, url))) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


def test_migrations_upgrade_downgrade_and_reproducible(pg: PgUrls) -> None:
    cfg = alembic_config(pg.migrator)
    admin = create_engine(pg.admin)
    try:
        command.downgrade(cfg, "base")
        with admin.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM alembic_version")).scalar_one() == 0
            assert (
                conn.execute(
                    text("SELECT count(*) FROM pg_proc WHERE proname = 'app_current_tenant'")
                ).scalar_one()
                == 0
            )

        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")  # repetir no falla ni cambia nada
        with admin.connect() as conn:
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "0006_business_knowledge_base"
            )
            owners = conn.execute(
                text(
                    "SELECT proname, pg_get_userbyid(proowner) FROM pg_proc "
                    "WHERE proname IN ('app_current_tenant', 'mp_enable_tenant_rls') ORDER BY 1"
                )
            ).all()
            assert [tuple(r) for r in owners] == [
                ("app_current_tenant", "mp_owner"),
                ("mp_enable_tenant_rls", "mp_owner"),
            ]
            assert (
                conn.execute(
                    text(
                        "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = 'alembic_version'"
                    )
                ).scalar_one()
                == "mp_owner"
            )
    finally:
        admin.dispose()
