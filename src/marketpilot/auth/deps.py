"""Dependencias de FastAPI: autenticación, usuario activo, tenant por membresía y rol mínimo.

Orden de decisión (todas las denegaciones son idénticas para "no existe" y "no es tuyo"):
 1. Token válido (401) -> 2. usuario existente y activo (403) -> 3. el tenant del encabezado
 X-Tenant-Id pertenece a SUS membresías y está activo (403) -> 4. el rol permite la acción (403).
El tenant efectivo jamás sale del cuerpo ni de la consulta. RLS actúa como segunda barrera.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import Engine

from marketpilot.auth.permissions import Action, can
from marketpilot.auth.tokens import AuthError, TokenVerifier
from marketpilot.db.identity import ResolvedMembership, VerifiedIdentity, resolve_identity
from marketpilot.db.tenancy import Actor

logger = logging.getLogger("marketpilot.auth")

TENANT_HEADER = "X-Tenant-Id"


@dataclass(frozen=True)
class Principal:
    identity: VerifiedIdentity
    user_id: uuid.UUID
    memberships: tuple[ResolvedMembership, ...]


@dataclass(frozen=True)
class AccessContext:
    principal: Principal
    tenant_id: uuid.UUID
    role: str

    @property
    def actor(self) -> Actor:
        return Actor(self.principal.user_id, self.role)


def _deny(status: int, code: str) -> HTTPException:
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return HTTPException(status_code=status, detail=code, headers=headers)


def get_identity(
    request: Request, authorization: str | None = Header(default=None)
) -> VerifiedIdentity:
    verifier: TokenVerifier | None = getattr(request.app.state, "verifier", None)
    if verifier is None or not verifier.configured:
        raise _deny(503, "auth_not_configured")
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _deny(401, "missing_token")
    try:
        return verifier.verify(token.strip())
    except AuthError as exc:
        logger.info("token rechazado: %s", exc.code)  # nunca se registra el token
        raise _deny(401, exc.public_code) from exc


def get_principal(
    request: Request, identity: VerifiedIdentity = Depends(get_identity)
) -> Principal:
    engine: Engine | None = getattr(request.app.state, "auth_engine", None)
    if engine is None:
        raise _deny(503, "auth_not_configured")
    resolved = resolve_identity(engine, identity)
    if resolved is None:
        raise _deny(403, "unknown_user")
    if resolved.status != "active":
        raise _deny(403, "user_disabled")
    return Principal(identity, resolved.user_id, resolved.memberships)


def membership_for(principal: Principal, tenant_id: uuid.UUID) -> ResolvedMembership | None:
    """ÚNICO punto que decide si el usuario pertenece al tenant. Las pruebas lo anulan a propósito
    para demostrar que sin esta comprobación el aislamiento se rompería (mutación de control)."""
    for membership in principal.memberships:
        if membership.tenant_id == tenant_id:
            return membership
    return None


def get_access(
    principal: Principal = Depends(get_principal),
    tenant_header: str | None = Header(default=None, alias=TENANT_HEADER),
) -> AccessContext:
    if not tenant_header:
        raise _deny(400, "tenant_required")
    try:
        tenant_id = uuid.UUID(tenant_header)
    except ValueError as exc:
        raise _deny(400, "invalid_tenant") from exc
    membership = membership_for(principal, tenant_id)
    if membership is None:
        raise _deny(403, "tenant_forbidden")
    if membership.tenant_status != "active":
        raise _deny(403, "tenant_inactive")
    return AccessContext(principal, tenant_id, membership.role)


def require(action: Action) -> Callable[[AccessContext], AccessContext]:
    def dependency(access: AccessContext = Depends(get_access)) -> AccessContext:
        if not can(access.role, action):
            raise _deny(403, "insufficient_role")
        return access

    return dependency
