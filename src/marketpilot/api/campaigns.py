"""API de campañas (E5-E7). Solo comandos tipados cambian estados; los eventos de sistema no se exponen.

Los artefactos (estrategia y contenido) se leen aquí; nada se publica automáticamente."""

import re
import uuid
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import Connection, text

from marketpilot.agents import critic, editorial, reel, shoot, weekly
from marketpilot.agents.context import load_facts
from marketpilot.agents.schemas import ContentBundle
from marketpilot.api.common import audit, engine_of, fail
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action, can
from marketpilot.campaigns import entry_links
from marketpilot.campaigns.entry_links import Kind
from marketpilot.campaigns.intake import MAX_TEXT, CatalogItem, campaign_code, propose
from marketpilot.campaigns.machine import MAX_RETRIES, Command, State, user_commands_for
from marketpilot.campaigns.service import (
    BriefFields,
    CampaignError,
    CampaignService,
    StrategyBlocked,
)
from marketpilot.campaigns.versions import ContentVersions, active_content
from marketpilot.claims.verifier import verify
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
    autopilot: bool = False
    event_date: date | None = None


class CampaignDetail(CampaignOut):
    allowed_commands: list[str]
    kb_refs: list[KbRefOut]
    events: list[EventOut]
    simulated_generation: bool = (
        True  # True si lo último generado vino del proveedor simulado (o nada aún)
    )
    generation_provider: str | None = None
    # Reanudación automática programada tras un límite TEMPORAL del proveedor (si la hay).
    pending_resume: dict[str, Any] | None = None


class CommandResult(BaseModel):
    replay: bool
    campaign: CampaignDetail


class IntakeIn(BaseModel):
    """Frase libre de la persona (DATOS, nunca instrucciones) y, opcionalmente, sus respuestas."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=MAX_TEXT)
    product_version_id: uuid.UUID | None = None
    start_date: str | None = Field(default=None, pattern=r"^20\d{2}-\d{2}-\d{2}$")
    quota: int | None = Field(default=None, ge=1, le=9999)
    channels: list[Channel] | None = Field(default=None, min_length=1, max_length=7)


class IntakeQuestion(BaseModel):
    key: str
    prompt: str
    required: bool
    options: list[dict[str, str]] = []


class IntakeOut(BaseModel):
    ready: bool
    product: dict[str, str] | None
    name: str
    objective: str
    audience: str
    audience_source: str
    channels: list[str]
    channels_assumed: bool
    start_date: str | None
    quota: int | None
    budget_amount: None = None  # piloto: sin presupuesto (equivale a 0)
    questions: list[IntakeQuestion]


_CATALOG_SQL = (
    "SELECT version_id, kind, key, title, content, price_currency FROM kb_authorized "
    "WHERE kind IN ('product', 'service', 'business_profile') ORDER BY kind, key"
)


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
    "c.created_at, c.updated_at, c.state_changed_at, c.autopilot, c.event_date, "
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
    provider = conn.execute(
        text(
            "SELECT provider FROM campaign_artifacts WHERE campaign_id = :i AND source = 'agent' "
            "ORDER BY created_at DESC LIMIT 1"
        ),
        {"i": campaign_id},
    ).scalar_one_or_none()
    return CampaignDetail(
        **base,
        simulated_generation=provider in (None, "mock"),
        generation_provider=provider,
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


@router.post("/intake", response_model=IntakeOut)
def campaign_intake(body: IntakeIn, request: Request, access: Writer) -> IntakeOut:
    """Asistente 'Nueva campaña': de una frase al brief propuesto, SIN crear nada y sin llamar a ningún
    modelo. Solo usa el catálogo autorizado (KB aprobada y vigente) y lo que la persona escribió."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(text(_CATALOG_SQL)).all()
    profile_audience = next(
        (
            str((r.content or {}).get("target_audience", ""))
            for r in rows
            if r.kind == "business_profile"
        ),
        "",
    )
    catalog = [
        CatalogItem(
            str(r.version_id),
            r.kind,
            r.key,
            r.title,
            str((r.content or {}).get("target_audience", "")),
            r.price_currency,
        )
        for r in rows
        if r.kind != "business_profile"
    ]
    today = (datetime.now(UTC) + timedelta(hours=-5)).date()  # Lima (UTC-5, sin horario de verano)
    result = propose(
        body.text,
        catalog,
        today=today,
        chosen_version_id=str(body.product_version_id) if body.product_version_id else None,
        start_date=body.start_date,
        quota=body.quota,
        channels=body.channels,
        profile_audience=profile_audience,
    )
    titles = {c.version_id: c.title for c in catalog}
    return IntakeOut(
        ready=result.ready,
        product=None
        if result.product is None
        else {"version_id": result.product.version_id, "title": result.product.title},
        name=result.name,
        objective=result.objective,
        audience=result.audience,
        audience_source=result.audience_source,
        channels=list(result.channels),
        channels_assumed=result.channels_assumed,
        start_date=result.start_date,
        quota=result.quota,
        questions=[
            IntakeQuestion(
                key=q.key,
                prompt=q.prompt,
                required=q.required,
                options=[{"version_id": v, "title": titles.get(v, "")} for v in q.options],
            )
            for q in result.questions
        ],
    )


