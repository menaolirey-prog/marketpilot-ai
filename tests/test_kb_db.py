"""Business Knowledge Base a nivel de base de datos: vista vigente (200 casos), DEMO, inmutabilidad y controles."""

import random
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from marketpilot.db.rls_audit import audit_all
from marketpilot.db.tenancy import Actor, tenant_transaction

from .e22b import Seeder, assert_permission_denied, assert_rls_denied, rolled_back, sqlstate
from .pg import PgUrls, app_engine, owner_engine

pytestmark = pytest.mark.integration

NOW = datetime.now(UTC)


@pytest.fixture
def admin(pg: PgUrls) -> Iterator[Engine]:
    engine = create_engine(pg.admin)
    yield engine
    engine.dispose()


@pytest.fixture
def app(pg: PgUrls) -> Iterator[Engine]:
    engine = app_engine(pg.app)
    yield engine
    engine.dispose()


def demo_tenant(seeder: Seeder) -> uuid.UUID:
    tid = uuid.uuid4()
    seeder.tenants.append(tid)
    with seeder.admin.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO tenants (id, name, slug, is_demo) VALUES (:i, 'Demo ficticia', :s, true)"
            ),
            {"i": tid, "s": f"d-{tid.hex[:14]}"},
        )
    return tid


def kb_entry(
    conn: Any, tenant: uuid.UUID, author: uuid.UUID, kind: str = "product", key: str | None = None
) -> uuid.UUID:
    eid = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO kb_entries (id, tenant_id, kind, key, created_by) VALUES (:i, :t, :k, :key, :u)"
        ),
        {"i": eid, "t": tenant, "k": kind, "key": key or f"k-{eid.hex[:12]}", "u": author},
    )
    return eid


def raw_version(
    conn: Any, tenant: uuid.UUID, entry: uuid.UUID, author: uuid.UUID, **over: Any
) -> uuid.UUID:
    """Inserta una versión tal cual (la prueba controla qué triggers están activos)."""
    vid = uuid.uuid4()
    row: dict[str, Any] = {
        "id": vid, "t": tenant, "e": entry, "n": 1, "status": "PENDIENTE", "price": None, "cur": None,
        "kd": "[]", "vf": NOW - timedelta(days=1), "vu": None, "rd": None, "u": author, "sub": None,
        "subby": None, "app": None, "appat": None, "sup": None, "src": "manual",
    }  # fmt: skip
    row.update(over)
    conn.execute(
        text(
            "INSERT INTO kb_entry_versions (id, tenant_id, entry_id, version_no, status, title, price_amount, "
            "price_currency, key_dates, valid_from, valid_until, review_due_at, created_by, last_edited_by, "
            "submitted_at, submitted_by, approved_by, approved_at, superseded_at, source_kind) VALUES "
            "(:id, :t, :e, :n, :status, 'Título ficticio', :price, :cur, CAST(:kd AS jsonb), :vf, :vu, :rd, :u, :u, "
            ":sub, :subby, :app, :appat, :sup, :src)"
        ),
        row,
    )
    return vid


@pytest.fixture
def staff(seeder: Seeder) -> dict[str, uuid.UUID]:
    return {n: seeder.user() for n in ("author", "approver", "submitter", "other")}


def attach(seeder: Seeder, tenant: uuid.UUID, staff: dict[str, uuid.UUID]) -> None:
    for name, role in (
        ("author", "editor"),
        ("approver", "approver"),
        ("submitter", "editor"),
        ("other", "viewer"),
    ):
        seeder.member(tenant, staff[name], role)


# ------------------------------------------------------------------ función de recuperación (plan E4: 200 casos)
def expected_authorized(case: dict[str, Any], tenant_is_demo: bool) -> bool:
    if case["sup"] is not None:
        return False
    if case["status"] == "DEMO":
        return tenant_is_demo
    if case["status"] != "APROBADO":
        return False
    if case["vf"] > NOW or (case["vu"] is not None and case["vu"] <= NOW):
        return False
    critical = case["price"] is not None or case["kd"] != "[]"
    return not critical or (case["rd"] is not None and case["rd"] > NOW)


