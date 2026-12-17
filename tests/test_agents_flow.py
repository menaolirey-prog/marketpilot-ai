"""E6/E7: flujo completo de agentes por la API (PostgreSQL 17 real, proveedor SIMULADO, IdP FALSO).

Corrección humana, re-verificación al aprobar, revalidación por cambios de KB, doble control,
aislamiento entre empresas, visibilidad de consumo, presupuesto agotado y barreras de la BD.
"""
# ruff: noqa: F811

import copy
import uuid
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from marketpilot.db.rls_audit import audit_all
from marketpilot.db.tenancy import Actor, tenant_transaction

from .e22b import Seeder
from .pg import PgUrls, app_engine
from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import cmd, configure_llm, current, in_review, new_campaign, world  # noqa: F401
from .test_kb_api import approve, approved, create, product, submit_ready, team, vurl  # noqa: F401

pytestmark = pytest.mark.integration


def artifacts(call: Caller, who: str, tenant: uuid.UUID, cid: str) -> list[dict[str, Any]]:
    r = call("GET", f"/v1/campaigns/{cid}/artifacts", who, tenant)
    assert r.status_code == 200, r.text
    assert r.json()["auto_publish"] is False
    code = r.json()["campaign_code"]  # Fase 15e: código corto y estable derivado del id
    assert code == "MP-" + cid.replace("-", "")[:6].upper()
    for art in r.json()["artifacts"]:
        links = art["entry_links"]  # solo el contenido lleva enlaces; sin enlaces registrados, null
        assert (art["kind"] == "content") == bool(links)
        assert all(v is None or code in v["url"] for v in links.values())
    return r.json()["artifacts"]  # type: ignore[no-any-return]


