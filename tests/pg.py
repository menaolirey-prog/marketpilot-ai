"""Utilidades para pruebas con PostgreSQL real (sin mocks de RLS)."""

import os
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from marketpilot.db.roles import OWNER_ROLE

ROOT = Path(__file__).resolve().parents[1]
ADMIN_ENV = "MARKETPILOT_TEST_ADMIN_DATABASE_URL"
APP_PW_ENV = "MP_APP_PASSWORD"
MIGRATOR_PW_ENV = "MP_MIGRATOR_PASSWORD"
AUTH_PW_ENV = "MP_AUTH_PASSWORD"
PROVISIONER_PW_ENV = "MP_PROVISIONER_PASSWORD"


@dataclass(frozen=True)
class PgUrls:
    admin: str
    app: str
    migrator: str
    database: str
    app_password: str
    migrator_password: str
    auth: str
    provisioner: str
    auth_password: str
    provisioner_password: str

    def with_database(self, database: str) -> "PgUrls":
        def swap(url: str) -> str:
            return make_url(url).set(database=database).render_as_string(hide_password=False)

        return PgUrls(
            swap(self.admin),
            swap(self.app),
            swap(self.migrator),
            database,
            self.app_password,
            self.migrator_password,
            swap(self.auth),
            swap(self.provisioner),
            self.auth_password,
            self.provisioner_password,
        )

    def bootstrap_args(self) -> tuple[str, str, str, str, str]:
        return (
            self.admin,
            self.app_password,
            self.migrator_password,
            self.auth_password,
            self.provisioner_password,
        )


def require_test_database_name(name: str | None) -> None:
    """Salvaguarda: pruebas destructivas solo contra bases cuyo nombre termina en _test."""
    if not (name or "").endswith("_test"):
        pytest.fail(f"La base de datos de pruebas debe terminar en '_test' (actual: {name!r})")


SYSTEM_DATABASES = frozenset({"postgres"})


def foreign_databases(names: list[str]) -> list[str]:
    """Bases que NO son de pruebas. Una instancia con alguna de ellas es un entorno operativo."""
    return sorted(n for n in names if n not in SYSTEM_DATABASES and not n.endswith("_test"))


def require_isolated_cluster(admin_url: str) -> None:
    """Salvaguarda de aislamiento: las pruebas crean y reconfiguran roles, que en PostgreSQL son
    COMUNES a toda la instancia (contraseñas, LOGIN, permisos). Por eso solo se ejecutan en una
    instancia dedicada a pruebas: si contiene cualquier otra base (p. ej. la operativa
    marketpilot_dev), se abortan antes de tocar nada."""
    engine = create_engine(admin_url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            names = list(
                conn.execute(
                    text("SELECT datname FROM pg_database WHERE NOT datistemplate")
                ).scalars()
            )
    finally:
        engine.dispose()
    foreign = foreign_databases(names)
    if foreign:
        pytest.exit(
            "Instancia PostgreSQL NO aislada: contiene bases que no son de pruebas "
            f"({', '.join(foreign)}). Usa la instancia de pruebas separada (scripts/test-db.sh).",
            returncode=3,
        )


def load_pg_urls() -> PgUrls:
    admin = os.environ.get(ADMIN_ENV)
    app_pw = os.environ.get(APP_PW_ENV)
    migrator_pw = os.environ.get(MIGRATOR_PW_ENV)
    auth_pw = os.environ.get(AUTH_PW_ENV)
    prov_pw = os.environ.get(PROVISIONER_PW_ENV)
    if not (admin and app_pw and migrator_pw and auth_pw and prov_pw):
        pytest.skip(
            f"Requiere {ADMIN_ENV}, {APP_PW_ENV}, {MIGRATOR_PW_ENV}, {AUTH_PW_ENV} y {PROVISIONER_PW_ENV}"
        )
    url = make_url(admin)
    require_test_database_name(url.database)
    require_isolated_cluster(admin)

    def build(user: str, password: str) -> str:
        return url.set(username=user, password=password).render_as_string(hide_password=False)

    return PgUrls(
        admin=admin,
        app=build("mp_app", app_pw),
        migrator=build("mp_migrator", migrator_pw),
        database=str(url.database),
        app_password=app_pw,
        migrator_password=migrator_pw,
        auth=build("mp_auth", auth_pw),
        provisioner=build("mp_provisioner", prov_pw),
        auth_password=auth_pw,
        provisioner_password=prov_pw,
    )


def alembic_config(migrator_url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.attributes["url"] = migrator_url
    return cfg


def owner_engine(migrator_url: str) -> Engine:
    """Motor del migrador con SET ROLE mp_owner (así crea objetos el migrador real)."""
    return create_engine(
        migrator_url, poolclass=NullPool, connect_args={"options": f"-c role={OWNER_ROLE}"}
    )


def app_engine(app_url: str, *, pool_size: int = 2) -> Engine:
    """Motor de la aplicación con pool pequeño para forzar la reutilización de conexiones."""
    return create_engine(
        app_url, pool_size=pool_size, max_overflow=0, pool_timeout=30, pool_pre_ping=False
    )


def new_tenant() -> uuid.UUID:
    return uuid.uuid4()
