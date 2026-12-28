"""Brand kits and PNG ad pieces. Pieces are rendered only from APPROVED content that still passes the
deterministic claim verifier; kits and pieces are approved by someone other than their author."""

import base64
import binascii
import hashlib
import io
import uuid
import zipfile
from dataclasses import asdict
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from marketpilot.api.common import audit, engine_of, fail
from marketpilot.api.ratelimit import AgentLimiter
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.campaigns.versions import active_content
from marketpilot.creative import art_direction, library, quality, similarity
from marketpilot.creative import html_render as H
from marketpilot.creative import render as R
from marketpilot.db.tenancy import tenant_transaction
from marketpilot.publishing.verify import approved_piece, require_usable_photos

router = APIRouter(prefix="/v1/creative")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Writer = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_WRITE))]
Approver = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_APPROVE))]
_Color = Annotated[str, Field(pattern=r"^#[0-9a-f]{6}$")]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class BrandKitIn(_In):
    brand_name: Annotated[str, Field(min_length=1, max_length=60)]
    background: _Color
    text_color: _Color
    accent: _Color
    font: Literal["inter", "montserrat", "poppins", "lora", "playfairdisplay"]
    logo_png_base64: Annotated[str, Field(max_length=1_400_000)] | None = None


class RenderIn(_In):
    campaign_id: uuid.UUID
    piece_ref: Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,40}$")]
    format: Literal["post_cuadrado", "post_vertical", "anuncio_horizontal", "carrusel"]
    template: Literal[
        "direccion", "campana", "infografica", "editorial", "comercial", "minimal", "banda", "marco"
    ] = "banda"
    photo_id: uuid.UUID | None = None
    # Only for "direccion": a chosen proposal for the first unit, mirrored or not, and more photos
    # for the following slots (never repeated).
    design: Annotated[str, Field(max_length=60)] = ""
    mirror: bool = False
    # Manual focal point of the main photo, in percent. Without it the crop is automatic.
    focal_x: Annotated[int | None, Field(ge=0, le=100)] = None
    focal_y: Annotated[int | None, Field(ge=0, le=100)] = None
    extra_photo_ids: Annotated[list[uuid.UUID], Field(max_length=4)] = []


class PreviewIn(RenderIn):
    slide: Annotated[int, Field(ge=1, le=5)] = 1


class PhotoDetailsIn(_In):
    source: Literal["pexels", "unsplash", "pixabay", "propia", "otra"]
    author: Annotated[str, Field(max_length=160)] = ""
    source_url: Annotated[str, Field(max_length=500)] = ""
    license_name: Annotated[str, Field(min_length=2, max_length=120)]
    license_terms: Annotated[str, Field(max_length=600)] = ""
    commercial_use: bool
    no_watermark: bool
    topic: Annotated[str, Field(max_length=120)] = ""
    sector: Annotated[str, Field(max_length=80)] = ""
    style: Annotated[str, Field(max_length=80)] = ""
    campaign_id: uuid.UUID | None = None


class PhotoBlockIn(_In):
    reason: Annotated[str, Field(min_length=3, max_length=300)]


class PhotoIn(_In):
    title: Annotated[str, Field(min_length=1, max_length=120)]
    provenance: Annotated[str, Field(min_length=5, max_length=500)]
    rights_confirmed: Literal[True]  # the uploader declares the company may use the photo
    image_base64: Annotated[str, Field(max_length=5_600_000)]
    details: PhotoDetailsIn | None = None


