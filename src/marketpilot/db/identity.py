"""Resolución de identidad y membresías con el rol mp_auth (componente de confianza).

IMPORTANTE: las variables de sesión de PostgreSQL NO son una prueba criptográfica de identidad.
Este módulo asume que quien lo llama ya verificó el token (firma, emisor, audiencia, expiración).
Esa verificación llegará en E2.3; por ahora el módulo solo se usa en pruebas internas con
identidades sintéticas y NINGUNA ruta HTTP debe importarlo ni aceptar issuer/subject del cliente
(hay una prueba que lo comprueba).

La credencial de mp_auth solo la tendrá la capa de autenticación, con su propio motor/pool.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import Connection, Engine, text

_MAX_ISSUER = 512
_MAX_SUBJECT = 255

_SET_IDENTITY = text(
    "SELECT set_config('app.auth_issuer', :issuer, true), "
    "set_config('app.auth_subject', :subject, true)"
)


@dataclass(frozen=True)
class IdentityRef:
    """Par (issuer, subject) con formato válido. Sirve para localizar un usuario; NO prueba nada."""

    issuer: str
    subject: str

    def __post_init__(self) -> None:
        if not self.issuer.startswith("https://") or len(self.issuer) > _MAX_ISSUER:
            raise ValueError("issuer inválido")
        if not self.subject or len(self.subject) > _MAX_SUBJECT:
            raise ValueError("subject inválido")
        if any(ch.isspace() or ord(ch) < 32 for ch in self.issuer) or any(
            ord(ch) < 32 for ch in self.subject
        ):
            raise ValueError("caracteres no permitidos en la identidad")


@dataclass(frozen=True)
class VerifiedIdentity(IdentityRef):
    """Par (issuer, subject) extraído de un token YA verificado (firma, iss, aud, exp…).

    Solo lo construye el verificador de tokens. Nunca viene del cuerpo, la consulta ni las
    cabeceras de la petición.
    """


@dataclass(frozen=True)
class ResolvedMembership:
    tenant_id: uuid.UUID
    role: str
    tenant_status: str
    tenant_name: str = ""
    tenant_slug: str = ""


@dataclass(frozen=True)
class ResolvedIdentity:
    user_id: uuid.UUID
    status: str
    memberships: tuple[ResolvedMembership, ...]


@contextmanager
def identity_transaction(engine: Engine, identity: IdentityRef) -> Iterator[Connection]:
    """Transacción con la identidad fijada con alcance de transacción (no persiste en el pool)."""
    if not isinstance(identity, IdentityRef):
        raise TypeError("se requiere un IdentityRef/VerifiedIdentity")
    with engine.begin() as conn:
        conn.execute(_SET_IDENTITY, {"issuer": identity.issuer, "subject": identity.subject})
        yield conn


def resolve_identity(engine: Engine, identity: IdentityRef) -> ResolvedIdentity | None:
    """Usuario y membresías de la identidad. None si el par (issuer, subject) no existe."""
    with identity_transaction(engine, identity) as conn:
        user = conn.execute(text("SELECT id, status FROM users")).one_or_none()
        if user is None:
            return None
        rows = conn.execute(
            text(
                "SELECT m.tenant_id, m.role, t.status AS tenant_status, t.name, t.slug "
                "FROM memberships m JOIN tenants t ON t.id = m.tenant_id "
                "ORDER BY m.tenant_id"
            )
        ).all()
    return ResolvedIdentity(
        user_id=user.id,
        status=user.status,
        memberships=tuple(
            ResolvedMembership(r.tenant_id, r.role, r.tenant_status, r.name, r.slug) for r in rows
        ),
    )
