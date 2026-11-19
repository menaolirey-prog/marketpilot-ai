"""Entorno de Alembic.

Corre con la credencial del rol migrador (MARKETPILOT_MIGRATION_DATABASE_URL) y asume mp_owner
en la sesión, de modo que todo objeto creado pertenezca a mp_owner y reciba los privilegios por
defecto definidos por el bootstrap. La API nunca recibe esta credencial.
"""

from alembic import context
from sqlalchemy import create_engine, pool

from marketpilot.core.config import MigrationSettings
from marketpilot.db.roles import OWNER_ROLE

config = context.config
target_metadata = None  # Se asignará el metadata de los modelos en entregas posteriores.


def _database_url() -> str:
    override = config.attributes.get("url")
    if isinstance(override, str):
        return override
    return MigrationSettings().migration_database_url.get_secret_value()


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
    engine = create_engine(
        _database_url(),
        poolclass=pool.NullPool,
        connect_args={"options": f"-c role={OWNER_ROLE}"},
    )
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
