"""Endpoints de salud. No exponen detalles internos ni requieren autenticación."""

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from marketpilot import __version__
from marketpilot.db.roles import auth_role_problems, runtime_role_problems

router = APIRouter(tags=["health"])
logger = logging.getLogger(__name__)


class HealthResponse(BaseModel):
    status: str
    version: str


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """Liveness: el proceso responde. No toca la base de datos."""
    return HealthResponse(status="ok", version=__version__)


@router.get("/ready", response_model=None)
def ready(request: Request) -> HealthResponse | JSONResponse:
    """Readiness: comprueba la conexión a PostgreSQL. El error se registra, no se devuelve."""
    engine: Engine = request.app.state.engine
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            problems = runtime_role_problems(conn)
        auth_engine: Engine | None = getattr(request.app.state, "auth_engine", None)
        if auth_engine is not None:
            with auth_engine.connect() as auth_conn:
                problems += [f"auth: {p}" for p in auth_role_problems(auth_conn)]
    except SQLAlchemyError:
        logger.exception("Fallo de readiness: base de datos no disponible")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    if problems:
        # Un rol que puede saltarse RLS invalida el aislamiento: la API se declara no lista.
        logger.error("Rol de base de datos inseguro: %s", "; ".join(problems))
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return HealthResponse(status="ready", version=__version__)
