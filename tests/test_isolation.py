"""Regresión: las pruebas nunca pueden tocar el entorno operativo (roles, contraseñas, datos)."""

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from .pg import PgUrls, foreign_databases, require_isolated_cluster


def test_a_cluster_with_any_non_test_database_is_refused() -> None:
    assert foreign_databases(["postgres", "marketpilot_test", "x_fresh_tmp_test"]) == []
    assert foreign_databases(["postgres", "marketpilot_test", "marketpilot_dev"]) == [
        "marketpilot_dev"
    ]
    assert foreign_databases(["produccion", "marketpilot"]) == ["marketpilot", "produccion"]


def test_the_guard_runs_before_any_role_is_touched(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests import pg

    calls: list[str] = []
    monkeypatch.setenv(pg.ADMIN_ENV, "postgresql+psycopg://u:p@127.0.0.1:1/x_test")
    for name in (pg.APP_PW_ENV, pg.MIGRATOR_PW_ENV, pg.AUTH_PW_ENV, pg.PROVISIONER_PW_ENV):
        monkeypatch.setenv(name, "ephemeral")
    monkeypatch.setattr(pg, "require_isolated_cluster", lambda url: calls.append(url))
    pg.load_pg_urls()
    assert calls == ["postgresql+psycopg://u:p@127.0.0.1:1/x_test"]


@pytest.mark.integration
def test_integration_tests_run_on_a_dedicated_instance(pg: PgUrls) -> None:
    require_isolated_cluster(pg.admin)  # does not exit
    engine = create_engine(pg.admin, poolclass=NullPool)
    with engine.connect() as conn:
        names = list(
            conn.execute(text("SELECT datname FROM pg_database WHERE NOT datistemplate")).scalars()
        )
    engine.dispose()
    assert foreign_databases(names) == []
