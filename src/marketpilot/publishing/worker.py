"""Publication queue worker. Claims one due job at a time (FOR UPDATE SKIP LOCKED) and runs it in a
single transaction, so a crash or restart leaves the job pending and nothing is published twice.

Before publishing it re-checks, with the scheduler's CURRENT membership, that the content is still
approved and verified against the authorised knowledge base and that every piece is still approved.
"""

import logging
import threading
import uuid
from typing import Protocol

from fastapi import HTTPException
from sqlalchemy import Connection, Engine, text

from marketpilot.db.tenancy import Actor, tenant_transaction
from marketpilot.publishing.verify import approved_piece, render_uses_blocked_photo

logger = logging.getLogger("marketpilot.publishing")

MAX_ATTEMPTS = 3
RETRY_SECONDS = (60, 300)
POLL_SECONDS = 10
_WRITERS = frozenset({"editor", "approver", "admin", "owner"})


class TransientPublishError(Exception):
    """The channel failed in a way worth retrying. `code` is stored; never raw responses."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Publisher(Protocol):
    def publish(self, *, idempotency_key: str, channel: str) -> str:
        """Returns the external reference. The same key must never create a second post."""
        ...


class DemoPublisher:
    """Publishes NOWHERE. It only returns a clearly labelled, deterministic reference."""

    def publish(self, *, idempotency_key: str, channel: str) -> str:
        return f"DEMO-{channel}-{idempotency_key}"


def due_jobs(scheduler: Engine, limit: int = 20) -> list[tuple[uuid.UUID, uuid.UUID]]:
    with scheduler.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT tenant_id, id FROM publications WHERE status = 'programada' "
                "AND next_attempt_at <= now() ORDER BY next_attempt_at LIMIT :n"
            ),
            {"n": limit},
        ).all()
    return [(r.tenant_id, r.id) for r in rows]


def _actor(conn: Connection, actor: Actor) -> None:
    conn.execute(
        text(
            "SELECT set_config('app.actor_user_id', :u, true), set_config('app.actor_role', :r, true)"
        ),
        {"u": "" if actor.user_id is None else str(actor.user_id), "r": actor.role},
    )


def _blocking_reason(conn: Connection, job: object) -> str | None:
    """Why this job must NOT be published. Runs as the person who scheduled it."""
    role = conn.execute(
        text(
            "SELECT m.role FROM memberships m JOIN users u ON u.id = m.user_id "
            "WHERE m.user_id = :u AND u.status = 'active'"
        ),
        {"u": job.scheduled_by},  # type: ignore[attr-defined]
    ).scalar_one_or_none()
    if role not in _WRITERS:
        return "scheduler_without_access"
    _actor(conn, Actor(job.scheduled_by, role))  # type: ignore[attr-defined]
    try:
        artifact, _ = approved_piece(conn, job.campaign_id, job.piece_ref)  # type: ignore[attr-defined]
    except HTTPException as exc:
        detail = exc.detail
        return str(detail.get("code") if isinstance(detail, dict) else detail)[:80]
    if artifact.id != job.artifact_id:  # type: ignore[attr-defined]
        return "content_changed"
    if render_uses_blocked_photo(conn, job.render_id):  # type: ignore[attr-defined]
        return "photo_blocked"
    statuses = set(
        conn.execute(
            text("SELECT status FROM creative_pieces WHERE render_id = :r"),
            {"r": job.render_id},  # type: ignore[attr-defined]
        ).scalars()
    )
    return None if statuses == {"aprobado"} else "render_not_approved"


def process_job(
    engine: Engine, tenant_id: uuid.UUID, publication_id: uuid.UUID, publisher: Publisher
) -> str | None:
    """Returns the resulting state, or None if there was nothing to do."""
    with tenant_transaction(engine, tenant_id, Actor.system()) as conn:
        if conn.execute(text("SELECT paused FROM automation_settings")).scalar_one_or_none():
            return None
        job = conn.execute(
            text(
                "SELECT id, campaign_id, artifact_id, render_id, piece_ref, channel, attempts, scheduled_by "
                "FROM publications WHERE id = :i AND status = 'programada' AND next_attempt_at <= now() "
                "FOR UPDATE SKIP LOCKED"
            ),
            {"i": publication_id},
        ).one_or_none()
        if job is None:
            return None
        reason = _blocking_reason(conn, job)
        _actor(conn, Actor.system())
        if reason is not None:  # not retried: a person has to fix and schedule it again
            conn.execute(
                text("UPDATE publications SET status = 'fallida', last_error = :e WHERE id = :i"),
                {"e": reason, "i": job.id},
            )
            return "fallida"
        try:
            reference = publisher.publish(idempotency_key=str(job.id), channel=job.channel)
        except TransientPublishError as exc:
            attempts = job.attempts + 1
            state = "fallida" if attempts >= MAX_ATTEMPTS else "programada"
            wait = RETRY_SECONDS[min(attempts, len(RETRY_SECONDS)) - 1]
            conn.execute(
                text(
                    "UPDATE publications SET status = :s, attempts = :a, last_error = :e, "
                    "next_attempt_at = now() + make_interval(secs => :w) WHERE id = :i"
                ),
                {"s": state, "a": attempts, "e": exc.code[:80], "w": wait, "i": job.id},
            )
            return state
        conn.execute(
            text(
                "UPDATE publications SET status = 'publicada', external_ref = :x, last_error = NULL, "
                "published_at = now() WHERE id = :i"
            ),
            {"x": reference, "i": job.id},
        )
        return "publicada"


def run_once(scheduler: Engine, engine: Engine, publisher: Publisher) -> int:
    done = 0
    for tenant_id, publication_id in due_jobs(scheduler):
        try:
            done += process_job(engine, tenant_id, publication_id, publisher) is not None
        except Exception:  # one broken job must not stop the queue; the row stays pending
            logger.exception("Fallo al procesar una publicación")
    return done


class Worker:
    """A single background thread inside the API process (no extra service to run)."""

    def __init__(
        self, scheduler: Engine, engine: Engine, publisher: Publisher | None = None
    ) -> None:
        self._args = (scheduler, engine, publisher or DemoPublisher())
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="publication-worker", daemon=True)

    def _loop(self) -> None:
        while not self._stop.wait(POLL_SECONDS):
            try:
                run_once(*self._args)
            except Exception:
                logger.exception("La cola de publicaciones no está disponible")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=POLL_SECONDS)
