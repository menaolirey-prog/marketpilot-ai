"""Background worker that resumes generations stopped by a TEMPORARY provider limit.

mp_scheduler only sees pending resumptions (which company, when); the resumption itself runs as the
system actor through CampaignService.resume, which re-checks everything under a row lock.
"""

import logging
import threading
import uuid
from typing import Protocol

from sqlalchemy import Engine, text

logger = logging.getLogger("marketpilot.campaigns")
POLL_SECONDS = 15


class Resumer(Protocol):
    def resume(self, tenant_id: uuid.UUID, resume_id: uuid.UUID) -> str: ...


def due(scheduler: Engine, limit: int = 10) -> list[tuple[uuid.UUID, uuid.UUID]]:
    with scheduler.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT tenant_id, id FROM generation_resumes WHERE status = 'pendiente' "
                "AND resume_at <= now() ORDER BY resume_at LIMIT :n"
            ),
            {"n": limit},
        ).all()
    return [(r.tenant_id, r.id) for r in rows]


def run_once(scheduler: Engine, service: Resumer) -> int:
    done = 0
    for tenant_id, resume_id in due(scheduler):
        try:
            done += service.resume(tenant_id, resume_id) != "sin_trabajo"
        except Exception:  # one broken resumption must not stop the others; it stays pending
            logger.exception("No se pudo reanudar una generación")
    return done


class ResumeWorker:
    def __init__(self, scheduler: Engine, service: Resumer) -> None:
        self._args = (scheduler, service)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="generation-resume", daemon=True)

    def _loop(self) -> None:
        while not self._stop.wait(POLL_SECONDS):
            try:
                run_once(*self._args)
            except Exception:
                logger.exception("La cola de reanudaciones no está disponible")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=POLL_SECONDS)
