"""One-step campaigns ("Tu semana"): one request prepares strategy, texts, images and dates; one person
other than the author reviews the whole package and approves it. Nothing is approved or published here
without that person, and every existing check (claims, four eyes, brand kit) still applies."""

import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import Connection, text

from marketpilot.agentic.trace import llm_mode
from marketpilot.agents.schemas import ContentBundle
from marketpilot.api import campaigns, creative, publications
from marketpilot.api.common import audit, engine_of, fail
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.campaigns.dates import suggested_dates
from marketpilot.campaigns.machine import GENERATIVE_STATES, Command, State
from marketpilot.campaigns.service import CampaignError, CampaignService
from marketpilot.campaigns.versions import active_content
from marketpilot.creative import art_direction
from marketpilot.creative import html_render as H
from marketpilot.db.tenancy import Actor, tenant_transaction
from marketpilot.llm.service import period_of

router = APIRouter(prefix="/v1/packages")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Writer = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_WRITE))]
Approver = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_APPROVE))]
PieceRef = Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,40}$")]

_LIMA = timedelta(hours=-5)  # sin horario de verano
_PUBLISH_AT = time(15, 0, tzinfo=UTC)  # 10:00 en Lima
_IMAGE_CHANNELS = frozenset({"instagram", "facebook", "linkedin", "anuncios"})
_IMAGE_FORMATS = frozenset({"post", "anuncio", "historia"})
_SCHEDULABLE = frozenset({"instagram", "facebook", "linkedin"})
_WRITERS = frozenset({"editor", "approver", "admin", "owner"})
_STUCK_SECONDS = 600.0


class PackageIn(campaigns.CampaignIn):
    event_date: date | None = None  # inicio de la oferta: las piezas se programan antes


class ProduceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kit_id: uuid.UUID  # el kit con el que se vio la vista previa
    scheduled_at: AwareDatetime | None = None


class PublicationOut(BaseModel):
    id: uuid.UUID
    status: str
    mode: str
    scheduled_at: datetime


class PackagePiece(BaseModel):
    ref: str
    channel: str
    format: str
    headline: str | None
    subject: str | None
    body: str
    cta: str
    hashtags: list[str]
    script: list[dict[str, Any]]
    image_format: str | None  # None: pieza de solo texto
    slide_count: int  # láminas del carrusel; 1 en las demás imágenes
    schedulable: bool  # tiene imagen y un canal con calendario
    suggested_at: datetime
    render_id: uuid.UUID | None = None
    produced: bool = False
    publication: PublicationOut | None = None


class PackageOut(BaseModel):
    campaign_id: uuid.UUID
    name: str
    state: str
    row_version: int
    last_error_code: str | None
    resume_at: datetime | None
    can_approve: bool
    can_produce: bool  # aprobado: quien no es autor puede generar las imágenes que falten
    needs_revalidation: bool
    simulated: bool
    kit_id: uuid.UUID | None
    strategy: dict[str, Any] | None
    pieces: list[PackagePiece]


class ReadinessOut(BaseModel):
    profile: bool
    offers: int
    brand_kit: bool
    ai: Literal["real", "simulada", "sin_configurar"]
    budget: bool


def _service(request: Request) -> CampaignService:
    service: CampaignService = request.app.state.campaign_service
    return service


def _kit(conn: Connection) -> Any:
    return conn.execute(
        text(
            "SELECT id, brand_name, background, text_color, accent, font, logo FROM brand_kits "
            "WHERE status = 'aprobado' ORDER BY version_no DESC LIMIT 1"
        )
    ).one_or_none()


def _package(conn: Connection, campaign_id: uuid.UUID) -> Any:
    row = conn.execute(
        text(
            "SELECT id, state, event_date, created_by, state_changed_at FROM campaigns "
            "WHERE id = :i AND autopilot"
        ),
        {"i": campaign_id},
    ).one_or_none()
    if row is None:
        raise fail(404, "campaign_not_found")
    return row


