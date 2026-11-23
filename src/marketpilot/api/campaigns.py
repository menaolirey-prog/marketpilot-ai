"""API de campañas (plan E5). Solo comandos tipados cambian estados; los eventos de sistema no se exponen."""

import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import Connection, text

from marketpilot.api.common import audit, engine_of, fail
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.campaigns.machine import MAX_RETRIES, Command, State, user_commands_for
from marketpilot.campaigns.service import BriefFields, CampaignError, CampaignService
from marketpilot.db.tenancy import tenant_transaction

router = APIRouter(prefix="/v1/campaigns")

Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Writer = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_WRITE))]
Channel = Literal["email", "instagram", "facebook", "linkedin", "whatsapp", "sitio_web", "anuncios"]
UserCommand = Literal[
    "SUBMIT_BRIEF",
    "REQUEST_STRATEGY_CHANGES",
    "APPROVE_STRATEGY",
    "START_CONTENT",
    "REVALIDATE",
    "REGENERATE_CONTENT",
    "REQUEST_CONTENT_CHANGES",
    "APPROVE_CONTENT",
    "REOPEN_STRATEGY",
    "RETRY",
    "CANCEL",
]
_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")


class CampaignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    objective: str = Field(default="", max_length=2000)
    audience: str = Field(default="", max_length=2000)
    channels: list[Channel] = Field(min_length=1, max_length=7)
    budget_amount: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    budget_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("nombre vacío")
        return value.strip()

    @field_validator("channels")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("canales repetidos")
        return value

    @model_validator(mode="after")
    def _budget(self) -> "CampaignIn":
        if (self.budget_amount is None) != (self.budget_currency is None):
            raise ValueError("el presupuesto exige importe y moneda")
        return self

    def to_fields(self) -> BriefFields:
        return BriefFields(
            self.name,
            self.objective,
            self.audience,
            list(self.channels),
            self.budget_amount,
            self.budget_currency,
        )


class BriefUpdateIn(CampaignIn):
    expected_version: int = Field(ge=0)


class CommandIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: UserCommand
    expected_version: int = Field(ge=0)
    feedback: str | None = Field(default=None, max_length=2000)


class KbRefOut(BaseModel):
    entry_id: uuid.UUID
    version_id: uuid.UUID
    kind: str
    key: str
    version_no: int
    stale_reason: str | None


class EventOut(BaseModel):
    id: uuid.UUID
    command: str
    from_state: str
    to_state: str
    actor: str
    row_version: int
    payload: dict[str, Any]
    at: datetime


class CampaignOut(BaseModel):
    id: uuid.UUID
    name: str
    objective: str
    audience: str
    channels: list[str]
    budget_amount: str | None
    budget_currency: str | None
    state: str
    previous_state: str | None
    retry_count: int
    row_version: int
    created_by: uuid.UUID
    submitted_by: uuid.UUID | None
    last_error_code: str | None
    created_at: datetime
    updated_at: datetime
    state_changed_at: datetime
    needs_revalidation: bool
    stale_reasons: list[str]


class CampaignDetail(CampaignOut):
    allowed_commands: list[str]
    kb_refs: list[KbRefOut]
    events: list[EventOut]
    simulated_generation: bool = True


class CommandResult(BaseModel):
    replay: bool
    campaign: CampaignDetail


def _service(request: Request) -> CampaignService:
    service: CampaignService = request.app.state.campaign_service
    return service


def _http(exc: CampaignError) -> Exception:
    return fail(exc.status, exc.code)


def _key(value: str | None) -> str | None:
    if value is None:
        return None
    if not _KEY.match(value):
        raise fail(422, "invalid_idempotency_key")
    return value


_LIST_SQL = (
    "SELECT c.id, c.name, c.objective, c.audience, c.channels, c.budget_amount, c.budget_currency, c.state, "
    "c.previous_state, c.retry_count, c.row_version, c.created_by, c.submitted_by, c.last_error_code, "
    "c.created_at, c.updated_at, c.state_changed_at, "
    "COALESCE((SELECT array_agg(DISTINCT s.reason) FROM campaign_stale_refs s "
    "WHERE s.campaign_id = c.id AND s.reason IS NOT NULL), ARRAY[]::text[]) AS stale_reasons "
    "FROM campaigns c"
)


