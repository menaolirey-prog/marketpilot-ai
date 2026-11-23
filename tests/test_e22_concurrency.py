"""T-ISO-7 sobre el modelo multiempresa real (tenants, users, memberships, audit_log)."""

import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from marketpilot.db.tenancy import Actor, tenant_transaction

from .conftest import World
from .pg import PgUrls, app_engine
from .test_iso_concurrency import Burst, leaky_tenant_transaction

pytestmark = pytest.mark.integration

TenantCtx = Callable[[Engine, uuid.UUID, Actor], AbstractContextManager[Connection]]
TABLES = ("tenants", "users", "memberships", "audit_log")
INSERT_AUDIT = text(
    "INSERT INTO audit_log (tenant_id, actor, action, entity) VALUES (:t, 'user:' || :u, :a, 'e')"
)


@contextmanager
def _leaky(engine: Engine, tenant_id: uuid.UUID, actor: Actor) -> Iterator[Connection]:
    """MUTACIÓN: tenant y actor fijados a nivel de SESIÓN (sin LOCAL). Debe provocar fugas."""
    with leaky_tenant_transaction(engine, tenant_id) as conn:
        conn.execute(
            text(
                "SELECT set_config('app.actor_user_id', :u, false), set_config('app.actor_role', :r, false)"
            ),
            {"u": str(actor.user_id), "r": actor.role},
        )
        yield conn


def _operation(engine: Engine, ctx: TenantCtx, world: World, i: int, burst: Burst) -> None:
    tenant = (world.tenant_a, world.tenant_b)[i % 2]
    expected_users = {
        world.tenant_a: {world.owner_a, world.viewer_a, world.shared},
        world.tenant_b: {world.admin_b, world.shared},
    }[tenant]
    actor = (
        Actor(world.owner_a, "owner") if tenant == world.tenant_a else Actor(world.admin_b, "admin")
    )
    kind = ("rw", "rw", "fail", "none")[(i // 2) % 4]
    violation: str | None = None
    pid: int | None = None

    if kind == "none":
        with engine.begin() as conn:
            pid = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
            for table in TABLES:
                n = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                if n:
                    violation = f"op{i}: sin contexto vio {n} filas en {table}"
        try:
            with engine.begin() as conn:
                conn.execute(
                    INSERT_AUDIT, {"t": tenant, "u": str(actor.user_id), "a": "sin-contexto"}
                )
            violation = violation or f"op{i}: INSERT sin contexto fue aceptado"
        except DBAPIError:
            pass
        burst.record(pid=pid, violation=violation)
        return

    try:
        with ctx(engine, tenant, actor) as conn:
            pid = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
            tenants = set(conn.execute(text("SELECT id FROM tenants")).scalars())
            members = set(conn.execute(text("SELECT tenant_id FROM memberships")).scalars())
            users = set(conn.execute(text("SELECT id FROM users")).scalars())
            audit = set(conn.execute(text("SELECT tenant_id FROM audit_log")).scalars())
            if tenants != {tenant} or members != {tenant} or audit != {tenant}:
                violation = f"op{i}: tenant {tenant} vio datos ajenos"
            if users != expected_users:
                violation = violation or f"op{i}: usuarios visibles incorrectos"
            conn.execute(
                INSERT_AUDIT,
                {
                    "t": tenant,
                    "u": str(actor.user_id),
                    "a": f"op{i}" if kind == "rw" else f"FAIL{i}",
                },
            )
            if kind == "fail":
                raise RuntimeError("fallo forzado")
    except RuntimeError:
        burst.record(pid=pid, violation=violation)
        return
    with burst._lock:
        burst.inserted[tenant] = burst.inserted.get(tenant, 0) + 1
    burst.record(pid=pid, violation=violation)


def _run(engine: Engine, ctx: TenantCtx, world: World, operations: int, workers: int) -> Burst:
    burst = Burst()
    if workers == 1:
        for i in range(operations):
            _operation(engine, ctx, world, i, burst)
        return burst
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for f in [pool.submit(_operation, engine, ctx, world, i, burst) for i in range(operations)]:
            f.result()
    return burst


def test_iso7_new_tables_do_not_leak_under_concurrency(pg: PgUrls, world: World) -> None:
    engine = app_engine(pg.app, pool_size=2)
    try:
        burst = _run(engine, tenant_transaction, world, 120, workers=8)
        assert burst.operations == 120
        assert burst.violations == []
        assert 1 <= len(burst.pids) <= 2
        print(
            f"T-ISO-7 (E2.2-a): {burst.operations} operaciones, {len(burst.pids)} conexiones "
            f"físicas, {sum(burst.inserted.values())} inserciones confirmadas, "
            f"{len(burst.violations)} violaciones"
        )
        for tenant, seeded in ((world.tenant_a, world.audit_a), (world.tenant_b, world.audit_b)):
            with tenant_transaction(engine, tenant) as conn:
                actions = conn.execute(text("SELECT action FROM audit_log")).scalars().all()
            assert len(actions) == seeded + burst.inserted.get(tenant, 0)
            assert not any(a.startswith("FAIL") for a in actions)  # lo fallido se revirtió
        with engine.begin() as conn:  # conexión reutilizada sin contexto: nada visible
            for table in TABLES:
                assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
    finally:
        engine.dispose()


def test_iso7_control_session_level_set_leaks_on_new_tables(pg: PgUrls, world: World) -> None:
    """Mutación de control: con SET de sesión (sin LOCAL) la prueba DEBE detectar fugas."""
    engine = app_engine(pg.app, pool_size=1)
    try:
        burst = _run(engine, _leaky, world, 16, workers=1)
        assert any("sin contexto vio" in v for v in burst.violations), burst.violations
        print(f"T-ISO-7 control (E2.2-a): {len(burst.violations)} fugas detectadas")
    finally:
        with engine.begin() as conn:
            conn.execute(text("SELECT set_config('app.tenant_id', '', false)"))
        engine.dispose()