@router.get("/campaigns/{campaign_id}/art-direction")
def campaign_art_direction(
    campaign_id: uuid.UUID, request: Request, access: Reader
) -> dict[str, Any]:
    """The composition the art director chose for each piece and slide of the active content, and
    any visual repetition left. Reads only; generates nothing."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        artifact = active_content(conn, campaign_id)
        if artifact is None:
            raise fail(409, "content_not_approved")
    pieces = artifact.body.get("pieces", [])
    planned = art_direction.plan(pieces)
    units: list[dict[str, Any]] = []
    for piece in pieces:
        roles = [s["role"] for s in piece.get("slides") or []] or [""]
        for number, (role, key) in enumerate(zip(roles, planned[piece["id"]], strict=True), 1):
            layout = art_direction.CATALOGUE[key]
            units.append(
                {
                    "piece_ref": piece["id"],
                    "slide": number if role else None,
                    "role": role or None,
                    "intent": art_direction.intent_of(piece),
                    **asdict(layout),
                }
            )
    return {
        "version_no": artifact.version_no,
        "units": units,
        "notes": art_direction.review([(u["piece_ref"], u["key"]) for u in units]),
    }


_PHOTOS_SQL = (
    "SELECT p.id, p.title, p.provenance, p.width, p.height, p.created_by, p.approved_by, p.created_at, "
    "p.approved_at, CASE WHEN e.event IS NULL THEN p.status ELSE e.event END AS status, "
    "e.reason AS blocked_reason, e.actor AS blocked_by, e.created_at AS blocked_at, "
    "d.source, d.author, d.source_url, d.license_name, d.license_terms, d.topic, d.sector, d.style, d.campaign_id, "
    "EXISTS (SELECT 1 FROM image_generations g WHERE g.photo_id = p.id AND g.status = 'ok') AS ai_generated, "
    "(e.event IS NULL AND (p.status = 'aprobado' OR EXISTS (SELECT 1 FROM image_generations g "
    "WHERE g.photo_id = p.id AND g.status = 'ok'))) AS usable, "
    "(SELECT count(DISTINCT c.render_id) FROM creative_pieces c WHERE c.photo_id = p.id "
    "OR p.id = ANY (c.extra_photo_ids)) AS used_in "
    "FROM brand_photos p LEFT JOIN photo_events e ON e.photo_id = p.id "
    "LEFT JOIN photo_details d ON d.photo_id = p.id ORDER BY p.created_at DESC LIMIT 200"
)


@router.get("/photos")
def list_photos(request: Request, access: Reader) -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        return [dict(r._mapping) for r in conn.execute(text(_PHOTOS_SQL))]


@router.get("/campaigns/{campaign_id}/photo-suggestions")
def photo_suggestions(
    campaign_id: uuid.UUID, piece_ref: str, request: Request, access: Reader
) -> list[dict[str, Any]]:
    """Approved photos ranked by the words their tags share with the approved piece."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        _, piece = approved_piece(conn, campaign_id, piece_ref)
        photos = [dict(r._mapping) for r in conn.execute(text(_PHOTOS_SQL))]
        used = {
            str(v)
            for v in conn.execute(
                text(
                    "SELECT photo_id FROM creative_pieces WHERE campaign_id = :c AND photo_id IS NOT NULL "
                    "AND piece_ref <> :p"
                ),
                {"c": campaign_id, "p": piece_ref},
            ).scalars()
        }
    approved = [p for p in photos if p["status"] == "aprobado"]
    return library.suggest(piece, approved, str(campaign_id), used)


@router.post("/photos/{photo_id}/block/{action}", response_model=None)
def block_photo(
    photo_id: uuid.UUID,
    action: Literal["reject", "withdraw"],
    body: PhotoBlockIn,
    request: Request,
    access: Approver,
) -> dict[str, Any]:
    """Rejects a pending photo or withdraws an approval. Final: it can never be used again; the
    file, the pieces already made and the history are kept."""
    event, required = ("rechazada", "borrador") if action == "reject" else ("retirada", "aprobado")
    try:
        with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
            status = conn.execute(
                text("SELECT status FROM brand_photos WHERE id = :i FOR UPDATE"), {"i": photo_id}
            ).scalar_one_or_none()
            if status is None:
                raise fail(404, "photo_not_found")
            if status != required:
                raise fail(409, "photo_wrong_status")
            conn.execute(
                text(
                    "INSERT INTO photo_events (tenant_id, photo_id, event, reason, actor) "
                    "VALUES (:t, :p, :e, :r, :u)"
                ),
                {"t": access.tenant_id, "p": photo_id, "e": event, "r": body.reason,
                 "u": access.principal.user_id},
            )  # fmt: skip
            audit(conn, access, request, f"creative.photo_{action}", "brand_photo", photo_id)
    except IntegrityError:
        raise fail(409, "photo_already_blocked") from None
    return {"id": photo_id, "status": event}


