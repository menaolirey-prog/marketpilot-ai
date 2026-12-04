"""WhatsApp Business: official webhook (signed), connected number, inbox, contract simulator and drafts.

Nothing is ever sent from MarketPilot yet: replies are drafts for a person. The webhook fails closed
(503) until the Meta app secret and verify token are configured on the server.
"""

import hmac
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from marketpilot.agents import sales as sales_agent
from marketpilot.api.common import audit, engine_of, fail
from marketpilot.api.ratelimit import AgentLimiter
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.core.config import Settings
from marketpilot.crm import scoring
from marketpilot.db.tenancy import tenant_transaction
from marketpilot.llm.service import LlmService
from marketpilot.whatsapp import cloud

webhook = APIRouter(prefix="/webhooks/whatsapp")
router = APIRouter(prefix="/v1/whatsapp")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Writer = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_WRITE))]
Manager = Annotated[AccessContext, Depends(require(Action.MEMBERS_MANAGE))]
_SIMULATOR_KEY = secrets.token_hex(32)  # per process: the simulator signs like Meta would


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


@webhook.get("")
def verify_subscription(request: Request) -> Response:
    """Meta's one-time verification of the callback URL (hub.challenge)."""
    token = _settings(request).whatsapp_verify_token
    if token is None:
        raise fail(503, "whatsapp_not_configured")
    params = request.query_params
    given = params.get("hub.verify_token", "")
    if params.get("hub.mode") != "subscribe" or not hmac.compare_digest(
        given, token.get_secret_value()
    ):
        raise fail(403, "verify_token_mismatch")
    challenge = params.get("hub.challenge", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", challenge):
        raise fail(422, "invalid_challenge")
    return Response(challenge, media_type="text/plain")


@webhook.post("")
async def receive(request: Request) -> dict[str, Any]:
    """One callback URL for every company: the signed payload says which number received the message,
    and only a company that connected that number stores it."""
    secret = _settings(request).whatsapp_app_secret
    scheduler: Engine | None = getattr(request.app.state, "scheduler_engine", None)
    if secret is None or scheduler is None:
        raise fail(503, "whatsapp_not_configured")
    raw = await request.body()
    try:
        cloud.check_signature(
            secret.get_secret_value(), raw, request.headers.get("x-hub-signature-256")
        )
        items = cloud.parse(raw)
    except cloud.WebhookError as exc:
        raise fail(401 if exc.code == "bad_signature" else 400, exc.code) from None
    owners = cloud.owners(scheduler, {i.phone_number_id for i in items})
    stored = 0
    for tenant_id in set(owners.values()):
        stored += cloud.store(engine_of(request), tenant_id, items, synthetic=False)
    return {"received": len(items), "stored": stored}


class AccountIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone_number_id: Annotated[str, Field(pattern=r"^[0-9]{5,30}$")]
    display_phone: Annotated[str, Field(max_length=30)] = ""
    active: bool = True


class SimulateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wa_id: Annotated[str, Field(pattern=r"^[1-9][0-9]{7,14}$")]
    name: Annotated[str, Field(min_length=1, max_length=80)]
    body: Annotated[str, Field(min_length=1, max_length=1000)]


@router.get("/status")
def status(request: Request, access: Reader) -> dict[str, Any]:
    settings = _settings(request)
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        account = conn.execute(
            text(
                "SELECT phone_number_id, display_phone, mode, active, updated_at FROM whatsapp_accounts"
            )
        ).one_or_none()
    return {
        "server_configured": settings.whatsapp_app_secret is not None
        and settings.whatsapp_verify_token is not None
        and getattr(request.app.state, "scheduler_engine", None) is not None,
        "account": dict(account._mapping) if account else None,
        "webhook_path": "/webhooks/whatsapp",
        "sending": "deshabilitado: las respuestas son borradores; enviar requiere autorización y plantillas aprobadas",
    }


@router.post("/account")
def save_account(body: AccountIn, request: Request, access: Manager) -> dict[str, Any]:
    try:
        with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
            conn.execute(
                text(
                    "INSERT INTO whatsapp_accounts (tenant_id, phone_number_id, display_phone, active, created_by) "
                    "VALUES (:t, :p, :d, :a, :u) ON CONFLICT (tenant_id) DO UPDATE SET phone_number_id = :p, "
                    "display_phone = :d, active = :a, updated_at = now()"
                ),
                {"t": access.tenant_id, "p": body.phone_number_id, "d": body.display_phone, "a": body.active,
                 "u": access.principal.user_id},
            )  # fmt: skip
            audit(conn, access, request, "whatsapp.account_saved", "tenant", access.tenant_id)
    except IntegrityError:
        raise fail(409, "whatsapp_number_taken") from None
    return {"saved": True}


@router.post("/simulate", status_code=201)
def simulate(body: SimulateIn, request: Request, access: Writer) -> dict[str, Any]:
    """Contract simulator: a message in the exact Cloud API format, signed and parsed by the same
    code as the real webhook, stored as SYNTHETIC. Nothing leaves the server."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        account = conn.execute(
            text("SELECT phone_number_id FROM whatsapp_accounts WHERE active")
        ).scalar_one_or_none()
    if account is None:
        raise fail(409, "whatsapp_account_missing")
    raw = cloud.simulated_payload(account, body.wa_id, body.name, body.body)
    try:
        cloud.check_signature(_SIMULATOR_KEY, raw, cloud.sign(_SIMULATOR_KEY, raw))
        items = cloud.parse(raw)
    except cloud.WebhookError as exc:
        raise fail(400, exc.code) from None
    stored = cloud.store(engine_of(request), access.tenant_id, items, synthetic=True)
    return {"received": len(items), "stored": stored}


@router.get("/inbox")
def inbox(request: Request, access: Reader) -> list[dict[str, Any]]:
    now = datetime.now(UTC)
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT c.id, c.contact_name, c.wa_id, c.status, c.handoff_reason, c.synthetic, c.last_inbound_at, "
                "c.updated_at, (SELECT body FROM sandbox_messages m WHERE m.conversation_id = c.id "
                "ORDER BY created_at DESC LIMIT 1) AS last_message, "
                "(SELECT array_agg(body ORDER BY created_at) FROM sandbox_messages m WHERE m.conversation_id = c.id "
                "AND role = 'cliente') AS customer, "
                "(SELECT id FROM crm_contacts k WHERE k.conversation_id = c.id) AS contact_id "
                "FROM sandbox_conversations c WHERE c.channel = 'whatsapp' ORDER BY c.updated_at DESC LIMIT 200"
            )
        ).all()
    out = []
    for r in rows:
        data = dict(r._mapping)
        words = data.pop("customer") or []
        data["intents"] = [name for name, _v, _w in scoring.intents(words)]
        last = r.last_inbound_at
        data["window_open"] = bool(
            last and now - last < timedelta(hours=cloud.SERVICE_WINDOW_HOURS)
        )
        out.append(data)
    return out


@router.post("/conversations/{conversation_id}/draft")
def draft_reply(conversation_id: uuid.UUID, request: Request, access: Writer) -> dict[str, Any]:
    """A person asks the Sales Agent for a reply DRAFT (it uses the company's configured model and
    authorised information). The draft is stored, never sent."""
    engine = engine_of(request)
    with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text("SELECT status, channel FROM sandbox_conversations WHERE id = :i"),
            {"i": conversation_id},
        ).one_or_none()
    if row is None or row.channel != "whatsapp":
        raise fail(404, "conversation_not_found")
    if row.status != "abierta":
        raise fail(409, "conversation_not_open")
    limiter: AgentLimiter = request.app.state.agent_limiter
    llm: LlmService = request.app.state.llm_service
    with limiter.slot(access.tenant_id, access.principal.user_id):
        outcome = sales_agent.respond(
            engine, llm, tenant_id=access.tenant_id, actor=access.actor, role=access.role,
            conversation_id=conversation_id,
        )  # fmt: skip
    with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
        audit(conn, access, request, "whatsapp.draft_requested", "conversation", conversation_id)
    return {"run_id": outcome.run_id, "status": outcome.status, "error_code": outcome.error_code}
