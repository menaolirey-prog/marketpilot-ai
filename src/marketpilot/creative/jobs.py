"""Reel render queue: one job at a time in a background thread, with progress and recovery.

- The HTTP request validates and enqueues; it never waits for the video.
- Only one render runs per API process (this single thread plus the renderer's own lock).
- Before claiming a job the worker checks free memory and leaves the job queued if it is low.
- A job that stops reporting progress (crash, restart) is put back in the queue, at most 3 tries.
- The render runs as the person who asked for it, with their CURRENT role: if they lost access,
  the job fails instead of running.
"""

import logging
import threading
import uuid
from collections.abc import Callable
from typing import Any

from fastapi import HTTPException
from sqlalchemy import Engine, text

from marketpilot.creative.html_render import MIN_AVAILABLE_MB
from marketpilot.creative.reel import available_memory_mb
from marketpilot.db.tenancy import Actor, tenant_transaction

logger = logging.getLogger("marketpilot.reels")

MAX_ATTEMPTS = 3
RETRY_SECONDS = 120
STALE_SECONDS = 600  # a render reports progress at least every few minutes
POLL_SECONDS = 5
TRANSIENT = frozenset({"renderer_busy", "insufficient_memory", "render_timeout", "voice_timeout"})
_WRITERS = frozenset({"editor", "approver", "admin", "owner"})

Progress = Callable[[str, int], None]
# produce(engine, tenant_id, actor, request_json, progress) -> reel_id
Produce = Callable[[Engine, uuid.UUID, Actor, dict[str, Any], Progress], uuid.UUID]


def pending(scheduler: Engine, limit: int = 10) -> list[tuple[uuid.UUID, uuid.UUID, str, bool]]:
    """(tenant, job, status, stale) visible to mp_scheduler: queued-and-due or running."""
    with scheduler.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT tenant_id, id, status, "
                "coalesce(heartbeat_at, started_at) < now() - make_interval(secs => :stale) AS stale "
                "FROM reel_jobs WHERE (status = 'en_cola' AND next_attempt_at <= now()) OR status = 'procesando' "
                "ORDER BY created_at LIMIT :n"
            ),
            {"n": limit, "stale": STALE_SECONDS},
        ).all()
    return [(r.tenant_id, r.id, r.status, bool(r.stale)) for r in rows]


def _set(engine: Engine, tenant: uuid.UUID, job: uuid.UUID, sql: str, **params: Any) -> None:
    with tenant_transaction(engine, tenant, Actor.system()) as conn:
        conn.execute(text(f"UPDATE reel_jobs SET {sql} WHERE id = :i"), {"i": job, **params})  # noqa: S608


def recover(engine: Engine, tenant: uuid.UUID, job: uuid.UUID) -> str:
    """A running job without recent progress: back to the queue, or failed after MAX_ATTEMPTS."""
    with tenant_transaction(engine, tenant, Actor.system()) as conn:
        row = conn.execute(
            text(
                "SELECT attempts FROM reel_jobs WHERE id = :i AND status = 'procesando' "
                "AND coalesce(heartbeat_at, started_at) < now() - make_interval(secs => :s) FOR UPDATE SKIP LOCKED"
            ),
            {"i": job, "s": STALE_SECONDS},
        ).one_or_none()
        if row is None:
            return "sin_cambios"
        if row.attempts >= MAX_ATTEMPTS:
            conn.execute(
                text(
                    "UPDATE reel_jobs SET status = 'fallido', error_code = 'interrumpido', stage = 'interrumpido', "
                    "finished_at = now() WHERE id = :i"
                ),
                {"i": job},
            )
            return "fallido"
        conn.execute(
            text(
                "UPDATE reel_jobs SET status = 'en_cola', stage = 'reanudará', progress = 0 WHERE id = :i"
            ),
            {"i": job},
        )
        return "en_cola"


