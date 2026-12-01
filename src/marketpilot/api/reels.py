"""Reels: only from an APPROVED carousel render whose content still passes the claim verifier."""

import hashlib
import json
import uuid
from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from marketpilot.api.common import audit, engine_of, fail
from marketpilot.api.creative import _file
from marketpilot.api.ratelimit import AgentLimiter
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.creative import art_direction, motion, reel
from marketpilot.creative import html_render as H
from marketpilot.creative import render as R
from marketpilot.db.tenancy import tenant_transaction
from marketpilot.publishing.verify import approved_piece, require_usable_photos

router = APIRouter(prefix="/v1/creative")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Writer = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_WRITE))]
Approver = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_APPROVE))]
_STATUS = {"renderer_busy": 429, "html_renderer_not_built": 503, "insufficient_memory": 503, "ffmpeg_not_available": 503,
           "render_timeout": 503, "render_failed": 500, "invalid_video": 500}  # fmt: skip


class ReelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_render_id: uuid.UUID


def _existing(request: Request, access: AccessContext, source: uuid.UUID) -> dict[str, Any] | None:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        found = conn.execute(
            text(
                "SELECT id FROM creative_reels WHERE source_render_id = :s AND engine_version = :v"
            ),
            {"s": source, "v": motion.ENGINE_VERSION},
        ).scalar_one_or_none()
    return None if found is None else {"reel_id": found, "replayed": True}


SCENE = (1080, 1920)  # design canvas; the video is 720x1280


def _scenes(
    brand: R.Brand,
    template: str,
    texts: list[R.Slide],
    photos: list[bytes],
    mirror: bool = False,
    focal: tuple[int, int] | None = None,
) -> list[tuple[bytes, bytes]]:
    """Native 9:16 layers from the same approved text: background at 2x (smooth zoom) and text."""
    if template == "direccion":
        taken = art_direction.assign_photos([s.layout for s in texts], len(photos))
        per_scene = [[photos[i] for i in indexes] for indexes in taken]
    else:
        per_scene = []
        for i, slide in enumerate(texts, 1):
            one = H.photo_for(template, photos[0] if photos else None, i, slide, len(texts))
            per_scene.append([one] if one else [])
    layers: dict[str, list[bytes]] = {}
    for layer, scale in (("bg", 4 / 3), ("fg", 2 / 3)):
        with H.studio(brand, scale) as studio:
            layers[layer] = [
                studio.png(
                    template,
                    SCENE,
                    slide,
                    (i, len(texts)),
                    per_scene[i - 1],
                    layer,
                    mirror=mirror and slide.layout in art_direction.MIRRORABLE,
                    focal=(focal[0] / 100, focal[1] / 100)
                    if focal and photos and photos[0] in per_scene[i - 1]
                    else None,
                )
                for i, slide in enumerate(texts, 1)
            ]
    return list(zip(layers["bg"], layers["fg"], strict=True))