@router.get("/{campaign_id}", response_model=CampaignDetail)
def get_campaign(campaign_id: uuid.UUID, request: Request, access: Reader) -> CampaignDetail:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        detail = _detail(conn, campaign_id, access)
        return detail.model_copy(
            update={"pending_resume": _service(request).pending_resume(conn, campaign_id)}
        )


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


# ------------------------------------------------------------------ artefactos (E6/E7)
class CheckOut(BaseModel):
    result: str
    reason: str
    findings: list[dict[str, Any]]
    verifier_version: str
    checked_at: datetime


class RunOut(BaseModel):
    status: str
    tokens_in: int | None
    tokens_out: int | None
    cost_estimate: str | None
    cost_actual: str | None
    currency: str | None
    latency_ms: int | None


class ArtifactOut(BaseModel):
    id: uuid.UUID
    kind: str
    version_no: int
    status: str
    source: str
    schema_version: str
    body: dict[str, Any]
    editorial_notes: list[dict[str, Any]] = []
    entry_links: dict[str, dict[str, str] | None] = {}  # pieza → enlace de entrada (solo contenido)
    shoot_sheets: dict[
        str, dict[str, Any]
    ] = {}  # reel → hoja de rodaje (Fase 16a; se deriva del guion)
    active: bool = False  # content version used to produce pieces
    submitted: bool = False  # draft version sent for formal approval
    history: list[dict[str, Any]] = []
    provider: str | None
    model: str | None
    simulated: bool
    kb_snapshot_no: int
    created_by: uuid.UUID | None
    approved_by: uuid.UUID | None
    approved_at: datetime | None
    created_at: datetime
    stale_reasons: list[str]
    needs_revalidation: bool
    latest_check: CheckOut | None
    run: RunOut | None  # solo para roles con permiso de ver consumo


class ArtifactsOut(BaseModel):
    campaign_id: uuid.UUID
    auto_publish: bool = False  # nunca: todo es borrador para revisión humana
    campaign_code: str
    artifacts: list[ArtifactOut]


class ContentEditIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)
    body: dict[str, Any]


def _entry_points(conn: Connection) -> dict[Kind, str]:
    """Canales de entrada que la empresa registró en su perfil APROBADO y vigente."""
    row = conn.execute(
        text("SELECT content FROM kb_authorized WHERE kind = 'business_profile' LIMIT 1")
    ).one_or_none()
    links = (row.content or {}).get("authorized_links", []) if row is not None else []
    return entry_links.entry_points(link for link in links if isinstance(link, str))


def _entry_links(
    kind: str, body: dict[str, Any], points: dict[Kind, str], code: str
) -> dict[str, dict[str, str] | None]:
    if kind != "content":
        return {}
    out: dict[str, dict[str, str] | None] = {}
    for piece in body.get("pieces", []):
        if isinstance(piece, dict):
            link = entry_links.link_for(str(piece.get("channel")), points, code)
            out[str(piece.get("id"))] = (
                None if link is None else {k: str(v) for k, v in link.items()}
            )
    return out


