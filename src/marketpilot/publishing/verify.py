"""One definition of "approved and still valid" for rendering, scheduling and publishing."""

import uuid
from typing import Any

from sqlalchemy import Connection, text

from marketpilot.api.common import fail
from marketpilot.campaigns.service import CampaignService
from marketpilot.campaigns.versions import active_content


def approved_piece(
    conn: Connection, campaign_id: uuid.UUID, piece_ref: str
) -> tuple[Any, dict[str, Any]]:
    """The approved piece, only if its claims are STILL verified against the authorised KB."""
    state = conn.execute(
        text("SELECT state FROM campaigns WHERE id = :i"), {"i": campaign_id}
    ).scalar_one_or_none()
    if state is None:
        raise fail(404, "campaign_not_found")
    artifact = active_content(conn, campaign_id)
    if state != "CONTENIDO_APROBADO" or artifact is None:
        raise fail(409, "content_not_approved")
    if not CampaignService._verify_artifact(conn, artifact).passed:
        raise fail(409, "claims_not_verified")
    piece = next((p for p in artifact.body.get("pieces", []) if p.get("id") == piece_ref), None)
    if piece is None:
        raise fail(404, "piece_not_found")
    return artifact, piece


def render_uses_blocked_photo(conn: Connection, render_id: uuid.UUID) -> bool:
    """A photo rejected or withdrawn after the design was made stops any further use of it."""
    return bool(
        conn.execute(
            text(
                "SELECT 1 FROM creative_pieces c JOIN photo_events e "
                "ON e.photo_id = ANY (array_append(c.extra_photo_ids, c.photo_id)) "
                "WHERE c.render_id = :r LIMIT 1"
            ),
            {"r": render_id},
        ).first()
    )


def require_usable_photos(conn: Connection, render_id: uuid.UUID) -> None:
    if render_uses_blocked_photo(conn, render_id):
        raise fail(409, "photo_blocked")
