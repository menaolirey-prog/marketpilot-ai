"""CRM: deduplication, pipeline rules, explainable scoring, conversation intake and isolation."""
# ruff: noqa: F811

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, text

from marketpilot.crm import scoring
from marketpilot.db.rls_audit import audit_all

from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import world  # noqa: F401
from .test_kb_api import team  # noqa: F401

NOW = datetime.now(UTC)


def _assess(**over: Any) -> scoring.Assessment:
    base: dict[str, Any] = {
        "stage": "nuevo", "has_phone": False, "has_email": False, "consent": "desconocido",
        "customer_messages": [], "last_activity": None, "pending_followups": 0, "now": NOW,
    }  # fmt: skip
    return scoring.assess(**{**base, **over})


def test_every_point_has_a_reason_and_words_come_from_the_customer() -> None:
    hot = _assess(stage="calificado", has_phone=True, consent="otorgado",
                  customer_messages=["¿Cuánto cuesta? Quiero agendar una llamada"], last_activity=NOW)  # fmt: skip
    assert hot.level == "caliente" and sum(p.points for p in hot.points) == hot.score
    assert any("Cuánto cuesta" in p.reason for p in hot.points)
    assert "reunión" in hot.next_step and "consentimiento" not in hot.next_step
    assert _assess().level == "frio"


def test_next_step_respects_complaints_and_refused_contact() -> None:
    assert "queja" in _assess(customer_messages=["Tengo una queja"]).next_step
    assert _assess(consent="rechazado").next_step.startswith("No contactar")
    assert "confirmar el consentimiento" in _assess(customer_messages=["precio?"]).next_step
    stale = _assess(last_activity=NOW - timedelta(days=40), stage="propuesta")
    assert any(p.points < 0 for p in stale.points)


@pytest.mark.integration
def test_crm_flow_duplicates_stages_history_and_isolation(
    call: Caller, world: Cast, admin: Engine
) -> None:
    def post(who: str, path: str, body: Any = None, tenant: Any = world.t1) -> Any:
        return call("POST", f"/v1/crm{path}", who, tenant, json=body)

    person = {
        "name": "Persona Ficticia",
        "phone": "+52 55 1234 5678",
        "email": "persona@example.com",
    }
    assert post("viewer1", "/contacts", person).status_code == 403
    made = post("editor1", "/contacts", person).json()
    again = post("editor1", "/contacts", {"name": "Otra", "email": "PERSONA@example.com"}).json()
    assert again == {"id": made["id"], "duplicate": True}
    assert post("editor1", "/contacts", {"name": "X", "phone": "123"}).status_code == 422
    opp = post(
        "editor1", "/opportunities", {"contact_id": made["id"], "title": "Taller ficticio"}
    ).json()
    same = post(
        "editor1", "/opportunities", {"contact_id": made["id"], "title": "taller ficticio"}
    ).json()
    assert same == {"id": opp["id"], "duplicate": True}
    oid = opp["id"]
    assert (
        detail(post("editor1", f"/opportunities/{oid}/stage", {"stage": "perdido"}))
        == "lost_reason_required"
    )
    assert post("editor1", f"/opportunities/{oid}/stage", {"stage": "propuesta"}).status_code == 200
    due = (NOW + timedelta(days=1)).isoformat()
    follow = post("editor1", "/activities", {"contact_id": made["id"], "kind": "seguimiento", "body": "Llamar", "due_at": due}).json()  # fmt: skip
    done = {
        "contact_id": made["id"],
        "kind": "seguimiento_hecho",
        "body": "Hecho",
        "ref_id": follow["id"],
    }
    assert post("editor1", "/activities", done).status_code == 201
    assert detail(post("editor1", "/activities", done)) == "followup_not_pending"
    lost = {"stage": "perdido", "lost_reason": "Eligió otra opción"}
    assert post("editor1", f"/opportunities/{oid}/stage", lost).status_code == 200
    assert (
        detail(post("editor1", f"/opportunities/{oid}/stage", {"stage": "ganado"}))
        == "opportunity_closed"
    )
    card = call("GET", f"/v1/crm/contacts/{made['id']}", "viewer1", world.t1).json()
    assert card["phone"] == "+525512345678" and card["pending_followups"] == []
    assert [a["kind"] for a in card["activities"]].count("cambio_etapa") == 2
    pipe = call("GET", "/v1/crm/pipeline", "viewer1", world.t1).json()
    assert pipe["totals"]["perdido"]["count"] == 1

    convo = call("POST", "/v1/agents/conversations", "editor1", world.t1, json={"contact_name": "Cliente sintético"}).json()  # fmt: skip
    assert (
        detail(post("editor1", f"/from-conversation/{convo['id']}"))
        == "conversation_without_messages"
    )
    with admin.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO sandbox_messages (tenant_id, conversation_id, role, body) "
                "VALUES (:t, :c, 'cliente', '¿Cuánto cuesta el taller? Quiero inscribirme')"
            ),
            {"t": world.t1, "c": convo["id"]},
        )
    first = post("editor1", f"/from-conversation/{convo['id']}").json()
    second = post("editor1", f"/from-conversation/{convo['id']}").json()
    assert second["replayed"] and second["contact_id"] == first["contact_id"]
    assert second["opportunity_id"] == first["opportunity_id"]
    card = call("GET", f"/v1/crm/contacts/{first['contact_id']}", "viewer1", world.t1).json()
    assert card["synthetic"] and card["opportunities"][0]["stage"] == "calificado"
    assert card["opportunities"][0]["synthetic"] and len(card["pending_followups"]) == 1
    assert card["conversation"][0]["role"] == "cliente"

    assert call("GET", "/v1/crm/pipeline", "other2", world.t2).json()["opportunities"] == []
    assert call("GET", f"/v1/crm/contacts/{made['id']}", "other2", world.t2).status_code == 404
    assert (
        post(
            "other2", f"/opportunities/{oid}/stage", {"stage": "nuevo"}, tenant=world.t2
        ).status_code
        == 404
    )
    with admin.connect() as conn:
        assert audit_all(conn) == []
