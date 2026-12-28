"""One-step campaigns: chained generation, one review of the whole package, four eyes intact."""
# ruff: noqa: F811

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import Engine, text

from marketpilot.campaigns.dates import suggested_dates

from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import brief, cmd, current, new_campaign, world  # noqa: F401
from .test_creative import KIT
from .test_kb_api import team  # noqa: F401


def _cal(*days: tuple[str, int, str]) -> list[Any]:
    return [SimpleNamespace(piece_id=p, week=w, day=d) for p, w, d in days]


def test_dates_start_next_monday_and_keep_the_suggested_days() -> None:
    today = date(2026, 12, 28)  # lunes
    out = suggested_dates(_cal(("b", 2, "miércoles"), ("a", 1, "martes")), today)
    assert out == {"a": date(2027, 1, 5), "b": date(2027, 1, 13)}
    assert suggested_dates([], today, date(2027, 1, 11)) == {}


@pytest.mark.parametrize("days_left", [1, 2, 5, 14])
def test_dates_fit_before_the_offer_starts_and_keep_their_order(days_left: int) -> None:
    today = date(2026, 12, 28)
    event = today + timedelta(days=days_left)
    calendar = _cal(("a", 1, "lunes"), ("b", 2, "martes"), ("c", 4, "viernes"))
    out = suggested_dates(calendar, today, event)
    assert list(out) == ["a", "b", "c"] and list(out.values()) == sorted(out.values())
    assert min(out.values()) > today
    # Con un solo día de margen no cabe nada antes del inicio: sale mañana.
    assert max(out.values()) < event or days_left == 1


def _prepare(call: Caller, who: str, tenant: uuid.UUID, **over: Any) -> Any:
    return call("POST", "/v1/packages", who, tenant, json=brief(**over))


def _kit(call: Caller, tenant: uuid.UUID, accent: str = "#d9480f") -> str:
    kit = call(
        "POST", "/v1/creative/brand-kits", "approver1", tenant, json={**KIT, "accent": accent}
    )
    kid = str(kit.json()["id"])
    ok = call("POST", f"/v1/creative/brand-kits/{kid}/approve", "approver2", tenant)
    assert ok.status_code == 200, ok.text
    return kid


def _get(call: Caller, who: str, tenant: uuid.UUID, cid: str) -> dict[str, Any]:
    r = call("GET", f"/v1/packages/{cid}", who, tenant)
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


@pytest.mark.integration
def test_one_request_prepares_everything_and_one_person_approves_it(
    call: Caller, world: Cast, admin: Engine
) -> None:
    kit = _kit(call, world.t1)
    event = (datetime.now(UTC) + timedelta(days=10)).date()
    r = _prepare(call, "editor1", world.t1, channels=["email", "instagram"], event_date=str(event))
    assert r.status_code == 202, r.text
    cid = r.json()["id"]
    detail_ = current(call, "editor1", world.t1, cid)
    # El simulador inventa una promoción: el verificador la bloquea y se reescribe una sola vez.
    assert [e["command"] for e in detail_["events"]] == [
        "SUBMIT_BRIEF", "STRATEGY_READY", "AUTO_CONTINUE", "CONTENT_READY", "VALIDATION_BLOCKED",
        "AUTO_CONTINUE", "CONTENT_READY", "VALIDATION_PASSED",
    ]  # fmt: skip
    assert detail_["state"] == "CONTENIDO_EN_REVISION"

    package = _get(call, "approver1", world.t1, cid)
    assert package["can_approve"] and package["kit_id"] == kit and package["strategy"]
    assert _get(call, "editor1", world.t1, cid)["can_approve"] is False
    days = [datetime.fromisoformat(p["suggested_at"]) for p in package["pieces"]]
    assert days == sorted(days) and all(d.date() < event for d in days)
    social = [p for p in package["pieces"] if p["image_format"] and p["schedulable"]]
    assert social, package["pieces"]
    ref = social[0]["ref"]
    url = f"/v1/packages/{cid}/pieces/{ref}"
    shown = call("GET", f"{url}/preview", "approver1", world.t1)
    assert shown.status_code == 200 and shown.content[:4] == b"\x89PNG"
    body = {"kit_id": kit}
    early = call("POST", f"{url}/produce", "approver1", world.t1, json=body)
    assert detail(early) == "content_not_approved"

    # Nada quedó aprobado todavía; quien la pidió no puede aprobarla.
    with admin.connect() as conn:
        sql = text(
            "SELECT count(*) FROM campaign_artifacts WHERE campaign_id = :c AND approved_by IS NOT NULL"
        )
        assert conn.execute(sql, {"c": cid}).scalar_one() == 0
    version = package["row_version"]
    assert cmd(call, "editor1", world.t1, cid, "APPROVE_CONTENT", version).status_code == 403
    done = cmd(call, "approver1", world.t1, cid, "APPROVE_CONTENT", version)
    assert done.json()["campaign"]["state"] == "CONTENIDO_APROBADO", done.text

    assert call("POST", f"{url}/produce", "editor1", world.t1, json=body).status_code == 403
    made = call("POST", f"{url}/produce", "approver1", world.t1, json=body)
    assert made.status_code == 200, made.text
    again = call("POST", f"{url}/produce", "approver1", world.t1, json=body)
    assert again.json() == made.json()  # repetir no duplica nada
    after = next(p for p in _get(call, "viewer1", world.t1, cid)["pieces"] if p["ref"] == ref)
    assert after["produced"] and after["publication"]["mode"] == "DEMO"
    with admin.connect() as conn:
        rows = conn.execute(
            text("SELECT created_by, approved_by FROM creative_pieces WHERE campaign_id = :c"),
            {"c": cid},
        ).all()
        kinds = conn.execute(
            text(
                "SELECT kind, approved_by FROM campaign_artifacts WHERE campaign_id = :c AND status = 'aprobado'"
            ),
            {"c": cid},
        ).all()
    assert rows and {(r.created_by, r.approved_by) for r in rows} == {
        (world.users["editor1"], world.users["approver1"])
    }
    assert {(k.kind, k.approved_by) for k in kinds} == {
        ("strategy", world.users["approver1"]), ("content", world.users["approver1"])
    }  # fmt: skip


