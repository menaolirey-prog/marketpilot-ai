"""Reels: only from an APPROVED carousel render whose content still passes the claim verifier."""

import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import asdict
from types import SimpleNamespace
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from marketpilot.api.common import audit, engine_of, fail
from marketpilot.api.creative import _file
from marketpilot.api.ratelimit import AgentLimiter
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.campaigns.service import CampaignService
from marketpilot.creative import art_direction, motion, reel, voice
from marketpilot.creative import captions as captions_module
from marketpilot.creative import html_render as H
from marketpilot.creative import render as R
from marketpilot.db.tenancy import Actor, tenant_transaction
from marketpilot.publishing.verify import approved_piece, require_usable_photos

router = APIRouter(prefix="/v1/creative")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Writer = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_WRITE))]
Approver = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_APPROVE))]
_STATUS = {"renderer_busy": 429, "html_renderer_not_built": 503, "insufficient_memory": 503, "ffmpeg_not_available": 503,
           "render_timeout": 503, "render_failed": 500, "invalid_video": 500}  # fmt: skip


class VoiceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    voice_id: Literal[
        "es_MX-claude-high", "es_ES-davefx-medium", "es_MX-ald-medium",
        "kokoro-ef_dora", "kokoro-em_alex", "kokoro-em_santa",
    ]  # fmt: skip
    speed: Annotated[float, Field(ge=voice.MIN_SPEED, le=voice.MAX_SPEED)] = 1.0


class ReelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_render_id: uuid.UUID
    voice: VoiceIn | None = None  # narration of the approved text; without it the reel is silent
    script: list[Annotated[str, Field(min_length=3, max_length=400)]] | None = Field(
        default=None, min_length=2, max_length=10
    )  # spoken text per scene; verified against the authorised information like any content
    captions: bool = True  # the body paragraph becomes a synchronised caption


def _voice_key(body: ReelIn) -> str:
    if body.voice is None:
        return ""
    key = f"{body.voice.voice_id}|{body.voice.speed:.2f}|{int(body.captions)}"
    if body.script:
        key += "|" + hashlib.sha256("\n".join(body.script).encode()).hexdigest()[:12]
    return key


def _script_verified(conn: Any, artifact: Any, piece_ref: str, script: list[str]) -> bool:
    """The spoken text passes the same deterministic claim check as written content."""
    pieces = [p for p in artifact.body["pieces"] if p["id"] == piece_ref]
    body = {**artifact.body, "pieces": [{**p, "body": "\n".join(script)} for p in pieces]}
    spoken = SimpleNamespace(
        id=artifact.id,
        body=body,
        campaign_id=artifact.campaign_id,
        kb_snapshot_no=artifact.kb_snapshot_no,
    )
    return CampaignService._verify_artifact(conn, spoken).passed


def _existing(
    request: Request, access: AccessContext, source: uuid.UUID, key: str = ""
) -> dict[str, Any] | None:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        found = conn.execute(
            text(
                "SELECT id FROM creative_reels WHERE source_render_id = :s AND engine_version = :v "
                "AND voice_key = :k"
            ),
            {"s": source, "v": motion.ENGINE_VERSION, "k": key},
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
    captions: bool = False,
) -> tuple[list[tuple[bytes, bytes]], list[Any]]:
    """Native 9:16 layers from the same approved text: background at 2x (smooth zoom) and text.
    With captions it also returns where each scene's paragraph sits (None when it has none)."""
    if template == "direccion":
        taken = art_direction.assign_photos([s.layout for s in texts], len(photos))
        per_scene = [[photos[i] for i in indexes] for indexes in taken]
    else:
        per_scene = []
        for i, slide in enumerate(texts, 1):
            one = H.photo_for(template, photos[0] if photos else None, i, slide, len(texts))
            per_scene.append([one] if one else [])
    layers: dict[str, list[bytes]] = {}
    boxes: list[Any] = []
    for layer, scale in (("bg", 4 / 3), ("fg", 2 / 3)):
        with H.studio(brand, scale) as studio:
            built = []
            for i, slide in enumerate(texts, 1):
                built.append(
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
                        captions=captions and layer == "fg" and template == "direccion",
                    )
                )
                if layer == "fg":
                    boxes.append(studio.caption_box)
            layers[layer] = built
    return list(zip(layers["bg"], layers["fg"], strict=True)), boxes


