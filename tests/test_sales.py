"""Quotes (catalogue prices, versions, four eyes, never sent by the system), PDF, and internal agenda."""
# ruff: noqa: F811

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine, text

from marketpilot.crm import pdf
from marketpilot.crm import quotes as q
from marketpilot.db.rls_audit import audit_all

from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import world  # noqa: F401
from .test_kb_api import approved, team  # noqa: F401


def test_totals_round_per_line_and_tax_is_optional() -> None:
    lines = [
        q.Line("A", Decimal("3"), Decimal("33.333"), None),
        q.Line("B", Decimal("1"), Decimal("0.005"), "k"),
    ]
    assert [x.amount for x in lines] == [Decimal("100.00"), Decimal("0.01")]
    assert q.totals(lines, None) == q.Totals(Decimal("100.01"), Decimal("0.00"), Decimal("100.01"))
    assert q.totals(lines, Decimal("16")).tax == Decimal("16.00")


def _quote(status: str = "borrador", items: int = 2) -> dict[str, Any]:
    return {
        "number": 7, "version": 2, "status": status, "currency": "MXN",
        "created_at": datetime(2026, 12, 4, tzinfo=UTC), "valid_until": date(2026, 12, 19),
        "items": [{"description": f"Taller práctico ({n}) — ñandú ¿sí? (paréntesis)", "quantity": "2",
                   "unit_price": "1500.00", "amount": "3000.00", "kb_version_id": None if n else "x"}
                  for n in range(items)],
        "subtotal": Decimal("6000.00"), "tax_rate": Decimal("16"), "tax": Decimal("960.00"),
        "total": Decimal("6960.00"), "notes": "Nota", "sha256": "a" * 64,
    }  # fmt: skip


def test_pdf_is_valid_deterministic_paginated_and_shows_status() -> None:
    one = q.document(_quote(), "Empresa Ficticia", "Ana", "Org", ["Curso: condiciones"])
    assert one.startswith(b"%PDF-1.4") and one.rstrip().endswith(b"%%EOF")
    assert one == q.document(_quote(), "Empresa Ficticia", "Ana", "Org", ["Curso: condiciones"])
    assert b"BORRADOR" in one and "ñandú".encode("cp1252") in one and b"\\(par" in one
    assert (
        b"COT-2026-0007" in one and b"6.960,00 MXN" in one and b"Precio indicado manualmente" in one
    )
    xref = int(re.search(rb"startxref\n(\d+)", one).group(1))  # type: ignore[union-attr]
    assert one[xref : xref + 4] == b"xref"
    long = q.document(_quote("aprobada", items=30), "E", "Ana", "", [])
    assert b"/Count 2" in long and b"BORRADOR" not in long
    assert pdf.wrap("uno dos tres", 10, 1) == ["uno", "dos", "tres"]


