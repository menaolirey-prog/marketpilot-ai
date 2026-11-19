"""Pruebas de integración con PostgreSQL real. Se omiten si no hay MARKETPILOT_TEST_DATABASE_URL."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from marketpilot.core.config import Environment
from marketpilot.main import create_app

from .conftest import make_settings

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[1]


def _require_test_database(url: str) -> None:
    """Salvaguarda: las pruebas que revierten migraciones solo corren en BD *_test."""
    name = make_url(url).database or ""
    if not name.endswith("_test"):
        pytest.fail(f"Por seguridad, la BD de pruebas debe terminar en '_test' (actual: {name!r})")


def _alembic_config(url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.attributes["url"] = url
    return cfg


def test_connection_and_ready_endpoint(test_database_url: str) -> None:
    engine = create_engine(test_database_url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT 1")).scalar_one() == 1
    finally:
        engine.dispose()

    settings = make_settings(env=Environment.TEST, url=test_database_url)
    with TestClient(create_app(settings)) as client:
        response = client.get("/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_migrations_upgrade_and_downgrade(test_database_url: str) -> None:
    _require_test_database(test_database_url)
    cfg = _alembic_config(test_database_url)
    engine = create_engine(test_database_url)
    try:
        command.downgrade(cfg, "base")
        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert version == "0001_baseline"

        command.downgrade(cfg, "base")
        assert "alembic_version" in inspect(engine).get_table_names()
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM alembic_version")).scalar_one() == 0

        command.upgrade(cfg, "head")  # re-aplicable tras revertir
    finally:
        engine.dispose()
