"""Business Knowledge Base: flujo completo, reglas de aprobación, aislamiento y concurrencia (API + PostgreSQL 17).

Datos 100 % ficticios. Los tokens los firma un emisor FALSO local.
"""

import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

import marketpilot.auth.deps as deps_module
from marketpilot.db.identity import ResolvedMembership

from .authkit import new_subject
from .e22b import Seeder
from .pg import PgUrls
from .test_auth_api import (  # noqa: F401  (fixtures compartidas)
    Caller,
    Cast,
    admin,
    call,
    cast,
    client,
    detail,
    fetcher,
    idp,
)

pytestmark = pytest.mark.integration
# ruff: noqa: F811


def iso(days: float = 0.0, seconds: float = 0.0) -> str:
    return (datetime.now(UTC) + timedelta(days=days, seconds=seconds)).isoformat()


def product(title: str = "Curso ficticio de Python", **over: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "title": title,
        "description": "Programa de ejemplo totalmente ficticio.",
        "features": ["Clases en vivo ficticias", "Proyecto final ficticio"],
        "conditions": "Condiciones ficticias de ejemplo.",
        "price_amount": "199.00",
        "price_currency": "USD",
        "valid_from": iso(-1),
        "valid_until": iso(30),
        "review_due_at": iso(20),
    }
    fields.update(over)
    return fields


DOC = {"evidence_type": "documento", "reference": "DOC-FICTICIO-001"}


@pytest.fixture
def team(cast: Cast, seeder: Seeder) -> Cast:
    """Añade a T1 un segundo editor y un segundo approver (para separar autor y aprobador)."""
    for name, role in (("editor2", "editor"), ("approver2", "approver")):
        cast.subjects[name] = new_subject()
        cast.users[name] = seeder.user(subject=cast.subjects[name])
        seeder.member(cast.t1, cast.users[name], role)
    return cast


def create(
    call: Caller, who: str, tenant: uuid.UUID, fields: dict[str, Any], kind: str = "product"
) -> dict[str, Any]:
    r = call("POST", "/v1/kb/entries", who, tenant, json={"kind": kind, "fields": fields})
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def vurl(entry: dict[str, Any], version: dict[str, Any], suffix: str) -> str:
    return f"/v1/kb/entries/{entry['id']}/versions/{version['id']}/{suffix}"


def submit_ready(
    call: Caller, who: str, tenant: uuid.UUID, entry: dict[str, Any]
) -> dict[str, Any]:
    v = entry["latest"]
    assert call("POST", vurl(entry, v, "evidence"), who, tenant, json=DOC).status_code == 201
    r = call(
        "POST", vurl(entry, v, "submit"), who, tenant, json={"rev": _rev(call, who, tenant, entry)}
    )
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def _rev(call: Caller, who: str, tenant: uuid.UUID, entry: dict[str, Any]) -> int:
    return int(call("GET", f"/v1/kb/entries/{entry['id']}", who, tenant).json()["latest"]["rev"])


def approve(call: Caller, who: str, tenant: uuid.UUID, entry: dict[str, Any]) -> Any:
    latest = call("GET", f"/v1/kb/entries/{entry['id']}", who, tenant).json()["latest"]
    return call("POST", vurl(entry, latest, "approve"), who, tenant, json={"rev": latest["rev"]})


def approved(
    call: Caller, tenant: uuid.UUID, title: str = "Curso ficticio de Python", **over: Any
) -> dict[str, Any]:
    entry = create(call, "editor1", tenant, product(title, **over))
    submit_ready(call, "editor1", tenant, entry)
    r = approve(call, "approver1", tenant, entry)
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


