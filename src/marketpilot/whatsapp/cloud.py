"""The official WhatsApp Cloud API webhook format, its signature and the inbox write.

Payload shape (Meta "messages" webhook): entry[].changes[].value with `metadata.phone_number_id`,
`contacts[].profile.name`, `contacts[].wa_id` and `messages[]` (`id`, `from`, `timestamp`, `type`,
`text.body` / media objects). Delivery `statuses` are ignored. The text received is DATA: it is stored
and shown, never executed nor obeyed. Media is recorded by type only; nothing is downloaded.
"""

import hashlib
import hmac
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, text

from marketpilot.db.tenancy import Actor, tenant_transaction

MAX_BODY = 256 * 1024
MEDIA = {"image", "audio", "video", "document", "sticker", "location", "contacts"}
SERVICE_WINDOW_HOURS = 24  # free-form replies are only possible inside this window (Meta rule)


class WebhookError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Inbound:
    phone_number_id: str
    wa_id: str
    name: str
    message_id: str
    sent_at: datetime
    kind: str  # text | image | audio | ...
    body: str


def sign(secret: str, raw: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def check_signature(secret: str, raw: bytes, header: str | None) -> None:
    if len(raw) > MAX_BODY:
        raise WebhookError("payload_too_large")
    if not header or not hmac.compare_digest(sign(secret, raw), header):
        raise WebhookError("bad_signature")


def _clean(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def parse(raw: bytes) -> list[Inbound]:
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise WebhookError("invalid_json") from None
    if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
        raise WebhookError("unexpected_object")
    found: list[Inbound] = []
    for entry in payload.get("entry") or []:
        for change in (entry or {}).get("changes") or []:
            value = (change or {}).get("value") or {}
            if (change or {}).get("field") != "messages" or not isinstance(value, dict):
                continue
            phone_id = _clean((value.get("metadata") or {}).get("phone_number_id"), 30)
            names = {
                _clean(c.get("wa_id"), 20): _clean((c.get("profile") or {}).get("name"), 80)
                for c in value.get("contacts") or []
                if isinstance(c, dict)
            }
            for message in value.get("messages") or []:
                if not isinstance(message, dict):
                    continue
                sender = _clean(message.get("from"), 20)
                mid = _clean(message.get("id"), 200)
                kind = _clean(message.get("type"), 20)
                if (
                    not re.fullmatch(r"[1-9]\d{7,14}", sender)
                    or len(mid) < 4
                    or not re.fullmatch(r"\d{5,30}", phone_id)
                ):
                    continue
                try:
                    when = datetime.fromtimestamp(int(str(message.get("timestamp"))), UTC)
                except (TypeError, ValueError, OverflowError):
                    when = datetime.now(UTC)
                if kind == "text":
                    body = _clean((message.get("text") or {}).get("body"), 2000)
                elif kind in MEDIA:
                    caption = _clean((message.get(kind) or {}).get("caption"), 1000)
                    body = f"[{kind}] {caption}".strip()
                elif kind in ("button", "interactive"):
                    detail = message.get("button") or message.get("interactive") or {}
                    body = _clean(json.dumps(detail, ensure_ascii=False), 500)
                else:
                    kind, body = "otro", f"[{kind or 'desconocido'}]"
                found.append(
                    Inbound(
                        phone_id,
                        sender,
                        names.get(sender) or "",
                        mid,
                        when,
                        kind,
                        body or f"[{kind}]",
                    )
                )
    return found


def owners(scheduler: Engine, phone_ids: set[str]) -> dict[str, uuid.UUID]:
    """Which company owns each connected number (read with the restricted routing role)."""
    if not phone_ids:
        return {}
    with scheduler.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT phone_number_id, tenant_id FROM whatsapp_accounts WHERE phone_number_id = ANY(:p)"
            ),
            {"p": sorted(phone_ids)},
        ).all()
    return {r.phone_number_id: r.tenant_id for r in rows}


def store(engine: Engine, tenant_id: uuid.UUID, items: list[Inbound], synthetic: bool) -> int:
    """Writes the messages of this tenant's connected number. Returns how many were new."""
    new = 0
    with tenant_transaction(engine, tenant_id, Actor.system()) as conn:
        account = conn.execute(
            text("SELECT phone_number_id FROM whatsapp_accounts WHERE active")
        ).scalar_one_or_none()
        for item in items:
            if account is None or item.phone_number_id != account:
                continue
            convo = conn.execute(
                text(
                    "INSERT INTO sandbox_conversations (tenant_id, channel, contact_name, synthetic, wa_id, "
                    "last_inbound_at) VALUES (:t, 'whatsapp', :n, :s, :w, :at) "
                    "ON CONFLICT (tenant_id, wa_id) WHERE wa_id IS NOT NULL DO UPDATE SET "
                    "last_inbound_at = GREATEST(sandbox_conversations.last_inbound_at, EXCLUDED.last_inbound_at), "
                    "updated_at = now() RETURNING id"
                ),
                {"t": tenant_id, "n": item.name or f"+{item.wa_id}", "s": synthetic, "w": item.wa_id,
                 "at": item.sent_at},
            ).scalar_one()  # fmt: skip
            new += conn.execute(
                text(
                    "INSERT INTO sandbox_messages (tenant_id, conversation_id, role, body, external_id, media_type, "
                    "created_at) VALUES (:t, :c, 'cliente', :b, :x, :m, :at) "
                    "ON CONFLICT (tenant_id, external_id) WHERE external_id IS NOT NULL DO NOTHING"
                ),
                {"t": tenant_id, "c": convo, "b": item.body, "x": item.message_id,
                 "m": None if item.kind == "text" else (item.kind if item.kind in MEDIA else "otro"),
                 "at": item.sent_at},
            ).rowcount  # fmt: skip
    return new


def simulated_payload(phone_number_id: str, wa_id: str, name: str, body: str) -> bytes:
    """A message exactly in the Cloud API webhook format, for the contract simulator."""
    payload = {
        "object": "whatsapp_business_account",
        "entry": [{
            "id": "SIMULADO",
            "changes": [{
                "field": "messages",
                "value": {
                    "messaging_product": "whatsapp",
                    "metadata": {"display_phone_number": "SIMULADO", "phone_number_id": phone_number_id},
                    "contacts": [{"profile": {"name": name}, "wa_id": wa_id}],
                    "messages": [{
                        "from": wa_id, "id": f"wamid.SIM{uuid.uuid4().hex}", "type": "text",
                        "timestamp": str(int(datetime.now(UTC).timestamp())), "text": {"body": body},
                    }],
                },
            }],
        }],
    }  # fmt: skip
    return json.dumps(payload, ensure_ascii=False).encode()