def _require_unblocked(conn: Connection, ids: list[uuid.UUID]) -> None:
    if conn.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM photo_events WHERE photo_id = ANY (CAST(:i AS uuid[])))"
        ),
        {"i": ids},
    ).scalar_one():
        raise fail(409, "photo_blocked")


@router.post("/photos", status_code=201)
def create_photo(body: PhotoIn, request: Request, access: Writer) -> dict[str, Any]:
    try:
        image, width, height = R.clean_photo(base64.b64decode(body.image_base64, validate=True))
    except binascii.Error:
        raise fail(422, "photo_invalid") from None
    except R.RenderError as exc:
        raise fail(422, exc.code) from None
    details = body.details.model_dump() if body.details else None
    if details is not None:
        try:
            library.check_details(details, width, height)
        except library.LibraryError as exc:
            raise fail(422, exc.code) from None
    try:
        with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
            wanted = similarity.fingerprint(image)
            digest = hashlib.sha256(image).hexdigest()
            for other in conn.execute(text("SELECT image, sha256 FROM brand_photos")):
                if (
                    other.sha256 != digest
                    and (similarity.fingerprint(bytes(other.image)) ^ wanted).bit_count()
                    <= similarity.NEAR_DUPLICATE_BITS
                ):
                    raise fail(409, "photo_too_similar")
            photo_id = conn.execute(
                text(
                    "INSERT INTO brand_photos (tenant_id, title, provenance, rights_confirmed, image, "
                    "width, height, sha256, created_by) VALUES (:t, :ti, :p, true, :img, :w, :h, :sha, :u) "
                    "RETURNING id"
                ),
                {"t": access.tenant_id, "ti": body.title, "p": body.provenance, "img": image,
                 "w": width, "h": height, "sha": hashlib.sha256(image).hexdigest(),
                 "u": access.principal.user_id},
            ).scalar_one()  # fmt: skip
            if details is not None:
                conn.execute(
                    text(
                        "INSERT INTO photo_details (tenant_id, photo_id, source, author, source_url, license_name, "
                        "license_terms, commercial_use, no_watermark, topic, sector, style, campaign_id, created_by) "
                        "VALUES (:t, :p, :source, :author, :source_url, :license_name, :license_terms, "
                        ":commercial_use, :no_watermark, :topic, :sector, :style, :campaign_id, :u)"
                    ),
                    {
                        **details,
                        "t": access.tenant_id,
                        "p": photo_id,
                        "u": access.principal.user_id,
                    },
                )
            audit(conn, access, request, "creative.photo_uploaded", "brand_photo", photo_id)
    except IntegrityError:
        raise fail(409, "photo_duplicated") from None
    return {"id": photo_id, "status": "borrador", "width": width, "height": height}


@router.post("/photos/{photo_id}/approve")
def approve_photo(photo_id: uuid.UUID, request: Request, access: Approver) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        photo = conn.execute(
            text("SELECT status, created_by FROM brand_photos WHERE id = :i FOR UPDATE"),
            {"i": photo_id},
        ).one_or_none()
        if photo is None:
            raise fail(404, "photo_not_found")
        _require_unblocked(conn, [photo_id])
        if photo.created_by == access.principal.user_id:
            raise fail(403, "author_cannot_approve")
        if photo.status != "borrador":
            raise fail(409, "invalid_status")
        conn.execute(
            text("UPDATE brand_photos SET status = 'aprobado', approved_by = :u WHERE id = :i"),
            {"u": access.principal.user_id, "i": photo_id},
        )
        audit(conn, access, request, "creative.photo_approved", "brand_photo", photo_id)
    return {"id": photo_id, "status": "aprobado"}


