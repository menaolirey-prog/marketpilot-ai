"""Rate limiting and concurrency for agent-triggering endpoints (in-process, single instance).

Sliding one-minute windows per user and per tenant, plus a per-tenant cap on concurrent agent runs.
Rejections are 429 with `Retry-After`. Multi-instance deployments need a shared limiter (documented).
"""

import threading
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from fastapi import HTTPException

WINDOW = 60.0


class AgentLimiter:
    def __init__(
        self, *, per_user: int = 10, per_tenant: int = 30, concurrent_per_tenant: int = 2,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:  # fmt: skip
        self.per_user, self.per_tenant, self.concurrent = (
            per_user,
            per_tenant,
            concurrent_per_tenant,
        )
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, uuid.UUID], deque[float]] = defaultdict(deque)
        self._running: dict[uuid.UUID, int] = defaultdict(int)

    def _check(self, key: tuple[str, uuid.UUID], limit: int, now: float) -> float | None:
        hits = self._hits[key]
        while hits and now - hits[0] >= WINDOW:
            hits.popleft()
        if len(hits) >= limit:
            return WINDOW - (now - hits[0])
        return None

    @contextmanager
    def slot(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> Iterator[None]:
        with self._lock:
            now = self._clock()
            wait = self._check(("user", user_id), self.per_user, now) or self._check(
                ("tenant", tenant_id), self.per_tenant, now
            )
            if wait is not None:
                raise HTTPException(
                    429, "rate_limited", headers={"Retry-After": str(int(wait) + 1)}
                )
            if self._running[tenant_id] >= self.concurrent:
                raise HTTPException(429, "agent_busy", headers={"Retry-After": "5"})
            self._hits[("user", user_id)].append(now)
            self._hits[("tenant", tenant_id)].append(now)
            self._running[tenant_id] += 1
        try:
            yield
        finally:
            with self._lock:
                self._running[tenant_id] -= 1
