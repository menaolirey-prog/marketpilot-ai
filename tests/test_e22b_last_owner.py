"""E2.2-b D: protección del último owner, concurrencia y bloqueos. PostgreSQL 17 real."""

import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from marketpilot.db.bootstrap import bootstrap_roles

from .e22b import Seeder, rolled_back, sqlstate
from .pg import PgUrls, alembic_config

pytestmark = pytest.mark.integration

DELETE_OWNER = text("DELETE FROM memberships WHERE tenant_id = :t AND user_id = :u")
DEMOTE_OWNER = text("UPDATE memberships SET role = 'viewer' WHERE tenant_id = :t AND user_id = :u")


@pytest.fixture
def admin(pg: PgUrls) -> Iterator[Engine]:
    engine = create_engine(pg.admin, pool_size=8, max_overflow=8)
    yield engine
    engine.dispose()


def _owners(engine: Engine, tenant: uuid.UUID) -> int:
    with engine.connect() as conn:
        return int(
            conn.execute(
                text("SELECT count(*) FROM memberships WHERE tenant_id = :t AND role = 'owner'"),
                {"t": tenant},
            ).scalar_one()
        )


def _expect_last_owner_error(exc: DBAPIError) -> None:
    assert sqlstate(exc) == "P0001" and "no puede quedarse sin owner" in str(exc.orig), exc.orig


# ------------------------------------------------------------------ casos secuenciales
@pytest.mark.parametrize("operation", ["delete", "demote"])
def test_last_owner_cannot_be_removed_or_demoted(
    admin: Engine, seeder: Seeder, operation: str
) -> None:
    tenant, (owner, *_) = seeder.tenant_with_owners(1, others=2)
    with pytest.raises(DBAPIError) as info, admin.begin() as conn:
        conn.execute(
            DELETE_OWNER if operation == "delete" else DEMOTE_OWNER, {"t": tenant, "u": owner}
        )
    _expect_last_owner_error(info.value)
    assert _owners(admin, tenant) == 1


def test_protection_has_no_exception_for_archived_tenants(admin: Engine, seeder: Seeder) -> None:
    """El plan aprobado no prevé excepción por tenant archivado: se protege igual."""
    tenant, (owner,) = seeder.tenant_with_owners(1)
    with admin.begin() as conn:
        conn.execute(text("UPDATE tenants SET status = 'archived' WHERE id = :t"), {"t": tenant})
    with pytest.raises(DBAPIError) as info, admin.begin() as conn:
        conn.execute(DELETE_OWNER, {"t": tenant, "u": owner})
    _expect_last_owner_error(info.value)


def test_legitimate_changes_are_allowed(admin: Engine, seeder: Seeder) -> None:
    tenant, (o1, o2, viewer) = seeder.tenant_with_owners(2, others=1)
    with admin.begin() as conn:  # con dos owners, quitar uno
        conn.execute(DELETE_OWNER, {"t": tenant, "u": o1})
    assert _owners(admin, tenant) == 1
    with admin.begin() as conn:  # quitar a un no-owner y cambiar campos no relacionados
        conn.execute(DELETE_OWNER, {"t": tenant, "u": viewer})
        conn.execute(
            text("UPDATE memberships SET created_at = now() WHERE user_id = :u"), {"u": o2}
        )
        conn.execute(text("UPDATE memberships SET role = 'owner' WHERE user_id = :u"), {"u": o2})
    assert _owners(admin, tenant) == 1


def test_owner_handover_inside_one_transaction_is_allowed(admin: Engine, seeder: Seeder) -> None:
    """Trigger diferido: se puede promover al sucesor y degradar al anterior en la misma transacción."""
    tenant, (old, new) = seeder.tenant_with_owners(1, others=1)
    with admin.begin() as conn:
        conn.execute(DEMOTE_OWNER, {"t": tenant, "u": old})  # transitoriamente sin owner
        conn.execute(
            text("UPDATE memberships SET role = 'owner' WHERE tenant_id = :t AND user_id = :u"),
            {"t": tenant, "u": new},
        )
    assert _owners(admin, tenant) == 1
    with admin.connect() as conn:
        role = conn.execute(
            text("SELECT role FROM memberships WHERE user_id = :u"), {"u": new}
        ).scalar_one()
    assert role == "owner"


