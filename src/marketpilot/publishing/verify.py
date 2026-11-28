"""One definition of "approved and still valid" for rendering, scheduling and publishing."""

import uuid
from typing import Any

from sqlalchemy import Connection, text

from marketpilot.api.common import fail
from marketpilot.campaigns.service import CampaignService


def approved_piece(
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
