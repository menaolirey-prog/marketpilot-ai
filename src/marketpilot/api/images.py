"""AI image proposals: only from approved content, stored as DRAFT photos, with hard daily limits."""

import hashlib
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from marketpilot.api.common import audit, engine_of, fail
from marketpilot.api.ratelimit import AgentLimiter
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.creative import render as R
from marketpilot.db.tenancy import tenant_transaction
from marketpilot.images import cloudflare as cf
from marketpilot.images.prompts import build_prompt
from marketpilot.publishing.verify import approved_piece

router = APIRouter(prefix="/v1/creative/images")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Writer = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_WRITE))]
Manager = Annotated[AccessContext, Depends(require(Action.MEMBERS_MANAGE))]
# Deliberately far below the free daily allocation (10 000 neurons ≈ 170 images of this model).
TENANT_DAILY_LIMIT = 10
ACCOUNT_DAILY_LIMIT = 20
_STATUS = {"provider_busy": 503, "network": 503, "provider_rate_limited": 429,
           "daily_quota_exhausted": 429, "invalid_credentials": 502, "paid_plan_required": 502}  # fmt: skip


class GenerateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    campaign_id: uuid.UUID
    piece_ref: str
    variant: Literal["a", "b"]
    rights_confirmed: Literal[True]  # the person declares the company may use the generated image


def _problem(request: Request) -> str | None:
    settings = request.app.state.settings
    if settings.cloudflare_account_id is None or settings.cloudflare_api_token is None:
        return "images_not_configured"
    return None if settings.cloudflare_free_plan_confirmed else "free_plan_not_confirmed"


def _client(request: Request) -> cf.CloudflareImages:
    problem = _problem(request)
    if problem:
        raise fail(409, problem)
    settings = request.app.state.settings
    transport = getattr(request.app.state, "image_transport", None) or cf._http
    try:
        return cf.CloudflareImages(
            settings.cloudflare_account_id.get_secret_value(),
            settings.cloudflare_api_token.get_secret_value(),
            transport,
        )
    except cf.ImageProviderError as exc:
        raise fail(502, exc.code) from None


def _used_today(conn: Connection) -> int:
    return int(
        conn.execute(
            text(
                "SELECT count(*) FROM image_generations "
                "WHERE created_at >= date_trunc('day', now() AT TIME ZONE 'utc') AT TIME ZONE 'utc'"
            )
        ).scalar_one()
    )


@router.get("")
def status(request: Request, access: Reader) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        used = _used_today(conn)
        rows = conn.execute(
            text(
                "SELECT g.id, g.campaign_id, g.piece_ref, g.variant, g.model, g.status, g.error_code, "
                "g.neurons_estimate, g.photo_id, p.status AS photo_status, g.created_by, g.created_at "
                "FROM image_generations g LEFT JOIN brand_photos p ON p.id = g.photo_id "
                "ORDER BY g.created_at DESC LIMIT 40"
            )
        ).all()
    return {
        "problem": _problem(request),
        "model": cf.MODEL,
        "used_today": used,
        "daily_limit": TENANT_DAILY_LIMIT,
        "neurons_per_image": cf.NEURONS_PER_IMAGE,
        "generations": [dict(r._mapping) for r in rows],
    }


@router.post("/check")
def check(request: Request, access: Manager) -> dict[str, Any]:
    """Verifies the credentials with Cloudflare without generating anything."""
    client = _client(request)
    try:
        client.check()
    except cf.ImageProviderError as exc:
        raise fail(_STATUS.get(exc.code, 502), exc.code) from None
    return {"credentials": "ok"}


def _reserve_account(request: Request) -> None:
    start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    with engine_of(request).begin() as conn:
        granted = conn.execute(
            text(
                "INSERT INTO llm_provider_usage (provider, window_kind, window_start, requests, tokens) "
                "VALUES ('cloudflare', 'day', :s, 1, :n) ON CONFLICT (provider, window_kind, window_start) "
                "DO UPDATE SET requests = llm_provider_usage.requests + 1, tokens = llm_provider_usage.tokens + :n "
                "WHERE llm_provider_usage.requests < :max RETURNING requests"
            ),
            {"s": start, "n": cf.NEURONS_PER_IMAGE, "max": ACCOUNT_DAILY_LIMIT},
        ).one_or_none()
    if granted is None:
        raise fail(429, "image_daily_limit")