# ------------------------------------------------------------------ flujo completo
def test_full_flow_create_evidence_submit_approve_and_read_as_current(
    call: Caller, team: Cast
) -> None:
    entry = create(call, "editor1", team.t1, product())
    v1 = entry["latest"]
    assert v1["status"] == "PENDIENTE" and v1["derived"] == "borrador" and v1["version_no"] == 1
    assert v1["created_by"] == str(team.users["editor1"])
    # El lector no ve borradores ni evidencias.
    assert call("GET", "/v1/kb/entries", "viewer1", team.t1).json() == []
    assert call("GET", f"/v1/kb/entries/{entry['id']}", "viewer1", team.t1).status_code == 404
    assert call("GET", "/v1/kb/authorized", "viewer1", team.t1).json() == []
    ev = call("POST", vurl(entry, v1, "evidence"), "editor1", team.t1, json=DOC)
    assert ev.status_code == 201
    sub = call(
        "POST",
        vurl(entry, v1, "submit"),
        "editor1",
        team.t1,
        json={"rev": _rev(call, "editor1", team.t1, entry)},
    )
    assert sub.status_code == 200 and sub.json()["latest"]["derived"] == "en_revision"
    inbox = call("GET", "/v1/kb/approvals", "approver1", team.t1).json()
    assert [e["id"] for e in inbox] == [entry["id"]] and inbox[0]["latest"]["evidence"][0][
        "reference"
    ] == DOC["reference"]
    assert (
        call("GET", "/v1/kb/authorized", "viewer1", team.t1).json() == []
    )  # pendiente: no autorizado
    done = approve(call, "approver1", team.t1, entry)
    assert done.status_code == 200 and done.json()["latest"]["derived"] == "vigente"
    assert done.json()["latest"]["approved_by"] == str(team.users["approver1"])
    for who in (
        "viewer1",
        "editor1",
        "approver1",
        "owner1",
    ):  # información vigente para todos los roles
        rows = call("GET", "/v1/kb/authorized", who, team.t1).json()
        assert [r["entry_id"] for r in rows] == [entry["id"]]
        assert rows[0]["fields"]["price_amount"] == "199.00" and rows[0]["status"] == "APROBADO"
    assert call("GET", "/v1/kb/approvals", "approver1", team.t1).json() == []
    # El lector ya ve el registro aprobado, sin evidencias ni borradores.
    seen = call("GET", f"/v1/kb/entries/{entry['id']}", "viewer1", team.t1).json()
    assert seen["authorized"]["status"] == "APROBADO" and seen["latest"]["evidence"] in (None, [])


def test_business_profile_follows_the_same_lifecycle(call: Caller, team: Cast) -> None:
    assert call("GET", "/v1/kb/profile", "editor1", team.t1).json() is None
    body = {
        "fields": {
            "title": "Academia Ficticia Aurora",
            "description": "Institución educativa inventada.",
            "target_audience": "Adultos que aprenden tecnología (ficticio)",
            "value_proposition": "Aprender haciendo (ficticio)",
            "tone": "cercano y claro",
            "authorized_links": ["https://aurora.example.invalid"],
            "commercial_restrictions": ["No prometer empleo garantizado"],
            "valid_from": iso(-1),
        }
    }
    r = call("PUT", "/v1/kb/profile", "editor1", team.t1, json=body)
    assert (
        r.status_code == 200
        and r.json()["kind"] == "business_profile"
        and r.json()["key"] == "profile"
    )
    entry = r.json()
    assert (
        call("GET", "/v1/kb/profile", "viewer1", team.t1).json() is None
    )  # borrador invisible para el lector
    submit_ready(call, "editor1", team.t1, entry)
    assert approve(call, "approver1", team.t1, entry).status_code == 200
    prof = call("GET", "/v1/kb/profile", "viewer1", team.t1).json()
    assert prof["authorized"]["fields"]["tone"] == "cercano y claro"
    # Editar el perfil aprobado no lo altera: nace una versión pendiente.
    edited = call(
        "PUT",
        "/v1/kb/profile",
        "editor1",
        team.t1,
        json={"fields": {**body["fields"], "tone": "formal"}},
    ).json()
    assert (
        edited["latest"]["version_no"] == 2
        and edited["authorized"]["fields"]["tone"] == "cercano y claro"
    )


# ------------------------------------------------------------------ requisitos de aprobación (T-KB-1)
def test_submission_requires_verifiable_evidence_and_validity(call: Caller, team: Cast) -> None:
    entry = create(call, "editor1", team.t1, product())
    v = entry["latest"]
    r = call("POST", vurl(entry, v, "submit"), "editor1", team.t1, json={"rev": v["rev"]})
    assert r.status_code == 422 and detail(r) == "evidence_required"
    for weak in (
        {"evidence_type": "otro", "reference": "nota libre"},
        {
            "evidence_type": "url",
            "reference": "https://ejemplo.example.invalid/x",
        },  # sin captured_at/checksum
        {
            "evidence_type": "declaracion_firmada",
            "reference": "firma-1",
        },  # sin responsable en la nota
    ):
        assert (
            call("POST", vurl(entry, v, "evidence"), "editor1", team.t1, json=weak).status_code
            == 201
        )
    assert (
        detail(
            call(
                "POST",
                vurl(entry, v, "submit"),
                "editor1",
                team.t1,
                json={"rev": _rev(call, "editor1", team.t1, entry)},
            )
        )
        == "evidence_required"
    )
    good_url = {
        "evidence_type": "url",
        "reference": "https://ejemplo.example.invalid/y",
        "captured_at": iso(),
        "checksum": "a" * 64,
    }
    assert (
        call("POST", vurl(entry, v, "evidence"), "editor1", team.t1, json=good_url).status_code
        == 201
    )
    assert (
        call(
            "POST",
            vurl(entry, v, "submit"),
            "editor1",
            team.t1,
            json={"rev": _rev(call, "editor1", team.t1, entry)},
        ).status_code
        == 200
    )


