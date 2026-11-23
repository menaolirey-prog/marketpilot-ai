"""E3: registro e infraestructura LLM con proveedor SIMULADO (PostgreSQL 17 real; sin red ni proveedores reales)."""

import ast
import logging
import pathlib
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

import marketpilot.llm as llm_package
from marketpilot.db.rls_audit import audit_all
from marketpilot.db.tenancy import Actor, tenant_transaction
from marketpilot.llm.base import LlmBudgetError, LlmConfigError, LlmError, LlmInProgressError
from marketpilot.llm.mock import MockProvider, MockStep
from marketpilot.llm.service import LlmService, period_of

from .e22b import Seeder, assert_permission_denied, assert_rls_denied, rolled_back
from .pg import PgUrls, app_engine

pytestmark = pytest.mark.integration

CANARY = "CANARY-SECRET-7f3a9c1e5b"
PROMPT_CANARY = "PROMPT-CANARY-privado-42"


@pytest.fixture
def admin(pg: PgUrls) -> Iterator[Engine]:
    engine = create_engine(pg.admin, pool_size=8, max_overflow=8)
    yield engine
    engine.dispose()


@pytest.fixture
def app(pg: PgUrls) -> Iterator[Engine]:
    engine = app_engine(pg.app, pool_size=6)
    yield engine
    engine.dispose()


@dataclass
class Tenant:
    id: uuid.UUID
    admin_user: uuid.UUID
    editor_user: uuid.UUID
    model: str


class DictResolver:
    def __init__(self, secrets: dict[str, str]) -> None:
        self._secrets = secrets

    def resolve(self, ref: str) -> str | None:
        return self._secrets.get(ref)


def make_tenant(seeder: Seeder, admin: Engine, *, tokens: int | None = 100_000, amount: str | None = None,
                max_tokens: int = 64, timeout: int = 5, retries: int = 2, secret_ref: str | None = None,
                budget: bool = True, model: str | None = None) -> Tenant:  # fmt: skip
    tid = seeder.tenant()
    admin_user, editor_user = seeder.user(), seeder.user()
    seeder.member(tid, admin_user, "admin")
    seeder.member(tid, editor_user, "editor")
    model = model or seeder.price_model()
    with admin.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO tenant_llm_settings (tenant_id, provider, model, secret_ref, max_tokens, timeout_seconds, "
                "max_retries, updated_by) VALUES (:t, 'mock', :m, :s, :mt, :to, :r, :u)"
            ),
            {
                "t": tid,
                "m": model,
                "s": secret_ref,
                "mt": max_tokens,
                "to": timeout,
                "r": retries,
                "u": admin_user,
            },
        )
        if budget:
            conn.execute(
                text(
                    "INSERT INTO usage_budgets (tenant_id, period, limit_tokens, limit_amount, currency, hard_stop) "
                    "VALUES (:t, :p, :lt, :la, :c, true)"
                ),
                {"t": tid, "p": period_of(__import__("datetime").datetime.now(__import__("datetime").UTC)), "lt": tokens, "la": amount, "c": "USD" if amount else None},
            )  # fmt: skip
    return Tenant(tid, admin_user, editor_user, model)


def service(
    app: Engine, provider: MockProvider | None = None, resolver: Any = None
) -> tuple[LlmService, MockProvider]:
    mock = provider or MockProvider()
    return LlmService(
        app, resolver=resolver or DictResolver({}), factories={"mock": lambda: mock}
    ), mock


def run(svc: LlmService, t: Tenant, prompt: str = "hola", key: str | None = None, **kw: Any) -> Any:
    return svc.run(
        t.id,
        t.editor_user,
        agent="sim",
        prompt_template="sim@1",
        prompt=prompt,
        idempotency_key=key,
        **kw,
    )


def budget_row(admin: Engine, t: Tenant) -> Any:
    with admin.connect() as conn:
        return conn.execute(
            text("SELECT * FROM usage_budgets WHERE tenant_id = :t"), {"t": t.id}
        ).one()


def runs(admin: Engine, t: Tenant) -> list[Any]:
    with admin.connect() as conn:
        return list(
            conn.execute(
                text("SELECT * FROM llm_runs WHERE tenant_id = :t ORDER BY created_at"), {"t": t.id}
            )
        )