@router.post("", status_code=201)
def generate(body: GenerateIn, request: Request, access: Writer) -> dict[str, Any]:
    """One request to the provider per call, never retried automatically."""
    client = _client(request)
    limiter: AgentLimiter = request.app.state.agent_limiter
    engine = engine_of(request)
    with limiter.slot(access.tenant_id, access.principal.user_id):
        with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
            _, piece = approved_piece(conn, body.campaign_id, body.piece_ref)
            kit = conn.execute(
                text(
                    "SELECT accent, text_color FROM brand_kits WHERE status = 'aprobado' "
                    "ORDER BY version_no DESC LIMIT 1"
                )
            ).one_or_none()
            campaign = conn.execute(
                text("SELECT name FROM campaigns WHERE id = :i"), {"i": body.campaign_id}
            ).scalar_one()
            if kit is None:
                raise fail(409, "brand_kit_not_approved")
            if _used_today(conn) >= TENANT_DAILY_LIMIT:
                raise fail(429, "image_daily_limit")
        approved_text = " ".join(str(piece.get(k) or "") for k in ("headline", "body"))
        prompt = build_prompt(
            approved_text, body.variant, kit.accent, kit.text_color, piece.get("visual_concept")
        )
        _reserve_account(request)
        with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
            generation = conn.execute(
                text(
                    "INSERT INTO image_generations (tenant_id, campaign_id, piece_ref, variant, model, "
                    "prompt_sha256, neurons_estimate, created_by) "
                    "VALUES (:t, :c, :p, :v, :m, :h, :n, :u) RETURNING id"
                ),
                {"t": access.tenant_id, "c": body.campaign_id, "p": body.piece_ref, "v": body.variant,
                 "m": cf.MODEL, "h": hashlib.sha256(prompt.encode()).hexdigest(),
                 "n": cf.NEURONS_PER_IMAGE, "u": access.principal.user_id},
            ).scalar_one()  # fmt: skip

        def finish_error(code: str) -> None:
            with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
                conn.execute(
                    text(
                        "UPDATE image_generations SET status = 'error', error_code = :e, finished_at = now() "
                        "WHERE id = :i"
                    ),
                    {"e": code, "i": generation},
                )

        try:
            image, width, height = R.clean_photo(client.generate(prompt))
        except cf.ImageProviderError as exc:
            finish_error(exc.code)
            raise fail(_STATUS.get(exc.code, 502), exc.code) from None
        except R.RenderError as exc:
            finish_error(exc.code)
            raise fail(502, "provider_image_invalid") from None
        title = f"IA propuesta {body.variant.upper()} · {campaign} · {str(generation)[:8]}"[:120]
        try:
            with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
                photo = conn.execute(
                    text(
                        "INSERT INTO brand_photos (tenant_id, title, provenance, rights_confirmed, image, width, "
                        "height, sha256, created_by) VALUES (:t, :title, :prov, true, :img, :w, :h, :sha, :u) "
                        "RETURNING id"
                    ),
                    {"t": access.tenant_id, "title": title,
                     "prov": f"Imagen generada con IA (Cloudflare Workers AI, {cf.MODEL}), sin texto ni logotipos solicitados",
                     "img": image, "w": width, "h": height, "sha": hashlib.sha256(image).hexdigest(),
                     "u": access.principal.user_id},
                ).scalar_one()  # fmt: skip
                conn.execute(
                    text(
                        "UPDATE image_generations SET status = 'ok', photo_id = :p, finished_at = now() WHERE id = :i"
                    ),
                    {"p": photo, "i": generation},
                )
                audit(
                    conn,
                    access,
                    request,
                    "creative.image_generated",
                    "image_generation",
                    generation,
                )
        except IntegrityError:
            finish_error("duplicated_image")
            raise fail(409, "duplicated_image") from None
    return {"generation_id": generation, "photo_id": photo, "status": "borrador"}
