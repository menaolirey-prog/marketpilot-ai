"""Configuración de la aplicación, leída solo de variables de entorno (prefijo MARKETPILOT_).

No hay valores por defecto con credenciales: la URL de base de datos es obligatoria.
"""

from enum import StrEnum
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER = "REPLACE_ME"
_DB_SCHEME = "postgresql+psycopg://"


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _check_url(label: str, value: str, *, allow_loopback_http: bool) -> None:
    parsed = urlparse(value)
    if not parsed.hostname or any(ch.isspace() for ch in value):
        raise ValueError(f"{label} no es una URL válida")
    if parsed.scheme == "https":
        return
    if allow_loopback_http and parsed.scheme == "http" and parsed.hostname in _LOOPBACK_HOSTS:
        return
    raise ValueError(f"{label} debe usar https")


class OidcIssuer(BaseModel):
    """Un emisor OIDC permitido. Independiente del proveedor: solo cadenas exactas y URLs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    issuer: str = Field(min_length=9, max_length=512)
    audience: str = Field(min_length=1, max_length=256)
    jwks_uri: str = Field(min_length=9, max_length=1024)
    # Datos PÚBLICOS para el flujo Authorization Code + PKCE del frontend (cliente público).
    client_id: str | None = Field(default=None, max_length=256)
    authorization_endpoint: str | None = Field(default=None, max_length=1024)
    token_endpoint: str | None = Field(default=None, max_length=1024)
    scope: str = Field(default="openid profile email", max_length=256)

    @property
    def frontend_ready(self) -> bool:
        return bool(self.client_id and self.authorization_endpoint and self.token_endpoint)


class ProviderPolicy(BaseModel):
    """Política del OPERADOR para un proveedor real. Los límites del nivel gratuito son configuración
    verificable (fuente y fecha en `verified_source`), nunca constantes del código. Sin
    `free_tier_confirmed` el servicio no llama al proveedor."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = False
    free_tier_confirmed: bool = False
    verified_source: str | None = Field(default=None, max_length=500)
    api_key_env: Literal["GROQ_API_KEY", "GEMINI_API_KEY"]
    default_model: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")
    requests_per_minute: int | None = Field(default=None, ge=1)
    requests_per_day: int | None = Field(default=None, ge=1)
    tokens_per_minute: int | None = Field(default=None, ge=1)
    tokens_per_day: int | None = Field(default=None, ge=1)
    max_concurrency: int = Field(default=2, ge=1, le=16)
    circuit_failures: int = Field(default=5, ge=1, le=100)
    circuit_cooldown_seconds: int = Field(default=60, ge=1, le=3600)
    max_backoff_seconds: float = Field(default=8.0, ge=0, le=60)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MARKETPILOT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Environment = Environment.DEVELOPMENT
    database_url: SecretStr
    # Credencial del rol mp_auth (componente de confianza de la capa de autenticación).
    auth_database_url: SecretStr | None = None
    # Rol mp_scheduler. Sin esta URL no arranca la cola de publicaciones.
    scheduler_database_url: SecretStr | None = None
    # Imágenes con Cloudflare Workers AI (sin prefijo MARKETPILOT_). Solo se usa con el plan gratuito confirmado.
    cloudflare_account_id: SecretStr | None = Field(
        default=None, validation_alias="CLOUDFLARE_ACCOUNT_ID"
    )
    cloudflare_api_token: SecretStr | None = Field(
        default=None, validation_alias="CLOUDFLARE_API_TOKEN"
    )
    cloudflare_free_plan_confirmed: bool = Field(
        default=False, validation_alias="CLOUDFLARE_FREE_PLAN_CONFIRMED"
    )
    # WhatsApp Business Cloud API: secreto de la app de Meta (firma X-Hub-Signature-256) y token de
    # verificación del webhook. Sin ambos, el webhook responde 503 (falla cerrado).
    whatsapp_app_secret: SecretStr | None = None
    whatsapp_verify_token: SecretStr | None = None
    # Publicación en redes con las API oficiales (OAuth). Sin estos datos solo funciona el simulador.
    # La publicación REAL además exige social_real_publishing=true, la clave de cifrado de tokens
    # (MARKETPILOT_SECRET_SOCIAL_TOKEN_KEY) y la confirmación de una segunda persona.
    meta_app_id: str | None = None
    meta_app_secret: SecretStr | None = None
    meta_graph_version: str = Field(default="v23.0", pattern=r"^v\d{2}\.\d$")
    linkedin_client_id: str | None = None
    linkedin_client_secret: SecretStr | None = None
    linkedin_version: str = Field(default="202510", pattern=r"^\d{6}$")
    oauth_redirect_base: str | None = Field(default=None, pattern=r"^https://[^\s/]+(/[^\s]*)?$")
    public_media_base_url: str | None = Field(default=None, pattern=r"^https://[^\s/]+(/[^\s]*)?$")
    social_real_publishing: bool = False
    # Lista permitida de emisores/audiencias (JSON en MARKETPILOT_OIDC_ISSUERS). Vacía = sin auth.
    oidc_issuers: tuple[OidcIssuer, ...] = ()
    jwt_leeway_seconds: int = Field(default=30, ge=0, le=120)
    # Entrada local para el navegador automático (MARKETPILOT_DEV_LOGIN=1). Solo en `development`,
    # nunca en contenedor ni en producción (ver auth/dev_login.py).
    dev_login: bool = False
    # Proveedores LLM reales habilitados por el operador (JSON en MARKETPILOT_LLM_PROVIDERS).
    llm_providers: dict[Literal["groq", "gemini"], ProviderPolicy] = Field(default_factory=dict)

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if not raw.startswith(_DB_SCHEME):
            raise ValueError(f"database_url debe empezar por {_DB_SCHEME}")
        if _PLACEHOLDER in raw:
            raise ValueError("database_url contiene el marcador de posición; defina credenciales")
        return value

    @field_validator(
        "cloudflare_account_id",
        "cloudflare_api_token",
        "whatsapp_app_secret",
        "whatsapp_verify_token",
        "meta_app_id",
        "meta_app_secret",
        "linkedin_client_id",
        "linkedin_client_secret",
        "oauth_redirect_base",
        "public_media_base_url",
        mode="before",
    )
    @classmethod
    def _empty_is_absent(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("cloudflare_free_plan_confirmed", "social_real_publishing", mode="before")
    @classmethod
    def _empty_is_false(cls, value: object) -> object:
        return False if value == "" else value

    @field_validator("scheduler_database_url")
    @classmethod
    def _validate_scheduler_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            raw = value.get_secret_value()
            if not raw.startswith(_DB_SCHEME) or _PLACEHOLDER in raw:
                raise ValueError("scheduler_database_url no es válida")
        return value

    @field_validator("auth_database_url")
    @classmethod
    def _validate_auth_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value()
        if not raw.startswith(_DB_SCHEME):
            raise ValueError(f"auth_database_url debe empezar por {_DB_SCHEME}")
        if _PLACEHOLDER in raw:
            raise ValueError("auth_database_url contiene el marcador de posición")
        return value

    @model_validator(mode="after")
    def _validate_dev_login(self) -> "Settings":
        if not self.dev_login:
            return self
        from marketpilot.auth.dev_login import running_in_container

        if self.env is not Environment.DEVELOPMENT:
            raise ValueError("dev_login solo se permite con env=development")
        if running_in_container():
            raise ValueError("dev_login no se permite dentro de un contenedor")
        if self.auth_database_url is None:
            raise ValueError("dev_login requiere auth_database_url (rol mp_auth)")
        return self

    @model_validator(mode="after")
    def _validate_oidc(self) -> "Settings":
        loopback = (
            self.env is not Environment.PRODUCTION
        )  # http solo en loopback y fuera de producción
        seen: set[str] = set()
        for cfg in self.oidc_issuers:
            _check_url(
                "issuer", cfg.issuer, allow_loopback_http=False
            )  # coincide con users.idp_issuer
            _check_url("jwks_uri", cfg.jwks_uri, allow_loopback_http=loopback)
            for label in ("authorization_endpoint", "token_endpoint"):
                value = getattr(cfg, label)
                if value is not None:
                    _check_url(label, value, allow_loopback_http=loopback)
            if cfg.issuer in seen:
                raise ValueError("emisor duplicado en oidc_issuers")
            seen.add(cfg.issuer)
        if self.oidc_issuers and self.auth_database_url is None:
            raise ValueError("oidc_issuers requiere auth_database_url (rol mp_auth)")
        return self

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


class ProviderSettings(BaseSettings):
    """Solo la política de proveedores (herramientas sin base de datos, p. ej. la evaluación)."""

    model_config = SettingsConfigDict(
        env_prefix="MARKETPILOT_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    llm_providers: dict[Literal["groq", "gemini"], ProviderPolicy] = Field(default_factory=dict)