def _out(row: Any) -> dict[str, Any]:
    data: dict[str, Any] = dict(row._asdict())
    data["budget_amount"] = None if data["budget_amount"] is None else str(data["budget_amount"])
    data["channels"] = list(data["channels"])
    data["stale_reasons"] = sorted(data["stale_reasons"])
    data["needs_revalidation"] = bool(data["stale_reasons"])
    return data


def _detail(conn: Connection, campaign_id: uuid.UUID, access: AccessContext) -> CampaignDetail:
    row = conn.execute(text(f"{_LIST_SQL} WHERE c.id = :i"), {"i": campaign_id}).one_or_none()
    if row is None:
        raise fail(404, "campaign_not_found")
    base = _out(row)
    refs = conn.execute(
        text(
            "SELECT r.entry_id, r.version_id, r.kind, r.key, r.version_no, s.reason AS stale_reason "
            "FROM campaign_kb_refs r LEFT JOIN campaign_stale_refs s ON s.campaign_id = r.campaign_id "
            "AND s.version_id = r.version_id AND s.snapshot_no = r.snapshot_no "
            "WHERE r.campaign_id = :i AND r.snapshot_no = (SELECT max(snapshot_no) FROM campaign_kb_refs WHERE campaign_id = :i) "
            "ORDER BY r.kind, r.key"
        ),
        {"i": campaign_id},
    ).all()
    events = conn.execute(
        text(
            "SELECT id, command, from_state, to_state, actor, row_version, payload, at FROM campaign_events "
            "WHERE campaign_id = :i ORDER BY row_version"
        ),
        {"i": campaign_id},
    ).all()
    state = State(base["state"])
    me = access.principal.user_id
    allowed = [c.value for c in user_commands_for(state, access.role)]
    if me in (
        base["created_by"],
        base["submitted_by"],
    ):  # doble control: pista para la UI (la BD lo impone)
        allowed = [c for c in allowed if c not in ("APPROVE_STRATEGY", "APPROVE_CONTENT")]
    if state == State.FALLIDA and base["retry_count"] >= MAX_RETRIES:
        allowed = [c for c in allowed if c != "RETRY"]
    return CampaignDetail(
        **base,
        allowed_commands=allowed,
        kb_refs=[KbRefOut(**r._asdict()) for r in refs],
        events=[EventOut(**e._asdict()) for e in events],
    )


@router.get("", response_model=list[CampaignOut])
def list_campaigns(request: Request, access: Reader) -> list[CampaignOut]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(text(f"{_LIST_SQL} ORDER BY c.created_at DESC, c.id")).all()
    return [CampaignOut(**_out(r)) for r in rows]


@router.post("", response_model=CampaignDetail, status_code=201)
def create_campaign(
    body: CampaignIn,
    request: Request,
    access: Writer,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> CampaignDetail:
    try:
        campaign_id, replay = _service(request).create(
            access.tenant_id, access.actor, body.to_fields(), _key(idempotency_key)
        )
    except CampaignError as exc:
        raise _http(exc) from exc
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        if not replay:
            audit(conn, access, request, "campaign.created", "campaign", campaign_id)
        return _detail(conn, campaign_id, access)


@router.get("/{campaign_id}", response_model=CampaignDetail)
def get_campaign(campaign_id: uuid.UUID, request: Request, access: Reader) -> CampaignDetail:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        return _detail(conn, campaign_id, access)


@router.patch("/{campaign_id}", response_model=CampaignDetail)
def update_brief(
    campaign_id: uuid.UUID, body: BriefUpdateIn, request: Request, access: Writer
) -> CampaignDetail:
    try:
        _service(request).update_brief(
            access.tenant_id, access.actor, campaign_id, body.to_fields(), body.expected_version
        )
    except CampaignError as exc:
        raise _http(exc) from exc
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        audit(conn, access, request, "campaign.brief_updated", "campaign", campaign_id)
        return _detail(conn, campaign_id, access)


@router.post("/{campaign_id}/commands", response_model=CommandResult)
def run_command(
    campaign_id: uuid.UUID,
    body: CommandIn,
    request: Request,
    access: Reader,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> CommandResult:
    command = Command(body.command)
    key = _key(idempotency_key)
    try:
        replay = _service(request).apply_command(
            access.tenant_id,
            access.actor,
            campaign_id,
            command,
            body.expected_version,
            key,
            body.feedback,
        )
    except CampaignError as exc:
        raise _http(exc) from exc
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        if not replay:
            audit(
                conn, access, request, f"campaign.{command.value.lower()}", "campaign", campaign_id
            )
        return CommandResult(replay=replay, campaign=_detail(conn, campaign_id, access))
