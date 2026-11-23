"""Utilidades compartidas por los routers de la API v1."""

import ipaddress
import uuid

from fastapi import HTTPException, Request
from sqlalchemy import Connection, Engine, text

from marketpilot.auth.deps import AccessContext


def fail(status: int, code: str) -> HTTPException:
    return HTTPException(status_code=status, detail=code)


def engine_of(request: Request) -> Engine:
    engine: Engine = request.app.state.engine
    return engine


def client_ip(request: Request) -> str | None:
    host = request.client.host if request.client else None
    try:
        return str(ipaddress.ip_address(host)) if host else None
    except ValueError:
        return None


def audit(
    conn: Connection,
    access: AccessContext,
    request: Request,
    action: str,
    entity: str,
    entity_id: uuid.UUID,
) -> None:
    """Registro de auditoría con el usuario autenticado (la BD exige actor = user:<verificado>)."""
    conn.execute(
        text(
            "INSERT INTO audit_log (tenant_id, actor, action, entity, entity_id, ip) "
            "VALUES (:t, :a, :act, :ent, :e, CAST(:ip AS inet))"
        ),
        {
            "t": access.tenant_id,
            "a": f"user:{access.principal.user_id}",
            "act": action,
            "ent": entity,
            "e": str(entity_id),
            "ip": client_ip(request),
        },
    )