def _content(conn: Connection, campaign: Any) -> Any:
    """What the person reviews: the draft waiting for approval or, afterwards, the approved version."""
    if campaign.state == State.CONTENIDO_APROBADO:
        return active_content(conn, campaign.id)
    if campaign.state in (State.CONTENIDO_EN_REVISION, State.CONTENIDO_BLOQUEADO):
        return CampaignService._latest_artifact(conn, campaign.id, "content", "borrador")
    return None


def _image_format(piece: dict[str, Any]) -> str | None:
    if piece["channel"] not in _IMAGE_CHANNELS or piece["format"] not in _IMAGE_FORMATS:
        return None
    return art_direction._natural_format(piece)


def _render_body(campaign_id: uuid.UUID, piece: dict[str, Any], fmt: str) -> dict[str, Any]:
    # Composición del director de arte; sin el exportador HTML, la plantilla básica.
    template = "direccion" if (H.WEB_DIR / "render.js").is_file() else "banda"
    return {
        "campaign_id": campaign_id,
        "piece_ref": piece["id"],
        "format": fmt,
        "template": template,
    }


@router.get("/readiness", response_model=ReadinessOut)
def readiness(request: Request, access: Reader) -> ReadinessOut:
    """Lo que hace falta para preparar una campaña. Solo indicadores: nunca claves ni importes."""
    engine = engine_of(request)
    with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
        kinds = conn.execute(text("SELECT kind FROM kb_authorized")).scalars().all()
        kit = _kit(conn) is not None
    with tenant_transaction(engine, access.tenant_id, Actor.system()) as conn:
        budget = conn.execute(
            text("SELECT 1 FROM usage_budgets WHERE period = :p"),
            {"p": period_of(datetime.now(UTC))},
        ).scalar_one_or_none()
    mode, provider, _ = llm_mode(engine, access.tenant_id)
    ai: Literal["real", "simulada", "sin_configurar"] = "real" if mode == "LIVE" else "simulada"
    return ReadinessOut(
        profile="business_profile" in kinds,
        offers=sum(k != "business_profile" for k in kinds),
        brand_kit=kit,
        ai="sin_configurar" if provider == "sin_configurar" else ai,
        budget=budget is not None,
    )


