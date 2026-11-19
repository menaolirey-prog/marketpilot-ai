"""Endpoints de salud. No exponen detalles internos ni requieren autenticación."""

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from marketpilot import __version__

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
    except SQLAlchemyError:
        logger.exception("Fallo de readiness: base de datos no disponible")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return HealthResponse(status="ready", version=__version__)