@router.get("/photos/{photo_id}/download")
def download_photo(photo_id: uuid.UUID, request: Request, access: Reader) -> Response:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        image = conn.execute(
            text("SELECT image FROM brand_photos WHERE id = :i"), {"i": photo_id}
        ).scalar_one_or_none()
    if image is None:
        raise fail(404, "photo_not_found")
    return _file(bytes(image), "image/jpeg", "foto.jpg")


@router.get("/brand-kits")
def list_kits(request: Request, access: Reader) -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT id, version_no, status, brand_name, background, text_color, accent, font, "
                "logo IS NOT NULL AS has_logo, created_by, approved_by, created_at FROM brand_kits "
                "ORDER BY version_no DESC"
            )
        )
        return [dict(r._mapping) for r in rows]


def _logo(encoded: str | None) -> bytes | None:
    if not encoded:
        return None
    try:
        logo = R.clean_logo(base64.b64decode(encoded, validate=True))
    except binascii.Error:
        raise fail(422, "logo_invalid_png") from None
    except R.RenderError as exc:
        raise fail(422, exc.code) from None
    if len(logo) > 1_048_576:
        raise fail(422, "logo_too_large")
    return logo


@router.post("/brand-kits", status_code=201)
def create_kit(body: BrandKitIn, request: Request, access: Writer) -> dict[str, Any]:
    if R.contrast(body.text_color, body.background) < R.MIN_CONTRAST:
        raise fail(422, "low_contrast")
    logo = _logo(body.logo_png_base64)
    try:
        with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
            row = conn.execute(
                text(
                    "INSERT INTO brand_kits (tenant_id, version_no, brand_name, background, text_color, "
                    "accent, font, logo, created_by) SELECT :t, COALESCE(max(version_no), 0) + 1, :n, :bg, "
                    ":tc, :ac, :f, :logo, :u FROM brand_kits RETURNING id, version_no, status"
                ),
                {"t": access.tenant_id, "n": body.brand_name, "bg": body.background,
                 "tc": body.text_color, "ac": body.accent, "f": body.font, "logo": logo,
                 "u": access.principal.user_id},
            ).one()  # fmt: skip
            audit(conn, access, request, "creative.brand_kit_created", "brand_kit", row.id)
    except IntegrityError:
        raise fail(409, "version_conflict") from None
    return dict(row._mapping)


@router.post("/brand-kits/{kit_id}/approve")
def approve_kit(kit_id: uuid.UUID, request: Request, access: Approver) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        kit = conn.execute(
            text("SELECT status, created_by FROM brand_kits WHERE id = :i FOR UPDATE"),
            {"i": kit_id},
        ).one_or_none()
        if kit is None:
            raise fail(404, "brand_kit_not_found")
        if kit.created_by == access.principal.user_id:
            raise fail(403, "author_cannot_approve")
        if kit.status != "borrador":
            raise fail(409, "invalid_status")
        conn.execute(text("UPDATE brand_kits SET status = 'reemplazado' WHERE status = 'aprobado'"))
        conn.execute(
            text("UPDATE brand_kits SET status = 'aprobado', approved_by = :u WHERE id = :i"),
            {"u": access.principal.user_id, "i": kit_id},
        )
        audit(conn, access, request, "creative.brand_kit_approved", "brand_kit", kit_id)
    return {"id": kit_id, "status": "aprobado"}


@router.get("/campaigns/{campaign_id}/pieces")
def list_pieces(campaign_id: uuid.UUID, request: Request, access: Reader) -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT id, campaign_id, render_id, format, template, piece_ref, slide_no, width, height, "
                "sha256, status, photo_id, brand_kit_id, artifact_id, created_by, approved_by, created_at, "
                "octet_length(png) AS bytes FROM creative_pieces WHERE campaign_id = :c "
                "ORDER BY created_at, slide_no"
            ),
            {"c": campaign_id},
        )
        return [dict(r._mapping) for r in rows]


def _existing(
    request: Request, access: AccessContext, key: dict[str, Any]
) -> dict[str, Any] | None:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT render_id FROM creative_pieces WHERE artifact_id = :a AND brand_kit_id = :k "
                "AND format = :f AND template = :tp AND piece_ref = :p "
                "AND photo_id IS NOT DISTINCT FROM CAST(:ph AS uuid) AND design = :d "
                "AND extra_photo_ids = CAST(:x AS uuid[])"
            ),
            key,
        ).scalars().all()  # fmt: skip
    return {"render_id": rows[0], "slides": len(rows), "replayed": True} if rows else None


