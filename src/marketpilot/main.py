"""Fábrica de la aplicación FastAPI."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import Engine, create_engine

from marketpilot import __version__
from marketpilot.api import health, kb, v1
from marketpilot.auth.jwks import Fetcher, JwksCache, http_fetch
from marketpilot.auth.tokens import TokenVerifier
from marketpilot.core.config import Settings
from marketpilot.db.session import create_db_engine


def _auth_engine(settings: Settings) -> Engine | None:
    if settings.auth_database_url is None:
        return None
    return create_engine(
        settings.auth_database_url.get_secret_value(),
        pool_size=5,
        max_overflow=5,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )


def create_app(settings: Settings | None = None, *, jwks_fetcher: Fetcher | None = None) -> FastAPI:
    """`jwks_fetcher` solo existe para pruebas (JWKS locales); en ejecución real siempre se usa
    la descarga HTTPS acotada y las claves salen de los emisores configurados."""
    resolved = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_db_engine(resolved)
        app.state.engine = engine
        auth_engine = _auth_engine(resolved)
        app.state.auth_engine = auth_engine
        try:
            yield
        finally:
            engine.dispose()
            if auth_engine is not None:
                auth_engine.dispose()

    app = FastAPI(
        title="MarketPilot AI",
        version=__version__,
        docs_url="/docs" if resolved.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if resolved.docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.settings = resolved
    app.state.auth_engine = None
    app.state.verifier = (
        TokenVerifier(
            resolved.oidc_issuers,
            JwksCache(jwks_fetcher or http_fetch),
            leeway_seconds=resolved.jwt_leeway_seconds,
        )
        if resolved.oidc_issuers
        else None
    )
    app.include_router(health.router)
    app.include_router(v1.router)
    app.include_router(kb.router)
    return app


def app_factory() -> FastAPI:
    """Punto de entrada para uvicorn (`--factory`)."""
    return create_app()