@pytest.mark.integration
def test_the_author_never_produces_and_a_changed_kit_needs_a_new_look(
    call: Caller, world: Cast
) -> None:
    kit = _kit(call, world.t1)
    # Aunque su rol pueda aprobar, quien pidió la campaña no aprueba ni produce la suya.
    cid = _prepare(call, "approver1", world.t1, channels=["instagram"]).json()["id"]
    package = _get(call, "approver1", world.t1, cid)
    assert package["state"] == "CONTENIDO_EN_REVISION" and package["can_approve"] is False
    version = package["row_version"]
    assert cmd(call, "approver1", world.t1, cid, "APPROVE_CONTENT", version).status_code == 403
    assert cmd(call, "approver2", world.t1, cid, "APPROVE_CONTENT", version).status_code == 200
    ref = next(p["ref"] for p in package["pieces"] if p["image_format"])
    url = f"/v1/packages/{cid}/pieces/{ref}/produce"
    own = call("POST", url, "approver1", world.t1, json={"kit_id": kit})
    assert own.status_code == 403 and detail(own) == "author_cannot_approve"
    _kit(call, world.t1, accent="#8a1c1c")
    changed = call("POST", url, "approver2", world.t1, json={"kit_id": kit})
    assert changed.status_code == 409 and detail(changed) == "brand_kit_changed"


@pytest.mark.integration
def test_packages_are_isolated_and_only_for_one_step_campaigns(
    call: Caller, world: Cast, admin: Engine
) -> None:
    assert _prepare(call, "viewer1", world.t1).status_code == 403
    past = _prepare(call, "editor1", world.t1, event_date="2020-01-01")
    assert past.status_code == 422 and detail(past) == "event_date_in_the_past"
    empty = _prepare(call, "other2", world.t2)
    assert empty.status_code == 409 and detail(empty) == "kb_required"
    assert call("GET", "/v1/campaigns", "other2", world.t2).json() == []  # sin borrador huérfano

    cid = _prepare(call, "editor1", world.t1).json()["id"]
    assert call("GET", f"/v1/packages/{cid}", "other2", world.t2).status_code == 404
    manual = new_campaign(call, "editor1", world.t1)
    assert call("GET", f"/v1/packages/{manual['id']}", "editor1", world.t1).status_code == 404

    # La base de datos no deja activar el modo después ni continuar sola una campaña manual.
    with pytest.raises(Exception, match="camp_err"), admin.begin() as conn:
        conn.execute(
            text("UPDATE campaigns SET autopilot = true WHERE id = :i"), {"i": manual["id"]}
        )
    r = cmd(call, "editor1", world.t1, manual["id"], "SUBMIT_BRIEF", manual["row_version"])
    assert r.json()["campaign"]["state"] == "ESTRATEGIA_EN_REVISION"
    with pytest.raises(Exception, match="camp_err:invalid_transition"), admin.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO campaign_events (tenant_id, campaign_id, row_version, command, from_state, to_state, actor) "
                "VALUES (:t, :c, 3, 'AUTO_CONTINUE', 'ESTRATEGIA_EN_REVISION', 'GENERANDO_CONTENIDO', 'system:orchestrator')"
            ),
            {"t": world.t1, "c": manual["id"]},
        )


@pytest.mark.integration
def test_readiness_says_what_is_missing(call: Caller, world: Cast) -> None:
    got = call("GET", "/v1/packages/readiness", "viewer1", world.t1).json()
    assert got["offers"] >= 1 and got["brand_kit"] is False and got["ai"] == "simulada"
    _kit(call, world.t1)
    assert call("GET", "/v1/packages/readiness", "viewer1", world.t1).json()["brand_kit"] is True
    other = call("GET", "/v1/packages/readiness", "other2", world.t2).json()
    assert (other["profile"], other["offers"], other["brand_kit"]) == (False, 0, False)