def _focal(body: RenderIn) -> tuple[int, int] | None:
    if body.focal_x is None and body.focal_y is None:
        return None
    if body.template != "direccion" or body.photo_id is None:
        raise fail(422, "focal_not_available")
    return (
        50 if body.focal_x is None else body.focal_x,
        50 if body.focal_y is None else body.focal_y,
    )


def _images(
    kit: Any,
    piece: dict[str, Any],
    fmt: str,
    template: str,
    photo: list[bytes],
    mirror: bool = False,
    focal: tuple[int, int] | None = None,
) -> list[bytes]:
    logo = bytes(kit.logo) if kit.logo is not None else None
    brand = R.Brand(kit.brand_name, kit.background, kit.text_color, kit.accent, kit.font, logo)
    try:
        slides = R.piece_slides(piece, fmt, template)
        if template == "direccion":
            slides = R.directed(
                slides, piece.get("layouts") or [], str(piece.get("visual_concept") or "")
            )
        if template in H.TEMPLATES:
            return _html_images(brand, slides, fmt, template, photo, mirror=mirror, focal=focal)
        return [
            R.render(
                brand,
                s,
                fmt,
                template,
                (i, len(slides)) if fmt == "carrusel" else None,
                photo[0] if i == 1 and photo else None,  # single piece or cover only
            )
            for i, s in enumerate(slides, 1)
        ]
    except R.RenderError as exc:
        raise fail(_RENDER_STATUS.get(exc.code, 422), exc.code) from None


_RENDER_STATUS = {"renderer_busy": 429, "insufficient_memory": 503,
                  "html_renderer_not_built": 503, "render_failed": 500}  # fmt: skip
MAX_PNG_BYTES = 3 * 1024 * 1024  # same limit as the database constraint
PREVIEW_SCALE = 0.5


def _photos_per_unit(
    slides: list[R.Slide], template: str, photos: list[bytes]
) -> list[list[bytes]]:
    if template == "direccion":
        return [
            [photos[i] for i in taken]
            for taken in art_direction.assign_photos([s.layout for s in slides], len(photos))
        ]
    out = []
    for i, slide in enumerate(slides, 1):
        one = H.photo_for(template, photos[0] if photos else None, i, slide, len(slides))
        out.append([one] if one else [])
    return out


def _html_images(
    brand: R.Brand,
    slides: list[R.Slide],
    fmt: str,
    template: str,
    photos: list[bytes],
    only: int | None = None,
    scale: float = 1.0,
    mirror: bool = False,
    findings: list[dict[str, Any]] | None = None,
    focal: tuple[int, int] | None = None,
) -> list[bytes]:
    per_unit = _photos_per_unit(slides, template, photos)
    out = []
    with H.studio(brand, scale) as studio:
        for i, slide in enumerate(slides, 1):
            if only is not None and i != only:
                continue
            # The manual focal point belongs to the main photo, wherever it is placed.
            main = bool(photos) and photos[0] in per_unit[i - 1]
            png = studio.png(
                template, R.SIZES[fmt], slide, (i, len(slides)) if fmt == "carrusel" else None,
                per_unit[i - 1], mirror=mirror and slide.layout in art_direction.MIRRORABLE,
                focal=(focal[0] / 100, focal[1] / 100) if focal and main else None,
            )  # fmt: skip
            if findings is not None:
                findings.extend(
                    {"slide": i, **f} for f in quality.probe(studio.page, studio.subjects)
                )
            out.append(R.within_limit(png, MAX_PNG_BYTES))
    return out