def test_critical_types_need_validity_and_review_dates(call: Caller, team: Cast) -> None:
    entry = create(call, "editor1", team.t1, product(valid_until=None, review_due_at=None))
    v = entry["latest"]
    call("POST", vurl(entry, v, "evidence"), "editor1", team.t1, json=DOC)
    r = call(
        "POST",
        vurl(entry, v, "submit"),
        "editor1",
        team.t1,
        json={"rev": _rev(call, "editor1", team.t1, entry)},
    )
    assert r.status_code == 422 and detail(r) == "validity_required"
    # Sin precio ni fechas clave (tipo estable) basta con valid_from.
    stable = create(
        call,
        "editor1",
        team.t1,
        product(
            "Descripción ficticia",
            price_amount=None,
            price_currency=None,
            valid_until=None,
            review_due_at=None,
        ),
    )
    submit_ready(call, "editor1", team.t1, stable)
    assert approve(call, "approver1", team.t1, stable).status_code == 200


def test_input_validation(call: Caller, team: Cast) -> None:
    bad = [
        product(price_currency="usd"), product(price_amount="-1"), product(price_amount="10.123"),
        product(price_currency=None), product(valid_until=iso(-5)), product(review_due_at=iso(60)),
        product(authorized_links=["javascript:alert(1)"]), product(title="  "), product(unknown="x"),
    ]  # fmt: skip
    for fields in bad:
        r = call(
            "POST", "/v1/kb/entries", "editor1", team.t1, json={"kind": "product", "fields": fields}
        )
        assert r.status_code == 422, fields
    assert (
        call(
            "POST",
            "/v1/kb/entries",
            "editor1",
            team.t1,
            json={"kind": "business_profile", "fields": product()},
        ).status_code
        == 422
    )
    assert (
        call(
            "POST",
            "/v1/kb/entries",
            "editor1",
            team.t1,
            json={"kind": "product", "fields": product(), "tenant_id": str(team.t2)},
        ).status_code
        == 422
    )


# ------------------------------------------------------------------ autor distinto del aprobador (T-KB-1)
def test_author_cannot_approve_regardless_of_role(call: Caller, team: Cast) -> None:
    for who in ("approver1", "owner1"):  # roles con permiso de aprobar
        entry = create(call, who, team.t1, product(f"Producto de {who}"))
        submit_ready(call, who, team.t1, entry)
        r = approve(call, who, team.t1, entry)
        assert r.status_code == 403 and detail(r) == "author_cannot_approve", who
    # Otro aprobador sí puede aprobar lo del owner.
    entry = create(call, "owner1", team.t1, product("Producto del owner"))
    submit_ready(call, "owner1", team.t1, entry)
    assert approve(call, "approver1", team.t1, entry).status_code == 200


def test_last_editor_and_submitter_cannot_approve_either(call: Caller, team: Cast) -> None:
    entry = create(call, "editor1", team.t1, product())
    call("POST", vurl(entry, entry["latest"], "evidence"), "editor1", team.t1, json=DOC)
    call(
        "PUT",
        f"/v1/kb/entries/{entry['id']}/draft",
        "approver2",
        team.t1,
        json={"fields": product(description="retocado")},
    )
    latest = call("GET", f"/v1/kb/entries/{entry['id']}", "approver2", team.t1).json()["latest"]
    assert latest["last_edited_by"] == str(team.users["approver2"])
    call(
        "POST", vurl(entry, latest, "submit"), "approver1", team.t1, json={"rev": latest["rev"]}
    )  # envía approver1
    assert (
        detail(approve(call, "approver2", team.t1, entry)) == "author_cannot_approve"
    )  # último editor
    assert (
        detail(approve(call, "approver1", team.t1, entry)) == "author_cannot_approve"
    )  # quien envió
    assert approve(call, "owner1", team.t1, entry).status_code == 200  # una tercera persona sí


def test_only_approver_and_owner_can_decide(call: Caller, team: Cast) -> None:
    entry = create(call, "editor1", team.t1, product())
    submit_ready(call, "editor1", team.t1, entry)
    latest = call("GET", f"/v1/kb/entries/{entry['id']}", "editor1", team.t1).json()["latest"]
    for who in ("editor2", "admin1", "viewer1", "editor1"):
        for action, payload in (
            ("approve", {"rev": latest["rev"]}),
            ("reject", {"rev": latest["rev"], "note": "x"}),
        ):
            r = call("POST", vurl(entry, latest, action), who, team.t1, json=payload)
            assert r.status_code == 403 and detail(r) == "insufficient_role", (who, action)
    assert call("GET", "/v1/kb/approvals", "admin1", team.t1).status_code == 403
    assert call("GET", "/v1/kb/approvals", "editor1", team.t1).status_code == 403