def _prepare(conn: Any, body: ReelIn) -> SimpleNamespace:
    """Checks that the source is an approved carousel whose content still passes verification."""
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
    if body.script is not None:
        if body.voice is None:
            raise fail(422, "script_needs_voice")
        if len(body.script) != len(slides):
            raise fail(422, "script_scene_count")
        if not _script_verified(conn, artifact, first.piece_ref, body.script):
            raise fail(422, "script_not_verified")
    return SimpleNamespace(
        slides=slides, first=first, artifact=artifact, piece=piece, artifact_pieces=artifact_pieces
    )


def _existing_id(
    engine: Any, tenant_id: uuid.UUID, actor: Actor, source: uuid.UUID, key: str
) -> uuid.UUID | None:
    with tenant_transaction(engine, tenant_id, actor) as conn:
        found = conn.execute(
            text(
                "SELECT id FROM creative_reels WHERE source_render_id = :s AND engine_version = :v "
                "AND voice_key = :k"
            ),
            {"s": source, "v": motion.ENGINE_VERSION, "k": key},
        ).scalar_one_or_none()
    return None if found is None else uuid.UUID(str(found))


def _audit_render(conn: Any, tenant_id: uuid.UUID, actor: Actor, reel_id: Any) -> None:
    conn.execute(
        text(
            "INSERT INTO audit_log (tenant_id, actor, action, entity, entity_id) "
            "VALUES (:t, :a, 'creative.reel_rendered', 'creative_reel', :e)"
        ),
        {"t": tenant_id, "a": f"user:{actor.user_id}", "e": str(reel_id)},
    )


