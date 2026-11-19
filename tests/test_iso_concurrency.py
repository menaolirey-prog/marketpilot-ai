"""T-ISO-7: aislamiento bajo concurrencia sobre un pool compartido, con mutación de control."""

import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field

import pytest
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from marketpilot.db.tenancy import tenant_transaction

from .pg import PgUrls, app_engine, new_tenant

pytestmark = pytest.mark.integration

SEED_PER_TENANT = 5
INSERT = text("INSERT INTO probe_items (tenant_id, label) VALUES (:t, :l)")
SELECT = text("SELECT label FROM probe_items")


@dataclass
class Burst:
    violations: list[str] = field(default_factory=list)
    pids: set[int] = field(default_factory=set)
    inserted: dict[uuid.UUID, int] = field(default_factory=dict)
    operations: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def record(self, *, pid: int | None = None, violation: str | None = None) -> None:
        with self._lock:
            self.operations += 1
            if pid is not None:
                self.pids.add(pid)
            if violation:
                self.violations.append(violation)


TenantCtx = Callable[[Engine, uuid.UUID], AbstractContextManager[Connection]]


@contextmanager
def leaky_tenant_transaction(engine: Engine, tenant_id: uuid.UUID) -> Iterator[Connection]:
    """MUTACIÓN: fija el tenant a nivel de SESIÓN (SET sin LOCAL). Debe provocar fugas."""
    with engine.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, false)"), {"t": str(tenant_id)})
        yield conn


def _seed(engine: Engine, tenants: list[uuid.UUID]) -> None:
    for tenant in tenants:
        with tenant_transaction(engine, tenant) as conn:
            for i in range(SEED_PER_TENANT):
                conn.execute(INSERT, {"t": tenant, "l": f"{tenant}:seed{i}"})


def _operation(
    engine: Engine, ctx: TenantCtx, tenants: list[uuid.UUID], i: int, burst: Burst
) -> None:
    tenant = tenants[i % 2]
    kind = ("rw", "rw", "fail", "none")[(i // 2) % 4]
    prefix = f"{tenant}:"

    if kind == "none":
        # Sin contexto: debe ver 0 filas y no poder escribir, aunque la conexión sea reutilizada.
        with engine.begin() as conn:
            pid = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
            rows = conn.execute(SELECT).scalars().all()
            none_violation = f"op{i}: sin contexto vio {len(rows)} filas" if rows else None
        try:
            with engine.begin() as conn:
                conn.execute(INSERT, {"t": tenant, "l": f"{prefix}sin-contexto{i}"})
            none_violation = none_violation or f"op{i}: INSERT sin contexto fue aceptado"
        except DBAPIError:
            pass
        burst.record(pid=pid, violation=none_violation)
        return

    violation: str | None = None
    try:
        with ctx(engine, tenant) as conn:
            pid = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
            labels = conn.execute(SELECT).scalars().all()
            foreign = [x for x in labels if not x.startswith(prefix)]
            if foreign:
                violation = f"op{i}: tenant {tenant} vio {len(foreign)} filas ajenas"
            if len(labels) < SEED_PER_TENANT:
                violation = violation or f"op{i}: faltan filas propias ({len(labels)})"
            if kind == "rw":
                conn.execute(INSERT, {"t": tenant, "l": f"{prefix}op{i}"})
            else:  # "fail": escribe y luego revierte por excepción
                conn.execute(INSERT, {"t": tenant, "l": f"{prefix}FAIL{i}"})
                raise RuntimeError("fallo forzado")
    except RuntimeError:
        burst.record(pid=pid, violation=violation)
        return
    with burst._lock:
        burst.inserted[tenant] = burst.inserted.get(tenant, 0) + 1
    burst.record(pid=pid, violation=violation)


def run_burst(
    engine: Engine,
    ctx: TenantCtx,
    tenants: list[uuid.UUID],
    operations: int,
    workers: int,
) -> Burst:
    burst = Burst()
    if workers == 1:
        for i in range(operations):
            _operation(engine, ctx, tenants, i, burst)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(_operation, engine, ctx, tenants, i, burst) for i in range(operations)
            ]
            for future in futures:
                future.result()
    return burst


@pytest.fixture
def tenants(pg: PgUrls, probe: str) -> Iterator[list[uuid.UUID]]:
    ids = [new_tenant(), new_tenant()]
    yield ids
    admin = create_engine(pg.admin)
    with admin.begin() as conn:
        conn.execute(
            text("DELETE FROM probe_items WHERE tenant_id IN (:a, :b)"), {"a": ids[0], "b": ids[1]}
        )
    admin.dispose()


def test_iso7_concurrent_operations_alternating_tenants_do_not_leak(
    pg: PgUrls, tenants: list[uuid.UUID]
) -> None:
    engine = app_engine(pg.app, pool_size=2)
    operations = 120
    try:
        _seed(engine, tenants)
        burst = run_burst(engine, tenant_transaction, tenants, operations, workers=8)

        assert burst.operations == operations >= 50
        assert burst.violations == []
        print(  # evidencia visible con `pytest -s`
            f"T-ISO-7: {burst.operations} operaciones, {len(burst.pids)} conexiones físicas, "
            f"{sum(burst.inserted.values())} inserciones confirmadas, "
            f"{len(burst.violations)} violaciones"
        )
        # Reutilización real del pool: 120 operaciones sobre como máximo 2 conexiones físicas.
        assert 1 <= len(burst.pids) <= 2

        for tenant in tenants:
            with tenant_transaction(engine, tenant) as conn:
                labels = conn.execute(SELECT).scalars().all()
            assert all(x.startswith(f"{tenant}:") for x in labels)
            assert len(labels) == SEED_PER_TENANT + burst.inserted.get(tenant, 0)
            assert not any("FAIL" in x for x in labels)  # las transacciones fallidas se revirtieron

        # Una conexión del pool sin contexto, tras toda la ráfaga, no ve nada.
        with engine.begin() as conn:
            assert conn.execute(text("SELECT count(*) FROM probe_items")).scalar_one() == 0
            leftover = conn.execute(
                text("SELECT current_setting('app.tenant_id', true)")
            ).scalar_one()
        assert leftover in (None, "")
    finally:
        engine.dispose()


def test_iso7_control_session_level_set_leaks_and_is_detected(
    pg: PgUrls, tenants: list[uuid.UUID]
) -> None:
    """Mutación de control determinista: con SET de sesión (sin LOCAL) la prueba DEBE detectar fugas.

    Pool de 1 conexión y ejecución secuencial: la operación 'none' hereda el tenant anterior.
    """
    engine = app_engine(pg.app, pool_size=1)
    try:
        _seed(engine, tenants)
        burst = run_burst(engine, leaky_tenant_transaction, tenants, 16, workers=1)
        assert any("sin contexto vio" in v for v in burst.violations), burst.violations
        print(f"T-ISO-7 control (SET de sesión): {len(burst.violations)} fugas detectadas")
    finally:
        # Limpia el contexto filtrado antes de devolver la conexión (solo para esta prueba).
        with engine.begin() as conn:
            conn.execute(text("SELECT set_config('app.tenant_id', '', false)"))
        engine.dispose()