def test_role_matrix_for_reading_and_writing(call: Caller, team: Cast) -> None:
    for who in ("viewer1",):
        assert (
            call(
                "POST",
                "/v1/kb/entries",
                who,
                team.t1,
                json={"kind": "product", "fields": product()},
            ).status_code
            == 403
        )
        assert (
            call("PUT", "/v1/kb/profile", who, team.t1, json={"fields": {"title": "x"}}).status_code
            == 403
        )
    for who in ("editor1", "approver1", "admin1", "owner1"):  # kb_write
        assert (
            call(
                "POST",
                "/v1/kb/entries",
                who,
                team.t1,
                json={"kind": "service", "fields": product(f"Servicio de {who}")},
            ).status_code
            == 201
        )
    entry = create(call, "editor1", team.t1, product())
    assert (
        call("GET", f"/v1/kb/entries/{entry['id']}/history", "viewer1", team.t1).status_code == 403
    )
    assert (
        call("GET", f"/v1/kb/entries/{entry['id']}/history", "editor1", team.t1).status_code == 200
    )


# ------------------------------------------------------------------ rechazo y revocación
def test_reject_returns_the_draft_with_a_note_and_allows_resubmission(
    call: Caller, team: Cast
) -> None:
    entry = create(call, "editor1", team.t1, product())
    submit_ready(call, "editor1", team.t1, entry)
    latest = call("GET", f"/v1/kb/entries/{entry['id']}", "approver1", team.t1).json()["latest"]
    assert (
        call(
            "POST",
            vurl(entry, latest, "reject"),
            "approver1",
            team.t1,
            json={"rev": latest["rev"], "note": ""},
        ).status_code
        == 422
    )
    r = call(
        "POST",
        vurl(entry, latest, "reject"),
        "approver1",
        team.t1,
        json={"rev": latest["rev"], "note": "Falta aclarar el precio"},
    )
    assert (
        r.status_code == 200
        and r.json()["latest"]["derived"] == "borrador"
        and r.json()["latest"]["review_note"] == "Falta aclarar el precio"
    )
    assert (
        call(
            "PUT",
            f"/v1/kb/entries/{entry['id']}/draft",
            "editor1",
            team.t1,
            json={"fields": product(description="aclarado")},
        ).status_code
        == 200
    )
    again = call(
        "POST",
        vurl(entry, latest, "submit"),
        "editor1",
        team.t1,
        json={"rev": _rev(call, "editor1", team.t1, entry)},
    )
    assert again.status_code == 200
    assert approve(call, "approver1", team.t1, entry).status_code == 200


def test_revoke_withdraws_the_information_and_never_resurrects_older_versions(
    call: Caller, team: Cast
) -> None:
    v1 = approved(call, team.t1)
    entry_id = v1["id"]
    edited = call(
        "PUT",
        f"/v1/kb/entries/{entry_id}/draft",
        "editor1",
        team.t1,
        json={"fields": product(price_amount="249.00")},
    ).json()
    submit_ready(call, "editor1", team.t1, edited)
    assert approve(call, "approver1", team.t1, edited).status_code == 200
    now = call("GET", "/v1/kb/authorized", "viewer1", team.t1).json()
    assert [r["fields"]["price_amount"] for r in now] == ["249.00"]
    latest = call("GET", f"/v1/kb/entries/{entry_id}", "approver1", team.t1).json()["latest"]
    assert (
        call("POST", vurl(v1, latest, "revoke"), "editor1", team.t1, json={"note": "x"}).status_code
        == 403
    )
    assert (
        call(
            "POST", vurl(v1, latest, "revoke"), "approver1", team.t1, json={"note": ""}
        ).status_code
        == 422
    )
    r = call(
        "POST", vurl(v1, latest, "revoke"), "approver1", team.t1, json={"note": "Precio retirado"}
    )
    assert r.status_code == 200 and r.json()["latest"]["derived"] == "borrador"
    # La v1 (precio viejo 199) NO vuelve a ser vigente: fue sustituida de forma permanente.
    assert call("GET", "/v1/kb/authorized", "viewer1", team.t1).json() == []
    versions = {v["version_no"]: v["derived"] for v in r.json()["versions"]}
    assert versions == {2: "borrador", 1: "sustituida"}


