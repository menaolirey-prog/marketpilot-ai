"""Editorial calendar: schedule approved pieces, reschedule, cancel, history and pause.

Modes: DEMO (publishes nowhere), SIMULADOR (official adapters against the contract simulator) and
REAL (official APIs; needs the server switch, a real connection and a second person's confirmation).
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from marketpilot.api.common import audit, engine_of, fail
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.db.tenancy import tenant_transaction
from marketpilot.publishing.verify import approved_piece, require_usable_photos

router = APIRouter(prefix="/v1/publications")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Writer = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_WRITE))]
Manager = Annotated[AccessContext, Depends(require(Action.MEMBERS_MANAGE))]
Approver = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_APPROVE))]
MAX_AHEAD = timedelta(days=365)
_KINDS = {
    "instagram": ("instagram",),
    "facebook": ("facebook_page",),
    "linkedin": ("linkedin_member", "linkedin_organization"),
}


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScheduleIn(_In):
    render_id: uuid.UUID
    channel: Literal["instagram", "facebook", "linkedin"]
    scheduled_at: AwareDatetime
    mode: Literal["DEMO", "SIMULADOR", "REAL"] = "DEMO"
    connection_id: uuid.UUID | None = None
    reel_id: uuid.UUID | None = None  # an approved reel made from this carousel


class RescheduleIn(_In):
    scheduled_at: AwareDatetime


class PauseIn(_In):
    paused: bool


def _check_when(moment: datetime) -> None:
    now = datetime.now(UTC)
    if not now - timedelta(minutes=1) <= moment <= now + MAX_AHEAD:
        raise fail(422, "invalid_schedule_time")


@router.get("")
def calendar(request: Request, access: Reader) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        items = conn.execute(
            text(
                "SELECT p.id, p.campaign_id, c.name AS campaign_name, p.render_id, p.piece_ref, p.channel, "
                "p.mode, p.status, p.scheduled_at, p.next_attempt_at, p.attempts, p.last_error, "
                "p.external_ref, p.published_at, p.scheduled_by, p.connection_id, p.confirmed_by, p.confirmed_at, "
                "s.display_name AS account_name, p.reel_id "
                "FROM publications p JOIN campaigns c ON c.id = p.campaign_id "
                "LEFT JOIN social_connections s ON s.id = p.connection_id "
                "ORDER BY p.scheduled_at DESC LIMIT 200"
            )
        ).all()
        # Only approved pieces of campaigns whose content is still approved can be scheduled.
        ready = conn.execute(
            text(
                "SELECT p.render_id, p.campaign_id, c.name AS campaign_name, p.piece_ref, p.format, "
                "p.template, count(*) AS slides FROM creative_pieces p JOIN campaigns c ON c.id = p.campaign_id "
                "WHERE c.state = 'CONTENIDO_APROBADO' GROUP BY p.render_id, p.campaign_id, c.name, "
                "p.piece_ref, p.format, p.template HAVING bool_and(p.status = 'aprobado') "
                "ORDER BY c.name, p.format"
            )
        ).all()
        reels = conn.execute(
            text(
                "SELECT r.id, r.source_render_id, r.campaign_id, c.name AS campaign_name, r.duration_ms, "
                "r.has_audio, r.created_at FROM creative_reels r JOIN campaigns c ON c.id = r.campaign_id "
                "WHERE r.status = 'aprobado' AND c.state = 'CONTENIDO_APROBADO' "
                "AND NOT EXISTS (SELECT 1 FROM reel_discards d WHERE d.reel_id = r.id) "
                "ORDER BY r.created_at DESC LIMIT 50"
            )
        ).all()
        paused = conn.execute(text("SELECT paused FROM automation_settings")).scalar_one_or_none()
    return {
        "reels": [dict(r._mapping) for r in reels],
        "items": [dict(r._mapping) for r in items],
        "schedulable": [dict(r._mapping) for r in ready],
        "paused": bool(paused),
        "mode": "DEMO",
        "modes": ["DEMO", "SIMULADOR"]
        + (["REAL"] if request.app.state.settings.social_real_publishing else []),
        "worker_running": getattr(request.app.state, "publication_worker", None) is not None,
    }


@router.get("/{publication_id}/events")
def history(publication_id: uuid.UUID, request: Request, access: Reader) -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT id, event, detail, scheduled_at, attempts, actor_user_id, at "
                "FROM publication_events WHERE publication_id = :i ORDER BY id"
            ),
            {"i": publication_id},
        ).all()
    if not rows:
        raise fail(404, "publication_not_found")
    return [dict(r._mapping) for r in rows]


@router.post("", status_code=201)
def schedule(body: ScheduleIn, request: Request, access: Writer) -> dict[str, Any]:
    """Idempotent: the same piece and channel returns the existing publication."""
    _check_when(body.scheduled_at)
    if (body.mode == "DEMO") != (body.connection_id is None):
        raise fail(
            422, "connection_required" if body.mode != "DEMO" else "connection_only_outside_demo"
        )
    if body.mode == "REAL" and not request.app.state.settings.social_real_publishing:
        raise fail(409, "real_publishing_disabled")
    engine = engine_of(request)
    find = text(
        "SELECT id FROM publications WHERE render_id = :r AND channel = :c "
        "AND (reel_id IS NOT NULL) = :reel AND status IN ('programada', 'publicada')"
    )
    key = {"r": body.render_id, "c": body.channel, "reel": body.reel_id is not None}
    if body.reel_id is not None and body.channel == "linkedin":
        raise fail(422, "reel_channel_not_supported")
    try:
        with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
            piece = conn.execute(
                text(
                    "SELECT campaign_id, artifact_id, piece_ref, bool_and(status = 'aprobado') OVER () AS approved "
                    "FROM creative_pieces WHERE render_id = :r LIMIT 1"
                ),
                {"r": body.render_id},
            ).one_or_none()
            if piece is None:
                raise fail(404, "render_not_found")
            if not piece.approved:
                raise fail(409, "render_not_approved")
            artifact, _ = approved_piece(conn, piece.campaign_id, piece.piece_ref)
            if artifact.id != piece.artifact_id:
                raise fail(409, "content_changed")
            require_usable_photos(conn, body.render_id)
            if body.reel_id is not None:
                reel = conn.execute(
                    text(
                        "SELECT status, source_render_id, EXISTS (SELECT 1 FROM reel_discards d "
                        "WHERE d.reel_id = creative_reels.id) AS discarded FROM creative_reels WHERE id = :i"
                    ),
                    {"i": body.reel_id},
                ).one_or_none()
                if (
                    reel is None
                    or reel.status != "aprobado"
                    or reel.discarded
                    or reel.source_render_id != body.render_id
                ):
                    raise fail(409, "reel_not_approved")
            if body.connection_id is not None:
                account = conn.execute(
                    text("SELECT kind, mode, status FROM social_connections WHERE id = :c"),
                    {"c": body.connection_id},
                ).one_or_none()
                if (
                    account is None
                    or account.status != "activa"
                    or account.mode != body.mode.lower()
                    or account.kind not in _KINDS[body.channel]
                ):
                    raise fail(409, "connection_mismatch")
            existing = conn.execute(find, key).scalar_one_or_none()
            if existing is not None:
                return {"id": existing, "replayed": True}
            new_id = conn.execute(
                text(
                    "INSERT INTO publications (tenant_id, campaign_id, artifact_id, render_id, piece_ref, "
                    "channel, scheduled_at, next_attempt_at, scheduled_by, mode, connection_id, reel_id) "
                    "VALUES (:t, :ca, :a, :r, :p, :c, :w, :w, :u, :m, :k, :reel_id) RETURNING id"
                ),
                {**key, "t": access.tenant_id, "ca": piece.campaign_id, "a": piece.artifact_id,
                 "p": piece.piece_ref, "w": body.scheduled_at, "u": access.principal.user_id,
                 "m": body.mode, "k": body.connection_id, "reel_id": body.reel_id},
            ).scalar_one()  # fmt: skip
            audit(conn, access, request, "publication.scheduled", "publication", new_id)
    except DBAPIError as exc:
        if "connection_mismatch" in str(exc.orig):
            raise fail(409, "connection_mismatch") from None
        if "reel_not_approved" in str(exc.orig):
            raise fail(409, "reel_not_approved") from None
        if not isinstance(exc, IntegrityError):
            raise
        with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
            existing = conn.execute(find, key).scalar_one_or_none()
        if existing is None:
            raise fail(409, "schedule_conflict") from None
        return {"id": existing, "replayed": True}
    return {"id": new_id, "replayed": False}


def _pending(request: Request, access: AccessContext, publication_id: uuid.UUID, sql: str,
             values: dict[str, Any], action: str) -> None:  # fmt: skip
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        status = conn.execute(
            text("SELECT status FROM publications WHERE id = :i FOR UPDATE"), {"i": publication_id}
        ).scalar_one_or_none()
        if status is None:
            raise fail(404, "publication_not_found")
        if status != "programada":
            raise fail(409, "publication_not_pending")
        conn.execute(text(sql), {**values, "i": publication_id})
        audit(conn, access, request, action, "publication", publication_id)


@router.post("/{publication_id}/cancel")
def cancel(publication_id: uuid.UUID, request: Request, access: Writer) -> dict[str, Any]:
    _pending(request, access, publication_id,
             "UPDATE publications SET status = 'cancelada' WHERE id = :i", {}, "publication.cancelled")  # fmt: skip
    return {"id": publication_id, "status": "cancelada"}


@router.post("/{publication_id}/reschedule")
def reschedule(
    publication_id: uuid.UUID, body: RescheduleIn, request: Request, access: Writer
) -> dict[str, Any]:
    _check_when(body.scheduled_at)
    _pending(
        request, access, publication_id,
        "UPDATE publications SET scheduled_at = :w, next_attempt_at = :w, scheduled_by = :u WHERE id = :i",
        {"w": body.scheduled_at, "u": access.principal.user_id}, "publication.rescheduled",
    )  # fmt: skip
    return {"id": publication_id, "status": "programada"}


@router.put("/pause")
def set_pause(body: PauseIn, request: Request, access: Manager) -> dict[str, Any]:
    """General stop for this company's automated publishing."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        conn.execute(
            text(
                "INSERT INTO automation_settings (tenant_id, paused, updated_by) VALUES (:t, :p, :u) "
                "ON CONFLICT (tenant_id) DO UPDATE SET paused = :p, updated_by = :u, updated_at = now()"
            ),
            {"t": access.tenant_id, "p": body.paused, "u": access.principal.user_id},
        )
        audit(
            conn, access, request, "automation.paused" if body.paused else "automation.resumed",
            "automation", access.tenant_id,
        )  # fmt: skip
    return {"paused": body.paused}


@router.post("/{publication_id}/confirm")
def confirm(publication_id: uuid.UUID, request: Request, access: Approver) -> dict[str, Any]:
    """Second-person confirmation required before a REAL publication can be sent."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text(
                "SELECT status, mode, scheduled_by, confirmed_by FROM publications WHERE id = :i FOR UPDATE"
            ),
            {"i": publication_id},
        ).one_or_none()
        if row is None:
            raise fail(404, "publication_not_found")
        if row.mode != "REAL":
            raise fail(409, "confirmation_only_for_real")
        if row.status != "programada" or row.confirmed_by is not None:
            raise fail(409, "publication_not_pending")
        if row.scheduled_by == access.principal.user_id:
            raise fail(403, "confirmation_needs_another_person")
        conn.execute(
            text("UPDATE publications SET confirmed_by = :u WHERE id = :i"),
            {"u": access.principal.user_id, "i": publication_id},
        )
        audit(conn, access, request, "publication.confirmed", "publication", publication_id)
    return {"id": publication_id, "confirmed": True}