def produce(
    engine: Any,
    tenant_id: uuid.UUID,
    actor: Actor,
    request: dict[str, Any],
    progress: Callable[[str, int], None],
) -> uuid.UUID:
    """Renders and stores one reel. Run by the background worker as the person who asked for it,
    re-checking that the source is still approved and verified."""
    body = ReelIn.model_validate(request)
    with tenant_transaction(engine, tenant_id, actor) as conn:
        ctx = _prepare(conn, body)
    slides, first, piece, artifact_pieces = ctx.slides, ctx.first, ctx.piece, ctx.artifact_pieces
    found = _existing_id(engine, tenant_id, actor, body.source_render_id, _voice_key(body))
    if found is not None:
        return found
    photos: list[bytes] = []
    wanted = [i for i in [first.photo_id, *first.extra_photo_ids] if i is not None]
    if wanted:
        with tenant_transaction(engine, tenant_id, actor) as conn:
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
        sound = None
        narration_json: dict[str, Any] = {}
        progress("escenas", 10)
        if first.template in H.TEMPLATES:
            scene_layers, boxes = _scenes(
                brand, first.template, texts, photos, mirror, focal,
                captions=body.voice is not None and body.captions,
            )  # fmt: skip
            if body.voice is not None:
                progress("voz", 35)
                narration = voice.plan(
                    texts,
                    [box is not None for box in boxes],
                    body.voice.voice_id,
                    body.voice.speed,
                    script=body.script,
                )
                unspoken = [
                    i for i, (box, scene) in enumerate(zip(boxes, narration.scenes, strict=True))
                    if box is not None and not any(line.caption for line in scene.lines)
                ]  # fmt: skip
                if unspoken:  # paragraphs that were not read stay on screen as approved text
                    plain, _ = _scenes(
                        brand, first.template, texts, photos, mirror, focal, captions=False
                    )
                    for i in unspoken:
                        scene_layers[i] = (scene_layers[i][0], plain[i][1])
                        boxes[i] = None
                overlays = [
                    [
                        (captions_module.caption_png(line.shown, box, brand, behind), line.start, line.start + line.seconds)
                        for line in scene.lines
                        for behind in [captions_module.backdrop(layer[0], box, reel.WIDTH) if box is not None else None]
                        if line.caption and box is not None
                    ]
                    for scene, box, layer in zip(narration.scenes, boxes, scene_layers, strict=True)
                ]  # fmt: skip
                sound = motion.Soundtrack(narration, overlays, boxes)
                narration_json = _narration_json(narration)
            progress("video", 60)
            video, duration_ms = motion.render_motion_reel(
                scene_layers, subtitles, [t.role for t in texts], sound
            )
        else:
            if body.voice is not None:
                raise fail(422, "voice_needs_motion_template")
            video, duration_ms = reel.render_reel(
                brand, [(bytes(s.png), sub) for s, sub in zip(slides, subtitles, strict=True)]
            )
    except voice.VoiceError as exc:
        raise fail(409 if exc.code == "voice_not_installed" else 503, exc.code) from None
    except R.RenderError as exc:
        raise fail(_STATUS.get(exc.code, 422), exc.code) from None
    moves = motion.storyboard([t.role for t in texts]) if first.template in H.TEMPLATES else []
    seconds = [sc.seconds for sc in sound.narration.scenes] if sound else reel.durations(subtitles)
    storyboard = [
        {"scene": i, "subtitle": sub, "seconds": round(sec, 2), "role": texts[i - 1].role,
         **(asdict(moves[i - 1]) if moves else {})}
        for i, (sub, sec) in enumerate(zip(subtitles, seconds, strict=True), 1)
    ]  # fmt: skip
    progress("guardando", 95)
    try:
        with tenant_transaction(engine, tenant_id, actor) as conn:
            reel_id = conn.execute(
                text(
                    "INSERT INTO creative_reels (tenant_id, campaign_id, artifact_id, brand_kit_id, "
                    "source_render_id, width, height, duration_ms, storyboard, mp4, sha256, created_by, engine_version, "
                    "voice_key, has_audio, narration) "
                    "VALUES (:t, :c, :a, :k, :s, :w, :h, :d, CAST(:sb AS jsonb), :mp4, :sha, :u, :ev, "
                    ":vk, :audio, CAST(:nar AS jsonb)) "
                    "RETURNING id"
                ),
                {"t": tenant_id, "c": first.campaign_id, "a": first.artifact_id,
                 "k": first.brand_kit_id, "s": body.source_render_id, "w": reel.WIDTH,
                 "h": reel.HEIGHT, "d": duration_ms, "sb": json.dumps(storyboard, ensure_ascii=False),
                 "mp4": video, "sha": hashlib.sha256(video).hexdigest(),
                 "ev": motion.ENGINE_VERSION, "u": actor.user_id,
                 "vk": _voice_key(body), "audio": sound is not None,
                 "nar": json.dumps(narration_json, ensure_ascii=False)},
            ).scalar_one()  # fmt: skip
            _audit_render(conn, tenant_id, actor, reel_id)
    except IntegrityError:
        found = _existing_id(engine, tenant_id, actor, body.source_render_id, _voice_key(body))
        if found is not None:
            return found
        raise fail(409, "render_conflict") from None
    return uuid.UUID(str(reel_id))