# ------------------------------------------------------------------ edición de lo aprobado (T-KB-4) y precio
def test_editing_an_approved_entry_creates_a_pending_version_and_the_approved_stays_valid(
    call: Caller, team: Cast
) -> None:
    v1 = approved(call, team.t1)
    approved_before = v1["latest"]
    r = call(
        "PUT",
        f"/v1/kb/entries/{v1['id']}/draft",
        "editor1",
        team.t1,
        json={"fields": product(price_amount="299.00")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["latest"]["version_no"] == 2 and body["latest"]["derived"] == "borrador"
    assert (
        body["authorized"]["version_no"] == 1
        and body["authorized"]["fields"]["price_amount"] == "199.00"
    )
    assert [
        row["fields"]["price_amount"]
        for row in call("GET", "/v1/kb/authorized", "viewer1", team.t1).json()
    ] == ["199.00"]
    # La versión aprobada no cambió ni un campo.
    old = next(v for v in body["versions"] if v["version_no"] == 1)
    assert (
        old["fields"] == approved_before["fields"]
        and old["status"] == "APROBADO"
        and old["rev"] == approved_before["rev"]
    )
    # Mientras la nueva espera revisión no se puede editar.
    submit_ready(call, "editor1", team.t1, body)
    assert (
        detail(
            call(
                "PUT",
                f"/v1/kb/entries/{v1['id']}/draft",
                "editor1",
                team.t1,
                json={"fields": product(price_amount="1.00")},
            )
        )
        == "awaiting_review"
    )
    assert [
        row["fields"]["price_amount"]
        for row in call("GET", "/v1/kb/authorized", "viewer1", team.t1).json()
    ] == ["199.00"]
    assert approve(call, "approver1", team.t1, body).status_code == 200
    assert [
        row["fields"]["price_amount"]
        for row in call("GET", "/v1/kb/authorized", "viewer1", team.t1).json()
    ] == ["299.00"]
    final = call("GET", f"/v1/kb/entries/{v1['id']}", "editor1", team.t1).json()
    assert {v["version_no"]: v["derived"] for v in final["versions"]} == {
        2: "vigente",
        1: "sustituida",
    }


def test_stale_revision_blocks_approving_content_the_approver_did_not_review(
    call: Caller, team: Cast
) -> None:
    entry = create(call, "editor1", team.t1, product())
    submit_ready(call, "editor1", team.t1, entry)
    latest = call("GET", f"/v1/kb/entries/{entry['id']}", "approver1", team.t1).json()["latest"]
    r = call(
        "POST",
        vurl(entry, latest, "approve"),
        "approver1",
        team.t1,
        json={"rev": latest["rev"] - 1},
    )
    assert r.status_code == 409 and detail(r) == "stale_revision"
    assert (
        call(
            "POST",
            vurl(entry, latest, "approve"),
            "approver1",
            team.t1,
            json={"rev": latest["rev"]},
        ).status_code
        == 200
    )
    again = call(
        "POST",
        vurl(entry, latest, "approve"),
        "approver2",
        team.t1,
        json={"rev": latest["rev"] + 1},
    )
    assert again.status_code == 409  # ya aprobada


# ------------------------------------------------------------------ evidencias
def test_evidence_only_on_drafts_and_history_is_kept(call: Caller, team: Cast) -> None:
    entry = create(call, "editor1", team.t1, product())
    v = entry["latest"]
    ev = call("POST", vurl(entry, v, "evidence"), "editor1", team.t1, json=DOC).json()
    assert (
        call("DELETE", vurl(entry, v, f"evidence/{ev['id']}"), "editor1", team.t1).status_code
        == 204
    )
    assert (
        call("DELETE", vurl(entry, v, f"evidence/{ev['id']}"), "editor1", team.t1).status_code
        == 404
    )
    submit_ready(call, "editor1", team.t1, entry)
    assert (
        detail(call("POST", vurl(entry, v, "evidence"), "editor1", team.t1, json=DOC))
        == "evidence_only_on_drafts"
    )
    ev2 = call("GET", f"/v1/kb/entries/{entry['id']}", "editor1", team.t1).json()["latest"][
        "evidence"
    ][0]
    assert (
        call("DELETE", vurl(entry, v, f"evidence/{ev2['id']}"), "editor1", team.t1).status_code
        == 409
    )
    assert call("POST", vurl(entry, v, "evidence"), "viewer1", team.t1, json=DOC).status_code == 403
    bad = {"evidence_type": "url", "reference": "ftp://x"}
    assert call("POST", vurl(entry, v, "evidence"), "editor1", team.t1, json=bad).status_code == 422


# ------------------------------------------------------------------ expiración de vigencia (T-KB-3)
def test_expired_information_stops_being_authorized(call: Caller, team: Cast) -> None:
    soon = approved(
        call,
        team.t1,
        "Oferta de vida corta",
        valid_from=iso(-1),
        valid_until=iso(seconds=4),
        review_due_at=iso(seconds=3),
    )
    assert [r["entry_id"] for r in call("GET", "/v1/kb/authorized", "viewer1", team.t1).json()] == [
        soon["id"]
    ]
    time.sleep(4.5)
    assert call("GET", "/v1/kb/authorized", "viewer1", team.t1).json() == []
    seen = call("GET", f"/v1/kb/entries/{soon['id']}", "approver1", team.t1).json()
    assert seen["latest"]["derived"] == "vencida" and seen["authorized"] is None


def test_overdue_review_expires_critical_information_even_before_valid_until(
    call: Caller, team: Cast
) -> None:
    entry = approved(
        call,
        team.t1,
        "Precio con revisión corta",
        valid_until=iso(30),
        review_due_at=iso(seconds=3),
    )
    assert len(call("GET", "/v1/kb/authorized", "viewer1", team.t1).json()) == 1
    time.sleep(3.5)
    assert call("GET", "/v1/kb/authorized", "viewer1", team.t1).json() == []
    assert (
        call("GET", f"/v1/kb/entries/{entry['id']}", "approver1", team.t1).json()["latest"][
            "derived"
        ]
        == "vencida"
    )


def test_stable_information_without_price_or_dates_only_needs_valid_from(
    call: Caller, team: Cast
) -> None:
    approved(
        call,
        team.t1,
        "Descripción estable",
        price_amount=None,
        price_currency=None,
        valid_until=None,
        review_due_at=None,
    )
    assert len(call("GET", "/v1/kb/authorized", "viewer1", team.t1).json()) == 1


# ------------------------------------------------------------------ aislamiento entre tenants
def test_other_tenants_cannot_read_or_change_the_knowledge_base(call: Caller, team: Cast) -> None:
    entry = approved(call, team.t1)
    draft = create(call, "editor1", team.t1, product("Borrador privado"))
    version = entry["latest"]
    # other2 es owner de T2: con su propio tenant no ve nada de T1, aunque conozca los ids.
    assert call("GET", "/v1/kb/entries", "other2", team.t2).json() == []
    assert call("GET", "/v1/kb/authorized", "other2", team.t2).json() == []
    for path in (
        f"/v1/kb/entries/{entry['id']}",
        f"/v1/kb/entries/{draft['id']}",
        f"/v1/kb/entries/{entry['id']}/history",
    ):
        assert call("GET", path, "other2", team.t2).status_code == 404, path
    r = call(
        "PUT",
        f"/v1/kb/entries/{entry['id']}/draft",
        "other2",
        team.t2,
        json={"fields": product(price_amount="1.00")},
    )
    assert r.status_code == 404
    assert (
        call(
            "POST", vurl(entry, version, "revoke"), "other2", team.t2, json={"note": "x"}
        ).status_code
        == 404
    )
    assert (
        call("POST", vurl(entry, version, "evidence"), "other2", team.t2, json=DOC).status_code
        == 404
    )
    # Con el tenant ajeno en la cabecera, el acceso se rechaza antes de tocar datos.
    assert detail(call("GET", "/v1/kb/entries", "other2", team.t1)) == "tenant_forbidden"
    # Y el propio T2 puede tener su catálogo sin mezclarse.
    mine = create(call, "other2", team.t2, product("Producto de T2"))
    assert [e["id"] for e in call("GET", "/v1/kb/entries", "other2", team.t2).json()] == [
        mine["id"]
    ]
    assert mine["id"] not in {
        e["id"] for e in call("GET", "/v1/kb/entries", "editor1", team.t1).json()
    }


def test_control_without_the_membership_check_reads_leak_but_writes_stay_denied(
    call: Caller, team: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = approved(call, team.t1)
    monkeypatch.setattr(
        deps_module,
        "membership_for",
        lambda principal, tid: ResolvedMembership(tid, "owner", "active"),
    )
    leak = call("GET", "/v1/kb/authorized", "other2", team.t1)
    assert leak.status_code == 200 and [r["entry_id"] for r in leak.json()] == [
        entry["id"]
    ]  # fuga (control)
    # La base de datos verifica al actor: un owner de T2 no puede escribir en T1 aunque la API se equivoque.
    w = call(
        "POST",
        "/v1/kb/entries",
        "other2",
        team.t1,
        json={"kind": "product", "fields": product("Intruso")},
    )
    assert w.status_code in (403,) and detail(w) == "forbidden"


def test_control_without_api_role_checks_the_database_still_enforces_roles(
    call: Caller, team: Cast, monkeypatch: pytest.MonkeyPatch, admin: Engine
) -> None:
    entry = create(call, "editor1", team.t1, product())
    submit_ready(call, "editor1", team.t1, entry)
    latest = call("GET", f"/v1/kb/entries/{entry['id']}", "approver1", team.t1).json()["latest"]
    monkeypatch.setattr(deps_module, "can", lambda role, action: True)
    # Un editor que "aprueba" (control del API retirado): lo detiene el trigger de la BD.
    r = call(
        "POST", vurl(entry, latest, "approve"), "editor2", team.t1, json={"rev": latest["rev"]}
    )
    assert r.status_code == 403 and detail(r) == "approver_role_required"
    # Un lector que escribe: lo detiene RLS.
    w = call(
        "POST",
        "/v1/kb/entries",
        "viewer1",
        team.t1,
        json={"kind": "product", "fields": product("Intruso")},
    )
    assert w.status_code == 403 and detail(w) == "forbidden"
    with admin.connect() as conn:
        status = conn.execute(
            text("SELECT status FROM kb_entry_versions WHERE id = :v"), {"v": latest["id"]}
        ).scalar_one()
    assert status == "PENDIENTE"


# ------------------------------------------------------------------ concurrencia
def _parallel(calls: list[Any]) -> list[Any]:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    barrier = threading.Barrier(len(calls), timeout=20)

    def run(fn: Any) -> Any:
        barrier.wait()
        return fn()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return [f.result() for f in [pool.submit(run, fn) for fn in calls]]


def test_two_approvers_approving_the_same_version_produce_exactly_one_approval(
    call: Caller, team: Cast, admin: Engine, pg: PgUrls, client: TestClient
) -> None:
    outcomes = []
    for i in range(8):
        entry = create(call, "editor1", team.t1, product(f"Producto concurrente {i}"))
        submit_ready(call, "editor1", team.t1, entry)
        latest = call("GET", f"/v1/kb/entries/{entry['id']}", "approver1", team.t1).json()["latest"]
        tokens = {w: call.token(w) for w in ("approver1", "approver2")}

        def attempt(
            who: str,
            latest: dict[str, Any] = latest,
            entry: dict[str, Any] = entry,
            tokens: dict[str, str] = tokens,
        ) -> int:
            return int(
                client.post(
                    vurl(entry, latest, "approve"),
                    headers={"Authorization": f"Bearer {tokens[who]}", "X-Tenant-Id": str(team.t1)},
                    json={"rev": latest["rev"]},
                ).status_code
            )

        got = _parallel([lambda: attempt("approver1"), lambda: attempt("approver2")])
        outcomes.append(sorted(got))
        with admin.connect() as conn:
            n = conn.execute(
                text(
                    "SELECT count(*) FROM kb_events WHERE version_id = :v AND action = 'APPROVED'"
                ),
                {"v": latest["id"]},
            ).scalar_one()
        assert n == 1 and sorted(got) == [200, 409], got
    print(f"aprobación concurrente: {outcomes}")


def test_concurrent_edits_of_an_approved_entry_never_create_two_open_versions(
    call: Caller, team: Cast, admin: Engine, client: TestClient
) -> None:
    for i in range(6):
        entry = approved(call, team.t1, f"Edición concurrente {i}")
        tokens = {w: call.token(w) for w in ("editor1", "editor2")}

        def edit(
            who: str, price: str, entry: dict[str, Any] = entry, tokens: dict[str, str] = tokens
        ) -> int:
            return int(
                client.put(
                    f"/v1/kb/entries/{entry['id']}/draft",
                    headers={"Authorization": f"Bearer {tokens[who]}", "X-Tenant-Id": str(team.t1)},
                    json={
                        "fields": product(entry["latest"]["fields"]["title"], price_amount=price)
                    },
                ).status_code
            )

        got = _parallel([lambda: edit("editor1", "10.00"), lambda: edit("editor2", "20.00")])
        assert set(got) <= {200, 409}, got
        with admin.connect() as conn:
            open_versions = conn.execute(
                text(
                    "SELECT count(*) FROM kb_entry_versions WHERE entry_id = :e AND status = 'PENDIENTE'"
                ),
                {"e": entry["id"]},
            ).scalar_one()
            total = conn.execute(
                text("SELECT count(*) FROM kb_entry_versions WHERE entry_id = :e"),
                {"e": entry["id"]},
            ).scalar_one()
            v1 = conn.execute(
                text(
                    "SELECT status, price_amount FROM kb_entry_versions WHERE entry_id = :e AND version_no = 1"
                ),
                {"e": entry["id"]},
            ).one()
        assert (open_versions, total) == (1, 2)
        assert (v1.status, str(v1.price_amount)) == ("APROBADO", "199.00")  # la aprobada no se tocó


def test_edit_and_approval_racing_on_a_submitted_version_keep_the_reviewed_content(
    call: Caller, team: Cast, client: TestClient
) -> None:
    entry = create(call, "editor1", team.t1, product())
    submit_ready(call, "editor1", team.t1, entry)
    latest = call("GET", f"/v1/kb/entries/{entry['id']}", "approver1", team.t1).json()["latest"]
    tokens = {w: call.token(w) for w in ("editor1", "approver1")}
    h = {
        w: {"Authorization": f"Bearer {t}", "X-Tenant-Id": str(team.t1)} for w, t in tokens.items()
    }
    got = _parallel(
        [
            lambda: int(
                client.put(
                    f"/v1/kb/entries/{entry['id']}/draft",
                    headers=h["editor1"],
                    json={"fields": product(price_amount="1.00")},
                ).status_code
            ),
            lambda: int(
                client.post(
                    vurl(entry, latest, "approve"),
                    headers=h["approver1"],
                    json={"rev": latest["rev"]},
                ).status_code
            ),
        ]
    )
    assert got[1] == 200 and got[0] in (
        409,
        200,
    )  # editar tras aprobar solo crea otra versión pendiente
    final = call("GET", f"/v1/kb/entries/{entry['id']}", "approver1", team.t1).json()
    v1 = next(v for v in final["versions"] if v["version_no"] == 1)
    assert v1["fields"]["price_amount"] == "199.00" and v1["status"] == "APROBADO"
    assert final["authorized"]["fields"]["price_amount"] == "199.00"


# ------------------------------------------------------------------ trazabilidad
def test_every_operation_is_traced_in_kb_events_and_audit_log(
    call: Caller, team: Cast, admin: Engine
) -> None:
    entry = approved(call, team.t1, "Producto trazable")
    call(
        "PUT",
        f"/v1/kb/entries/{entry['id']}/draft",
        "editor1",
        team.t1,
        json={"fields": product("Producto trazable", price_amount="5.00")},
    )
    hist = call("GET", f"/v1/kb/entries/{entry['id']}/history", "owner1", team.t1).json()
    actions = [h["action"] for h in hist]
    assert actions[:5] == ["CREATED", "EVIDENCE_ADDED", "SUBMITTED", "APPROVED", "VERSION_CREATED"]
    actors = {h["action"]: h["actor"] for h in hist}
    assert (
        actors["CREATED"] == f"user:{team.users['editor1']}"
        and actors["APPROVED"] == f"user:{team.users['approver1']}"
    )
    with admin.connect() as conn:
        audited = {
            r.action: r.actor
            for r in conn.execute(
                text(
                    "SELECT action, actor FROM audit_log WHERE tenant_id = :t AND entity = 'kb_version'"
                ),
                {"t": team.t1},
            )
        }
    assert {
        "kb.created",
        "kb.evidence_added",
        "kb.submitted",
        "kb.approved",
        "kb.version_created",
    } <= set(audited)
    assert audited["kb.approved"] == f"user:{team.users['approver1']}"
    # Con una versión pendiente abierta no se puede revocar la aprobada (una sola versión abierta).
    latest = call("GET", f"/v1/kb/entries/{entry['id']}", "owner1", team.t1).json()["versions"][1]
    blocked = call(
        "POST", vurl(entry, latest, "revoke"), "approver1", team.t1, json={"note": "retirada"}
    )
    assert blocked.status_code == 409 and detail(blocked) == "open_version_exists"
    # La aprobación y sus eventos permanecen tras una revocación posterior.
    other = approved(call, team.t1, "Producto revocable")
    rv = call(
        "POST",
        vurl(other, other["latest"], "revoke"),
        "approver1",
        team.t1,
        json={"note": "retirada"},
    )
    assert rv.status_code == 200, rv.text
    after = [
        h["action"]
        for h in call("GET", f"/v1/kb/entries/{other['id']}/history", "owner1", team.t1).json()
    ]
    assert after == ["CREATED", "EVIDENCE_ADDED", "SUBMITTED", "APPROVED", "REVOKED"]


def test_api_never_creates_demo_records_and_has_no_delete_route(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    kb_methods = {
        (m.upper(), p) for p, ops in spec["paths"].items() if p.startswith("/v1/kb") for m in ops
    }
    assert not any(
        m == "DELETE" and "evidence" not in p for m, p in kb_methods
    )  # solo se borran evidencias de borradores
    assert not any("demo" in p.lower() for _, p in kb_methods)
    assert not _contains(spec, "tenant_id")


def _contains(node: Any, needle: str) -> bool:
    if isinstance(node, dict):
        return any(needle == str(k).lower() or _contains(v, needle) for k, v in node.items())
    if isinstance(node, list):
        return any(_contains(i, needle) for i in node)
    return False


def test_access_context_is_the_only_source_of_tenant(call: Caller, team: Cast) -> None:
    r = call("GET", "/v1/kb/entries", "editor1")
    assert r.status_code == 400 and detail(r) == "tenant_required"
    for method, path in (
        ("GET", "/v1/kb/profile"),
        ("GET", "/v1/kb/authorized"),
        ("GET", "/v1/kb/approvals"),
    ):
        assert call(method, path).status_code == 401