def _approved_inputs(
    body: RenderIn, request: Request, access: AccessContext
) -> tuple[Any, dict[str, Any], Any, list[bytes]]:
    """Approved content, approved brand kit and (optional) approved photo of this tenant."""
    engine = engine_of(request)
    with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
        artifact, piece = approved_piece(conn, body.campaign_id, body.piece_ref)
        # The art director looks at the whole approved campaign, so pieces differ from each other.
        piece = {
            **piece,
            "layouts": art_direction.layouts_for(
                artifact.body["pieces"], body.piece_ref, body.format
            ),
        }
        kit = conn.execute(
            text(
                "SELECT id, brand_name, background, text_color, accent, font, logo FROM brand_kits "
                "WHERE status = 'aprobado' ORDER BY version_no DESC LIMIT 1"
            )
        ).one_or_none()
    if kit is None:
        raise fail(409, "brand_kit_not_approved")
    if body.design:
        layout = art_direction.CATALOGUE.get(body.design)
        if (
            body.template != "direccion"
            or layout is None
            or layout.kind != art_direction.kind_of(body.format, piece)
            or not piece["layouts"]
        ):
            raise fail(422, "design_not_available")
        piece["layouts"] = [body.design, *piece["layouts"][1:]]
    if body.extra_photo_ids and (body.template != "direccion" or body.photo_id is None):
        raise fail(422, "extra_photos_not_available")
    wanted = [i for i in [body.photo_id, *body.extra_photo_ids] if i is not None]
    if len(set(wanted)) != len(wanted):
        raise fail(422, "photo_repeated")
    photos: list[bytes] = []
    if wanted:
        with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
            _require_unblocked(conn, wanted)
            for photo_id in wanted:
                row = conn.execute(
                    text(
                        "SELECT p.image, p.status, "
                        "EXISTS (SELECT 1 FROM image_generations g WHERE g.photo_id = p.id AND g.status = 'ok') "
                        "AS generated FROM brand_photos p WHERE p.id = :i"
                    ),
                    {"i": photo_id},
                ).one_or_none()
                if row is None:
                    raise fail(404, "photo_not_found")
                # An image generated by the enabled provider is an internal resource for DRAFTS: the
                # final piece is what a person approves. Anything uploaded still needs its own review.
                if row.status != "aprobado" and not row.generated:
                    raise fail(409, "photo_not_approved")
                photos.append(bytes(row.image))
    return artifact, piece, kit, photos


@router.post("/renders/preview")
def preview_render(body: PreviewIn, request: Request, access: Writer) -> Response:
    """One slide at half size with the same approved inputs as the final render. Nothing is stored."""
    limiter: AgentLimiter = request.app.state.agent_limiter
    with limiter.slot(access.tenant_id, access.principal.user_id):
        _, piece, kit, photo = _approved_inputs(body, request, access)
        return preview_response(body, piece, kit, photo)


def preview_response(
    body: PreviewIn, piece: dict[str, Any], kit: Any, photo: list[bytes]
) -> Response:
    """One slide at half size. Nothing is stored."""
    logo = bytes(kit.logo) if kit.logo is not None else None
    brand = R.Brand(kit.brand_name, kit.background, kit.text_color, kit.accent, kit.font, logo)
    try:
        slides = R.piece_slides(piece, body.format, body.template)
        if body.template == "direccion":
            slides = R.directed(
                slides, piece.get("layouts") or [], str(piece.get("visual_concept") or "")
            )
        if body.slide > len(slides):
            raise R.RenderError("slide_out_of_range")
        if body.template in H.TEMPLATES:
            png = _html_images(
                brand,
                slides,
                body.format,
                body.template,
                photo,
                body.slide,
                PREVIEW_SCALE,
                body.mirror,
                focal=_focal(body),
            )[0]
        else:
            png = _images(kit, piece, body.format, body.template, photo)[body.slide - 1]
    except R.RenderError as exc:
        raise fail(_RENDER_STATUS.get(exc.code, 422), exc.code) from None
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
               "X-Slide-Count": str(len(slides))}  # fmt: skip
    return Response(png, media_type="image/png", headers=headers)