@pytest.mark.integration
def test_quotes_agenda_and_crm_link(call: Caller, world: Cast, admin: Engine) -> None:
    def post(who: str, path: str, body: Any = None, tenant: Any = world.t1) -> Any:
        return call("POST", f"/v1/crm{path}", who, tenant, json=body)

    course = approved(call, world.t1, price_currency="MXN", price_amount="1500.00")
    version_id = course["latest"]["id"]
    contact = post(
        "editor1", "/contacts", {"name": "Cliente Ficticio", "phone": "+525500001111"}
    ).json()
    opp = post(
        "editor1", "/opportunities", {"contact_id": contact["id"], "title": "Taller ficticio"}
    ).json()
    base = {"opportunity_id": opp["id"], "currency": "MXN", "tax_rate": "16"}
    bad = [{"kb_version_id": version_id, "unit_price": "1.00"}]
    assert (
        detail(post("editor1", "/quotes", {**base, "items": bad}))
        == "quote_price_differs_from_catalogue"
    )
    assert (
        detail(
            post(
                "editor1",
                "/quotes",
                {**base, "currency": "USD", "items": [{"kb_version_id": version_id}]},
            )
        )
        == "quote_item_without_price"
    )
    late = (date.today() + timedelta(days=200)).isoformat()
    assert (
        detail(
            post(
                "editor1",
                "/quotes",
                {**base, "valid_until": late, "items": [{"kb_version_id": version_id}]},
            )
        )
        == "quote_outlives_price"
    )
    assert (
        detail(post("editor1", "/quotes", {**base, "items": [{"description": "Extra"}]}))
        == "quote_manual_item_incomplete"
    )
    items = [
        {"kb_version_id": version_id, "quantity": "2"},
        {"description": "Material impreso", "unit_price": "100.00"},
    ]
    assert post("viewer1", "/quotes", {**base, "items": items}).status_code == 403
    v1 = post("editor1", "/quotes", {**base, "items": items}).json()
    assert v1["version"] == 1 and v1["total"] == "3596.00"  # (3000 + 100) * 1.16
    assert detail(post("editor1", f"/quotes/{v1['id']}/approve")) in (
        "forbidden",
        "insufficient_role",
    )
    assert (
        detail(post("editor1", f"/quotes/{v1['id']}/sent", {"channel": "correo"}))
        == "quote_not_approved"
    )

    v2 = post("editor1", "/quotes", {**base, "items": items[:1], "replaces": v1["id"]}).json()
    assert v2["number"] == v1["number"] and v2["version"] == 2
    listed = {
        r["id"]: r
        for r in call(
            "GET", f"/v1/crm/quotes?opportunity_id={opp['id']}", "viewer1", world.t1
        ).json()
    }
    assert (
        listed[v1["id"]]["status"] == "reemplazada" and listed[v2["id"]]["manual_prices"] is False
    )
    assert post("approver1", f"/quotes/{v2['id']}/approve").status_code == 200
    assert detail(post("approver1", f"/quotes/{v2['id']}/approve")) == "quote_invalid_transition"
    with admin.begin() as conn, pytest.raises(Exception, match="quote_err:immutable"):
        conn.execute(text("UPDATE crm_quotes SET total = 1 WHERE id = :i"), {"i": v2["id"]})

    document = call("GET", f"/v1/crm/quotes/{v2['id']}/pdf", "viewer1", world.t1)
    assert document.status_code == 200 and document.content.startswith(b"%PDF")
    assert b"Aprobada internamente" in document.content and b"Condiciones" in document.content
    assert (
        post(
            "editor1", f"/quotes/{v2['id']}/sent", {"channel": "correo", "note": "Lo envió Ana"}
        ).status_code
        == 200
    )
    assert post("editor1", f"/quotes/{v2['id']}/decision", {"accepted": True}).status_code == 200

    card = call("GET", f"/v1/crm/contacts/{contact['id']}", "viewer1", world.t1).json()
    assert card["opportunities"][0]["stage"] == "propuesta"
    assert card["opportunities"][0]["value_amount"] == "3480.00"
    bodies = " | ".join(a["body"] for a in card["activities"])
    assert (
        "aprobada internamente" in bodies
        and "enviada por una persona" in bodies
        and "aceptó" in bodies
    )

    start = datetime.now(UTC) + timedelta(days=2)
    meet = {"contact_id": contact["id"], "opportunity_id": opp["id"], "title": "Revisión de propuesta",
            "kind": "videollamada", "starts_at": start.isoformat(), "ends_at": (start + timedelta(hours=1)).isoformat()}  # fmt: skip
    made = post("editor1", "/appointments", meet).json()
    clash = {
        **meet,
        "starts_at": (start + timedelta(minutes=30)).isoformat(),
        "ends_at": (start + timedelta(hours=2)).isoformat(),
    }
    assert detail(post("editor1", "/appointments", clash)) == "appointment_overlap"
    assert post("approver1", "/appointments", clash).status_code == 201  # other person's agenda
    past = {
        **meet,
        "starts_at": (start - timedelta(days=5)).isoformat(),
        "ends_at": (start - timedelta(days=4, hours=23)).isoformat(),
    }
    assert detail(post("editor1", "/appointments", past)) == "appointment_in_past"
    ics = call("GET", f"/v1/crm/appointments/{made['id']}/ics", "viewer1", world.t1)
    assert "BEGIN:VEVENT" in ics.text and "Revisión de propuesta" in ics.text
    assert (
        detail(post("editor1", f"/appointments/{made['id']}/status", {"status": "realizada"}))
        == "appointment_outcome_required"
    )
    done = {"status": "realizada", "outcome": "Pidió ajustar fechas", "follow_up_days": 3}
    assert post("editor1", f"/appointments/{made['id']}/status", done).status_code == 200
    assert (
        detail(post("editor1", f"/appointments/{made['id']}/status", done)) == "appointment_closed"
    )
    board = call("GET", "/v1/crm/agenda?days=30", "viewer1", world.t1).json()
    assert {a["status"] for a in board["appointments"]} == {"realizada", "programada"}
    assert any("Seguimiento tras" in f["body"] for f in board["followups"])

    assert call("GET", "/v1/crm/quotes", "other2", world.t2).json() == []
    assert call("GET", f"/v1/crm/quotes/{v2['id']}/pdf", "other2", world.t2).status_code == 404
    assert call("GET", "/v1/crm/agenda", "other2", world.t2).json()["appointments"] == []
    with admin.connect() as conn:
        assert audit_all(conn) == []