def latest(arts: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    return next(a for a in arts if a["kind"] == kind)  # vienen por versión descendente


def blocked_campaign(call: Caller, tenant: uuid.UUID) -> dict[str, Any]:
    c = in_review(call, tenant)
    ok = cmd(call, "approver1", tenant, c["id"], "APPROVE_STRATEGY", c["row_version"]).json()[
        "campaign"
    ]
    d: dict[str, Any] = cmd(
        call, "editor1", tenant, c["id"], "START_CONTENT", ok["row_version"]
    ).json()["campaign"]
    assert d["state"] == "CONTENIDO_BLOQUEADO"
    return d


def corrected(body: dict[str, Any], findings: list[dict[str, Any]]) -> dict[str, Any]:
    bad = {f["piece_id"] for f in findings}
    fixed = copy.deepcopy(body)
    fixed["pieces"] = [p for p in fixed["pieces"] if p["id"] not in bad]
    return fixed


def put_content(
    call: Caller, who: str, tenant: uuid.UUID, cid: str, body: dict[str, Any], version: int
) -> Any:
    return call(
        "PUT",
        f"/v1/campaigns/{cid}/content",
        who,
        tenant,
        json={"expected_version": version, "body": body},
    )


# ------------------------------------------------------------------ estrategia
def test_strategy_artifact_is_structured_traceable_and_simulated(call: Caller, world: Cast) -> None:
    c = in_review(call, world.t1)
    assert c["simulated_generation"] is True and c["generation_provider"] == "mock"
    s = latest(artifacts(call, "approver1", world.t1, c["id"]), "strategy")
    assert (s["status"], s["source"], s["provider"], s["simulated"]) == (
        "borrador",
        "agent",
        "mock",
        True,
    )
    body = s["body"]
    assert body["schema_version"] == "strategy.v1" and body["budget_basis"] == "propuesta"
    kb_ids = {r["version_id"] for r in c["kb_refs"]}
    assert body["verified_facts"] and all(
        f["kb_version_id"] in kb_ids for f in body["verified_facts"]
    )
    assert {b["channel"] for b in body["budget_allocation"]} == {"email", "instagram"}
    assert s["run"]["tokens_out"] > 0 and s["run"]["status"] == "ok"  # el aprobador ve el consumo
    assert (
        latest(artifacts(call, "viewer1", world.t1, c["id"]), "strategy")["run"] is None
    )  # el lector no


def test_reopen_strategy_creates_a_new_draft_and_replaces_dependent_content(
    call: Caller, world: Cast
) -> None:
    d = blocked_campaign(call, world.t1)
    r = cmd(call, "approver2", world.t1, d["id"], "REOPEN_STRATEGY", d["row_version"])
    assert r.status_code == 200 and r.json()["campaign"]["state"] == "ESTRATEGIA_EN_REVISION", (
        r.text
    )
    arts = artifacts(call, "approver1", world.t1, d["id"])
    strategies = [a for a in arts if a["kind"] == "strategy"]
    assert [(a["version_no"], a["status"]) for a in strategies] == [
        (2, "borrador"),
        (1, "reemplazado"),
    ]
    assert all(a["status"] == "reemplazado" for a in arts if a["kind"] == "content")
    again = cmd(
        call,
        "approver1",
        world.t1,
        d["id"],
        "APPROVE_STRATEGY",
        r.json()["campaign"]["row_version"],
    )
    assert again.status_code == 200 and again.json()["campaign"]["state"] == "ESTRATEGIA_APROBADA"


# ------------------------------------------------------------------ contenido, corrección y aprobación
def test_human_correction_is_reverified_and_approved_by_a_different_person(
    call: Caller, world: Cast
) -> None:
    d = blocked_campaign(call, world.t1)
    content = latest(artifacts(call, "editor1", world.t1, d["id"]), "content")
    check = content["latest_check"]
    assert check["result"] == "BLOQUEA" and check["verifier_version"] == "det-2"
    # Una corrección que mantiene un precio inventado vuelve a bloquearse.
    still_bad = corrected(content["body"], check["findings"])
    still_bad["pieces"][0]["body"] += " Ahora a 50 USD."
    assert (
        put_content(call, "editor2", world.t1, d["id"], still_bad, d["row_version"]).status_code
        == 200
    )
    again = cmd(call, "editor2", world.t1, d["id"], "REVALIDATE", d["row_version"]).json()[
        "campaign"
    ]
    assert again["state"] == "CONTENIDO_BLOQUEADO"
    # Corrección válida: se retira la variante con la promoción inventada.
    fixed = corrected(content["body"], check["findings"])
    r = put_content(call, "editor2", world.t1, d["id"], fixed, again["row_version"])
    assert r.status_code == 200, r.text
    human = latest(r.json()["artifacts"], "content")
    assert (human["source"], human["status"], human["created_by"]) == (
        "human_edit",
        "borrador",
        str(world.users["editor2"]),
    )
    ok = cmd(call, "editor2", world.t1, d["id"], "REVALIDATE", again["row_version"]).json()[
        "campaign"
    ]
    assert ok["state"] == "CONTENIDO_EN_REVISION"
    done = cmd(call, "approver1", world.t1, d["id"], "APPROVE_CONTENT", ok["row_version"])
    assert done.status_code == 200 and done.json()["campaign"]["state"] == "CONTENIDO_APROBADO"
    final = latest(artifacts(call, "viewer1", world.t1, d["id"]), "content")
    assert (final["status"], final["approved_by"]) == ("aprobado", str(world.users["approver1"]))
    assert (
        final["latest_check"]["reason"] == "approval" and final["latest_check"]["result"] == "PASA"
    )


def test_whoever_edited_the_content_cannot_approve_it(call: Caller, world: Cast) -> None:
    d = blocked_campaign(call, world.t1)
    content = latest(artifacts(call, "approver2", world.t1, d["id"]), "content")
    fixed = corrected(content["body"], content["latest_check"]["findings"])
    assert (
        put_content(call, "approver2", world.t1, d["id"], fixed, d["row_version"]).status_code
        == 200
    )
    ok = cmd(call, "editor1", world.t1, d["id"], "REVALIDATE", d["row_version"]).json()["campaign"]
    own = cmd(call, "approver2", world.t1, d["id"], "APPROVE_CONTENT", ok["row_version"])
    assert own.status_code == 403 and detail(own) == "author_cannot_approve"
    assert (
        cmd(call, "approver1", world.t1, d["id"], "APPROVE_CONTENT", ok["row_version"]).status_code
        == 200
    )


def test_content_edit_rules(call: Caller, world: Cast) -> None:
    d = blocked_campaign(call, world.t1)
    content = latest(artifacts(call, "editor1", world.t1, d["id"]), "content")
    fixed = corrected(content["body"], content["latest_check"]["findings"])
    assert (
        put_content(call, "viewer1", world.t1, d["id"], fixed, d["row_version"]).status_code == 403
    )
    assert (
        detail(put_content(call, "editor1", world.t1, d["id"], fixed, d["row_version"] - 1))
        == "stale_version"
    )
    assert (
        detail(put_content(call, "editor1", world.t1, d["id"], {"pieces": []}, d["row_version"]))
        == "invalid_content"
    )
    other_channel = copy.deepcopy(fixed)
    other_channel["pieces"][0]["channel"] = "whatsapp"
    assert (
        detail(put_content(call, "editor1", world.t1, d["id"], other_channel, d["row_version"]))
        == "invalid_content"
    )
    review = in_review(call, world.t1)
    assert (
        detail(put_content(call, "editor1", world.t1, review["id"], fixed, review["row_version"]))
        == "content_not_editable"
    )


def test_approval_reverifies_and_blocks_when_the_kb_source_changed(
    call: Caller, world: Cast, admin: Engine
) -> None:
    d = blocked_campaign(call, world.t1)
    ok = cmd(call, "editor1", world.t1, d["id"], "REGENERATE_CONTENT", d["row_version"]).json()[
        "campaign"
    ]
    assert ok["state"] == "CONTENIDO_EN_REVISION"
    kb = call("GET", "/v1/kb/entries", "approver1", world.t1).json()[0]
    v = call("GET", f"/v1/kb/entries/{kb['id']}", "approver1", world.t1).json()["latest"]
    assert (
        call(
            "POST", vurl(kb, v, "revoke"), "approver1", world.t1, json={"note": "precio retirado"}
        ).status_code
        == 200
    )
    content = latest(artifacts(call, "approver1", world.t1, d["id"]), "content")
    assert content["needs_revalidation"] is True and content["stale_reasons"] == ["revoked"]
    r = cmd(call, "approver1", world.t1, d["id"], "APPROVE_CONTENT", ok["row_version"])
    assert r.status_code == 409 and detail(r) in ("claims_blocked", "revalidation_required")
    assert current(call, "approver1", world.t1, d["id"])["state"] == "CONTENIDO_EN_REVISION"
    with admin.connect() as conn:
        checks = conn.execute(
            text(
                "SELECT result, reason FROM claim_checks WHERE campaign_id = :c ORDER BY checked_at"
            ),
            {"c": d["id"]},
        ).all()
    assert ("BLOQUEA", "approval") in [
        tuple(c) for c in checks
    ]  # el bloqueo al aprobar queda registrado
    assert all(
        a["status"] != "aprobado"
        for a in artifacts(call, "approver1", world.t1, d["id"])
        if a["kind"] == "content"
    )


def test_budget_exhausted_during_content_generation_fails_without_artifact(
    call: Caller, world: Cast, admin: Engine
) -> None:
    c = in_review(call, world.t1)
    ok = cmd(call, "approver1", world.t1, c["id"], "APPROVE_STRATEGY", c["row_version"]).json()[
        "campaign"
    ]
    with admin.begin() as conn:
        conn.execute(
            text("UPDATE usage_budgets SET limit_tokens = used_tokens WHERE tenant_id = :t"),
            {"t": world.t1},
        )
    d = cmd(call, "editor1", world.t1, c["id"], "START_CONTENT", ok["row_version"]).json()[
        "campaign"
    ]
    assert (d["state"], d["last_error_code"]) == ("FALLIDA", "BUDGET")
    assert not [a for a in artifacts(call, "editor1", world.t1, c["id"]) if a["kind"] == "content"]


def test_other_companies_cannot_read_or_edit_artifacts(call: Caller, world: Cast) -> None:
    d = blocked_campaign(call, world.t1)
    assert call("GET", f"/v1/campaigns/{d['id']}/artifacts", "other2", world.t2).status_code == 404
    assert put_content(
        call, "other2", world.t2, d["id"], {"x": 1}, d["row_version"]
    ).status_code in (404, 422)
    body = latest(artifacts(call, "editor1", world.t1, d["id"]), "content")["body"]
    assert put_content(call, "other2", world.t2, d["id"], body, d["row_version"]).status_code == 404


# ------------------------------------------------------------------ barreras de la base de datos
def test_database_requires_a_same_transaction_pass_check_and_a_strategy_artifact(
    pg: PgUrls, call: Caller, world: Cast
) -> None:
    d = blocked_campaign(call, world.t1)
    ok = cmd(call, "editor1", world.t1, d["id"], "REGENERATE_CONTENT", d["row_version"]).json()[
        "campaign"
    ]
    engine = app_engine(pg.app)
    try:
        approver = Actor(world.users["approver1"], "approver")
        with (
            pytest.raises(DBAPIError) as exc,
            tenant_transaction(engine, world.t1, approver) as conn,
        ):
            # El PASA de la validación es de OTRA transacción: no sirve para aprobar.
            conn.execute(
                text(
                    "INSERT INTO campaign_events (tenant_id, campaign_id, command, from_state, to_state, actor, row_version) "
                    "VALUES (:t, :c, 'APPROVE_CONTENT', 'CONTENIDO_EN_REVISION', 'CONTENIDO_APROBADO', :a, :v)"
                ),
                {
                    "t": world.t1,
                    "c": d["id"],
                    "a": f"user:{world.users['approver1']}",
                    "v": ok["row_version"] + 1,
                },
            )
        assert "claims_not_verified" in str(exc.value.orig)
        fresh = in_review(call, world.t1)
        with admin_conn(pg) as conn:
            conn.execute(text("SET LOCAL session_replication_role = replica"))
            conn.execute(
                text("UPDATE campaign_artifacts SET status = 'reemplazado' WHERE campaign_id = :c"),
                {"c": fresh["id"]},
            )
        with (
            pytest.raises(DBAPIError) as exc2,
            tenant_transaction(engine, world.t1, approver) as conn,
        ):
            conn.execute(
                text(
                    "INSERT INTO campaign_events (tenant_id, campaign_id, command, from_state, to_state, actor, row_version) "
                    "VALUES (:t, :c, 'APPROVE_STRATEGY', 'ESTRATEGIA_EN_REVISION', 'ESTRATEGIA_APROBADA', :a, :v)"
                ),
                {
                    "t": world.t1,
                    "c": fresh["id"],
                    "a": f"user:{world.users['approver1']}",
                    "v": fresh["row_version"] + 1,
                },
            )
        assert "no_strategy_artifact" in str(exc2.value.orig)
    finally:
        engine.dispose()


def admin_conn(pg: PgUrls) -> Any:
    from sqlalchemy import create_engine

    return create_engine(pg.admin).begin()


def test_artifacts_and_checks_are_immutable_and_only_the_system_creates_agent_artifacts(
    pg: PgUrls, call: Caller, world: Cast
) -> None:
    d = blocked_campaign(call, world.t1)
    engine = app_engine(pg.app)
    try:
        system = Actor.system()
        editor = Actor(world.users["editor1"], "editor")
        for sql in (
            "UPDATE campaign_artifacts SET body = '{}'::jsonb WHERE campaign_id = :c",
            "DELETE FROM campaign_artifacts WHERE campaign_id = :c",
            "UPDATE claim_checks SET result = 'PASA' WHERE campaign_id = :c",
            "DELETE FROM claim_checks WHERE campaign_id = :c",
        ):
            with pytest.raises(DBAPIError), tenant_transaction(engine, world.t1, system) as conn:
                assert conn.execute(text(sql), {"c": d["id"]}).rowcount > 0
        with pytest.raises(DBAPIError) as exc, tenant_transaction(engine, world.t1, editor) as conn:
            conn.execute(
                text(
                    "INSERT INTO campaign_artifacts (tenant_id, campaign_id, kind, version_no, source, schema_version, body, "
                    "llm_run_id, kb_snapshot_no) SELECT tenant_id, campaign_id, kind, 99, 'agent', schema_version, body, "
                    "llm_run_id, kb_snapshot_no FROM campaign_artifacts WHERE campaign_id = :c LIMIT 1"
                ),
                {"c": d["id"]},
            )
        assert (
            getattr(exc.value.orig, "sqlstate", None) == "42501"
        )  # un usuario no puede fingir salida de agente
    finally:
        engine.dispose()


def test_catalog_audit_is_clean_with_agent_tables(admin: Engine) -> None:
    with admin.connect() as conn:
        assert audit_all(conn) == []


# ------------------------------------------------------------------ proveedores en la API
def test_provider_status_and_settings_gate(call: Caller, world: Cast, seeder: Seeder) -> None:
    r = call("GET", "/v1/llm/providers", "admin1", world.t1)
    assert r.status_code == 200
    rows = {p["provider"]: p for p in r.json()}
    assert rows["mock"]["integration_status"] == "simulado"
    for name in ("groq", "gemini"):
        assert rows[name]["usable"] is False and rows[name]["integration_status"] in (
            "no_configurado",
            "pendiente_de_validacion",
        )
    assert call("GET", "/v1/llm/providers", "editor1", world.t1).status_code == 403
    put = call("PUT", "/v1/llm/settings", "admin1", world.t1,
               json={"provider": "groq", "model": "openai/gpt-oss-120b", "max_tokens": 2048})  # fmt: skip
    assert put.status_code == 409 and detail(put) == "provider_not_enabled"
    sneaky = call("PUT", "/v1/llm/settings", "admin1", world.t1,
                  json={"provider": "mock", "model": "x", "api_key": "sk-falsa"})  # fmt: skip  # pragma: allowlist secret
    assert sneaky.status_code == 422


def test_editor_can_keep_only_some_pieces_and_a_different_approver_approves(
    call: Caller, world: Cast
) -> None:
    """Fase 15f: elegir piezas solo quita piezas; la versión queda a nombre de quien elige y la aprueba otra persona."""
    d = blocked_campaign(call, world.t1)
    content = latest(artifacts(call, "editor1", world.t1, d["id"]), "content")
    fixed = corrected(content["body"], content["latest_check"]["findings"])
    assert put_content(call, "editor2", world.t1, d["id"], fixed, d["row_version"]).status_code == 200  # fmt: skip
    ok = cmd(call, "editor2", world.t1, d["id"], "REVALIDATE", d["row_version"]).json()["campaign"]
    assert ok["state"] == "CONTENIDO_EN_REVISION" and len(fixed["pieces"]) >= 2
    keep = fixed["pieces"][0]["id"]

    def select(who: str, ids: list[str]) -> Any:
        return call(
            "POST",
            f"/v1/campaigns/{d['id']}/content/select-pieces",
            who,
            world.t1,
            json={"expected_version": ok["row_version"], "piece_ids": ids},
        )

    assert select("viewer1", [keep]).status_code == 403  # solo quien puede editar
    assert select("editor1", ["no-existe"]).status_code == 422
    r = select("editor1", [keep])
    assert r.status_code == 200, r.text
    draft = latest(r.json()["artifacts"], "content")
    assert [p["id"] for p in draft["body"]["pieces"]] == [keep]
    assert len(draft["body"]["calendar"]) == 1  # el calendario se recalcula
    assert draft["created_by"] == str(world.users["editor1"])  # queda a nombre de quien elige
    assert draft["latest_check"]["result"] == "PASA"
    done = cmd(call, "approver1", world.t1, d["id"], "APPROVE_CONTENT", ok["row_version"])
    assert done.status_code == 200 and done.json()["campaign"]["state"] == "CONTENIDO_APROBADO"
    final = latest(artifacts(call, "viewer1", world.t1, d["id"]), "content")
    assert final["status"] == "aprobado" and [p["id"] for p in final["body"]["pieces"]] == [keep]


def test_reel_hook_options_are_readable_by_anyone_in_the_team_and_ranked(
    call: Caller, world: Cast
) -> None:
    """Fase 11b: cinco ganchos de reel por campaña, del mejor al peor puntaje."""
    c = in_review(call, world.t1)
    for who in ("viewer1", "editor1"):
        r = call("GET", f"/v1/campaigns/{c['id']}/reel-hooks", who, world.t1)
        assert r.status_code == 200, r.text
        options = r.json()["options"]
        assert r.json()["treatment"] in ("tu", "usted") and len(options) == 5
        assert [o["score"] for o in options] == sorted((o["score"] for o in options), reverse=True)
    assert (
        call("GET", f"/v1/campaigns/{uuid.uuid4()}/reel-hooks", "viewer1", world.t1).status_code
        == 404
    )


def test_weekly_plan_gives_five_to_seven_reel_sheets_and_rejects_other_counts(
    call: Caller, world: Cast
) -> None:
    """Fase 16f: plan semanal de hojas de rodaje, solo lectura y sin guardar nada."""
    c = in_review(call, world.t1)
    for who in ("viewer1", "editor1"):
        r = call("GET", f"/v1/campaigns/{c['id']}/weekly-plan?count=6", who, world.t1)
        assert r.status_code == 200, r.text
        sheets = r.json()["sheets"]
        assert r.json()["draft"] is True and len(sheets) == 6
        assert all(len(s["takes"]) >= 6 and s["best_day"] for s in sheets)
    assert (
        call("GET", f"/v1/campaigns/{c['id']}/weekly-plan?count=4", "editor1", world.t1).status_code
        == 422
    )
    assert (
        call("GET", f"/v1/campaigns/{uuid.uuid4()}/weekly-plan", "editor1", world.t1).status_code
        == 404
    )