def test_authorized_view_returns_only_current_approved_over_200_generated_cases(
    seeder: Seeder, admin: Engine, staff: dict[str, uuid.UUID]
) -> None:
    rng = random.Random(20260101)  # noqa: S311  (datos de prueba reproducibles)
    real = seeder.tenant()
    demo = demo_tenant(seeder)
    expected: dict[uuid.UUID, tuple[uuid.UUID, bool]] = {}
    with admin.begin() as conn:
        conn.execute(
            text("SET LOCAL session_replication_role = replica")
        )  # carga directa de estados mezclados
        for i in range(200):
            tenant = demo if i % 2 else real
            status = rng.choice(["DEMO", "PENDIENTE", "APROBADO", "APROBADO", "APROBADO"])
            critical = rng.random() < 0.5
            vf = NOW + timedelta(days=rng.choice([-30, -1, -1, 2]))
            vu = None if rng.random() < 0.3 else NOW + timedelta(days=rng.choice([-10, -1, 1, 20]))
            if vu is not None and vu <= vf:
                vu = vf + timedelta(days=1)
            rd = None
            if critical:
                if vu is None:
                    vu = max(vf, NOW) + timedelta(
                        days=20
                    )  # crítico aprobado exige vigencia y revisión
                rd = min(vu, NOW + timedelta(days=rng.choice([-5, -1, 3, 10])))
                if rd <= vf - timedelta(days=60):
                    rd = vu
            case = {
                "status": status, "price": "10.00" if critical else None, "kd": "[]", "vf": vf, "vu": vu, "rd": rd,
                "sup": NOW - timedelta(hours=1) if rng.random() < 0.2 else None,
            }  # fmt: skip
            entry = kb_entry(conn, tenant, staff["author"])
            approved = status == "APROBADO"
            vid = raw_version(
                conn, tenant, entry, staff["author"], status=status, price=case["price"], cur="USD" if critical else None,
                vf=vf, vu=vu, rd=rd, sup=case["sup"],
                sub=NOW - timedelta(days=2) if approved else None, subby=staff["submitter"] if approved else None,
                app=staff["approver"] if approved else None, appat=NOW - timedelta(days=1) if approved else None,
            )  # fmt: skip
            expected[vid] = (tenant, expected_authorized(case, tenant == demo))
    with admin.connect() as conn:
        got = {
            r.version_id
            for r in conn.execute(
                text("SELECT version_id FROM kb_authorized WHERE tenant_id = ANY(:t)"),
                {"t": [real, demo]},
            )
        }
    want = {vid for vid, (_, ok) in expected.items() if ok}
    assert len(expected) == 200 and 20 < len(want) < 180  # mezcla real de casos
    assert got == want, (len(got), len(want))
    print(f"vista vigente: 200 casos, {len(want)} autorizados, 0 diferencias")


def test_expiry_boundary_is_evaluated_at_query_time(
    seeder: Seeder, admin: Engine, staff: dict[str, uuid.UUID]
) -> None:
    tenant = seeder.tenant()
    with admin.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        entry = kb_entry(conn, tenant, staff["author"])
        raw_version(
            conn, tenant, entry, staff["author"], status="APROBADO", vu=datetime.now(UTC) + timedelta(seconds=2),
            sub=NOW, subby=staff["submitter"], app=staff["approver"], appat=NOW,
        )  # fmt: skip
    with admin.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM kb_authorized WHERE tenant_id = :t"), {"t": tenant}
            ).scalar_one()
            == 1
        )
    import time

    time.sleep(2.5)
    with admin.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM kb_authorized WHERE tenant_id = :t"), {"t": tenant}
            ).scalar_one()
            == 0
        )


