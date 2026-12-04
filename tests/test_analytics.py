"""Commercial analytics: funnel from history, observed vs simulated, no forecasts, CSV safety."""
# ruff: noqa: F811

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine

from marketpilot.analytics import commercial as calc
from marketpilot.api.analytics import _cell
from marketpilot.db.rls_audit import audit_all

from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import world  # noqa: F401
from .test_kb_api import team  # noqa: F401


def test_lost_deal_keeps_the_stage_it_reached() -> None:
    notes = ["Etapa: nuevo → propuesta", "Etapa: propuesta → perdido. Motivo: precio"]
    history = calc.stages_from_notes(notes)
    assert calc.FUNNEL[calc.furthest("perdido", history)] == "propuesta"
    assert calc.furthest("nuevo", []) == 0


def test_funnel_separates_origins_and_flags_small_samples() -> None:
    opps = [
        calc.Opp("ganado", False, ["nuevo", "calificado", "calificado", "ganado"]),
        calc.Opp("perdido", False, ["nuevo", "propuesta", "propuesta", "perdido"], lost_reason="precio"),
        calc.Opp("nuevo", False),
        calc.Opp("calificado", True),
    ]  # fmt: skip
    out = calc.funnel(opps)
    real, sim = out["observado"], out["simulado"]
    assert real["oportunidades"] == 3 and sim["oportunidades"] == 1
    assert real["alcanzaron"]["calificado"] == 2  # skipping a stage still counts as passing it
    assert real["conversion"][0] == {"de": "nuevo", "a": "calificado", "parte": 2, "total": 3,
                                     "porcentaje": 66.7, "muestra_insuficiente": True}  # fmt: skip
    assert real["tasa_cierre"]["porcentaje"] == 50.0 and real["motivos_perdida"] == [("precio", 1)]
    assert calc.funnel([])["observado"]["tasa_cierre"]["porcentaje"] is None


def test_money_is_summed_by_currency_never_converted_or_weighted() -> None:
    opps = [
        calc.Opp("propuesta", False, value=Decimal("100.50"), currency="MXN"),
        calc.Opp("negociacion", False, value=Decimal("10"), currency="USD"),
        calc.Opp("ganado", False, value=Decimal("200"), currency="MXN"),
        calc.Opp("perdido", False, value=Decimal("999"), currency="MXN"),
        calc.Opp("nuevo", False),
        calc.Opp("nuevo", True, value=Decimal("5"), currency="MXN"),
    ]
    real = calc.money(opps)["observado"]
    assert real["abierto"] == {"MXN": "100.50", "USD": "10"} and real["ganado"] == {"MXN": "200"}
    assert real["sin_valor"] == 1 and real["monedas"] == ["MXN", "USD"]
    assert calc.money(opps)["simulado"]["abierto"] == {"MXN": "5"}


def test_csv_cells_cannot_become_formulas() -> None:
    assert _cell("=HYPERLINK(1)") == "'=HYPERLINK(1)" and _cell("Ana") == "Ana"


@pytest.mark.integration
def test_dashboard_and_import_against_postgres(call: Caller, world: Cast, admin: Engine) -> None:
    def post(path: str, body: Any) -> Any:
        return call("POST", f"/v1/crm{path}", "editor1", world.t1, json=body)

    csv_text = (
        "nombre;telefono;correo;color\n"
        "Ana Ficticia;+52 55 1111 2222;ana@example.com;rojo\n"
        "Duplicada;+525511112222;;\n"
        "Sin datos válidos;123;;\n"
        "Beto Ficticio;;beto@example.com;\n"
    )
    dry = post("/import", {"csv": csv_text}).json()
    assert dry["dry_run"] and dry["created"] == 0 and dry["unknown_columns"] == ["color"]
    assert dry["summary"] == {"nuevo": 2, "duplicado_en_archivo": 1, "error": 1}
    done = post("/import", {"csv": csv_text, "dry_run": False}).json()
    assert done["created"] == 2
    again = post("/import", {"csv": csv_text}).json()
    assert again["summary"]["ya_existe"] == 2
    assert (
        call("POST", "/v1/crm/import", "viewer1", world.t1, json={"csv": csv_text}).status_code
        == 403
    )

    contacts = call("GET", "/v1/crm/contacts?q=Ana", "viewer1", world.t1).json()
    opp = post("/opportunities", {"contact_id": contacts[0]["id"], "title": "Taller ficticio",
                                  "value_amount": "1500.00", "value_currency": "MXN"}).json()  # fmt: skip
    post(f"/opportunities/{opp['id']}/stage", {"stage": "propuesta"})
    post(f"/opportunities/{opp['id']}/stage", {"stage": "perdido", "lost_reason": "Presupuesto"})
    due = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    post("/activities", {"contact_id": contacts[0]["id"], "kind": "seguimiento", "body": "Llamar", "due_at": due})  # fmt: skip
    convo = call("POST", "/v1/agents/conversations", "editor1", world.t1, json={"contact_name": "Prueba"}).json()  # fmt: skip

    board = call("GET", "/v1/analytics/commercial", "viewer1", world.t1).json()
    real = board["embudo"]["observado"]
    assert real["alcanzaron"]["propuesta"] == 1 and real["motivos_perdida"] == [["Presupuesto", 1]]
    assert board["valor_pipeline"]["observado"]["abierto"] == {}  # lost value is not pipeline
    assert board["leads"]["observado"]["por_origen"] == {"importacion": 2}
    assert board["seguimientos"]["observado"]["vencidos"] == 1
    assert board["whatsapp"]["simulado"]["conversaciones"] >= 1 and convo["id"]
    assert any("WhatsApp" in u["metrica"] for u in board["no_disponible"])
    assert all(c["alcance_e_interacciones"] == "no_disponible" for c in board["campanas"])

    exported = call("GET", "/v1/analytics/opportunities.csv", "viewer1", world.t1)
    assert exported.status_code == 200 and "Taller ficticio" in exported.text
    assert "propuesta" in exported.text and "observado" in exported.text
    other = call("GET", "/v1/analytics/commercial", "other2", world.t2).json()
    assert other["embudo"]["observado"]["oportunidades"] == 0
    with admin.connect() as conn:
        assert audit_all(conn) == []
