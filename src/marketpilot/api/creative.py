"""Brand kits and PNG ad pieces. Pieces are rendered only from APPROVED content that still passes the
deterministic claim verifier; kits and pieces are approved by someone other than their author."""

import base64
import binascii
import hashlib
import io
import uuid
import zipfile
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from marketpilot.api.common import audit, engine_of, fail
from marketpilot.api.ratelimit import AgentLimiter
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.campaigns.service import CampaignService
from marketpilot.creative import render as R
from marketpilot.db.tenancy import tenant_transaction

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
    template: Literal["banda", "marco"] = "banda"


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


def _approved_piece(
    conn: Connection, campaign_id: uuid.UUID, piece_ref: str
) -> tuple[Any, dict[str, Any]]:
    """The approved piece, only if its claims are STILL verified against the authorised KB."""
    state = conn.execute(
        text("SELECT state FROM campaigns WHERE id = :i"), {"i": campaign_id}
    ).scalar_one_or_none()
    if state is None:
        raise fail(404, "campaign_not_found")
    artifact = conn.execute(
        text(
            "SELECT id, campaign_id, body, kb_snapshot_no, status FROM campaign_artifacts "
            "WHERE campaign_id = :c AND kind = 'content' ORDER BY version_no DESC LIMIT 1"
        ),
        {"c": campaign_id},
    ).one_or_none()
    if state != "CONTENIDO_APROBADO" or artifact is None or artifact.status != "aprobado":
        raise fail(409, "content_not_approved")
    if not CampaignService._verify_artifact(conn, artifact).passed:
        raise fail(409, "claims_not_verified")
    piece = next((p for p in artifact.body.get("pieces", []) if p.get("id") == piece_ref), None)
    if piece is None:
        raise fail(404, "piece_not_found")
    return artifact, piece


@router.get("/campaigns/{campaign_id}/pieces")
def list_pieces(campaign_id: uuid.UUID, request: Request, access: Reader) -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT id, campaign_id, render_id, format, template, piece_ref, slide_no, width, height, "
                "sha256, status, brand_kit_id, artifact_id, created_by, approved_by, created_at, "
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
                "AND format = :f AND template = :tp AND piece_ref = :p"
            ),
            key,
        ).scalars().all()  # fmt: skip
    return {"render_id": rows[0], "slides": len(rows), "replayed": True} if rows else None


def _images(kit: Any, piece: dict[str, Any], fmt: str, template: str) -> list[bytes]:
    logo = bytes(kit.logo) if kit.logo is not None else None
    brand = R.Brand(kit.brand_name, kit.background, kit.text_color, kit.accent, kit.font, logo)
    try:
        slides = R.slides_for(
            fmt, piece.get("headline") or piece.get("subject") or "", piece.get("body", ""),
            piece.get("cta", ""),
        )  # fmt: skip
        return [
            R.render(brand, s, fmt, template, (i, len(slides)) if fmt == "carrusel" else None)
            for i, s in enumerate(slides, 1)
        ]
    except R.RenderError as exc:
        raise fail(422, exc.code) from None


@router.post("/renders", status_code=201)
def create_render(body: RenderIn, request: Request, access: Writer) -> dict[str, Any]:
    """Idempotent: same content, kit, format, template and piece return the existing render."""
    limiter: AgentLimiter = request.app.state.agent_limiter
    engine = engine_of(request)
    with limiter.slot(access.tenant_id, access.principal.user_id):
        with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
            artifact, piece = _approved_piece(conn, body.campaign_id, body.piece_ref)
            kit = conn.execute(
                text(
                    "SELECT id, brand_name, background, text_color, accent, font, logo FROM brand_kits "
                    "WHERE status = 'aprobado' ORDER BY version_no DESC LIMIT 1"
                )
            ).one_or_none()
        if kit is None:
            raise fail(409, "brand_kit_not_approved")
        key = {
            "a": artifact.id,
            "k": kit.id,
            "f": body.format,
            "tp": body.template,
            "p": body.piece_ref,
        }
        existing = _existing(request, access, key)
        if existing:
            return existing
        images = _images(kit, piece, body.format, body.template)
        render_id = uuid.uuid4()
        width, height = R.SIZES[body.format]
        try:
            with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
                for i, png in enumerate(images, 1):
                    conn.execute(
                        text(
                            "INSERT INTO creative_pieces (tenant_id, campaign_id, artifact_id, "
                            "brand_kit_id, render_id, format, template, piece_ref, slide_no, width, "
                            "height, png, sha256, created_by) VALUES (:t, :c, :a, :k, :r, :f, :tp, :p, "
                            ":n, :w, :h, :png, :sha, :u)"
                        ),
                        {**key, "t": access.tenant_id, "c": body.campaign_id, "r": render_id, "n": i,
                         "w": width, "h": height, "png": png, "sha": hashlib.sha256(png).hexdigest(),
                         "u": access.principal.user_id},
                    )  # fmt: skip
                audit(conn, access, request, "creative.rendered", "creative_render", render_id)
        except IntegrityError:
            existing = _existing(request, access, key)  # a concurrent identical request won
            if existing:
                return existing
            raise fail(409, "render_conflict") from None
    return {"render_id": render_id, "slides": len(images), "replayed": False}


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
        artifact, _ = _approved_piece(conn, rows[0].campaign_id, rows[0].piece_ref)  # re-verified
        if artifact.id != rows[0].artifact_id:
            raise fail(409, "content_changed")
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