@router.post("/renders/proposals")
def render_proposals(body: RenderIn, request: Request, access: Writer) -> dict[str, Any]:
    """Three clearly different layouts for the single piece (or the cover). Reads only."""
    _, piece, _, photo = _approved_inputs(body.model_copy(update={"design": ""}), request, access)
    if body.template != "direccion" or not piece["layouts"]:
        raise fail(422, "design_not_available")
    roles = [s["role"] for s in piece.get("slides") or []] if body.format == "carrusel" else []
    keys = art_direction.proposals(
        art_direction.kind_of(body.format, piece), art_direction.intent_of(piece), piece["layouts"][0],
        bool(photo), roles[0] if roles else "",
    )  # fmt: skip
    return {"proposals": [{**asdict(art_direction.CATALOGUE[k]), "mirrorable": k in art_direction.MIRRORABLE,
                           "recommended": k == piece["layouts"][0]} for k in keys]}  # fmt: skip


@router.post("/renders/check")
def check_render(body: RenderIn, request: Request, access: Writer) -> dict[str, Any]:
    """Measurable quality checks of every slide, plus repetition. Saves nothing."""
    _, piece, kit, photo = _approved_inputs(body, request, access)
    if body.template not in H.TEMPLATES:
        raise fail(422, "check_not_available")
    logo = bytes(kit.logo) if kit.logo is not None else None
    brand = R.Brand(kit.brand_name, kit.background, kit.text_color, kit.accent, kit.font, logo)
    findings: list[dict[str, Any]] = []
    try:
        slides = R.piece_slides(piece, body.format, body.template)
        if body.template == "direccion":
            slides = R.directed(slides, piece["layouts"], str(piece.get("visual_concept") or ""))
        _html_images(
            brand,
            slides,
            body.format,
            body.template,
            photo,
            scale=PREVIEW_SCALE,
            mirror=body.mirror,
            findings=findings,
            focal=_focal(body),
        )
    except R.RenderError as exc:
        raise fail(_RENDER_STATUS.get(exc.code, 422), exc.code) from None
    if body.template == "direccion":
        repeats = art_direction.review([(str(i), s.layout) for i, s in enumerate(slides, 1)])
        findings.extend({"slide": 0, **r} for r in repeats)
    for ref in _reused_hero(request, access, body, photo[0] if photo else None):
        findings.append({"slide": 0, "code": "foto_principal_repetida", "detail": ref})
    return {"findings": findings, "human_review": list(quality.HUMAN_REVIEW)}


@router.post("/renders", status_code=201)
def create_render(body: RenderIn, request: Request, access: Writer) -> dict[str, Any]:
    """Idempotent: same content, kit, format, template and piece return the existing render."""
    return store_render(body, request, access)


def store_render(
    body: RenderIn,
    request: Request,
    access: AccessContext,
    *,
    record: bool = True,
    limiter: AgentLimiter | None = None,
) -> dict[str, Any]:
    """`record=False`: the caller audits the action itself."""
    limiter = limiter or request.app.state.agent_limiter
    engine = engine_of(request)
    with limiter.slot(access.tenant_id, access.principal.user_id):
        artifact, piece, kit, photo = _approved_inputs(body, request, access)
        key = {
            "a": artifact.id,
            "k": kit.id,
            "f": body.format,
            "tp": body.template,
            "p": body.piece_ref,
            "ph": body.photo_id,
            "d": art_direction.encode_design(body.design, body.mirror, _focal(body)),
            "x": list(body.extra_photo_ids),
        }
        existing = _existing(request, access, key)
        if existing:
            return existing
        images = _images(kit, piece, body.format, body.template, photo, body.mirror, _focal(body))
        render_id = uuid.uuid4()
        width, height = R.SIZES[body.format]
        try:
            with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
                for i, png in enumerate(images, 1):
                    conn.execute(
                        text(
                            "INSERT INTO creative_pieces (tenant_id, campaign_id, artifact_id, "
                            "brand_kit_id, render_id, format, template, piece_ref, slide_no, width, "
                            "height, png, sha256, created_by, photo_id, design, extra_photo_ids) VALUES (:t, :c, :a, :k, :r, :f, :tp, :p, "
                            ":n, :w, :h, :png, :sha, :u, :ph, :d, CAST(:x AS uuid[]))"
                        ),
                        {**key, "t": access.tenant_id, "c": body.campaign_id, "r": render_id, "n": i,
                         "w": width, "h": height, "png": png, "sha": hashlib.sha256(png).hexdigest(),
                         "u": access.principal.user_id},
                    )  # fmt: skip
                if record:
                    audit(conn, access, request, "creative.rendered", "creative_render", render_id)
        except IntegrityError:
            existing = _existing(request, access, key)  # a concurrent identical request won
            if existing:
                return existing
            raise fail(409, "render_conflict") from None
    reused = _reused_hero(request, access, body, photo[0] if photo else None)
    return {
        "render_id": render_id,
        "slides": len(images),
        "replayed": False,
        "hero_reused_in": reused,
    }