@router.post("/reels", status_code=202)
def create_reel(
    body: ReelIn, request: Request, response: Response, access: Writer
) -> dict[str, Any]:
    """Validates now and queues the render; the video is made in the background, one at a time.
    Idempotent: an existing reel, or the active job for the same source and voice, is returned."""
    engine = engine_of(request)
    with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
        ctx = _prepare(conn, body)
    existing = _existing(request, access, body.source_render_id, _voice_key(body))
    if existing:
        response.status_code = 200
        return existing
    with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
        job = conn.execute(
            text(
                "INSERT INTO reel_jobs (tenant_id, campaign_id, source_render_id, voice_key, request, created_by) "
                "VALUES (:t, :c, :s, :k, CAST(:r AS jsonb), :u) "
                "ON CONFLICT (tenant_id, source_render_id, voice_key) WHERE status IN ('en_cola', 'procesando') "
                "DO NOTHING RETURNING id"
            ),
            {"t": access.tenant_id, "c": ctx.first.campaign_id, "s": body.source_render_id,
             "k": _voice_key(body), "r": json.dumps(body.model_dump(mode="json")),
             "u": access.principal.user_id},
        ).scalar_one_or_none()  # fmt: skip
        replayed = job is None
        if job is None:
            job = conn.execute(
                text(
                    "SELECT id FROM reel_jobs WHERE source_render_id = :s AND voice_key = :k "
                    "AND status IN ('en_cola', 'procesando')"
                ),
                {"s": body.source_render_id, "k": _voice_key(body)},
            ).scalar_one()
        else:
            audit(conn, access, request, "creative.reel_queued", "reel_job", job)
    worker = getattr(request.app.state, "reel_worker", None)
    if worker is not None:
        worker.wake()
    return {"job_id": job, "status": "en_cola", "replayed": replayed}


_JOB_COLUMNS = (
    "id, campaign_id, source_render_id, status, stage, progress, attempts, error_code, reel_id, "
    "created_at, started_at, finished_at, next_attempt_at, request->'voice'->>'voice_id' AS voice_id"
)


@router.get("/reel-jobs/{job_id}")
def reel_job(job_id: uuid.UUID, request: Request, access: Reader) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text(f"SELECT {_JOB_COLUMNS} FROM reel_jobs WHERE id = :i"),  # noqa: S608
            {"i": job_id},
        ).one_or_none()
    if row is None:
        raise fail(404, "job_not_found")
    return dict(row._mapping)


@router.get("/campaigns/{campaign_id}/reel-jobs")
def reel_jobs(campaign_id: uuid.UUID, request: Request, access: Reader) -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                f"SELECT {_JOB_COLUMNS} FROM reel_jobs WHERE campaign_id = :c "  # noqa: S608
                "ORDER BY created_at DESC LIMIT 20"
            ),
            {"c": campaign_id},
        ).all()
    return [dict(r._mapping) for r in rows]


@router.post("/reel-jobs/{job_id}/cancel")
def cancel_job(job_id: uuid.UUID, request: Request, access: Writer) -> dict[str, Any]:
    """Only a queued job can be cancelled; a running render finishes (it cannot be cut safely)."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        done = conn.execute(
            text(
                "UPDATE reel_jobs SET status = 'cancelado', stage = 'cancelado', finished_at = now() "
                "WHERE id = :i AND status = 'en_cola' RETURNING id"
            ),
            {"i": job_id},
        ).first()
        if done is None:
            exists = conn.execute(
                text("SELECT 1 FROM reel_jobs WHERE id = :i"), {"i": job_id}
            ).first()
            if exists is None:
                raise fail(404, "job_not_found")
            raise fail(409, "job_not_cancellable")
        audit(conn, access, request, "creative.reel_job_cancelled", "reel_job", job_id)
    return {"id": job_id, "status": "cancelado"}


@router.get("/campaigns/{campaign_id}/reels")
def list_reels(campaign_id: uuid.UUID, request: Request, access: Reader) -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT id, source_render_id, width, height, duration_ms, storyboard, sha256, status, "
                "created_by, approved_by, created_at, engine_version, has_audio, voice_key, narration, "
                "octet_length(mp4) AS bytes, "
                "(SELECT e.reason FROM reel_discards e WHERE e.reel_id = creative_reels.id) AS discarded_reason "
                "FROM creative_reels WHERE campaign_id = :c ORDER BY created_at"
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
        if conn.execute(
            text("SELECT 1 FROM reel_discards WHERE reel_id = :i"), {"i": reel_id}
        ).first():
            raise fail(409, "reel_discarded")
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


class DiscardIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Annotated[str, Field(min_length=3, max_length=300)]


@router.post("/reels/{reel_id}/discard")
def discard_reel(
    reel_id: uuid.UUID, body: DiscardIn, request: Request, access: Writer
) -> dict[str, Any]:
    """Marks a reel as discarded for good. The file and its history stay; it can never be approved."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        if not conn.execute(
            text("SELECT 1 FROM creative_reels WHERE id = :i FOR UPDATE"), {"i": reel_id}
        ).first():
            raise fail(404, "reel_not_found")
        inserted = conn.execute(
            text(
                "INSERT INTO reel_discards (tenant_id, reel_id, reason, actor) VALUES (:t, :i, :r, :u) "
                "ON CONFLICT DO NOTHING RETURNING reel_id"
            ),
            {"t": access.tenant_id, "i": reel_id, "r": body.reason, "u": access.principal.user_id},
        ).first()
        if inserted:
            audit(conn, access, request, "creative.reel_discarded", "creative_reel", reel_id)
    return {"reel_id": reel_id, "discarded": True}