# ------------------------------------------------------------------ registro completo
def test_every_simulated_call_creates_a_complete_run_without_storing_prompt_or_response(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = make_tenant(seeder, admin)
    svc, _ = service(app)
    result = run(svc, t, f"Resumen {PROMPT_CANARY}")
    assert result.status == "ok" and result.text and result.text.startswith("[respuesta simulada")
    (row,) = runs(admin, t)
    assert (row.status, row.model, row.provider, row.agent, row.prompt_template) == (
        "ok",
        t.model,
        "mock",
        "sim",
        "sim@1",
    )
    assert (
        row.tokens_in > 0
        and row.tokens_out == 16
        and row.latency_ms is not None
        and row.attempts == 1
    )
    assert (
        row.price_book_version == 1
        and row.created_by == t.editor_user
        and row.finished_at is not None
    )
    assert len(row.input_hash) == 64
    # Costo ESTIMADO = tokens x tarifa (0.5 / 1.5 por 1.000); el REAL queda vacío (el mock no lo informa).
    expected = (Decimal(row.tokens_in) * Decimal("0.5") + Decimal(16) * Decimal("1.5")) / 1000
    assert row.cost_estimate == expected.quantize(Decimal("0.000001")) and row.cost_actual is None
    with (
        admin.connect() as conn
    ):  # ningún texto sensible en ninguna columna ni en la respuesta guardada
        dump = str(
            conn.execute(
                text("SELECT row_to_json(r)::text FROM llm_runs r WHERE tenant_id = :t"),
                {"t": t.id},
            ).scalar_one()
        )
    assert PROMPT_CANARY not in dump and result.text not in dump
    b = budget_row(admin, t)
    assert (b.used_tokens, b.reserved_tokens) == (row.tokens_in + 16, 0) and b.reserved_amount == 0


def test_real_cost_reported_by_a_provider_is_stored_apart_from_the_estimate(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    class Billing(MockProvider):
        def complete(self, request: Any, *, api_key: str | None, timeout_seconds: float) -> Any:
            base = super().complete(request, api_key=api_key, timeout_seconds=timeout_seconds)
            return type(base)(base.text, base.tokens_in, base.tokens_out, Decimal("0.123456"))

    t = make_tenant(seeder, admin)
    svc, _ = service(app, Billing())
    r = run(svc, t)
    (row,) = runs(admin, t)
    assert (
        row.cost_actual == Decimal("0.123456")
        and row.cost_estimate != row.cost_actual
        and r.cost_actual == Decimal("0.123456")
    )


# ------------------------------------------------------------------ T-LLM-1/2/3: configuración aislada
def test_llm1_each_tenant_uses_its_own_model_in_sequence_and_in_parallel(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    a, b = make_tenant(seeder, admin), make_tenant(seeder, admin)
    assert a.model != b.model
    svc, _ = service(app)
    for t in (a, b, a, b):
        run(svc, t)

    def parallel(t: Tenant) -> None:
        run(svc, t, f"p-{uuid.uuid4()}")

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(parallel, [a, b] * 10))
    for t in (a, b):
        rows = runs(admin, t)
        assert len(rows) == 12 and {r.model for r in rows} == {t.model}


def test_llm2_changing_one_tenants_config_does_not_affect_a_running_job_of_another(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    a, b = make_tenant(seeder, admin), make_tenant(seeder, admin)
    new_model = seeder.price_model("2", "3")
    svc, _ = service(app, MockProvider([MockStep("slow", delay=1.0)]))
    box: dict[str, Any] = {}
    worker = threading.Thread(target=lambda: box.setdefault("r", run(svc, b)))
    worker.start()
    with admin.begin() as conn:  # mientras B ejecuta, se cambia la configuración de A
        conn.execute(
            text("UPDATE tenant_llm_settings SET model = :m WHERE tenant_id = :t"),
            {"m": new_model, "t": a.id},
        )
    worker.join()
    assert box["r"].status == "ok"
    assert {r.model for r in runs(admin, b)} == {b.model}
    run(svc, a)
    assert {r.model for r in runs(admin, a)} == {new_model}


def test_llm3_results_do_not_depend_on_initialization_order_or_process_restarts(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    a, b = make_tenant(seeder, admin), make_tenant(seeder, admin)
    outcomes = []
    for order in ((a, b), (b, a), (a, b)):
        svc, _ = service(app)  # servicio nuevo = "proceso reiniciado"
        outcomes.append(tuple(run(svc, t, "mismo prompt").text for t in order))
    assert outcomes[0] == outcomes[2] and outcomes[1] == outcomes[0][::-1]
    assert {r.model for r in runs(admin, a)} == {a.model} and {r.model for r in runs(admin, b)} == {
        b.model
    }


# ------------------------------------------------------------------ T-LLM-4: sin globales mutables
def _mutable_globals(tree: ast.Module) -> list[str]:
    problems = []
    for node in tree.body:
        if isinstance(node, ast.Global):
            problems.append("global")
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
            if isinstance(node, ast.AnnAssign)
            else []
        )
        value = getattr(node, "value", None)
        if not targets or value is None:
            continue
        if isinstance(
            value, ast.List | ast.Dict | ast.Set | ast.ListComp | ast.DictComp | ast.SetComp
        ) or (
            isinstance(value, ast.Call)
            and getattr(value.func, "id", "")
            in ("list", "dict", "set", "defaultdict", "deque", "Counter")
        ):
            problems.append(ast.unparse(node)[:60])
    return problems


def test_llm4_no_mutable_globals_in_llm_and_campaign_packages() -> None:
    root = pathlib.Path(llm_package.__file__).parent.parent
    for package in ("llm", "campaigns"):
        for source in (root / package).rglob("*.py"):
            assert _mutable_globals(ast.parse(source.read_text(encoding="utf-8"))) == [], source


def test_llm4_control_the_lint_detects_a_mutable_global() -> None:
    assert _mutable_globals(ast.parse("CACHE = {}\nCLIENTS = []\nx = dict()\nglobal y")) != []
    assert _mutable_globals(ast.parse("OK = (1, 2)\nNAMES = frozenset({'a'})")) == []


# ------------------------------------------------------------------ T-LLM-5/7: secretos y errores
def test_llm5_secret_canary_never_appears_in_logs_errors_runs_or_budgets(
    seeder: Seeder, admin: Engine, app: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    t = make_tenant(seeder, admin, secret_ref="vault:tenant-key", retries=0)
    svc, _ = service(
        app,
        MockProvider([MockStep("ok"), MockStep("echo_error")], required_key=CANARY),
        DictResolver({"vault:tenant-key": CANARY}),
    )
    with caplog.at_level(logging.DEBUG):
        ok = run(svc, t, "uno")
        with pytest.raises(LlmError) as info:
            run(svc, t, "dos")
    assert ok.status == "ok"
    assert (
        str(info.value) == "PROVIDER_ERROR"
        and CANARY not in repr(info.value)
        and CANARY not in "".join(info.value.args)
    )
    with admin.connect() as conn:
        dump = "".join(
            conn.execute(
                text("SELECT row_to_json(r)::text FROM llm_runs r WHERE tenant_id = :t"),
                {"t": t.id},
            ).scalars()
        )
        dump += str(
            conn.execute(
                text("SELECT row_to_json(s)::text FROM tenant_llm_settings s WHERE tenant_id = :t"),
                {"t": t.id},
            ).scalar_one()
        )
    assert CANARY not in dump and CANARY not in caplog.text
    assert "Bearer" not in caplog.text and "Authorization" not in caplog.text


def test_llm7_provider_error_echoing_headers_is_reduced_to_a_constant_code(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = make_tenant(seeder, admin, secret_ref="vault:k", retries=0)
    svc, _ = service(app, MockProvider([MockStep("echo_error")]), DictResolver({"vault:k": CANARY}))
    with pytest.raises(LlmError) as info:
        run(svc, t)
    assert info.value.code == "PROVIDER_ERROR" and "Unauthorized" not in str(info.value)
    (row,) = runs(admin, t)
    assert (row.status, row.error_code) == ("error", "PROVIDER_ERROR")


# ------------------------------------------------------------------ errores, timeouts y reintentos
def test_timeouts_are_enforced_retried_recorded_and_release_the_reservation(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = make_tenant(seeder, admin, timeout=1, retries=1)
    svc, mock = service(
        app, MockProvider([MockStep("slow", delay=1.6), MockStep("slow", delay=1.6)])
    )
    with pytest.raises(LlmError) as info:
        run(svc, t)
    assert info.value.code == "TIMEOUT" and mock.calls == 2  # un intento y un reintento
    (row,) = runs(admin, t)
    assert (row.status, row.error_code) == ("timeout", "TIMEOUT")
    b = budget_row(admin, t)
    assert (b.reserved_tokens, b.used_tokens, b.reserved_amount) == (0, 0, 0)


def test_transient_errors_are_retried_but_permanent_ones_are_not(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = make_tenant(seeder, admin, retries=2)
    svc, mock = service(
        app, MockProvider([MockStep("transient"), MockStep("transient"), MockStep("ok")])
    )
    assert run(svc, t, "a").status == "ok"
    assert runs(admin, t)[0].attempts == 3 and mock.calls == 3
    svc2, mock2 = service(app, MockProvider([MockStep("error"), MockStep("ok")]))
    with pytest.raises(LlmError):
        run(svc2, t, "b")
    assert mock2.calls == 1  # sin reintento
    assert budget_row(admin, t).reserved_tokens == 0


def test_missing_configuration_or_price_is_a_typed_error_without_a_provider_call(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    bare = seeder.tenant()
    editor = seeder.user()
    seeder.member(bare, editor, "editor")
    svc, mock = service(app)
    with pytest.raises(LlmConfigError):
        svc.run(bare, editor, agent="sim", prompt_template="sim@1", prompt="x")
    assert mock.calls == 0


# ------------------------------------------------------------------ T-LLM-6: presupuesto
def test_llm6_exhausted_budget_is_rejected_before_any_call_and_other_tenants_are_unaffected(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    a, b = make_tenant(seeder, admin, tokens=10), make_tenant(seeder, admin)
    svc, mock = service(app)
    with pytest.raises(LlmBudgetError) as info:
        run(svc, a)
    assert info.value.code == "BUDGET" and mock.calls == 0  # 0 llamadas salientes
    (row,) = runs(admin, a)
    assert (row.status, row.error_code, row.reserved_tokens) == ("budget_rejected", "BUDGET", 0)
    assert run(svc, b).status == "ok" and mock.calls == 1  # B sigue funcionando


def test_amount_limit_and_missing_budget_are_enforced_too(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    amount = make_tenant(seeder, admin, tokens=None, amount="0.000001")
    none = make_tenant(seeder, admin, budget=False)
    svc, mock = service(app)
    with pytest.raises(LlmBudgetError):
        run(svc, amount)
    with pytest.raises(LlmBudgetError) as info:
        run(svc, none)
    assert info.value.code == "BUDGET_NOT_CONFIGURED" and mock.calls == 0


def test_soft_budgets_do_not_block_but_usage_is_still_counted(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = make_tenant(seeder, admin, tokens=10)
    with admin.begin() as conn:
        conn.execute(
            text("UPDATE usage_budgets SET hard_stop = false WHERE tenant_id = :t"), {"t": t.id}
        )
    svc, mock = service(app)
    assert run(svc, t).status == "ok" and mock.calls == 1
    assert budget_row(admin, t).used_tokens > 10


def test_quota_is_never_exceeded_under_concurrency(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    """Con las llamadas en vuelo (reservas vivas) solo caben `allowed`; el resto se rechaza antes de la red."""
    reserve = 1 + 64  # prompt "x" (1 token) + max_tokens 64
    allowed = 7
    limit = allowed * reserve + 10
    t = make_tenant(seeder, admin, tokens=limit, max_tokens=64)
    # Cada llamada tarda 1 s: durante la ráfaga ninguna libera su reserva, así que el resultado es exacto.
    svc, mock = service(app, MockProvider([MockStep("slow", delay=1.0)] * 24))
    outcomes: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(24, timeout=30)

    def worker(i: int) -> None:
        barrier.wait()
        try:
            run(svc, t, "x", key=f"k-{i}")
            result = "ok"
        except LlmBudgetError:
            result = "budget"
        with lock:
            outcomes.append(result)

    with ThreadPoolExecutor(max_workers=24) as pool:
        list(pool.map(worker, range(24)))
    b = budget_row(admin, t)
    assert outcomes.count("ok") == allowed and outcomes.count("budget") == 24 - allowed
    assert mock.calls == allowed  # solo las admitidas salieron a la red
    assert b.used_tokens <= limit and b.reserved_tokens == 0
    print(f"cuota concurrente: 24 solicitudes, {allowed} admitidas, uso {b.used_tokens}/{limit}")


def test_quota_invariant_holds_when_calls_finish_quickly_and_free_capacity(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    """Si las llamadas terminan rápido liberan reserva y caben más, pero NUNCA se supera el límite."""
    limit = 7 * 65 + 10
    t = make_tenant(seeder, admin, tokens=limit, max_tokens=64)
    svc, mock = service(app, MockProvider())
    results: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(24, timeout=30)

    def worker(i: int) -> None:
        barrier.wait()
        try:
            run(svc, t, "x", key=f"q-{i}")
            outcome = "ok"
        except LlmBudgetError:
            outcome = "budget"
        with lock:
            results.append(outcome)

    with ThreadPoolExecutor(max_workers=24) as pool:
        list(pool.map(worker, range(24)))
    b = budget_row(admin, t)
    assert results.count("ok") >= 7 and mock.calls == results.count("ok")
    assert b.used_tokens <= limit and b.reserved_tokens == 0 and b.reserved_amount == 0
    assert b.used_tokens == results.count("ok") * 17  # tokens reales de cada ejecución correcta


# ------------------------------------------------------------------ idempotencia e interrupciones
def test_same_idempotency_key_executes_once_even_in_parallel(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = make_tenant(seeder, admin)
    svc, mock = service(app, MockProvider([MockStep("slow", delay=0.5)]))
    first = run(svc, t, "x", key="clave-1")
    again = run(svc, t, "x", key="clave-1")
    assert (
        (first.replay, again.replay) == (False, True)
        and again.run_id == first.run_id
        and again.text is None
    )
    assert mock.calls == 1 and len(runs(admin, t)) == 1
    barrier = threading.Barrier(6, timeout=20)
    results: list[Any] = []

    def worker() -> None:
        barrier.wait()
        try:
            results.append(run(svc, t, "y", key="clave-2"))
        except LlmInProgressError:
            results.append("en curso")

    with ThreadPoolExecutor(max_workers=6) as pool:
        for f in [pool.submit(worker) for _ in range(6)]:
            f.result()
    assert (
        len([r for r in results if r != "en curso" and not r.replay]) == 1
    )  # una sola ejecución real
    assert mock.calls == 2 and len(runs(admin, t)) == 2
    b = budget_row(admin, t)
    assert b.reserved_tokens == 0


def test_interrupted_runs_are_closed_and_their_reservation_released(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = make_tenant(seeder, admin)
    svc, _ = service(app)
    started = svc._start_once(
        t.id,
        t.editor_user,
        "sim",
        "sim@1",
        "x",
        "0" * 64,
        None,
        None,
        __import__("datetime").datetime.now(__import__("datetime").UTC),
    )
    assert (
        not hasattr(started, "replay") and budget_row(admin, t).reserved_tokens > 0
    )  # "el proceso murió" aquí
    assert svc.reconcile_interrupted(t.id, older_than_seconds=0) == 1
    (row,) = runs(admin, t)
    assert (row.status, row.error_code) == ("error", "INTERRUPTED")
    assert budget_row(admin, t).reserved_tokens == 0 and svc.reconcile_interrupted(t.id, 0) == 0


# ------------------------------------------------------------------ RLS, roles e inmutabilidad
def test_settings_budgets_and_runs_are_isolated_and_role_restricted(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    a, b = make_tenant(seeder, admin), make_tenant(seeder, admin)
    svc, _ = service(app)
    run(svc, a)
    admin_a, editor_a = Actor(a.admin_user, "admin"), Actor(a.editor_user, "editor")
    with tenant_transaction(app, a.id, admin_a) as conn:  # el admin de A ve lo suyo
        assert conn.execute(text("SELECT count(*) FROM tenant_llm_settings")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM usage_budgets")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM llm_runs")).scalar_one() == 1
    with tenant_transaction(
        app, a.id, editor_a
    ) as conn:  # el editor no lee configuración ni ejecuciones
        for table in ("tenant_llm_settings", "usage_budgets", "llm_runs"):
            assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0, table
    with tenant_transaction(app, b.id, Actor(b.admin_user, "admin")) as conn:  # B no ve nada de A
        assert conn.execute(text("SELECT count(*) FROM llm_runs")).scalar_one() == 0
        assert conn.execute(text("SELECT model FROM tenant_llm_settings")).scalar_one() == b.model
    with app.begin() as conn:  # sin contexto
        assert conn.execute(text("SELECT count(*) FROM llm_runs")).scalar_one() == 0


def test_only_admin_changes_limits_and_only_the_system_changes_counters_or_creates_runs(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = make_tenant(seeder, admin)
    admin_actor, editor_actor = Actor(t.admin_user, "admin"), Actor(t.editor_user, "editor")
    with tenant_transaction(app, t.id, admin_actor) as conn:
        assert conn.execute(text("UPDATE usage_budgets SET limit_tokens = 5000")).rowcount == 1
        assert (
            conn.execute(
                text("UPDATE tenant_llm_settings SET max_tokens = 128, updated_by = :u"),
                {"u": t.admin_user},
            ).rowcount
            == 1
        )
    with (
        pytest.raises(DBAPIError) as info,
        tenant_transaction(app, t.id, admin_actor) as conn,
    ):  # el admin NO toca contadores
        conn.execute(text("UPDATE usage_budgets SET used_tokens = 5"))
    assert "llm_err:counters_are_system_only" in str(info.value.orig)
    with tenant_transaction(
        app, t.id, editor_actor
    ) as conn:  # el editor no cambia límites (0 filas visibles)
        assert conn.execute(text("UPDATE usage_budgets SET limit_tokens = 99999999")).rowcount == 0
        assert (
            conn.execute(
                text("UPDATE tenant_llm_settings SET max_tokens = 1, updated_by = :u"),
                {"u": t.editor_user},
            ).rowcount
            == 0
        )
    with (
        pytest.raises(DBAPIError) as info,
        tenant_transaction(app, t.id, admin_actor) as conn,
    ):  # nadie crea ejecuciones desde la API
        conn.execute(
            text(
                "INSERT INTO llm_runs (tenant_id, agent, prompt_template, provider, model, input_hash) VALUES (:t, 'x', 'x@1', 'mock', 'm', :h)"
            ),
            {"t": t.id, "h": "0" * 64},
        )
    assert_rls_denied(info.value)
    with (
        pytest.raises(DBAPIError) as info,
        tenant_transaction(app, t.id, Actor.system()) as conn,
    ):  # el sistema no cambia límites
        conn.execute(text("UPDATE usage_budgets SET limit_tokens = 1"))
    assert "llm_err:limits_need_admin" in str(info.value.orig)
    with (
        pytest.raises(DBAPIError) as info,
        tenant_transaction(app, t.id, admin_actor) as conn,
    ):  # modelo fuera de la lista permitida
        conn.execute(
            text("UPDATE tenant_llm_settings SET model = 'modelo-no-listado', updated_by = :u"),
            {"u": t.admin_user},
        )
    assert "llm_err:model_not_allowed" in str(info.value.orig)


def test_finished_runs_price_book_and_history_are_immutable_and_undeletable(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = make_tenant(seeder, admin)
    svc, _ = service(app)
    run(svc, t)
    for sql in (
        "UPDATE llm_runs SET tokens_in = 0",
        "DELETE FROM llm_runs",
        "UPDATE price_book SET unit_price_in = 0 WHERE model = :m",
        "DELETE FROM price_book WHERE model = :m",
    ):
        with pytest.raises(DBAPIError) as info, admin.begin() as conn:
            conn.execute(text(sql), {"m": t.model})
        assert "llm_err:" in str(info.value.orig)
    for sql in (
        "DELETE FROM llm_runs",
        "TRUNCATE llm_runs",
        "INSERT INTO price_book (model, version, currency, unit_price_in, unit_price_out, effective_from) VALUES ('x', 1, 'USD', 0, 0, now())",
        "UPDATE price_book SET currency = 'EUR'",
    ):
        with (
            pytest.raises(DBAPIError) as info,
            tenant_transaction(app, t.id, Actor.system()) as conn,
        ):
            conn.execute(text(sql))
        assert_permission_denied(info.value)


def test_catalog_audit_covers_the_llm_tables_and_detects_unsafe_changes(admin: Engine) -> None:
    with admin.connect() as conn:
        assert audit_all(conn) == []
    for ddl, expected in (
        ("GRANT DELETE ON llm_runs TO mp_app", "llm_runs: mp_app tiene"),
        ("GRANT INSERT ON price_book TO mp_app", "price_book: mp_app tiene"),
        ("ALTER TABLE llm_runs NO FORCE ROW LEVEL SECURITY", "llm_runs: RLS no forzada"),
        (
            "ALTER TABLE usage_budgets DISABLE ROW LEVEL SECURITY",
            "usage_budgets: RLS no habilitada",
        ),
        ("CREATE POLICY mut ON llm_runs FOR DELETE USING (true)", "llm_runs: órdenes con política"),
        ("GRANT SELECT ON tenant_llm_settings TO mp_auth", "tenant_llm_settings: mp_auth tiene"),
    ):
        with rolled_back(admin) as conn:
            conn.execute(text(ddl))
            assert any(expected in v for v in audit_all(conn)), ddl
