"""Aprovisionamiento administrativo local: tenant + usuario inicial + primera membresía owner.

Uso (PowerShell, sesión del operador; la URL del rol mp_provisioner va en el ENTORNO, nunca en
argumentos ni en archivos versionados):

    $env:MARKETPILOT_PROVISIONER_DATABASE_URL = "postgresql+psycopg://mp_provisioner:...@127.0.0.1:5432/db"
    python -m marketpilot.db.provision --name "Empresa" --slug empresa `
        --owner-issuer https://issuer.example --owner-subject <sub> --owner-email persona@example.com

Vinculación de identidad: el operador debe haber obtenido y VERIFICADO por un canal propio el par
(issuer, subject) de la persona (p. ej. leyéndolo del panel del proveedor de identidad tras el
primer inicio de sesión de esa persona). El correo electrónico es solo informativo y NO sirve
para vincular ni autenticar. La CLI no valida el par contra el proveedor: el operador responde de
él, y cada alta queda registrada en audit_log con actor 'operator:<usuario>'.

Todo ocurre en UNA transacción: si cualquier paso falla no queda nada creado.
"""

import argparse
import getpass
import logging
import os
import re
import sys
import uuid
from dataclasses import dataclass

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from marketpilot.db.identity import IdentityRef

logger = logging.getLogger("marketpilot.provision")

URL_ENV = "MARKETPILOT_PROVISIONER_DATABASE_URL"
_OPERATOR_RE = re.compile(r"^[A-Za-z0-9._@-]{1,64}$")


@dataclass(frozen=True)
class Provisioned:
    tenant_id: uuid.UUID
    user_id: uuid.UUID


def provision_tenant(
    engine: Engine,
    *,
    name: str,
    slug: str,
    owner: IdentityRef,
    owner_email: str,
    operator: str,
    is_demo: bool = False,
    existing_user_id: uuid.UUID | None = None,
) -> Provisioned:
    """Crea tenant, usuario y membresía owner con su auditoría, de forma atómica.

    Los identificadores se generan aquí (el rol mp_provisioner no puede leer lo que inserta).
    """
    if not _OPERATOR_RE.fullmatch(operator):
        raise ValueError("operator inválido")
    tenant_id, user_id = uuid.uuid4(), existing_user_id or uuid.uuid4()
    audit = text(
        "INSERT INTO audit_log (tenant_id, actor, action, entity, entity_id) "
        "VALUES (:t, :actor, :action, :entity, :entity_id)"
    )
    actor = f"operator:{operator}"
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO tenants (id, name, slug, is_demo) VALUES (:i, :n, :s, :d)"),
            {"i": tenant_id, "n": name, "s": slug, "d": is_demo},
        )
        if existing_user_id is None:
            conn.execute(
                text(
                    "INSERT INTO users (id, idp_issuer, idp_subject, email) VALUES (:i, :iss, :sub, :e)"
                ),
                {"i": user_id, "iss": owner.issuer, "sub": owner.subject, "e": owner_email.lower()},
            )
        conn.execute(
            text("INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, 'owner')"),
            {"t": tenant_id, "u": user_id},
        )
        for action, entity, entity_id in (
            ("tenant.provisioned", "tenant", str(tenant_id)),
            *([] if existing_user_id else [("user.provisioned", "user", str(user_id))]),
            ("membership.owner_granted", "membership", f"{tenant_id}:{user_id}"),
        ):
            conn.execute(
                audit,
                {
                    "t": tenant_id,
                    "actor": actor,
                    "action": action,
                    "entity": entity,
                    "entity_id": entity_id,
                },
            )
    return Provisioned(tenant_id=tenant_id, user_id=user_id)


def provision_user(engine: Engine, *, owner: IdentityRef, email: str) -> uuid.UUID:
    """Alta administrativa de un usuario SIN empresa (para incorporarlo luego a una empresa por la
    API). No genera auditoría de empresa porque no pertenece a ninguna; queda en el registro de
    la CLI del operador."""
    user_id = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (id, idp_issuer, idp_subject, email) VALUES (:i, :iss, :sub, :e)"
            ),
            {"i": user_id, "iss": owner.issuer, "sub": owner.subject, "e": email.lower()},
        )
    return user_id


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Crea un tenant con su owner inicial.")
    parser.add_argument("--name")
    parser.add_argument("--slug")
    parser.add_argument(
        "--user-only", action="store_true", help="solo da de alta al usuario (sin empresa)"
    )
    parser.add_argument("--owner-issuer", required=True)
    parser.add_argument("--owner-subject", required=True)
    parser.add_argument("--owner-email", required=True)
    parser.add_argument("--operator", default=getpass.getuser())
    parser.add_argument("--demo", action="store_true", help="marca el tenant como demostración")
    args = parser.parse_args(argv)
    if not args.user_only and not (args.name and args.slug):
        parser.error("--name y --slug son obligatorios salvo con --user-only")

    url = os.environ.get(URL_ENV, "")
    if not url:
        logger.error("Falta la variable de entorno %s", URL_ENV)
        return 2
    try:
        owner = IdentityRef(args.owner_issuer, args.owner_subject)
        engine = create_engine(url)
        if args.user_only:
            try:
                user_id = provision_user(engine, owner=owner, email=args.owner_email)
            finally:
                engine.dispose()
            logger.info("user_id=%s", user_id)
            return 0
        try:
            result = provision_tenant(
                engine,
                name=args.name,
                slug=args.slug,
                owner=owner,
                owner_email=args.owner_email,
                operator=args.operator,
                is_demo=args.demo,
            )
        finally:
            engine.dispose()
    except ValueError as exc:
        logger.error("Datos inválidos: %s", exc)
        return 2
    except (DBAPIError, SQLAlchemyError) as exc:
        # Sin la URL, contraseñas ni parámetros: solo el tipo de error y su código SQLSTATE.
        code = getattr(getattr(exc, "orig", None), "sqlstate", None)
        logger.error(
            "Aprovisionamiento fallido y revertido (%s, SQLSTATE %s)", type(exc).__name__, code
        )
        return 1
    logger.info("tenant_id=%s user_id=%s", result.tenant_id, result.user_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
