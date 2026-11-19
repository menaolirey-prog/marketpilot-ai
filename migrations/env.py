"""Entorno de Alembic. La URL proviene de la configuración, nunca de alembic.ini."""

from alembic import context
from sqlalchemy import create_engine, pool

from marketpilot.core.config import Settings

config = context.config
target_metadata = None  # Se asignará el metadata de los modelos en entregas posteriores.


def _database_url() -> str:
    override = config.attributes.get("url")
    if isinstance(override, str):
        return override
    return Settings().database_url.get_secret_value()


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
