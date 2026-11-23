"""API v1: sesión, empresa activa y gestión de membresías.

Todo (salvo /v1/auth/config, público) exige un token verificado. Las operaciones de empresa
requieren además X-Tenant-Id con una membresía real y un rol suficiente. Las escrituras se
ejecutan como mp_app con el tenant y el actor fijados por transacción; la base de datos vuelve a
verificar al actor y la matriz de asignación (migración 0005).
"""

import ipaddress
import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from marketpilot.auth.deps import AccessContext, Principal, get_principal, require
from marketpilot.auth.permissions import Action, Role, assignable_roles, permissions_for
from marketpilot.core.config import Settings
from marketpilot.db.identity import IdentityRef, resolve_identity
from marketpilot.db.tenancy import tenant_transaction

logger = logging.getLogger("marketpilot.api")
router = APIRouter(prefix="/v1")

ManageAccess = Annotated[AccessContext, Depends(require(Action.MEMBERS_MANAGE))]
ReadAccess = Annotated[AccessContext, Depends(require(Action.READ))]
CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


# ------------------------------------------------------------------ esquemas
class AuthConfigOut(BaseModel):
    enabled: bool
    issuer: str | None = None
    client_id: str | None = None
    authorization_endpoint: str | None = None
    token_endpoint: str | None = None
    scope: str | None = None


class TenantOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    role: str
    status: str
    selectable: bool


class MeOut(BaseModel):
    user_id: uuid.UUID
    tenants: list[TenantOut]


class WorkspaceOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    is_demo: bool
    role: str
    permissions: list[str]
    assignable_roles: list[str]


class MemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    status: str
    role: str
    created_at: datetime


class AddMemberIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issuer: str
    subject: str
    role: Role

    @field_validator("issuer")
    @classmethod
    def _issuer(cls, value: str) -> str:
        IdentityRef(value, "x")  # reutiliza la validación de formato
        return value


class ChangeRoleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role


# ------------------------------------------------------------------ utilidades
def _fail(status: int, code: str) -> HTTPException:
    return HTTPException(status_code=status, detail=code)


def _engine(request: Request) -> Engine:
    engine: Engine = request.app.state.engine
    return engine


@contextmanager
def _db_errors() -> Iterator[None]:
    """Traduce errores de la base de datos a respuestas sin filtrar detalles internos."""
    try:
        yield
    except DBAPIError as exc:
        state = getattr(exc.orig, "sqlstate", None)
        text_ = str(exc.orig)
        if state == "23505":
            raise _fail(409, "already_member") from exc
        if state == "P0001" and "sin owner" in text_:
            raise _fail(409, "last_owner") from exc
        if state == "42501":
            raise _fail(403, "forbidden") from exc
        logger.error("error de base de datos no esperado (SQLSTATE %s)", state)
        raise _fail(500, "internal_error") from exc


def _client_ip(request: Request) -> str | None:
    host = request.client.host if request.client else None
    try:
        return str(ipaddress.ip_address(host)) if host else None
    except ValueError:
        return None


def _audit(
    conn: Connection, access: AccessContext, request: Request, action: str, target: uuid.UUID
) -> None:
    conn.execute(
        text(
            "INSERT INTO audit_log (tenant_id, actor, action, entity, entity_id, ip) "
            "VALUES (:t, :a, :act, 'membership', :e, CAST(:ip AS inet))"
        ),
        {
            "t": access.tenant_id,
            "a": f"user:{access.principal.user_id}",
            "act": action,
            "e": str(target),
            "ip": _client_ip(request),
        },
    )


def _member(conn: Connection, user_id: uuid.UUID) -> MemberOut | None:
    row = conn.execute(
        text(
            "SELECT m.user_id, u.email, u.status, m.role, m.created_at FROM memberships m "
            "JOIN users u ON u.id = m.user_id WHERE m.user_id = :u"
        ),
        {"u": user_id},
    ).one_or_none()
    return None if row is None else MemberOut(**row._asdict())


# ------------------------------------------------------------------ endpoints
@router.get("/auth/config", response_model=AuthConfigOut)
def auth_config(request: Request) -> AuthConfigOut:
    """Datos PÚBLICOS para iniciar el flujo Authorization Code + PKCE. `enabled=false` si no hay
    un emisor autorizado con cliente público configurado: no existe login alternativo."""
    settings: Settings = request.app.state.settings
    for cfg in settings.oidc_issuers:
        if cfg.frontend_ready:
            return AuthConfigOut(
                enabled=True,
                issuer=cfg.issuer,
                client_id=cfg.client_id,
                authorization_endpoint=cfg.authorization_endpoint,
                token_endpoint=cfg.token_endpoint,
                scope=cfg.scope,
            )
    return AuthConfigOut(enabled=False)


