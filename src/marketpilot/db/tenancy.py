"""Contexto de tenant por transacción.

El tenant se fija con `set_config(..., is_local => true)` (equivale a SET LOCAL): el valor
desaparece al terminar la transacción, por lo que NO persiste en la conexión del pool.

Fuente del tenant: nunca el cuerpo, la consulta ni las cabeceras de la petición. Solo
`request.state.tenant_id`, que en entregas posteriores establecerá la capa de autenticación
a partir de la membresía verificada del usuario (ARQUITECTURA §4).
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from fastapi import HTTPException, Request
from sqlalchemy import Connection, Engine, text

_SET_TENANT = text("SELECT set_config('app.tenant_id', :tenant, true)")


_SET_ACTOR = text(
    "SELECT set_config('app.actor_user_id', :user, true), set_config('app.actor_role', :role, true)"
)
_ROLES = frozenset({"owner", "admin", "editor", "approver", "viewer"})
SYSTEM_ROLE = "system"


@dataclass(frozen=True)
class Actor:
    """Usuario autenticado que actúa en el tenant. Lo construye solo la capa de autorización a
    partir de una membresía verificada; la base de datos lo vuelve a comprobar contra memberships."""

    user_id: uuid.UUID | None
    role: str

    def __post_init__(self) -> None:
        if self.user_id is None:
            if self.role != SYSTEM_ROLE:
                raise ValueError("actor inválido")
        elif not isinstance(self.user_id, uuid.UUID) or self.role not in _ROLES:
            raise ValueError("actor inválido")

    @classmethod
    def system(cls) -> "Actor":
        """Contexto del orquestador/servicio LLM (sin persona). Solo lo construye código del servidor;
        ninguna ruta HTTP lo expone y las políticas de la BD limitan lo que puede hacer."""
        return cls(None, SYSTEM_ROLE)


@contextmanager
def tenant_transaction(
    engine: Engine, tenant_id: uuid.UUID, actor: Actor | None = None
) -> Iterator[Connection]:
    """Abre una transacción con el tenant (y opcionalmente el actor) fijados, con alcance de
    transacción. Confirma al salir o revierte si hay error."""
    if not isinstance(tenant_id, uuid.UUID):
        raise TypeError("tenant_id debe ser uuid.UUID (no se aceptan cadenas libres)")
    if actor is not None and not isinstance(actor, Actor):
        raise TypeError("actor debe ser Actor")
    with engine.begin() as conn:
        conn.execute(_SET_TENANT, {"tenant": str(tenant_id)})
        if actor is not None:
            conn.execute(
                _SET_ACTOR,
                {"user": "" if actor.user_id is None else str(actor.user_id), "role": actor.role},
            )
        yield conn


@dataclass(frozen=True)
class TenantContext:
    tenant_id: uuid.UUID


def require_tenant_context(request: Request) -> TenantContext:
    """Dependencia de FastAPI: lee SOLO `request.state.tenant_id` (establecido por la autenticación).

    Sin contexto verificado responde 401; ignora por completo cuerpo, consulta y cabeceras.
    """
    tenant_id = getattr(request.state, "tenant_id", None)
    if not isinstance(tenant_id, uuid.UUID):
        raise HTTPException(status_code=401, detail="Contexto de tenant no establecido")
    return TenantContext(tenant_id=tenant_id)
