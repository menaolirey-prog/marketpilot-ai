"""Onboarding of a real company: pending drafts with evidence, as the owner, isolated, never approved."""
# ruff: noqa: F811

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, text

from marketpilot.db import onboard
from marketpilot.db.identity import IdentityRef
from marketpilot.db.tenancy import Actor, tenant_transaction

from .pg import PgUrls, app_engine
from .test_auth_api import admin  # noqa: F401


def package(slug: str) -> dict[str, Any]:
    url = {"evidence_type": "url", "reference": "https://empresa.example/pagina"}
    return {
        "company": {"name": "Empresa de prueba", "slug": slug},
        "entries": [
            {"kind": "business_profile", "evidence": [url],
             "fields": {"title": "Empresa de prueba", "description": "Descripción pública."}},
            {"kind": "service", "evidence": [url], "fields": {"title": "Servicio de consultoría"}},
        ],
        "pending_confirmation": ["Precio del servicio"],
    }  # fmt: skip


def test_package_validation_rejects_missing_evidence_and_unknown_fields(tmp_path: Path) -> None:
    good = package("empresa-x")
    path = tmp_path / "p.json"
    for bad in (
        {**good, "entries": [{**good["entries"][1], "evidence": []}]},
        {**good, "extra": 1},
        {
            **good,
            "entries": [{**good["entries"][1], "fields": {"title": "x", "price_amount": "10"}}],
        },
    ):
        path.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(onboard.OnboardError):
            onboard.load_package(path)


@pytest.mark.integration
def test_real_company_gets_only_pending_unapproved_records(
    pg: PgUrls, admin: Engine, tmp_path: Path
) -> None:
    slug = f"real-{uuid.uuid4().hex[:8]}"
    path = tmp_path / "p.json"
    path.write_text(json.dumps(package(slug)), encoding="utf-8")
    loaded = onboard.load_package(path)
    provisioner, app = create_engine(pg.provisioner), app_engine(pg.app)
    try:
        owner = IdentityRef("https://idp.example", f"sub-{uuid.uuid4().hex}")
        tenant, user = onboard.tenant_for(
            provisioner, loaded.company, owner, "owner@empresa.example"
        )
        assert len(onboard.register(app, tenant, user, loaded)) == 2
        assert onboard.register(app, tenant, user, loaded) == []  # idempotente
        with tenant_transaction(app, tenant, Actor(user, "owner")) as conn:
            assert conn.execute(text("SELECT count(*) FROM kb_authorized")).scalar_one() == 0
            assert conn.execute(text("SELECT count(*) FROM tenant_llm_settings")).scalar_one() == 0
        with admin.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT status, submitted_at, price_amount FROM kb_entry_versions WHERE tenant_id = :t"
                ),
                {"t": tenant},
            ).all()
            assert [tuple(r) for r in rows] == [("PENDIENTE", None, None)] * 2
            assert (
                conn.execute(
                    text("SELECT count(*) FROM kb_evidence WHERE tenant_id = :t"), {"t": tenant}
                ).scalar_one()
                == 2
            )
            assert (
                conn.execute(
                    text("SELECT is_demo FROM tenants WHERE id = :t"), {"t": tenant}
                ).scalar_one()
                is False
            )
        # La misma persona puede ser owner de una segunda empresa (usuario ya registrado).
        second = loaded.company.model_copy(update={"slug": f"{slug}-b"})
        tenant_b, same = onboard.tenant_for(
            provisioner, second, owner, "owner@empresa.example", user
        )
        assert same == user and tenant_b != tenant
        with pytest.raises(onboard.OnboardError, match="no corresponde"):
            onboard.register(
                app, tenant_b, user, loaded, IdentityRef("https://idp.example", "otro")
            )
        assert len(onboard.register(app, tenant_b, user, loaded, owner)) == 2
        with pytest.raises(onboard.OnboardError):  # otro usuario no puede registrar en esa empresa
            onboard.register(app, tenant, uuid.uuid4(), loaded)
    finally:
        provisioner.dispose()
        app.dispose()