@router.get("/me", response_model=MeOut)
def me(principal: CurrentPrincipal) -> MeOut:
    return MeOut(
        user_id=principal.user_id,
        tenants=[
            TenantOut(
                id=m.tenant_id,
                name=m.tenant_name,
                slug=m.tenant_slug,
                role=m.role,
                status=m.tenant_status,
                selectable=m.tenant_status == "active",
            )
            for m in principal.memberships
        ],
    )


@router.get("/workspace", response_model=WorkspaceOut)
def workspace(request: Request, access: ReadAccess) -> WorkspaceOut:
    with _db_errors(), tenant_transaction(_engine(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(text("SELECT id, name, slug, is_demo FROM tenants")).one_or_none()
    if row is None:  # no debería ocurrir: RLS y membresía coinciden
        raise _fail(403, "tenant_forbidden")
    return WorkspaceOut(
        id=row.id,
        name=row.name,
        slug=row.slug,
        is_demo=row.is_demo,
        role=access.role,
        permissions=permissions_for(access.role),
        assignable_roles=sorted(r.value for r in assignable_roles(access.role)),
    )


@router.get("/members", response_model=list[MemberOut])
def list_members(request: Request, access: ManageAccess) -> list[MemberOut]:
    with _db_errors(), tenant_transaction(_engine(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT m.user_id, u.email, u.status, m.role, m.created_at FROM memberships m "
                "JOIN users u ON u.id = m.user_id ORDER BY m.created_at, m.user_id"
            )
        ).all()
    return [MemberOut(**r._asdict()) for r in rows]


@router.post("/members", response_model=MemberOut, status_code=201)
def add_member(
    body: AddMemberIn,
    request: Request,
    access: ManageAccess,
) -> MemberOut:
    if body.role not in assignable_roles(access.role):
        raise _fail(403, "insufficient_role")
    # Solo se pueden incorporar usuarios ya aprovisionados (el alta de usuarios es administrativa;
    # las invitaciones por correo son una extensión posterior).
    auth_engine: Engine = request.app.state.auth_engine
    target = resolve_identity(auth_engine, IdentityRef(body.issuer, body.subject))
    if target is None:
        raise _fail(404, "user_not_found")
    if target.status != "active":
        raise _fail(409, "user_disabled")
    if target.user_id == access.principal.user_id:
        raise _fail(403, "cannot_modify_self")
    with _db_errors(), tenant_transaction(_engine(request), access.tenant_id, access.actor) as conn:
        conn.execute(
            text("INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, :r)"),
            {"t": access.tenant_id, "u": target.user_id, "r": body.role.value},
        )
        _audit(conn, access, request, "member.added", target.user_id)
        member = _member(conn, target.user_id)
    if member is None:
        raise _fail(500, "internal_error")
    return member


@router.patch("/members/{user_id}", response_model=MemberOut)
def change_role(
    user_id: uuid.UUID,
    body: ChangeRoleIn,
    request: Request,
    access: ManageAccess,
) -> MemberOut:
    if user_id == access.principal.user_id:
        raise _fail(403, "cannot_modify_self")
    allowed = assignable_roles(access.role)
    with _db_errors(), tenant_transaction(_engine(request), access.tenant_id, access.actor) as conn:
        current = _member(conn, user_id)
        if current is None:
            raise _fail(404, "member_not_found")
        if Role(current.role) not in allowed or body.role not in allowed:
            raise _fail(403, "insufficient_role")
        updated = conn.execute(
            text("UPDATE memberships SET role = :r WHERE user_id = :u"),
            {"r": body.role.value, "u": user_id},
        ).rowcount
        if updated != 1:  # la base de datos (RLS) lo denegó
            raise _fail(403, "forbidden")
        _audit(conn, access, request, "member.role_changed", user_id)
        member = _member(conn, user_id)
    if member is None:
        raise _fail(500, "internal_error")
    return member


@router.delete("/members/{user_id}", status_code=204)
def revoke_member(
    user_id: uuid.UUID,
    request: Request,
    access: ManageAccess,
) -> None:
    if user_id == access.principal.user_id:
        raise _fail(403, "cannot_modify_self")
    allowed = assignable_roles(access.role)
    result: dict[str, Any] = {}
    with _db_errors(), tenant_transaction(_engine(request), access.tenant_id, access.actor) as conn:
        current = _member(conn, user_id)
        if current is None:
            raise _fail(404, "member_not_found")
        if Role(current.role) not in allowed:
            raise _fail(403, "insufficient_role")
        result["deleted"] = conn.execute(
            text("DELETE FROM memberships WHERE user_id = :u"), {"u": user_id}
        ).rowcount
        if result["deleted"] != 1:
            raise _fail(403, "forbidden")
        _audit(conn, access, request, "member.revoked", user_id)