# ------------------------------------------------------------------ DEMO (T-KB-2)
def test_demo_status_is_only_possible_in_demo_tenants(
    seeder: Seeder, admin: Engine, staff: dict[str, uuid.UUID], app: Engine
) -> None:
    real, demo = seeder.tenant(), demo_tenant(seeder)
    attach(seeder, real, staff)
    attach(seeder, demo, staff)
    with pytest.raises(DBAPIError) as info, admin.begin() as conn:  # ni siquiera el superusuario
        raw_version(
            conn, real, kb_entry(conn, real, staff["author"]), staff["author"], status="DEMO"
        )
    assert sqlstate(info.value) == "P0001" and "kb_err:demo_only_in_demo_tenants" in str(
        info.value.orig
    )
    with admin.begin() as conn:
        raw_version(
            conn, demo, kb_entry(conn, demo, staff["author"]), staff["author"], status="DEMO"
        )  # semilla del operador
    # La API (mp_app) nunca crea DEMO ni aprobados directamente, ni siquiera en un tenant demo.
    for status in ("DEMO", "APROBADO"):
        with (
            pytest.raises(DBAPIError) as info,
            tenant_transaction(app, demo, Actor(staff["author"], "editor")) as conn,
        ):
            eid = kb_entry(conn, demo, staff["author"])
            raw_version(conn, demo, eid, staff["author"], status=status)
        assert sqlstate(info.value) in ("42501", "P0001"), str(
            info.value.orig
        )  # RLS (DEMO) o trigger (APROBADO)
    # Un DEMO "colado" sin trigger no se vuelve visible en un tenant real (la vista lo vuelve a comprobar).
    with admin.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        raw_version(
            conn, real, kb_entry(conn, real, staff["author"]), staff["author"], status="DEMO"
        )
    with admin.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM kb_authorized WHERE tenant_id = :t"), {"t": real}
            ).scalar_one()
            == 0
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM kb_authorized WHERE tenant_id = :t"), {"t": demo}
            ).scalar_one()
            == 1
        )


def test_control_without_the_demo_trigger_a_real_tenant_would_accept_demo_rows(
    seeder: Seeder, admin: Engine, staff: dict[str, uuid.UUID]
) -> None:
    real = seeder.tenant()
    with rolled_back(admin) as conn:
        conn.execute(text("DROP TRIGGER kb_versions_ins ON kb_entry_versions"))
        raw_version(
            conn, real, kb_entry(conn, real, staff["author"]), staff["author"], status="DEMO"
        )  # no falla


