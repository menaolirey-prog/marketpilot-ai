"""Fábrica de la aplicación FastAPI."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import Engine, create_engine

from marketpilot import __version__
from marketpilot.api import (
    agents,
    analytics,
    campaigns,
    creative,
    crm,
    health,
    images,
    integrations,
    kb,
    llm,
    packages,
    publications,
    reels,
    sales,
    social,
    trends,
    v1,
    whatsapp,
)
from marketpilot.api.ratelimit import AgentLimiter
from marketpilot.auth.dev_login import DevIdp, dev_issuer
from marketpilot.auth.dev_login import router as dev_router
from marketpilot.auth.jwks import Fetcher, JwksCache, http_fetch
from marketpilot.auth.tokens import TokenVerifier
from marketpilot.campaigns.resume import ResumeWorker
from marketpilot.campaigns.service import CampaignService
from marketpilot.core.config import Settings
from marketpilot.creative.jobs import ReelWorker
from marketpilot.db.session import create_db_engine
from marketpilot.llm.registry import PROVIDER_FACTORIES, ProviderFactory
from marketpilot.llm.secrets import SecretResolver
from marketpilot.llm.service import LlmService
from marketpilot.publishing.dispatch import SocialPublisher
from marketpilot.publishing.worker import Worker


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


def create_app(
    settings: Settings | None = None,
    *,
    jwks_fetcher: Fetcher | None = None,
    llm_factories: Mapping[str, ProviderFactory] | None = None,
    llm_resolver: SecretResolver | None = None,
) -> FastAPI:
    """`jwks_fetcher` solo existe para pruebas (JWKS locales); en ejecución real siempre se usa
    la descarga HTTPS acotada y las claves salen de los emisores configurados. `llm_*` existen para
    pruebas (proveedor simulado con comportamientos programados). El verificador de afirmaciones no es
    sustituible."""
    resolved = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_db_engine(resolved)
        app.state.engine = engine
        llm_service = LlmService(
            engine,
            resolver=llm_resolver,
            factories=llm_factories or PROVIDER_FACTORIES,
            policies={str(k): v for k, v in resolved.llm_providers.items()},
        )
        app.state.llm_service = llm_service
        app.state.campaign_service = CampaignService(engine, llm_service)
        auth_engine = _auth_engine(resolved)
        app.state.auth_engine = auth_engine
        scheduler_engine, worker, reel_worker, resume_worker = None, None, None, None
        if resolved.scheduler_database_url is not None:
            scheduler_engine = create_engine(
                resolved.scheduler_database_url.get_secret_value(),
                pool_size=2,
                max_overflow=0,
                pool_pre_ping=True,
                connect_args={"connect_timeout": 5},
            )
            worker = Worker(
                scheduler_engine,
                engine,
                social=SocialPublisher(
                    real_enabled=resolved.social_real_publishing,
                    public_media_base=resolved.public_media_base_url,
                    graph_version=resolved.meta_graph_version,
                    linkedin_version=resolved.linkedin_version,
                ),
            )
            worker.start()
            reel_worker = ReelWorker(scheduler_engine, engine, reels.produce)
            reel_worker.start()
            resume_worker = ResumeWorker(scheduler_engine, app.state.campaign_service)
            resume_worker.start()
        app.state.publication_worker = worker
        app.state.reel_worker = reel_worker
        app.state.scheduler_engine = scheduler_engine
        try:
            yield
        finally:
            if worker is not None:
                worker.stop()
            if reel_worker is not None:
                reel_worker.stop()
            if resume_worker is not None:
                resume_worker.stop()
            if scheduler_engine is not None:
                scheduler_engine.dispose()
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
    app.state.agent_limiter = AgentLimiter()
    # Revisar un paquete pide varias imágenes seguidas: límite propio, sin gastar el de los agentes.
    app.state.package_limiter = AgentLimiter(per_user=60, per_tenant=120)
    app.state.auth_engine = None
    dev_idp = DevIdp() if resolved.dev_login else None
    app.state.dev_idp = dev_idp
    issuers = (*resolved.oidc_issuers, *((dev_issuer(),) if dev_idp else ()))
    fetcher = jwks_fetcher or http_fetch
    if dev_idp is not None:
        fetcher = dev_idp.fetcher(fetcher)
    app.state.verifier = (
        TokenVerifier(issuers, JwksCache(fetcher), leeway_seconds=resolved.jwt_leeway_seconds)
        if issuers
        else None
    )
    app.include_router(health.router)
    app.include_router(v1.router)
    app.include_router(kb.router)
    app.include_router(llm.router)
    app.include_router(campaigns.router)
    app.include_router(packages.router)
    app.include_router(agents.router)
    app.include_router(creative.router)
    app.include_router(reels.router)
    app.include_router(publications.router)
    app.include_router(images.router)
    app.include_router(trends.router)
    app.include_router(crm.router)
    app.include_router(whatsapp.router)
    app.include_router(whatsapp.webhook)
    app.include_router(integrations.router)
    app.include_router(analytics.router)
    app.include_router(sales.router)
    app.include_router(social.router)
    app.include_router(social.callback)
    if dev_idp is not None:
        app.include_router(dev_router)
    return app


def app_factory() -> FastAPI:
    """Punto de entrada para uvicorn (`--factory`)."""
    return create_app()
