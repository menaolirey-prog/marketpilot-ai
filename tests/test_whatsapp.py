"""WhatsApp Cloud API gateway: official payload contract, signature, dedup, isolation, CRM link.

No network and nothing is ever sent: the webhook only receives, and replies stay drafts.
"""
# ruff: noqa: F811

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine

from marketpilot.db.rls_audit import audit_all
from marketpilot.whatsapp import cloud

from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import world  # noqa: F401
from .test_kb_api import team  # noqa: F401

PHONE_ID = "106540352242922"
# Shape copied from Meta's documented "text message" webhook example (values replaced).
OFFICIAL = {
    "object": "whatsapp_business_account",
    "entry": [{"id": "0", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp",
        "metadata": {"display_phone_number": "15550000000", "phone_number_id": PHONE_ID},
        "contacts": [{"profile": {"name": "Persona Ficticia"}, "wa_id": "5215512345678"}],
        "messages": [
            {"from": "5215512345678", "id": "wamid.ABC123", "timestamp": "1767225600", "type": "text",
             "text": {"body": "¿Cuánto cuesta el taller?"}},
            {"from": "5215512345678", "id": "wamid.ABC124", "timestamp": "1767225660", "type": "image",
             "image": {"id": "1", "mime_type": "image/jpeg", "caption": "Mi factura"}},
        ],
        "statuses": [{"id": "wamid.OUT", "status": "delivered"}],
    }}]}],
}  # fmt: skip


def raw(payload: dict[str, Any] = OFFICIAL) -> bytes:
    return json.dumps(payload).encode()


def test_the_official_payload_is_parsed_and_statuses_ignored() -> None:
    text_msg, image = cloud.parse(raw())
    assert (text_msg.wa_id, text_msg.name, text_msg.body) == (
        "5215512345678",
        "Persona Ficticia",
        "¿Cuánto cuesta el taller?",
    )
    assert image.kind == "image" and image.body == "[image] Mi factura"
    assert (
        cloud.parse(cloud.simulated_payload(PHONE_ID, "5215500000001", "Sim", "Hola"))[0].body
        == "Hola"
    )
    with pytest.raises(cloud.WebhookError, match="unexpected_object"):
        cloud.parse(b'{"object": "page"}')
    bad = json.loads(raw())
    bad["entry"][0]["changes"][0]["value"]["messages"][0]["from"] = "+52 55; DROP"
    assert len(cloud.parse(json.dumps(bad).encode())) == 1  # malformed sender skipped


def test_signature_is_checked_in_constant_time_and_size_limited() -> None:
    body = raw()
    cloud.check_signature("secreto", body, cloud.sign("secreto", body))
    for header in (None, "", "sha256=00", cloud.sign("otro", body)):
        with pytest.raises(cloud.WebhookError, match="bad_signature"):
            cloud.check_signature("secreto", body, header)
    with pytest.raises(cloud.WebhookError, match="payload_too_large"):
        cloud.check_signature("secreto", b"x" * (cloud.MAX_BODY + 1), "sha256=x")


@pytest.mark.integration
def test_webhook_fails_closed_then_stores_once_per_message_and_feeds_the_crm(
    call: Caller, client: TestClient, world: Cast, admin: Engine
) -> None:
    hook = f"/webhooks/whatsapp/{world.t1}"
    assert client.post(hook, content=raw()).status_code == 503  # not configured: nothing accepted
    settings = client.app.state.settings  # type: ignore[attr-defined]
    client.app.state.settings = settings.model_copy(  # type: ignore[attr-defined]
        update={
            "whatsapp_app_secret": SecretStr("s3creto-de-prueba"),
            "whatsapp_verify_token": SecretStr("verifica"),
        }  # pragma: allowlist secret
    )
    try:
        ok = {"hub.mode": "subscribe", "hub.verify_token": "verifica", "hub.challenge": "1234"}
        assert client.get(hook, params=ok).text == "1234"
        assert client.get(hook, params={**ok, "hub.verify_token": "no"}).status_code == 403
        assert (
            client.post(
                hook, content=raw(), headers={"X-Hub-Signature-256": "sha256=00"}
            ).status_code
            == 401
        )
        signed = {
            "X-Hub-Signature-256": cloud.sign("s3creto-de-prueba", raw())
        }  # pragma: allowlist secret
        assert client.post(hook, content=raw(), headers=signed).json() == {
            "received": 2,
            "stored": 0,
        }  # no number yet
        assert (
            call(
                "POST",
                "/v1/whatsapp/account",
                "editor1",
                world.t1,
                json={"phone_number_id": PHONE_ID},
            ).status_code
            == 403
        )
        assert (
            call(
                "POST",
                "/v1/whatsapp/account",
                "admin1",
                world.t1,
                json={"phone_number_id": PHONE_ID},
            ).status_code
            == 200
        )
        assert client.post(hook, content=raw(), headers=signed).json() == {
            "received": 2,
            "stored": 2,
        }
        assert (
            client.post(hook, content=raw(), headers=signed).json()["stored"] == 0
        )  # Meta retries: deduplicated
        other = f"/webhooks/whatsapp/{world.t2}"
        assert (
            client.post(other, content=raw(), headers=signed).json()["stored"] == 0
        )  # not that company's number
    finally:
        client.app.state.settings = settings  # type: ignore[attr-defined]
    box = call("GET", "/v1/whatsapp/inbox", "viewer1", world.t1).json()
    assert len(box) == 1 and box[0]["synthetic"] is False and set(box[0]["intents"]) == {"precio"}
    sim = {
        "wa_id": "5215500000001",
        "name": "Prospecto simulado",
        "body": "Quiero agendar una llamada",
    }
    assert call("POST", "/v1/whatsapp/simulate", "viewer1", world.t1, json=sim).status_code == 403
    assert (
        call("POST", "/v1/whatsapp/simulate", "editor1", world.t1, json=sim).json()["stored"] == 1
    )
    box = call("GET", "/v1/whatsapp/inbox", "viewer1", world.t1).json()
    simulated = next(c for c in box if c["synthetic"])
    real = next(c for c in box if not c["synthetic"])
    person = call("POST", "/v1/crm/contacts", "editor1", world.t1, json={"name": "Ya registrada", "phone": "+5215512345678"}).json()  # fmt: skip
    linked = call("POST", f"/v1/crm/from-conversation/{real['id']}", "editor1", world.t1).json()
    assert linked["contact_id"] == person["id"]  # same phone: linked, not duplicated
    made = call("POST", f"/v1/crm/from-conversation/{simulated['id']}", "editor1", world.t1).json()
    card = call("GET", f"/v1/crm/contacts/{made['contact_id']}", "viewer1", world.t1).json()
    assert card["source"] == "whatsapp" and card["synthetic"] and card["phone"] == "+5215500000001"
    assert call("GET", "/v1/whatsapp/inbox", "other2", world.t2).json() == []
    assert (
        detail(call("POST", "/v1/whatsapp/simulate", "other2", world.t2, json=sim))
        == "whatsapp_account_missing"
    )
    with admin.connect() as conn:
        assert audit_all(conn) == []