def claim(engine: Engine, tenant: uuid.UUID, job: uuid.UUID) -> tuple[Actor, dict[str, Any]] | str:
    """Marks the job as running. Returns (actor, request) or the reason it cannot run."""
    with tenant_transaction(engine, tenant, Actor.system()) as conn:
        row = conn.execute(
            text(
                "SELECT id, request, created_by, attempts FROM reel_jobs WHERE id = :i AND status = 'en_cola' "
                "AND next_attempt_at <= now() FOR UPDATE SKIP LOCKED"
            ),
            {"i": job},
        ).one_or_none()
        if row is None:
            return "sin_trabajo"
        role = conn.execute(
            text(
                "SELECT m.role FROM memberships m JOIN users u ON u.id = m.user_id "
                "WHERE m.user_id = :u AND u.status = 'active'"
            ),
            {"u": row.created_by},
        ).scalar_one_or_none()
        if role not in _WRITERS:
            conn.execute(
                text(
                    "UPDATE reel_jobs SET status = 'fallido', error_code = 'requester_without_access', "
                    "stage = 'sin acceso', finished_at = now() WHERE id = :i"
                ),
                {"i": job},
            )
            return "requester_without_access"
        conn.execute(
            text(
                "UPDATE reel_jobs SET status = 'procesando', stage = 'preparando', progress = 2, "
                "attempts = attempts + 1, started_at = now(), heartbeat_at = now() WHERE id = :i"
            ),
            {"i": job},
        )
        return Actor(row.created_by, role), dict(row.request)


def execute(engine: Engine, tenant: uuid.UUID, job: uuid.UUID, produce: Produce) -> str:
    claimed = claim(engine, tenant, job)
    if isinstance(claimed, str):
        return claimed
    actor, request = claimed

    def progress(stage: str, pct: int) -> None:
        _set(
            engine,
            tenant,
            job,
            "stage = :s, progress = :p, heartbeat_at = now()",
            s=stage[:60],
            p=max(0, min(pct, 99)),
        )

    try:
        reel_id = produce(engine, tenant, actor, request, progress)
    except HTTPException as exc:
        code = str(exc.detail)[:80]
        transient = code in TRANSIENT or (
            exc.status_code in (429, 503) and code != "voice_not_installed"
        )
        return _failed(engine, tenant, job, code, transient)
    except Exception:
        logger.exception("Fallo inesperado al renderizar un reel")
        return _failed(engine, tenant, job, "render_failed", False)
    _set(
        engine, tenant, job,
        "status = 'completado', reel_id = :r, stage = 'listo', progress = 100, finished_at = now()",
        r=reel_id,
    )  # fmt: skip
    return "completado"


def _failed(engine: Engine, tenant: uuid.UUID, job: uuid.UUID, code: str, transient: bool) -> str:
    with tenant_transaction(engine, tenant, Actor.system()) as conn:
        attempts = conn.execute(
            text("SELECT attempts FROM reel_jobs WHERE id = :i FOR UPDATE"), {"i": job}
        ).scalar_one()
        if transient and attempts < MAX_ATTEMPTS:
            conn.execute(
                text(
                    "UPDATE reel_jobs SET status = 'en_cola', stage = :s, progress = 0, "
                    "next_attempt_at = now() + make_interval(secs => :w) WHERE id = :i"
                ),
                {"s": f"reintentará ({code})"[:60], "w": RETRY_SECONDS, "i": job},
            )
            return "en_cola"
        conn.execute(
            text(
                "UPDATE reel_jobs SET status = 'fallido', error_code = :c, stage = 'falló', "
                "finished_at = now() WHERE id = :i"
            ),
            {"c": code, "i": job},
        )
        return "fallido"


def memory_ok() -> bool:
    free = available_memory_mb()
    return free is None or free >= MIN_AVAILABLE_MB


def run_once(
    scheduler: Engine, engine: Engine, produce: Produce, memory: Callable[[], bool] = memory_ok
) -> int:
    """Recovers stale jobs, then renders at most ONE queued job. Returns how many it touched."""
    touched = 0
    jobs = pending(scheduler)
    for tenant, job, status, stale in jobs:
        if status == "procesando" and stale:
            touched += recover(engine, tenant, job) != "sin_cambios"
    for tenant, job, status, _ in pending(scheduler) if touched else jobs:
        if status != "en_cola":
            continue
        if not memory():
            logger.warning("Memoria insuficiente: el reel queda en cola")
            return touched
        try:
            result = execute(engine, tenant, job, produce)
        except Exception:  # the row stays as it is; recovery will requeue it
            logger.exception("La cola de reels no pudo procesar un trabajo")
            return touched
        if result != "sin_trabajo":
            return touched + 1
    return touched


class ReelWorker:
    """A single background thread inside the API process: at most one render at a time."""

    def __init__(self, scheduler: Engine, engine: Engine, produce: Produce) -> None:
        self._args = (scheduler, engine, produce)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="reel-worker", daemon=True)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(POLL_SECONDS)
            self._wake.clear()
            if self._stop.is_set():
                break
            try:
                while run_once(*self._args) and not self._stop.is_set():
                    pass
            except Exception:
                logger.exception("La cola de reels no está disponible")

    def wake(self) -> None:
        self._wake.set()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._thread.join(timeout=POLL_SECONDS)