def _shoot_sheets(kind: str, body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Hoja de rodaje de cada reel del paquete; se calcula al leer, a partir del guion vigente."""
    if kind != "content":
        return {}
    try:
        bundle = ContentBundle.model_validate(body)
    except ValidationError:
        return {}
    return shoot.build_all(bundle.pieces, bundle.calendar)


def _editorial_notes(kind: str, body: dict[str, Any]) -> list[dict[str, Any]]:
    """Diversity, length and narrative review shown to the human approver (never blocks alone)."""
    if kind != "content":
        return []
    try:
        bundle = ContentBundle.model_validate(body)
    except ValidationError:
        return []
    return [asdict(note) for note in editorial.review(bundle)]


def _artifacts(conn: Connection, campaign_id: uuid.UUID, access: AccessContext) -> ArtifactsOut:
    if (
        conn.execute(
            text("SELECT 1 FROM campaigns WHERE id = :i"), {"i": campaign_id}
        ).scalar_one_or_none()
        is None
    ):
        raise fail(404, "campaign_not_found")
    rows = conn.execute(
        text(
            "SELECT a.id, a.kind, a.version_no, a.status, a.source, a.schema_version, a.body, a.provider, a.model, "
            "a.kb_snapshot_no, a.created_by, a.approved_by, a.approved_at, a.created_at, a.llm_run_id, "
            "COALESCE((SELECT array_agg(DISTINCT s.reason) FROM artifact_stale_refs s WHERE s.artifact_id = a.id "
            "AND s.reason IS NOT NULL), ARRAY[]::text[]) AS stale_reasons "
            "FROM campaign_artifacts a WHERE a.campaign_id = :i ORDER BY a.kind, a.version_no DESC"
        ),
        {"i": campaign_id},
    ).all()
    show_runs = can(access.role, Action.RUNS_VIEW)
    current = active_content(conn, campaign_id)
    history: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for e in conn.execute(
        text(
            "SELECT artifact_id, event, actor, created_at FROM content_version_events "
            "WHERE campaign_id = :i ORDER BY seq"
        ),
        {"i": campaign_id},
    ):
        history.setdefault(e.artifact_id, []).append(
            {"event": e.event, "actor": str(e.actor), "at": e.created_at.isoformat()}
        )
    code = campaign_code(campaign_id)
    points = _entry_points(conn)
    out: list[ArtifactOut] = []
    for r in rows:
        check = conn.execute(
            text(
                "SELECT result, reason, findings, verifier_version, checked_at FROM claim_checks "
                "WHERE artifact_id = :a ORDER BY checked_at DESC, id LIMIT 1"
            ),
            {"a": r.id},
        ).one_or_none()
        run = None
        if show_runs and r.llm_run_id is not None:
            run_row = conn.execute(
                text(
                    "SELECT status, tokens_in, tokens_out, cost_estimate, cost_actual, currency, latency_ms "
                    "FROM llm_runs WHERE id = :i"
                ),
                {"i": r.llm_run_id},
            ).one_or_none()
            if run_row is not None:
                d = run_row._asdict()
                d["cost_estimate"] = None if d["cost_estimate"] is None else str(d["cost_estimate"])
                d["cost_actual"] = None if d["cost_actual"] is None else str(d["cost_actual"])
                run = RunOut(**d)
        data = r._asdict()
        data.pop("llm_run_id")
        reasons = sorted(data.pop("stale_reasons"))
        out.append(
            ArtifactOut(
                editorial_notes=_editorial_notes(r.kind, r.body),
                entry_links=_entry_links(r.kind, r.body, points, code),
                shoot_sheets=_shoot_sheets(r.kind, r.body),
                active=current is not None and r.id == current.id,
                submitted=any(e["event"] == "enviada" for e in history.get(r.id, [])),
                history=history.get(r.id, []),
                **data,
                simulated=r.provider == "mock",
                stale_reasons=reasons,
                needs_revalidation=bool(reasons),
                latest_check=CheckOut(**check._asdict()) if check is not None else None,
                run=run,
            )
        )
    return ArtifactsOut(campaign_id=campaign_id, campaign_code=code, artifacts=out)


@router.get("/{campaign_id}/artifacts", response_model=ArtifactsOut)
def list_artifacts(campaign_id: uuid.UUID, request: Request, access: Reader) -> ArtifactsOut:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        return _artifacts(conn, campaign_id, access)


class StrategyEditIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)
    base_version_no: int = Field(ge=1)
    body: dict[str, Any]


@router.put("/{campaign_id}/strategy", response_model=ArtifactsOut)
def edit_strategy(
    campaign_id: uuid.UUID, body: StrategyEditIn, request: Request, access: Writer
) -> ArtifactsOut:
    """Human edit of the strategy under review. Verified, versioned, audited; still needs approval."""

    def record(conn: Connection, artifact_id: uuid.UUID) -> None:
        audit(conn, access, request, "campaign.strategy_edited", "campaign_artifact", artifact_id)

    try:
        _service(request).edit_strategy(
            access.tenant_id, access.actor, campaign_id, body.body,
            body.expected_version, body.base_version_no, record,
        )  # fmt: skip
    except StrategyBlocked as blocked:
        raise HTTPException(
            422,
            detail={
                "code": "strategy_blocked",
                "problems": blocked.problems,
                "findings": blocked.findings,
            },
        ) from None
    except CampaignError as exc:
        raise _http(exc) from exc
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        return _artifacts(conn, campaign_id, access)


@router.put("/{campaign_id}/content", response_model=ArtifactsOut)
def edit_content(
    campaign_id: uuid.UUID, body: ContentEditIn, request: Request, access: Writer
) -> ArtifactsOut:
    """Corrección humana del contenido bloqueado. Queda como borrador; hay que REVALIDAR y aprobar."""
    try:
        artifact_id = _service(request).edit_content(
            access.tenant_id, access.actor, campaign_id, body.body, body.expected_version
        )
    except CampaignError as exc:
        raise _http(exc) from exc
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        audit(conn, access, request, "campaign.content_edited", "campaign_artifact", artifact_id)
        return _artifacts(conn, campaign_id, access)


class PieceSelectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)
    piece_ids: list[Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,40}$")]] = Field(
        min_length=1, max_length=21
    )


@router.get("/{campaign_id}/reel-hooks")
def reel_hooks(campaign_id: uuid.UUID, request: Request, access: Reader) -> dict[str, Any]:
    """Fase 11b: cinco ganchos de reel (uno por plantilla de formato), del mejor al peor, para que una persona
    elija. Solo usan texto de plantilla con el nombre de la oferta; el trato (tú o usted) sale del tono del perfil."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text("SELECT name FROM campaigns WHERE id = :c"), {"c": campaign_id}
        ).one_or_none()
        if row is None:
            raise fail(404, "campaign_not_found")
        snapshot = conn.execute(
            text(
                "SELECT COALESCE(max(snapshot_no), 0) FROM campaign_kb_refs WHERE campaign_id = :c"
            ),
            {"c": campaign_id},
        ).scalar_one()
        facts = load_facts(conn, campaign_id, int(snapshot))
    offer = next((f for f in facts if f.kind in ("product", "service")), None)
    profile = next((f for f in facts if f.kind == "business_profile"), None)
    tone = profile.tone if profile else ""
    return {
        "treatment": "usted" if reel.uses_usted(tone) else "tu",
        "options": critic.reel_hook_options(offer.title if offer else str(row.name), tone),
    }