# ------------------------------------------------------------------ garantías de la base de datos
def _version_for_review(
    admin: Engine, seeder: Seeder, staff: dict[str, uuid.UUID], evidence: tuple[str, ...] = ()
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """Borrador con sus evidencias y luego ENVIADO (flujo real: la evidencia va antes del envío)."""
    tenant = seeder.tenant()
    attach(seeder, tenant, staff)
    with admin.begin() as conn:
        entry = kb_entry(conn, tenant, staff["author"])
        vid = raw_version(
            conn, tenant, entry, staff["author"], price="50.00", cur="USD",
            vu=NOW + timedelta(days=30), rd=NOW + timedelta(days=20),
        )  # fmt: skip
        for kind in evidence:
            conn.execute(
                text(
                    "INSERT INTO kb_evidence (tenant_id, version_id, evidence_type, reference, registered_by) "
                    "VALUES (:t, :v, :k, 'REF-1', :u)"
                ),
                {"t": tenant, "v": vid, "k": kind, "u": staff["author"]},
            )
    with admin.begin() as conn:
        conn.execute(
            text(
                "UPDATE kb_entry_versions SET submitted_at = now(), submitted_by = :s WHERE id = :v"
            ),
            {"v": vid, "s": staff["submitter"]},
        )
    return tenant, entry, vid


def approve_sql(conn: Any, vid: uuid.UUID, by: uuid.UUID) -> None:
    conn.execute(
        text(
            "UPDATE kb_entry_versions SET status = 'APROBADO', approved_by = :u, approved_at = now() WHERE id = :v"
        ),
        {"u": by, "v": vid},
    )


def test_database_refuses_approval_without_evidence_or_by_the_author(
    admin: Engine, seeder: Seeder, staff: dict[str, uuid.UUID]
) -> None:
    _, _, no_evidence = _version_for_review(admin, seeder, staff)
    _, _, weak = _version_for_review(admin, seeder, staff, ("otro",))  # una nota libre no cuenta
    _, _, good = _version_for_review(admin, seeder, staff, ("documento",))
    for vid in (no_evidence, weak):
        with pytest.raises(DBAPIError) as info, admin.begin() as conn:
            approve_sql(conn, vid, staff["approver"])
        assert "kb_err:evidence_required" in str(info.value.orig)
    for forbidden in ("author", "submitter"):  # autor o quien envió
        with pytest.raises(DBAPIError) as info, admin.begin() as conn:
            approve_sql(conn, good, staff[forbidden])
        assert "kb_err:author_cannot_approve" in str(info.value.orig)
    with admin.begin() as conn:
        approve_sql(conn, good, staff["approver"])
    with admin.connect() as conn:
        assert (
            conn.execute(
                text("SELECT status FROM kb_entry_versions WHERE id = :v"), {"v": good}
            ).scalar_one()
            == "APROBADO"
        )


def test_control_without_the_trigger_evidence_is_not_enforced_but_self_approval_is_still_blocked_by_a_check(
    admin: Engine, seeder: Seeder, staff: dict[str, uuid.UUID]
) -> None:
    _, _, vid = _version_for_review(admin, seeder, staff)
    with rolled_back(admin) as conn:  # mutación: sin el trigger de transiciones
        conn.execute(text("DROP TRIGGER kb_versions_upd ON kb_entry_versions"))
        approve_sql(
            conn, vid, staff["approver"]
        )  # se aprueba SIN evidencia: la prueba anterior habría fallado
    with pytest.raises(DBAPIError) as info, rolled_back(admin) as conn:
        conn.execute(text("DROP TRIGGER kb_versions_upd ON kb_entry_versions"))
        approve_sql(conn, vid, staff["author"])
    assert sqlstate(info.value) == "23514"  # defensa en profundidad: restricción CHECK


def test_approved_and_historical_data_cannot_be_changed_or_deleted(
    admin: Engine, seeder: Seeder, staff: dict[str, uuid.UUID], pg: PgUrls, app: Engine
) -> None:
    tenant, entry, vid = _version_for_review(admin, seeder, staff, ("documento",))
    with admin.begin() as conn:
        approve_sql(conn, vid, staff["approver"])
    owner = owner_engine(pg.migrator)
    try:
        for engine in (admin, owner):
            for sql, fragment in (
                (
                    "UPDATE kb_entry_versions SET price_amount = 1 WHERE id = :v",
                    "approved_is_immutable",
                ),
                (
                    "UPDATE kb_entry_versions SET title = 'otro' WHERE id = :v",
                    "approved_is_immutable",
                ),
                ("DELETE FROM kb_entry_versions WHERE id = :v", "append_only"),
                ("UPDATE kb_events SET note = 'x' WHERE version_id = :v", "append_only"),
                ("DELETE FROM kb_events WHERE version_id = :v", "append_only"),
                ("DELETE FROM kb_entries WHERE id = :e", "append_only"),
                (
                    "UPDATE kb_evidence SET reference = 'x' WHERE version_id = :v",
                    "evidence_is_immutable",
                ),
                ("DELETE FROM kb_evidence WHERE version_id = :v", "evidence_only_on_drafts"),
                ("TRUNCATE kb_events", "append_only"),
                (
                    "TRUNCATE kb_entry_versions",
                    "cannot truncate",
                ),  # lo impide PostgreSQL por las FK
            ):
                try:
                    with engine.begin() as conn:
                        conn.execute(
                            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)}
                        )
                        result = conn.execute(text(sql), {"v": vid, "e": entry})
                except DBAPIError as exc:
                    assert fragment in str(exc.orig) or sqlstate(exc) == "42501", (
                        sql,
                        str(exc.orig),
                    )
                else:
                    # El dueño (FORCE RLS) no tiene políticas de UPDATE/DELETE: 0 filas, nada cambia.
                    assert engine is owner and result.rowcount == 0, (sql, "se ejecutó sin error")
    finally:
        owner.dispose()
    # mp_app (aunque tenga el contexto) no puede borrar el historial ni truncar: falta el privilegio.
    for sql in (
        "DELETE FROM kb_entry_versions",
        "DELETE FROM kb_events",
        "DELETE FROM kb_entries",
        "TRUNCATE kb_events",
        "UPDATE kb_events SET note = 'x'",
        "UPDATE kb_entries SET key = 'x'",
    ):
        with (
            pytest.raises(DBAPIError) as info,
            tenant_transaction(app, tenant, Actor(staff["approver"], "approver")) as conn,
        ):
            conn.execute(text(sql))
        assert_permission_denied(info.value)