@router.post("", response_model=campaigns.CampaignDetail, status_code=202)
def prepare(
    body: PackageIn,
    request: Request,
    access: Writer,
    tasks: BackgroundTasks,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> campaigns.CampaignDetail:
    """Crea la campaña y responde enseguida; la estrategia y el contenido se generan en segundo plano."""
    service = _service(request)
    key = campaigns._key(idempotency_key)
    engine = engine_of(request)
    if body.event_date is not None and body.event_date <= (datetime.now(UTC) + _LIMA).date():
        raise fail(422, "event_date_in_the_past")
    with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
        if conn.execute(text("SELECT 1 FROM kb_authorized LIMIT 1")).scalar_one_or_none() is None:
            raise fail(409, "kb_required")  # antes de crear: no deja un borrador huérfano
    try:
        campaign_id, _ = service.create(
            access.tenant_id,
            access.actor,
            body.to_fields(),
            key,
            autopilot=True,
            event_date=body.event_date,
        )
        with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
            pending = campaigns._detail(conn, campaign_id, access)
        if pending.state == State.BORRADOR:
            service.apply_command(
                access.tenant_id, access.actor, campaign_id, Command.SUBMIT_BRIEF,
                pending.row_version, f"package:{campaign_id}", None, advance=False,
            )  # fmt: skip
            with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
                audit(conn, access, request, "package.requested", "campaign", campaign_id)
            tasks.add_task(service.advance, access.tenant_id, campaign_id)
    except CampaignError as exc:
        raise fail(exc.status, exc.code) from exc
    with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
        return campaigns._detail(conn, campaign_id, access)


@router.get("/{campaign_id}", response_model=PackageOut)
def get_package(campaign_id: uuid.UUID, request: Request, access: Reader) -> PackageOut:
    engine = engine_of(request)
    with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
        found = _package(conn, campaign_id)
    if found.state in GENERATIVE_STATES and (
        datetime.now(UTC) - found.state_changed_at > timedelta(seconds=_STUCK_SECONDS)
    ):  # el servidor se reinició a mitad de una generación
        _service(request).reap_stuck(access.tenant_id, _STUCK_SECONDS)
    with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
        campaign = _package(conn, campaign_id)
        detail = campaigns._detail(conn, campaign_id, access)
        resume = _service(request).pending_resume(conn, campaign_id)
        artifact = _content(conn, campaign)
        strategy = CampaignService._latest_artifact(conn, campaign_id, "strategy")
        kit = _kit(conn)
        renders = {
            r.piece_ref: r
            for r in conn.execute(
                text(
                    "SELECT piece_ref, render_id, bool_and(status = 'aprobado') AS approved, min(created_at) AS at "
                    "FROM creative_pieces WHERE campaign_id = :c AND artifact_id = :a "
                    "GROUP BY piece_ref, render_id ORDER BY at"
                ),
                {"c": campaign_id, "a": artifact.id if artifact is not None else None},
            )
        }
        scheduled = {
            p.piece_ref: p
            for p in conn.execute(
                text(
                    "SELECT id, piece_ref, status, mode, scheduled_at FROM publications "
                    "WHERE campaign_id = :c AND status <> 'cancelada' ORDER BY created_at"
                ),
                {"c": campaign_id},
            )
        }
    pieces: list[PackagePiece] = []
    if artifact is not None:
        bundle = ContentBundle.model_validate(artifact.body)
        today = (datetime.now(UTC) + _LIMA).date()
        days = suggested_dates(bundle.calendar, today, campaign.event_date)
        for piece in bundle.pieces:
            raw = piece.model_dump(mode="json")
            render, job = renders.get(piece.id), scheduled.get(piece.id)
            pieces.append(
                PackagePiece(
                    ref=piece.id,
                    channel=piece.channel,
                    format=piece.format,
                    headline=piece.headline,
                    subject=piece.subject,
                    body=piece.body,
                    cta=piece.cta,
                    hashtags=piece.hashtags,
                    script=raw["script"],
                    image_format=_image_format(raw),
                    slide_count=max(len(raw["slides"]), 1),
                    schedulable=piece.channel in _SCHEDULABLE and _image_format(raw) is not None,
                    suggested_at=datetime.combine(days[piece.id], _PUBLISH_AT),
                    render_id=render.render_id if render else None,
                    produced=bool(render and render.approved),
                    publication=PublicationOut(
                        id=job.id, status=job.status, mode=job.mode, scheduled_at=job.scheduled_at
                    )
                    if job
                    else None,
                )
            )
        pieces.sort(key=lambda p: (p.suggested_at, p.ref))
    return PackageOut(
        campaign_id=campaign_id,
        name=detail.name,
        state=detail.state,
        row_version=detail.row_version,
        last_error_code=detail.last_error_code,
        resume_at=resume["resume_at"] if resume else None,
        can_approve="APPROVE_CONTENT" in detail.allowed_commands,
        can_produce=campaign.state == State.CONTENIDO_APROBADO
        and access.role in ("approver", "owner")
        and campaign.created_by != access.principal.user_id,
        needs_revalidation=detail.needs_revalidation,
        simulated=detail.generation_provider == "mock",
        kit_id=kit.id if kit else None,
        strategy=None if strategy is None else dict(strategy.body),
        pieces=pieces,
    )


@router.get("/{campaign_id}/pieces/{piece_ref}/preview")
def preview(
    campaign_id: uuid.UUID, piece_ref: PieceRef, request: Request, access: Writer, slide: int = 1
) -> Response:
    """La misma imagen que se producirá al aprobar, a media escala y sin guardar nada."""
    if not 1 <= slide <= 5:
        raise fail(422, "slide_out_of_range")
    limiter = request.app.state.package_limiter
    with limiter.slot(access.tenant_id, access.principal.user_id):
        with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
            artifact = _content(conn, _package(conn, campaign_id))
            kit = _kit(conn)
        if artifact is None:
            raise fail(409, "content_not_ready")
        if kit is None:
            raise fail(409, "brand_kit_not_approved")
        pieces = artifact.body["pieces"]
        piece = next((p for p in pieces if p["id"] == piece_ref), None)
        if piece is None:
            raise fail(404, "piece_not_found")
        fmt = _image_format(piece)
        if fmt is None:
            raise fail(422, "piece_without_image")
        piece = {**piece, "layouts": art_direction.layouts_for(pieces, piece_ref, fmt)}
        body = creative.PreviewIn(**_render_body(campaign_id, piece, fmt), slide=slide)
        return creative.preview_response(body, piece, kit, [])


@router.post("/{campaign_id}/pieces/{piece_ref}/produce")
def produce(
    campaign_id: uuid.UUID,
    piece_ref: PieceRef,
    body: ProduceIn,
    request: Request,
    access: Approver,
) -> dict[str, Any]:
    """Tras aprobar el paquete: genera la imagen, la aprueba quien la revisó y la deja en el calendario.

    La imagen se guarda a nombre de quien pidió la campaña (con su membresía VIGENTE, igual que la cola
    de publicación) y la aprueba quien llama: siguen siendo dos personas, y la base de datos lo exige."""
    engine = engine_of(request)
    with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
        campaign = _package(conn, campaign_id)
        kit = _kit(conn)
        artifact = active_content(conn, campaign_id)
    if campaign.state != State.CONTENIDO_APROBADO or artifact is None:
        raise fail(409, "content_not_approved")
    if campaign.created_by == access.principal.user_id:
        raise fail(403, "author_cannot_approve")
    if kit is None:
        raise fail(409, "brand_kit_not_approved")
    if kit.id != body.kit_id:
        raise fail(409, "brand_kit_changed")
    piece = next((p for p in artifact.body["pieces"] if p["id"] == piece_ref), None)
    if piece is None:
        raise fail(404, "piece_not_found")
    fmt = _image_format(piece)
    if fmt is None:
        raise fail(422, "piece_without_image")
    with tenant_transaction(engine, access.tenant_id, Actor.system()) as conn:
        role = conn.execute(
            text(
                "SELECT m.role FROM memberships m JOIN users u ON u.id = m.user_id "
                "WHERE m.user_id = :u AND u.status = 'active'"
            ),
            {"u": campaign.created_by},
        ).scalar_one_or_none()
    if role not in _WRITERS:
        raise fail(409, "author_without_access")
    author = replace(
        access, principal=replace(access.principal, user_id=campaign.created_by), role=role
    )
    render = creative.RenderIn(**_render_body(campaign_id, piece, fmt))
    render_id = uuid.UUID(
        str(
            creative.store_render(
                render,
                request,
                author,
                record=False,
                limiter=request.app.state.package_limiter,
            )["render_id"]
        )
    )
    with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
        done = conn.execute(
            text("SELECT bool_and(status = 'aprobado') FROM creative_pieces WHERE render_id = :r"),
            {"r": render_id},
        ).scalar_one()
        audit(conn, access, request, "package.piece_produced", "creative_render", render_id)
    if not done:
        creative.approve_render(render_id, request, access)
    publication: uuid.UUID | None = None
    if piece["channel"] in _SCHEDULABLE:
        when = body.scheduled_at
        if when is None:
            bundle = ContentBundle.model_validate(artifact.body)
            today = (datetime.now(UTC) + _LIMA).date()
            days = suggested_dates(bundle.calendar, today, campaign.event_date)
            when = datetime.combine(days[piece_ref], _PUBLISH_AT)
        job = publications.ScheduleIn(
            render_id=render_id, channel=piece["channel"], scheduled_at=when
        )  # modo DEMO: no sale de MarketPilot
        publication = publications.schedule(job, request, access)["id"]
    return {"render_id": render_id, "publication_id": publication}