@router.post("/reels", status_code=201)
def create_reel(body: ReelIn, request: Request, access: Writer) -> dict[str, Any]:
    """Idempotent per source render. Runs synchronously; only one render at a time."""
    limiter: AgentLimiter = request.app.state.agent_limiter
    engine = engine_of(request)
    with limiter.slot(access.tenant_id, access.principal.user_id):
        with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
            slides = conn.execute(
                text(
                    "SELECT p.campaign_id, p.artifact_id, p.brand_kit_id, p.piece_ref, p.slide_no, p.png, "
                    "p.format, p.status, p.template, p.photo_id, p.design, p.extra_photo_ids, k.brand_name, k.background, k.text_color, "
                    "k.accent, k.font, k.logo "
                    "FROM creative_pieces p JOIN brand_kits k ON k.id = p.brand_kit_id "
                    "WHERE p.render_id = :r ORDER BY p.slide_no"
                ),
                {"r": body.source_render_id},
            ).all()
            if not slides:
                raise fail(404, "render_not_found")
            first = slides[0]
            if first.format != "carrusel":
                raise fail(422, "source_must_be_carousel")
            require_usable_photos(conn, body.source_render_id)
            if any(s.status != "aprobado" for s in slides):
                raise fail(409, "source_not_approved")
            artifact, piece = approved_piece(conn, first.campaign_id, first.piece_ref)
            artifact_pieces = artifact.body["pieces"]
            if artifact.id != first.artifact_id:
                raise fail(409, "content_changed")
        existing = _existing(request, access, body.source_render_id)
        if existing:
            return existing
        photos: list[bytes] = []
        wanted = [i for i in [first.photo_id, *first.extra_photo_ids] if i is not None]
        if wanted:
            with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
                photos = [
                    bytes(conn.execute(text("SELECT image FROM brand_photos WHERE id = :i"), {"i": i}).scalar_one())
                    for i in wanted
                ]  # fmt: skip
        design, mirror, focal = art_direction.decode_design(first.design)
        brand = R.Brand(
            first.brand_name, first.background, first.text_color, first.accent, first.font,
            bytes(first.logo) if first.logo is not None else None,
        )  # fmt: skip
        try:
            texts = R.piece_slides(piece, "carrusel", first.template)
            if first.template == "direccion":
                layouts = art_direction.layouts_for(artifact_pieces, first.piece_ref, "carrusel")
                if design and layouts:
                    layouts = [design, *layouts[1:]]
                texts = R.directed(texts, layouts, str(piece.get("visual_concept") or ""))
            if len(texts) != len(slides):
                raise fail(409, "content_changed")
            subtitles = [reel.subtitle_for(t) for t in texts]
            if first.template in H.TEMPLATES:
                video, duration_ms = motion.render_motion_reel(
                    _scenes(brand, first.template, texts, photos, mirror, focal),
                    subtitles,
                    [t.role for t in texts],
                )
            else:
                video, duration_ms = reel.render_reel(
                    brand, [(bytes(s.png), sub) for s, sub in zip(slides, subtitles, strict=True)]
                )
        except R.RenderError as exc:
            raise fail(_STATUS.get(exc.code, 422), exc.code) from None
        moves = motion.storyboard([t.role for t in texts]) if first.template in H.TEMPLATES else []
        storyboard = [
            {"scene": i, "subtitle": sub, "seconds": sec, "role": texts[i - 1].role,
             **(asdict(moves[i - 1]) if moves else {})}
            for i, (sub, sec) in enumerate(zip(subtitles, reel.durations(subtitles), strict=True), 1)
        ]  # fmt: skip
        try:
            with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
                reel_id = conn.execute(
                    text(
                        "INSERT INTO creative_reels (tenant_id, campaign_id, artifact_id, brand_kit_id, "
                        "source_render_id, width, height, duration_ms, storyboard, mp4, sha256, created_by, engine_version) "
                        "VALUES (:t, :c, :a, :k, :s, :w, :h, :d, CAST(:sb AS jsonb), :mp4, :sha, :u, :ev) "
                        "RETURNING id"
                    ),
                    {"t": access.tenant_id, "c": first.campaign_id, "a": first.artifact_id,
                     "k": first.brand_kit_id, "s": body.source_render_id, "w": reel.WIDTH,
                     "h": reel.HEIGHT, "d": duration_ms, "sb": json.dumps(storyboard, ensure_ascii=False),
                     "mp4": video, "sha": hashlib.sha256(video).hexdigest(),
                     "ev": motion.ENGINE_VERSION, "u": access.principal.user_id},
                ).scalar_one()  # fmt: skip
                audit(conn, access, request, "creative.reel_rendered", "creative_reel", reel_id)
        except IntegrityError:
            existing = _existing(request, access, body.source_render_id)
            if existing:
                return existing
            raise fail(409, "render_conflict") from None
    return {"reel_id": reel_id, "replayed": False, "duration_ms": duration_ms}


@router.get("/campaigns/{campaign_id}/reels")
def list_reels(campaign_id: uuid.UUID, request: Request, access: Reader) -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT id, source_render_id, width, height, duration_ms, storyboard, sha256, status, "
                "created_by, approved_by, created_at, engine_version, octet_length(mp4) AS bytes FROM creative_reels "
                "WHERE campaign_id = :c ORDER BY created_at"
            ),
            {"c": campaign_id},
        )
        return [
            {**dict(r._mapping), "current_engine": r.engine_version == motion.ENGINE_VERSION}
            for r in rows
        ]


@router.post("/reels/{reel_id}/approve")
def approve_reel(reel_id: uuid.UUID, request: Request, access: Approver) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text(
                "SELECT campaign_id, artifact_id, source_render_id, status, created_by "
                "FROM creative_reels WHERE id = :i FOR UPDATE"
            ),
            {"i": reel_id},
        ).one_or_none()
        if row is None:
            raise fail(404, "reel_not_found")
        if row.created_by == access.principal.user_id:
            raise fail(403, "author_cannot_approve")
        if row.status != "borrador":
            raise fail(409, "invalid_status")
        ref = conn.execute(
            text("SELECT piece_ref FROM creative_pieces WHERE render_id = :r LIMIT 1"),
            {"r": row.source_render_id},
        ).scalar_one()
        artifact, _ = approved_piece(conn, row.campaign_id, ref)  # re-verified now
        if artifact.id != row.artifact_id:
            raise fail(409, "content_changed")
        conn.execute(
            text("UPDATE creative_reels SET status = 'aprobado', approved_by = :u WHERE id = :i"),
            {"u": access.principal.user_id, "i": reel_id},
        )
        audit(conn, access, request, "creative.reel_approved", "creative_reel", reel_id)
    return {"reel_id": reel_id, "status": "aprobado"}


@router.get("/reels/{reel_id}/download")
def download_reel(reel_id: uuid.UUID, request: Request, access: Reader) -> Response:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text("SELECT mp4, status FROM creative_reels WHERE id = :i"), {"i": reel_id}
        ).one_or_none()
    if row is None:
        raise fail(404, "reel_not_found")
    return _file(bytes(row.mp4), "video/mp4", f"reel-{row.status}.mp4")