def _reused_hero(
    request: Request, access: AccessContext, body: RenderIn, photo: bytes | None
) -> list[str]:
    """Other pieces of the campaign whose main image is the same or nearly the same one."""
    if photo is None:
        return []
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT DISTINCT c.piece_ref, c.format, c.template, b.id AS photo_id, b.image "
                "FROM creative_pieces c JOIN brand_photos b ON b.id = c.photo_id "
                "WHERE c.campaign_id = :c AND c.template = :tp "
                "AND NOT (c.piece_ref = :p AND c.format = :f)"
            ),
            {"c": body.campaign_id, "tp": body.template, "p": body.piece_ref, "f": body.format},
        ).all()
    seen: dict[Any, bool] = {}
    for row in rows:
        if row.photo_id not in seen:
            seen[row.photo_id] = similarity.near_duplicate(photo, bytes(row.image))
    return sorted(f"{r.piece_ref}:{r.format}" for r in rows if seen[r.photo_id])


@router.post("/renders/{render_id}/approve")
def approve_render(render_id: uuid.UUID, request: Request, access: Approver) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT campaign_id, artifact_id, piece_ref, status, created_by FROM creative_pieces "
                "WHERE render_id = :r FOR UPDATE"
            ),
            {"r": render_id},
        ).all()
        if not rows:
            raise fail(404, "render_not_found")
        if rows[0].created_by == access.principal.user_id:
            raise fail(403, "author_cannot_approve")
        if rows[0].status != "borrador":
            raise fail(409, "invalid_status")
        artifact, _ = approved_piece(conn, rows[0].campaign_id, rows[0].piece_ref)  # re-verified
        if artifact.id != rows[0].artifact_id:
            raise fail(409, "content_changed")
        require_usable_photos(conn, render_id)
        conn.execute(
            text(
                "UPDATE creative_pieces SET status = 'aprobado', approved_by = :u WHERE render_id = :r"
            ),
            {"u": access.principal.user_id, "r": render_id},
        )
        audit(conn, access, request, "creative.approved", "creative_render", render_id)
    return {"render_id": render_id, "status": "aprobado"}


def _file(content: bytes, media_type: str, name: str) -> Response:
    headers = {
        "Content-Disposition": f'attachment; filename="{name}"',
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    }
    return Response(content, media_type=media_type, headers=headers)


@router.get("/pieces/{piece_id}/download")
def download_piece(piece_id: uuid.UUID, request: Request, access: Reader) -> Response:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text("SELECT png, format, slide_no, status FROM creative_pieces WHERE id = :i"),
            {"i": piece_id},
        ).one_or_none()
    if row is None:
        raise fail(404, "piece_not_found")
    return _file(bytes(row.png), "image/png", f"{row.format}-{row.slide_no}-{row.status}.png")


@router.get("/renders/{render_id}/zip")
def download_zip(render_id: uuid.UUID, request: Request, access: Reader) -> Response:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT png, format, slide_no, status FROM creative_pieces WHERE render_id = :r "
                "ORDER BY slide_no"
            ),
            {"r": render_id},
        ).all()
    if not rows:
        raise fail(404, "render_not_found")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for row in rows:
            archive.writestr(f"{row.format}-{row.slide_no}.png", bytes(row.png))
    return _file(buffer.getvalue(), "application/zip", f"{rows[0].format}-{rows[0].status}.zip")
