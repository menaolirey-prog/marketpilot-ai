"""Fábrica del motor de base de datos. Sin estado global: el motor vive en app.state."""

from sqlalchemy import Engine, create_engine

from marketpilot.core.config import Settings


def create_db_engine(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )
