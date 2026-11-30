"""New content versions: the approved one stays usable, approval never switches production, four
eyes, selection of the version used to produce, history and tenant isolation (also in the database)."""
# ruff: noqa: F811

import copy
import uuid
from typing import Any

import pytest
from sqlalchemy import Engine, text

from marketpilot.db.rls_audit import audit_all

from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import world  # noqa: F401
from .test_creative import _approved_campaign
from .test_kb_api import team  # noqa: F401


@pytest.mark.integration
def test_new_version_lifecycle_keeps_the_approved_one_in_production(
    call: Caller, world: Cast, admin: Engine
) -> None:
    cid, ref = _approved_campaign(call, world.t1)

    def api(
        method: str, who: str, path: str, body: Any = None, tenant: uuid.UUID = world.t1
    ) -> Any:
        return call(method, f"/v1/campaigns/{cid}{path}", who, tenant, json=body)

    def contents(who: str = "viewer1") -> list[dict[str, Any]]:
        items = api("GET", who, "/artifacts").json()["artifacts"]
        return sorted(
            (a for a in items if a["kind"] == "content"), key=lambda a: int(a["version_no"])
        )

    def active() -> int:
        return next(int(a["version_no"]) for a in contents() if a["active"])

    original = contents()[-1]
    first = original["version_no"]
    assert active() == first and original["status"] == "aprobado"

    body = copy.deepcopy(original["body"])
    body["pieces"][0]["headline"] = "Un titular distinto para revisar"
    new = {"latest_version_no": first, "body": body}
    assert api("POST", "viewer1", "/content-versions", new).status_code == 403
    assert api("POST", "other2", "/content-versions", new, world.t2).status_code == 404
    made = api("POST", "editor1", "/content-versions", new)
    assert made.status_code == 201, made.text
    assert detail(api("POST", "editor1", "/content-versions", new)) == "stale_version"

    draft = contents()[-1]
    path = f"/content-versions/{draft['id']}"
    assert draft["status"] == "borrador" and not draft["submitted"] and not draft["active"]
    assert draft["latest_check"]["result"] == "PASA"
    assert contents()[0 if first == 1 else -2]["body"] == original["body"]
    assert active() == first
    assert api("GET", "viewer1", "").json()["state"] == "CONTENIDO_APROBADO"

    assert detail(api("POST", "approver1", f"{path}/approve")) == "version_not_submitted"
    assert detail(api("POST", "approver1", f"{path}/activate")) == "version_not_approved"
    assert api("POST", "editor1", f"{path}/submit").status_code == 200
    assert detail(api("POST", "editor1", f"{path}/submit")) == "version_not_draft"
    assert api("POST", "editor1", f"{path}/approve").status_code == 403
    assert active() == first

    assert api("POST", "approver1", f"{path}/approve").status_code == 200
    assert active() == first  # approving never switches production
    assert [a["status"] for a in contents()][-2:] == ["aprobado", "aprobado"]

    assert api("POST", "editor1", f"{path}/activate").status_code == 403
    assert api("POST", "approver1", f"{path}/activate").status_code == 200
    assert active() == draft["version_no"]
    assert (
        api("POST", "approver1", f"/content-versions/{original['id']}/activate").status_code == 200
    )
    assert active() == first
    events = [e["event"] for e in contents()[-1]["history"]]
    assert events == ["creada", "enviada", "aprobada", "activada"]
    assert ref in [p["id"] for p in contents()[-2]["body"]["pieces"]]

    with admin.connect() as conn:
        assert audit_all(conn) == []
    with pytest.raises(Exception, match="camp_err"), admin.begin() as conn:
        conn.execute(text("DELETE FROM content_version_events"))


@pytest.mark.integration
def test_a_version_with_unsupported_claims_cannot_be_submitted(call: Caller, world: Cast) -> None:
    cid, _ = _approved_campaign(call, world.t1)
    url = f"/v1/campaigns/{cid}"
    items = call("GET", f"{url}/artifacts", "editor1", world.t1).json()["artifacts"]
    original = max((a for a in items if a["kind"] == "content"), key=lambda a: a["version_no"])
    body = copy.deepcopy(original["body"])
    body["pieces"][0]["slides"] = [
        {
            "role": "gancho",
            "headline": "Oferta",
            "body": "50% de descuento con resultados garantizados",
        }
    ]
    made = call("POST", f"{url}/content-versions", "editor1", world.t1,
                json={"latest_version_no": original["version_no"], "body": body})  # fmt: skip
    assert made.status_code == 201, made.text
    draft = max(
        (a for a in made.json()["artifacts"] if a["kind"] == "content"),
        key=lambda a: a["version_no"],
    )
    assert draft["latest_check"]["result"] == "BLOQUEA"
    submit = call("POST", f"{url}/content-versions/{draft['id']}/submit", "editor1", world.t1)
    assert detail(submit) == "claims_blocked"