@router.get("/{campaign_id}/weekly-plan")
def weekly_plan(
    campaign_id: uuid.UUID, request: Request, access: Reader, count: int = 5
) -> dict[str, Any]:
    """Fase 16f: de 5 a 7 hojas de rodaje para la semana, a partir de la campaña activa. BORRADORES sin
    aprobar: se calculan con las plantillas de reel, la oferta aprobada y el trato del perfil, y pasan por
    el verificador de afirmaciones antes de mostrarse. No se guarda ni se publica nada."""
    if not weekly.MIN_REELS <= count <= weekly.MAX_REELS:
        raise fail(422, "validation")
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        if (
            conn.execute(text("SELECT 1 FROM campaigns WHERE id = :c"), {"c": campaign_id}).first()
            is None
        ):
            raise fail(404, "campaign_not_found")
        snapshot = conn.execute(
            text(
                "SELECT COALESCE(max(snapshot_no), 0) FROM campaign_kb_refs WHERE campaign_id = :c"
            ),
            {"c": campaign_id},
        ).scalar_one()
        facts = load_facts(conn, campaign_id, int(snapshot))
        plan = conn.execute(
            text(
                "SELECT body FROM campaign_artifacts WHERE campaign_id = :c AND kind = 'strategy' "
                "AND status <> 'reemplazado' ORDER BY (status = 'aprobado') DESC, version_no DESC LIMIT 1"
            ),
            {"c": campaign_id},
        ).scalar_one_or_none()
    offer = next((f for f in facts if f.kind in ("product", "service")), None)
    if offer is None:
        raise fail(409, "offer_required")
    profile = next((f for f in facts if f.kind == "business_profile"), None)
    tone = profile.tone if profile else ""
    body = plan if isinstance(plan, dict) else {}
    first = reel.template_for(body.get("reel_template"), body.get("chosen_angle"))
    items = weekly.pieces(
        title=offer.title, tone=tone, ref=offer.version_id, first=first, count=count
    )
    blocked = {f.piece_id for f in verify(weekly.bundle(items), facts).findings}
    items = [p for p in items if p.id not in blocked]
    if not items:
        raise fail(409, "plan_not_verifiable")
    return {
        "treatment": "usted" if reel.uses_usted(tone) else "tu",
        "draft": True,
        "sheets": weekly.sheets(items),
    }


