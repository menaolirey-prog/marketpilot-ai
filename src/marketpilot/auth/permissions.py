"""Matriz de permisos por rol (ARQUITECTURA §4). Una sola fuente de verdad para la API.

La base de datos aplica además su propia matriz de asignación de roles (migración 0005) y RLS.
"""

from enum import StrEnum


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    EDITOR = "editor"
    APPROVER = "approver"
    VIEWER = "viewer"


class Action(StrEnum):
    READ = "read"  # KB, campañas, artefactos y el propio espacio de trabajo
    KB_WRITE = "kb_write"
    KB_APPROVE = "kb_approve"
    CAMPAIGN_WRITE = "campaign_write"
    CAMPAIGN_APPROVE = "campaign_approve"
    MEMBERS_MANAGE = "members_manage"  # también config LLM y presupuestos
    RUNS_VIEW = "runs_view"
    TENANT_DELETE = "tenant_delete"


_ALL = frozenset(Role)
_EDIT = frozenset({Role.EDITOR, Role.APPROVER, Role.ADMIN, Role.OWNER})

MATRIX: dict[Action, frozenset[Role]] = {
    Action.READ: _ALL,
    Action.KB_WRITE: _EDIT,
    Action.KB_APPROVE: frozenset({Role.APPROVER, Role.OWNER}),
    Action.CAMPAIGN_WRITE: _EDIT,
    Action.CAMPAIGN_APPROVE: frozenset({Role.APPROVER, Role.OWNER}),
    Action.MEMBERS_MANAGE: frozenset({Role.ADMIN, Role.OWNER}),
    Action.RUNS_VIEW: frozenset({Role.APPROVER, Role.ADMIN, Role.OWNER}),
    Action.TENANT_DELETE: frozenset({Role.OWNER}),
}


def can(role: str, action: Action) -> bool:
    try:
        return Role(role) in MATRIX[action]
    except ValueError:
        return False


def permissions_for(role: str) -> list[str]:
    return sorted(a.value for a in Action if can(role, a))


def assignable_roles(actor_role: str) -> frozenset[Role]:
    """Roles que el actor puede conceder o retirar (espejo de app_actor_can_assign en la BD)."""
    if actor_role == Role.OWNER:
        return frozenset(Role)
    if actor_role == Role.ADMIN:
        return frozenset({Role.EDITOR, Role.APPROVER, Role.VIEWER})
    return frozenset()
