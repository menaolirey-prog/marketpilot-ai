"""AI images with a FAKE Cloudflare transport (no network): limits, errors, drafts and isolation."""
# ruff: noqa: F811

import base64
import io
import json
import re
from typing import Any

import pytest
from PIL import Image
from pydantic import SecretStr
from sqlalchemy import Engine, text

from marketpilot.db.rls_audit import audit_all
from marketpilot.images import cloudflare as cf
from marketpilot.images.prompts import build_prompt

from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import world  # noqa: F401
from .test_creative import KIT, _approved_campaign
from .test_kb_api import team  # noqa: F401

ACCOUNT = "0" * 32


def _jpeg(colour: int) -> str:
    out = io.BytesIO()
    Image.new("RGB", (1024, 1024), (colour, 120, 200)).save(out, "JPEG")
    return base64.b64encode(out.getvalue()).decode()


def test_prompt_is_visual_only_and_sends_no_company_text() -> None:
    company_text = "ACME Ficticia ana@example.invalid automatización de reportes"
    prompt = build_prompt(company_text, "a", "#029fc0", "#0b1930")
    assert "ACME" not in prompt and "@" not in prompt
    # No digits or hex codes, and nothing that invites the model to draw writing.
    assert not re.search(r"[0-9#]|text|letter|logo|document|paper|screen|sign", prompt, re.I)
    assert "deep navy blue" in prompt and "cyan blue" in prompt
    assert prompt != build_prompt(company_text, "b", "#029fc0", "#0b1930")


@pytest.mark.parametrize(
    ("status", "payload", "code"),
    [
        (429, {"errors": [{"code": 3036}]}, "daily_quota_exhausted"),
        (403, {"errors": [{"code": 5035}]}, "paid_plan_required"),
        (401, {"errors": []}, "invalid_credentials"),
        (500, None, "provider_error"),
    ],
)
def test_provider_errors_become_safe_codes(status: int, payload: Any, code: str) -> None:
    client = cf.CloudflareImages(ACCOUNT, "t", lambda *_: (status, json.dumps(payload).encode()))
    with pytest.raises(cf.ImageProviderError) as caught:
        client.generate("x")
    assert caught.value.code == code


@pytest.mark.integration
def test_generation_is_limited_logged_draft_and_isolated(
    call: Caller, world: Cast, admin: Engine, client: Any
) -> None:
    cid, ref = _approved_campaign(call, world.t1)
    body = {"campaign_id": cid, "piece_ref": ref, "variant": "a", "rights_confirmed": True}

    def api(method: str, who: str, path: str = "", json_body: Any = None, t: Any = world.t1) -> Any:
        return call(method, f"/v1/creative/images{path}", who, t, json=json_body)

    kit = call("POST", "/v1/creative/brand-kits", "approver1", world.t1, json=KIT).json()
    call("POST", f"/v1/creative/brand-kits/{kit['id']}/approve", "approver2", world.t1)
    assert detail(api("POST", "editor1", json_body=body)) == "images_not_configured"

    state = client.app.state
    sent: list[str] = []
    answers: list[tuple[int, Any]] = [
        (200, {"success": True, "result": {"image": _jpeg(10)}}),
        (429, {"success": False, "errors": [{"code": 3036}]}),
    ]

    def transport(
        method: str, url: str, headers: dict[str, str], data: bytes | None
    ) -> tuple[int, bytes]:
        sent.append(url)
        status, payload = answers.pop(0)
        return status, json.dumps(payload).encode()

    state.settings = state.settings.model_copy(
        update={"cloudflare_account_id": SecretStr(ACCOUNT), "cloudflare_api_token": SecretStr("fake"),
                "cloudflare_free_plan_confirmed": False}
    )  # fmt: skip
    assert detail(api("POST", "editor1", json_body=body)) == "free_plan_not_confirmed"
    state.settings = state.settings.model_copy(update={"cloudflare_free_plan_confirmed": True})
    state.image_transport = transport

    assert api("POST", "viewer1", json_body=body).status_code == 403
    assert api("POST", "editor1", json_body={**body, "rights_confirmed": False}).status_code == 422
    made = api("POST", "editor1", json_body=body)
    assert made.status_code == 201, made.text
    failed = api("POST", "editor1", json_body={**body, "variant": "b"})
    assert failed.status_code == 429 and detail(failed) == "daily_quota_exhausted"
    assert len(sent) == 2  # one request per call, no automatic retry

    listing = api("GET", "viewer1").json()
    assert listing["used_today"] == 2
    assert sorted((g["status"], g["photo_status"]) for g in listing["generations"]) == [
        ("error", None), ("ok", "borrador")]  # fmt: skip
    assert "fake" not in json.dumps(listing)
    photo = made.json()["photo_id"]
    assert (
        call("POST", f"/v1/creative/photos/{photo}/approve", "editor1", world.t1).status_code == 403
    )
    assert (
        call("GET", f"/v1/creative/photos/{photo}/download", "viewer1", world.t1).status_code == 200
    )
    assert api("GET", "other2", t=world.t2).json()["generations"] == []
    assert (
        call("GET", f"/v1/creative/photos/{photo}/download", "other2", world.t2).status_code == 404
    )

    with admin.connect() as conn:
        assert audit_all(conn) == []
        assert (
            conn.execute(
                text("SELECT count(*) FROM image_generations WHERE status = 'iniciada'")
            ).scalar_one()
            == 0
        )
    with pytest.raises(Exception, match="image_err"), admin.begin() as conn:
        conn.execute(text("DELETE FROM image_generations"))