def test_revocation_and_rejection_need_a_note_and_state_machine_is_closed(
    admin: Engine, seeder: Seeder, staff: dict[str, uuid.UUID]
) -> None:
    tenant, entry, vid = _version_for_review(admin, seeder, staff)
    for sql in (
        "UPDATE kb_entry_versions SET submitted_at = NULL WHERE id = :v",  # rechazo sin nota
        "UPDATE kb_entry_versions SET status = 'DEMO' WHERE id = :v",  # PENDIENTE -> DEMO prohibido
        "UPDATE kb_entry_versions SET superseded_at = now() WHERE id = :v",  # no se sustituye lo no aprobado
    ):
        with pytest.raises(DBAPIError) as info, admin.begin() as conn:
            conn.execute(text(sql), {"v": vid})
        assert "kb_err:" in str(info.value.orig) or sqlstate(info.value) == "23514", sql
    with pytest.raises(DBAPIError) as info, admin.begin() as conn:  # versión enviada: congelada
        conn.execute(
            text("UPDATE kb_entry_versions SET title = 'cambio' WHERE id = :v"), {"v": vid}
        )
    assert "kb_err:awaiting_review_is_frozen" in str(info.value.orig)
    assert entry and tenant


def test_agent_suggested_records_cannot_be_approved_without_human_edit(
    admin: Engine, seeder: Seeder, staff: dict[str, uuid.UUID]
) -> None:
    tenant = seeder.tenant()
    with pytest.raises(DBAPIError) as info, admin.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        raw_version(conn, tenant, kb_entry(conn, tenant, staff["author"]), staff["author"], status="APROBADO", src="agent_suggested",
                    sub=NOW, subby=staff["submitter"], app=staff["approver"], appat=NOW)  # fmt: skip
    assert sqlstate(info.value) == "23514"


# ------------------------------------------------------------------ RLS y privilegios
def test_without_actor_or_as_viewer_only_approved_information_is_visible_and_forging_is_denied(
    seeder: Seeder, admin: Engine, app: Engine, staff: dict[str, uuid.UUID]
) -> None:
    tenant = seeder.tenant()
    attach(seeder, tenant, staff)
    with admin.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        entry = kb_entry(conn, tenant, staff["author"])
        draft = raw_version(conn, tenant, entry, staff["author"])
        conn.execute(
            text(
                "INSERT INTO kb_evidence (tenant_id, version_id, evidence_type, reference, registered_by) VALUES (:t, :v, 'documento', 'D', :u)"
            ),
            {"t": tenant, "v": draft, "u": staff["author"]},
        )
        approved_entry = kb_entry(conn, tenant, staff["author"])
        raw_version(
            conn,
            tenant,
            approved_entry,
            staff["author"],
            status="APROBADO",
            sub=NOW,
            subby=staff["submitter"],
            app=staff["approver"],
            appat=NOW,
        )
    for actor in (None, Actor(staff["other"], "viewer")):
        with tenant_transaction(app, tenant, actor) as conn:
            statuses = set(conn.execute(text("SELECT status FROM kb_entry_versions")).scalars())
            assert statuses == {"APROBADO"}, actor  # sin borradores
            assert conn.execute(text("SELECT count(*) FROM kb_evidence")).scalar_one() == 0
            assert conn.execute(text("SELECT count(*) FROM kb_events")).scalar_one() == 0
    with tenant_transaction(
        app, tenant, Actor(staff["author"], "editor")
    ) as conn:  # un editor sí ve borradores
        assert {"PENDIENTE", "APROBADO"} <= set(
            conn.execute(text("SELECT status FROM kb_entry_versions")).scalars()
        )
    # Sin actor verificado no se escribe nada; un rol inventado tampoco.
    for actor in (None, Actor(staff["other"], "viewer"), Actor(staff["other"], "owner")):
        with pytest.raises(DBAPIError) as info, tenant_transaction(app, tenant, actor) as conn:
            kb_entry(conn, tenant, staff["other"])
        assert_rls_denied(info.value)
    # Eventos falsificados: el actor debe ser el usuario verificado.
    with (
        pytest.raises(DBAPIError) as info,
        tenant_transaction(app, tenant, Actor(staff["author"], "editor")) as conn,
    ):
        conn.execute(
            text(
                "INSERT INTO kb_events (tenant_id, entry_id, version_id, actor, action) VALUES (:t, :e, :v, 'user:otro', 'APPROVED')"
            ),
            {"t": tenant, "e": entry, "v": draft},
        )
    assert_rls_denied(info.value)


