"""Fábrica de la aplicación FastAPI."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from marketpilot import __version__
from marketpilot.api import health
from marketpilot.core.config import Settings
from marketpilot.db.session import create_db_engine


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_db_engine(resolved)
        app.state.engine = engine
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(
        title="MarketPilot AI",
        version=__version__,
        docs_url="/docs" if resolved.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if resolved.docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.settings = resolved
    app.include_router(health.router)
    return app


def app_factory() -> FastAPI:
    """Punto de entrada para uvicorn (`--factory`)."""
    return create_app()