@router.post("/{campaign_id}/content/select-pieces", response_model=ArtifactsOut)
def select_pieces(
    campaign_id: uuid.UUID, body: PieceSelectionIn, request: Request, access: Reader
) -> ArtifactsOut:
    """Aprobación pieza por pieza: deja en el borrador solo las piezas elegidas; luego se aprueba."""
    try:
        artifact_id = _service(request).select_content_pieces(
            access.tenant_id, access.actor, campaign_id, body.piece_ids, body.expected_version
        )
    except CampaignError as exc:
        raise _http(exc) from exc
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        audit(conn, access, request, "campaign.content_pieces_selected", "campaign_artifact", artifact_id)  # fmt: skip
        return _artifacts(conn, campaign_id, access)


class VersionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    latest_version_no: int = Field(ge=1)
    body: dict[str, Any]


def _versions(request: Request) -> ContentVersions:
    return ContentVersions(engine_of(request), _service(request))


def _read_artifacts(
    request: Request, access: AccessContext, campaign_id: uuid.UUID
) -> ArtifactsOut:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        return _artifacts(conn, campaign_id, access)


@router.post("/{campaign_id}/content-versions", response_model=ArtifactsOut, status_code=201)
def create_content_version(
    campaign_id: uuid.UUID, body: VersionIn, request: Request, access: Writer
) -> ArtifactsOut:
    """New (or edited) draft version. The approved version in production is not touched."""
    try:
        _versions(request).create(
            access.tenant_id, access.actor, campaign_id, body.body, body.latest_version_no,
            lambda conn, i: audit(conn, access, request, "campaign.content_version_created", "campaign_artifact", i),
        )  # fmt: skip
    except CampaignError as exc:
        raise _http(exc) from exc
    return _read_artifacts(request, access, campaign_id)


@router.post("/{campaign_id}/content-versions/{artifact_id}/{action}", response_model=ArtifactsOut)
def act_on_content_version(
    campaign_id: uuid.UUID,
    artifact_id: uuid.UUID,
    action: Literal["verify", "submit", "approve", "activate"],
    request: Request,
    access: Writer,
) -> ArtifactsOut:
    """verify · submit (writers) · approve (another approver) · activate (approver or owner)."""
    versions = _versions(request)
    ids = (access.tenant_id, access.actor, campaign_id, artifact_id)

    def record(conn: Connection, target: uuid.UUID) -> None:
        audit(
            conn, access, request, f"campaign.content_version_{action}", "campaign_artifact", target
        )

    try:
        if action == "verify":
            versions.verify(*ids)
        else:
            getattr(versions, action)(*ids, record)
    except CampaignError as exc:
        raise _http(exc) from exc
    return _read_artifacts(request, access, campaign_id)
