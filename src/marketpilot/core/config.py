"""Configuración de la aplicación, leída solo de variables de entorno (prefijo MARKETPILOT_).

No hay valores por defecto con credenciales: la URL de base de datos es obligatoria.
"""

from enum import StrEnum

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER = "REPLACE_ME"
_DB_SCHEME = "postgresql+psycopg://"


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MARKETPILOT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Environment = Environment.DEVELOPMENT
    database_url: SecretStr

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if not raw.startswith(_DB_SCHEME):
            raise ValueError(f"database_url debe empezar por {_DB_SCHEME}")
        if _PLACEHOLDER in raw:
            raise ValueError("database_url contiene el marcador de posición; defina credenciales")
        return value

    @property
    def docs_enabled(self) -> bool:
        """La documentación interactiva de la API solo se expone fuera de producción."""
        return self.env is not Environment.PRODUCTION


class MigrationSettings(BaseSettings):
    """Credencial del rol migrador. Solo la usa Alembic; la API nunca la recibe."""

    model_config = SettingsConfigDict(
        env_prefix="MARKETPILOT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    migration_database_url: SecretStr

    @field_validator("migration_database_url")
    @classmethod
    def _validate_url(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if not raw.startswith(_DB_SCHEME):
            raise ValueError(f"migration_database_url debe empezar por {_DB_SCHEME}")
        if _PLACEHOLDER in raw:
            raise ValueError("migration_database_url contiene el marcador de posición")
        return value