def test_changing_the_membership_key_of_the_last_owner_is_blocked(
    admin: Engine, seeder: Seeder
) -> None:
    tenant, (owner,) = seeder.tenant_with_owners(1)
    other = seeder.tenant()
    with pytest.raises(DBAPIError) as info, admin.begin() as conn:
        conn.execute(
            text("UPDATE memberships SET tenant_id = :o WHERE tenant_id = :t"),
            {"o": other, "t": tenant},
        )
    _expect_last_owner_error(info.value)
    assert _owners(admin, tenant) == 1 and owner


def test_control_without_the_trigger_the_last_owner_can_be_deleted(
    admin: Engine, seeder: Seeder
) -> None:
    """Mutación de control: retirar la protección permite dejar al tenant sin owner."""
    tenant, (owner,) = seeder.tenant_with_owners(1)
    with rolled_back(admin) as conn:
        conn.execute(text("DROP TRIGGER memberships_last_owner ON memberships"))
        conn.execute(DELETE_OWNER, {"t": tenant, "u": owner})
        assert (
            conn.execute(
                text("SELECT count(*) FROM memberships WHERE tenant_id = :t AND role = 'owner'"),
                {"t": tenant},
            ).scalar_one()
            == 0
        )


def test_trigger_requires_read_committed(admin: Engine, seeder: Seeder) -> None:
    """Con una instantánea fija el recuento podría ser obsoleto: se falla cerrado (25000)."""
    tenant, (o1, _o2) = seeder.tenant_with_owners(2)
    for level in ("REPEATABLE READ", "SERIALIZABLE"):
        with (
            pytest.raises(DBAPIError) as info,
            admin.connect().execution_options(isolation_level=level) as conn,
            conn.begin(),
        ):
            conn.execute(DELETE_OWNER, {"t": tenant, "u": o1})
        assert sqlstate(info.value) == "25000"
    assert _owners(admin, tenant) == 2


def test_trigger_works_for_a_restricted_role_under_rls(admin: Engine, seeder: Seeder) -> None:
    """Aunque mp_app no tiene escritura (E2.2-a), si algún día la tuviera el trigger funcionaría
    con sus privilegios y RLS (sin SECURITY DEFINER). Mutación de control revertida."""
    tenant, (owner, *_) = seeder.tenant_with_owners(1, others=1)
    with rolled_back(admin) as conn:
        conn.execute(text("GRANT UPDATE, DELETE ON memberships TO mp_app"))
        for cmd, tail in (("UPDATE", "USING"), ("DELETE", "USING")):
            conn.execute(
                text(
                    f"CREATE POLICY mut_{cmd.lower()} ON memberships FOR {cmd} TO mp_app {tail} (tenant_id = app_current_tenant())"
                )
            )
        conn.execute(text("SET LOCAL ROLE mp_app"))
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)})
        conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        with pytest.raises(DBAPIError) as info:
            conn.execute(DELETE_OWNER, {"t": tenant, "u": owner})
        _expect_last_owner_error(info.value)


# ------------------------------------------------------------------ concurrencia
def _race(
    admin: Engine, tenant: uuid.UUID, victims: list[uuid.UUID], *, demote: list[bool]
) -> list[str]:
    """Una transacción por víctima: todas ejecutan su cambio, esperan en una barrera y confirman."""
    barrier = threading.Barrier(len(victims), timeout=20)
    outcomes: list[str] = [""] * len(victims)

    def worker(i: int) -> None:
        try:
            with admin.connect() as conn:
                tx = conn.begin()
                conn.execute(
                    DEMOTE_OWNER if demote[i] else DELETE_OWNER, {"t": tenant, "u": victims[i]}
                )
                barrier.wait()
                try:
                    tx.commit()
                    outcomes[i] = "commit"
                except DBAPIError as exc:
                    outcomes[i] = f"error:{sqlstate(exc)}"
        except threading.BrokenBarrierError:
            outcomes[i] = "barrier"

    with ThreadPoolExecutor(max_workers=len(victims)) as pool:
        for f in [pool.submit(worker, i) for i in range(len(victims))]:
            f.result()
    return outcomes