@router.get("/reels/{reel_id}/download")
def download_reel(reel_id: uuid.UUID, request: Request, access: Reader) -> Response:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text("SELECT mp4, status FROM creative_reels WHERE id = :i"), {"i": reel_id}
        ).one_or_none()
    if row is None:
        raise fail(404, "reel_not_found")
    return _file(bytes(row.mp4), "video/mp4", f"reel-{row.status}.mp4")


def _narration_json(narration: voice.Narration) -> dict[str, Any]:
    chosen = voice.VOICES[narration.voice]
    return {
        "voice": chosen.id, "speed": narration.speed, "trimmed": narration.trimmed,
        "licence": chosen.licence, "licence_url": chosen.licence_url, "engine": voice.ENGINES[chosen.engine],
        "scenes": [
            {"seconds": round(scene.seconds, 2),
             "lines": [{"text": ln.text, "caption": ln.caption, "start": round(ln.start, 2),
                        "seconds": round(ln.seconds, 2)} for ln in scene.lines]}
            for scene in narration.scenes
        ],
    }  # fmt: skip


@router.get("/reels/voices")
def list_voices(request: Request, access: Reader) -> dict[str, Any]:
    """Voices that can narrate a reel, with the licence read from their official model cards."""
    return {
        "engine": " · ".join(voice.ENGINES.values()),
        "min_speed": voice.MIN_SPEED,
        "max_speed": voice.MAX_SPEED,
        "voices": [
            {
                **asdict(v),
                "engine_detail": voice.ENGINES[v.engine],
                "installed": voice.installed(v.id),
                "default": v.id == voice.DEFAULT_VOICE,
            }
            for v in voice.VOICES.values()
        ],
    }


@router.post("/reels/voices/{voice_id}/preview")
def preview_voice(voice_id: str, request: Request, access: Writer, speed: float = 1.0) -> Response:
    """A short sample so a person can LISTEN before choosing: whether a voice sounds natural is not
    something the system can judge. Local; it consumes no external service."""
    if voice_id not in voice.VOICES:
        raise fail(404, "voice_not_found")
    speed = min(voice.MAX_SPEED, max(voice.MIN_SPEED, speed))
    limiter: AgentLimiter = request.app.state.agent_limiter
    try:
        with limiter.slot(access.tenant_id, access.principal.user_id):
            (wav,) = voice.synthesize(
                voice_id,
                [
                    "Antes de elegir una herramienta, elija la tarea. Lo repetitivo se esconde en la rutina."
                ],
                speed,
            )
    except voice.VoiceError as exc:
        raise fail(409 if exc.code == "voice_not_installed" else 503, exc.code) from None
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    return Response(wav, media_type="audio/wav", headers=headers)
