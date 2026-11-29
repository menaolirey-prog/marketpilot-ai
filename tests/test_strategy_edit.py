"""Human strategy edits: verified, versioned, audited, still pending approval (real PostgreSQL)."""
# ruff: noqa: F811

from typing import Any

import pytest
from sqlalchemy import Engine, text

from .test_agents_flow import artifacts, latest
from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import cmd, new_campaign, world  # noqa: F401
from .test_kb_api import team  # noqa: F401


@pytest.mark.integration
def test_edit_is_verified_versioned_and_pending(call: Caller, world: Cast, admin: Engine) -> None:
    tenant = world.t1
    campaign = new_campaign(call, "editor1", tenant)
    current = cmd(call, "editor1", tenant, campaign["id"], "SUBMIT_BRIEF", campaign["row_version"])
    d = current.json()["campaign"]
    assert d["state"] == "ESTRATEGIA_EN_REVISION", d
    original = latest(artifacts(call, "editor1", tenant, d["id"]), "strategy")

    def runs() -> int:
        with admin.connect() as conn:
            return int(
                conn.execute(
                    text("SELECT count(*) FROM llm_runs WHERE tenant_id = :t"), {"t": tenant}
                ).scalar_one()
            )

    before = runs()
    edited = {**original["body"], "summary": "Campaña para recibir consultas."}

    def put(who: str, body: Any, base: int, t: Any = tenant) -> Any:
        payload = {"expected_version": d["row_version"], "base_version_no": base, "body": body}
        return call("PUT", f"/v1/campaigns/{d['id']}/strategy", who, t, json=payload)

    assert put("viewer1", edited, original["version_no"]).status_code == 403
    assert put("other2", edited, original["version_no"], world.t2).status_code == 404

    unsupported = {**edited, "summary": "Garantizamos resultados y damos un 90 % de descuento."}
    blocked = put("admin1", unsupported, original["version_no"])
    assert blocked.status_code == 422 and blocked.json()["detail"]["code"] == "strategy_blocked"
    assert latest(artifacts(call, "editor1", tenant, d["id"]), "strategy")["id"] == original["id"]

    facts = [*edited["verified_facts"]]
    invented = {
        **edited,
        "verified_facts": [{**facts[0], "statement": "Texto inventado"}, *facts[1:]],
    }
    rejected = put("admin1", invented, original["version_no"])
    assert rejected.json()["detail"]["problems"] == ["hecho_verificado_modificado"]

    saved = put("admin1", edited, original["version_no"])
    assert saved.status_code == 200, saved.text
    new = latest(artifacts(call, "editor1", tenant, d["id"]), "strategy")
    assert new["version_no"] == original["version_no"] + 1
    assert (new["source"], new["status"]) == ("human_edit", "borrador")
    assert new["created_by"] == str(world.users["admin1"])
    assert new["latest_check"]["result"] == "PASA"
    old = next(a for a in artifacts(call, "editor1", tenant, d["id"]) if a["id"] == original["id"])
    assert old["status"] == "reemplazado" and old["body"] == original["body"]
    assert runs() == before
    with admin.connect() as conn:
        who = conn.execute(
            text(
                "SELECT actor FROM audit_log WHERE action = 'campaign.strategy_edited' AND tenant_id = :t"
            ),
            {"t": tenant},
        ).scalar_one()
    assert who == f"user:{world.users['admin1']}"

    # A stale base cannot overwrite, the state is unchanged, and another person approves.
    assert detail(put("admin1", edited, original["version_no"])) == "stale_version"
    state = call("GET", f"/v1/campaigns/{d['id']}", "editor1", tenant).json()
    assert state["state"] == "ESTRATEGIA_EN_REVISION" and state["row_version"] == d["row_version"]
    approved = cmd(call, "approver1", tenant, d["id"], "APPROVE_STRATEGY", d["row_version"])
    assert approved.status_code == 200, approved.text
    assert approved.json()["campaign"]["state"] == "ESTRATEGIA_APROBADA"
    assert runs() == before