@pytest.mark.parametrize("mode", ["delete-delete", "demote-demote", "delete-demote"])
def test_two_owners_removing_each_other_simultaneously_never_leave_zero(
    admin: Engine, seeder: Seeder, mode: str
) -> None:
    demote = {
        "delete-delete": [False, False],
        "demote-demote": [True, True],
        "delete-demote": [False, True],
    }[mode]
    rounds = 25
    committed = failed = 0
    for _ in range(rounds):
        tenant, owners = seeder.tenant_with_owners(2)
        outcomes = _race(admin, tenant, owners, demote=demote)
        assert sorted(outcomes) == ["commit", "error:P0001"], outcomes  # uno solo prospera
        assert _owners(admin, tenant) == 1
        committed += outcomes.count("commit")
        failed += outcomes.count("error:P0001")
    assert (committed, failed) == (rounds, rounds)
    print(
        f"último owner [{mode}]: {rounds} carreras, {committed} confirmadas, {failed} rechazadas, 0 tenants sin owner"
    )


def test_many_owners_concurrently_keep_at_least_one(admin: Engine, seeder: Seeder) -> None:
    for _ in range(10):
        tenant, owners = seeder.tenant_with_owners(6)
        outcomes = _race(admin, tenant, owners, demote=[i % 2 == 0 for i in range(6)])
        assert "barrier" not in outcomes
        assert set(outcomes) <= {"commit", "error:P0001"}  # sin deadlocks ni otros errores
        assert outcomes.count("commit") == 5 and outcomes.count("error:P0001") == 1
        assert _owners(admin, tenant) == 1


def test_cross_tenant_transactions_in_opposite_order_are_resolved_without_losing_owners(
    admin: Engine, seeder: Seeder
) -> None:
    """Análisis de bloqueos: una transacción que tocara DOS tenants en orden opuesto puede formar un
    ciclo. PostgreSQL lo resuelve (40P01) y nunca queda un tenant sin owner. El rol de la API ve un
    único tenant por transacción (RLS), por lo que no puede formar este ciclo."""
    (t1, (a1, b1)), (t2, (a2, b2)) = seeder.tenant_with_owners(2), seeder.tenant_with_owners(2)
    results: dict[int, str] = {}
    barrier = threading.Barrier(2, timeout=20)

    def worker(
        idx: int, first: tuple[uuid.UUID, uuid.UUID], second: tuple[uuid.UUID, uuid.UUID]
    ) -> None:
        with admin.connect() as conn:
            tx = conn.begin()
            conn.execute(DELETE_OWNER, {"t": first[0], "u": first[1]})
            conn.execute(DELETE_OWNER, {"t": second[0], "u": second[1]})
            barrier.wait()
            try:
                tx.commit()
                results[idx] = "commit"
            except DBAPIError as exc:
                results[idx] = f"error:{sqlstate(exc)}"

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(worker, 0, (t1, a1), (t2, a2)),
            pool.submit(worker, 1, (t2, b2), (t1, b1)),
        ]
        for f in futures:
            f.result()
    assert set(results.values()) <= {"commit", "error:40P01", "error:P0001"}, results
    print(f"cruce de tenants en orden opuesto: {sorted(results.values())}")
    assert list(results.values()).count("commit") == 1, results  # uno prospera, el otro se revierte
    assert _owners(admin, t1) >= 1 and _owners(admin, t2) >= 1


@pytest.fixture
def fresh_head_db(empty_db: PgUrls) -> PgUrls:
    bootstrap_roles(*empty_db.bootstrap_args(), [empty_db.database])
    command.upgrade(alembic_config(empty_db.migrator), "head")
    return empty_db


def test_control_race_without_protection_leaves_tenants_without_owner(
    fresh_head_db: PgUrls,
) -> None:
    """Mutación de control (en una base temporal): sin el trigger la misma carrera deja 0 owners,
    así que las pruebas anteriores sí detectan la ausencia de protección."""
    engine = create_engine(fresh_head_db.admin, pool_size=4, max_overflow=4)
    seeder = Seeder(engine)
    try:
        with engine.begin() as conn:
            conn.execute(text("DROP TRIGGER memberships_last_owner ON memberships"))
        zero = 0
        for _ in range(10):
            tenant, owners = seeder.tenant_with_owners(2)
            outcomes = _race(engine, tenant, owners, demote=[False, False])
            assert outcomes == ["commit", "commit"]
            zero += _owners(engine, tenant) == 0
        assert zero == 10
    finally:
        seeder.cleanup()
        engine.dispose()