def test_catalog_audit_covers_the_new_tables_and_detects_unsafe_changes(admin: Engine) -> None:
    with admin.connect() as conn:
        assert audit_all(conn) == []
    mutations = [
        ("ALTER TABLE kb_events NO FORCE ROW LEVEL SECURITY", "kb_events: RLS no forzada"),
        ("GRANT DELETE ON kb_entry_versions TO mp_app", "kb_entry_versions: mp_app tiene"),
        ("GRANT UPDATE ON kb_events TO mp_app", "kb_events: mp_app tiene"),
        ("GRANT UPDATE ON kb_evidence TO mp_app", "kb_evidence: mp_app tiene"),
        (
            "CREATE POLICY mut ON kb_entry_versions FOR DELETE USING (tenant_id = app_current_tenant())",
            "kb_entry_versions: órdenes con política",
        ),
        (
            "CREATE POLICY mut ON kb_entries FOR UPDATE USING (true)",
            "kb_entries: órdenes con política",
        ),
        ("GRANT SELECT ON kb_events TO mp_auth", "kb_events: mp_auth tiene"),
        ("GRANT INSERT ON kb_entries TO mp_provisioner", "kb_entries: mp_provisioner tiene"),
    ]
    for ddl, expected in mutations:
        with rolled_back(admin) as conn:
            conn.execute(text(ddl))
            assert any(expected in v for v in audit_all(conn)), ddl


def test_authorized_view_runs_as_the_invoker_and_is_read_only(
    admin: Engine, app: Engine, seeder: Seeder, staff: dict[str, uuid.UUID]
) -> None:
    with admin.connect() as conn:
        options = conn.execute(
            text("SELECT reloptions FROM pg_class WHERE relname = 'kb_authorized'")
        ).scalar_one()
        assert any("security_invoker=true" in o for o in options)
        privs = {
            p
            for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
            if conn.execute(
                text("SELECT has_table_privilege('mp_app', 'kb_authorized', :p)"), {"p": p}
            ).scalar_one()
        }
        assert privs == {"SELECT"}
        for role in ("mp_auth", "mp_provisioner"):
            assert not conn.execute(
                text("SELECT has_table_privilege(:r, 'kb_authorized', 'SELECT')"), {"r": role}
            ).scalar_one()
    t1, t2 = seeder.tenant(), seeder.tenant()
    with admin.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        raw_version(
            conn,
            t1,
            kb_entry(conn, t1, staff["author"]),
            staff["author"],
            status="APROBADO",
            sub=NOW,
            subby=staff["submitter"],
            app=staff["approver"],
            appat=NOW,
        )
    with tenant_transaction(
        app, t2
    ) as conn:  # contexto de otro tenant: la vista respeta RLS del invocador
        assert conn.execute(text("SELECT count(*) FROM kb_authorized")).scalar_one() == 0
    with tenant_transaction(app, t1) as conn:
        assert conn.execute(text("SELECT count(*) FROM kb_authorized")).scalar_one() == 1
    with app.begin() as conn:  # sin contexto
        assert conn.execute(text("SELECT count(*) FROM kb_authorized")).scalar_one() == 0
