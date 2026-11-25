"""Onboards a REAL (non-demo) company from a JSON package. Operator tool; never exposed by the API.

    MARKETPILOT_PROVISIONER_DATABASE_URL=...  MARKETPILOT_DATABASE_URL=...
    python -m marketpilot.db.onboard company.json --owner-issuer https://idp --owner-subject <sub> \
        --owner-email person@company.com

1. Creates the tenant and its owner with the existing provisioning (idempotent by slug).
2. Registers the knowledge base AS THE OWNER through the application role (same RLS, validation and
   audit as the API). Every record stays PENDING: nothing is submitted or approved. Approval needs
   evidence, validity and a different person than the author.
No LLM provider or budget is configured, so nothing can be sent to any model.
"""

import argparse
import json
import logging
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Engine, create_engine, text

from marketpilot.api.kb import EvidenceIn, KbFields, _create_entry, _slug
from marketpilot.db import provision
from marketpilot.db.identity import IdentityRef
from marketpilot.db.tenancy import Actor, tenant_transaction

logger = logging.getLogger("marketpilot.onboard")


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompanyIn(_M):
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")


class EntryIn(_M):
    kind: Literal["business_profile", "product", "service"]
    fields: KbFields
    evidence: list[EvidenceIn] = Field(min_length=1, max_length=10)


class Package(_M):
    company: CompanyIn
    entries: list[EntryIn] = Field(min_length=1, max_length=100)
    # Reported to the operator only: never stored in the KB, so it can never reach an ad.
    pending_confirmation: list[str] = Field(default_factory=list, max_length=100)


class OnboardError(Exception):
    pass


def tenant_for(provisioner: Engine, company: CompanyIn, owner: IdentityRef,
               email: str, existing_user_id: uuid.UUID | None = None) -> tuple[uuid.UUID, uuid.UUID]:  # fmt: skip
    """(tenant_id, owner user_id) of a new real tenant (existing provisioning, audited)."""
    try:
        created = provision.provision_tenant(
            provisioner, name=company.name, slug=company.slug, owner=owner, owner_email=email,
            operator="onboard-cli", is_demo=False, existing_user_id=existing_user_id,
        )  # fmt: skip
        return created.tenant_id, created.user_id
    except Exception as exc:
        raise OnboardError(
            f"no se pudo aprovisionar '{company.slug}' ({type(exc).__name__}): ¿ya existe el slug?"
        ) from None


def register(
    app: Engine, tenant_id: uuid.UUID, user_id: uuid.UUID, package: Package,
    identity: IdentityRef | None = None,
) -> list[str]:  # fmt: skip
    """Creates the missing KB entries as PENDING drafts with their evidence; returns the new keys."""
    access = SimpleNamespace(tenant_id=tenant_id, principal=SimpleNamespace(user_id=user_id))
    request = SimpleNamespace(client=None)
    actor = Actor(user_id, "owner")
    created: list[str] = []
    with tenant_transaction(app, tenant_id, actor) as conn:
        tenant = conn.execute(
            text("SELECT is_demo FROM tenants WHERE id = :i"), {"i": tenant_id}
        ).one_or_none()
        role = conn.execute(
            text("SELECT role FROM memberships WHERE user_id = :u"), {"u": user_id}
        ).scalar_one_or_none()
        if tenant is None or role != "owner":
            raise OnboardError("el usuario indicado no es owner de esa empresa")
        if identity is not None:
            found = conn.execute(
                text("SELECT idp_issuer, idp_subject FROM users WHERE id = :u"), {"u": user_id}
            ).one_or_none()
            if found is None or tuple(found) != (identity.issuer, identity.subject):
                raise OnboardError(
                    "--owner-user-id no corresponde a esa identidad: no se registra nada"
                )
        if tenant.is_demo:
            raise OnboardError(
                "la empresa es de demostración: no se mezclan datos reales con la demo"
            )
        for entry in package.entries:
            key = "profile" if entry.kind == "business_profile" else _slug(entry.fields.title)
            exists = conn.execute(
                text("SELECT 1 FROM kb_entries WHERE kind = :k AND key = :key"),
                {"k": entry.kind, "key": key},
            ).first()
            if exists:
                continue
            entry_id = _create_entry(conn, access, request, entry.kind, key, entry.fields)  # type: ignore[arg-type]
            version = conn.execute(
                text("SELECT id FROM kb_entry_versions WHERE entry_id = :e"), {"e": entry_id}
            ).scalar_one()
            for evidence in entry.evidence:
                conn.execute(
                    text(
                        "INSERT INTO kb_evidence (tenant_id, version_id, evidence_type, reference, "
                        "captured_at, checksum, note, registered_by) "
                        "VALUES (:t, :v, :type, :ref, :cap, :sum, :note, :u)"
                    ),
                    {"t": tenant_id, "v": version, "type": evidence.evidence_type,
                     "ref": evidence.reference, "cap": evidence.captured_at, "sum": evidence.checksum,
                     "note": evidence.note, "u": user_id},
                )  # fmt: skip
            created.append(f"{entry.kind}:{key}")
    return created


def load_package(path: Path) -> Package:
    try:
        return Package.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, ValidationError) as exc:
        raise OnboardError(f"paquete no válido: {str(exc)[:600]}") from None


def main(argv: list[str] | None = None, environ: Any = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    env = environ if environ is not None else os.environ
    parser = argparse.ArgumentParser(
        description="Incorpora una empresa real desde un paquete JSON."
    )
    parser.add_argument("package", type=Path)
    parser.add_argument("--owner-issuer", required=True)
    parser.add_argument("--owner-subject", required=True)
    parser.add_argument("--owner-email", required=True)
    parser.add_argument(
        "--owner-user-id",
        type=uuid.UUID,
        help="usuario YA registrado que será owner (se comprueba que su identidad coincide)",
    )
    parser.add_argument("--check", action="store_true", help="solo valida el paquete")
    args = parser.parse_args(argv)
    try:
        package = load_package(args.package)
        if args.check:
            logger.info("paquete válido: %d registros", len(package.entries))
            return 0
        app = create_engine(env["MARKETPILOT_DATABASE_URL"])
        prov = create_engine(env["MARKETPILOT_PROVISIONER_DATABASE_URL"])
        try:
            owner = IdentityRef(args.owner_issuer, args.owner_subject)
            tenant_id, user_id = tenant_for(
                prov, package.company, owner, args.owner_email, args.owner_user_id
            )
            created = register(app, tenant_id, user_id, package, owner)
        finally:
            app.dispose()
            prov.dispose()
    except OnboardError as exc:
        logger.error("%s", exc)
        return 1
    except KeyError as exc:
        logger.error("falta la variable de entorno %s", exc)
        return 2
    logger.info("tenant_id=%s registros pendientes creados: %d", tenant_id, len(created))
    for item in package.pending_confirmation:
        logger.info("PENDIENTE DE CONFIRMAR: %s", item)
    return 0


if __name__ == "__main__":
    sys.exit(main())
