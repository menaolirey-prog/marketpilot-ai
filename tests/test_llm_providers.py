"""E6/E7: política de proveedores reales con transporte FALSO y PostgreSQL 17 real (sin red).

- Un proveedor real solo se llama si el operador lo habilitó, confirmó el nivel gratuito y hay clave.
- Cuota REAL del proveedor (global, por ventana) distinta del presupuesto interno de la empresa.
- 429 con Retry-After, backoff acotado, circuit breaker y límite de concurrencia.
- La clave nunca aparece en filas, errores ni registros.
"""
# ruff: noqa: F811

import logging
import threading
import time
from collections.abc import Mapping
from typing import Any

import pytest
from sqlalchemy import Engine, text

from marketpilot.core.config import ProviderPolicy
from marketpilot.llm.base import (
    LlmConfigError,
    LlmError,
    ProviderCallError,
    ProviderQuotaError,
    ProviderRateLimitedError,
    ProviderRequestTooLargeError,
    RateLimitError,
)
from marketpilot.llm.mock import MockProvider
from marketpilot.llm.providers import GroqProvider
from marketpilot.llm.service import LlmService

from .e22b import Seeder
from .test_llm import Tenant, admin, app, make_tenant, run, runs  # noqa: F401

pytestmark = pytest.mark.integration

KEY = "FAKE-GROQ-KEY-solo-pruebas-1234"
OK = {"choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
      "usage": {"prompt_tokens": 7, "completion_tokens": 3}}  # fmt: skip


class Transport:
    """Transporte falso: respuestas programadas; registra llamadas y concurrencia máxima."""

    def __init__(self, *outcomes: Any, delay: float = 0.0) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()

    def __call__(
        self, url: str, headers: Mapping[str, str], body: Mapping[str, Any], timeout: float
    ) -> Mapping[str, Any]:
        with self._lock:
            self.calls += 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            outcome = self.outcomes.pop(0) if self.outcomes else OK
        try:
            if self.delay:
                time.sleep(self.delay)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        finally:
            with self._lock:
                self.active -= 1


def policy(**over: Any) -> ProviderPolicy:
    base: dict[str, Any] = {"enabled": True, "free_tier_confirmed": True, "api_key_env": "GROQ_API_KEY",
                            "default_model": "openai/gpt-oss-120b", "verified_source": "prueba (ficticia)",
                            "max_backoff_seconds": 2.0}  # fmt: skip
    base.update(over)
    return ProviderPolicy(**base)


def groq_tenant(seeder: Seeder, admin: Engine, retries: int = 0) -> Tenant:
    t = make_tenant(seeder, admin, retries=retries)
    with admin.begin() as conn:
        conn.execute(
            text("UPDATE tenant_llm_settings SET provider = 'groq' WHERE tenant_id = :t"),
            {"t": t.id},
        )
        conn.execute(text("DELETE FROM llm_provider_usage"))  # tabla global: solo BD de pruebas
    return t


def svc(app: Engine, transport: Transport, pol: ProviderPolicy | None, *, key: str | None = KEY,
        sleeps: list[float] | None = None) -> LlmService:  # fmt: skip
    return LlmService(
        app,
        factories={"mock": MockProvider, "groq": lambda: GroqProvider(transport)},
        policies={"groq": pol} if pol else {},
        environ={"GROQ_API_KEY": key} if key else {},
        sleep=(sleeps.append if sleeps is not None else lambda s: None),
    )


@pytest.mark.parametrize(
    ("pol", "key", "code"),
    [
        (None, KEY, "PROVIDER_NOT_ENABLED"),
        ({"enabled": False}, KEY, "PROVIDER_NOT_ENABLED"),
        ({"free_tier_confirmed": False}, KEY, "PROVIDER_NOT_ENABLED"),  # no se asume gratuidad
        ({}, None, "MISSING_API_KEY"),
    ],
)
def test_real_provider_is_never_called_without_enabled_policy_free_tier_and_key(
    seeder: Seeder,
    admin: Engine,
    app: Engine,
    pol: dict[str, Any] | None,
    key: str | None,
    code: str,
) -> None:
    t = groq_tenant(seeder, admin)
    transport = Transport()
    s = svc(app, transport, policy(**pol) if pol is not None else None, key=key)
    with pytest.raises(LlmConfigError) as exc:
        run(s, t)
    assert exc.value.code == code and transport.calls == 0
    row = runs(admin, t)[-1]
    assert (row.status, row.error_code, row.provider) == ("error", code, "groq")


def test_enabled_provider_records_run_and_global_provider_usage(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = groq_tenant(seeder, admin)
    transport = Transport()
    s = svc(app, transport, policy(requests_per_minute=10, requests_per_day=100))
    result = run(s, t)
    assert (
        result.status == "ok"
        and transport.calls == 1
        and (result.tokens_in, result.tokens_out) == (7, 3)
    )
    with admin.connect() as conn:
        usage = {
            r.window_kind: r.requests
            for r in conn.execute(text("SELECT * FROM llm_provider_usage WHERE provider = 'groq'"))
        }
    assert usage == {"minute": 1, "day": 1}
    status = {p["provider"]: p for p in s.provider_status()}
    assert status["groq"]["usable"] and status["groq"]["key_present"] is True
    assert KEY not in repr(status)  # nunca se devuelve la clave


def test_provider_quota_is_enforced_before_calling_and_is_separate_from_the_tenant_budget(
    seeder: Seeder,
    admin: Engine,
    app: Engine,
) -> None:
    t1, t2 = groq_tenant(seeder, admin), make_tenant(seeder, admin)
    with admin.begin() as conn:
        conn.execute(
            text("UPDATE tenant_llm_settings SET provider = 'groq' WHERE tenant_id = :t"),
            {"t": t2.id},
        )
    transport = Transport()
    s = svc(app, transport, policy(requests_per_minute=1))
    assert run(s, t1).status == "ok"
    with pytest.raises(ProviderRateLimitedError) as limited:
        run(s, t2)  # la cuota del proveedor es de la clave del operador: compartida entre empresas
    assert 0 < (limited.value.retry_after or 0) <= 61
    assert transport.calls == 1
    assert runs(admin, t2)[-1].error_code == "PROVIDER_RATE_LIMITED"  # ventana por minuto: temporal
    with admin.connect() as conn:
        budget = conn.execute(
            text("SELECT reserved_tokens FROM usage_budgets WHERE tenant_id = :t"), {"t": t2.id}
        ).scalar_one()
    assert budget == 0  # la reserva interna se liberó


def test_tokens_per_window_limit(seeder: Seeder, admin: Engine, app: Engine) -> None:
    t = groq_tenant(seeder, admin)
    transport = Transport()
    with pytest.raises(ProviderRequestTooLargeError):
        run(
            svc(app, transport, policy(tokens_per_minute=10)), t
        )  # la reserva (prompt + max_tokens) no cabe ni reduciendo la salida: no es una cuota temporal
    assert transport.calls == 0


def test_rate_limit_retries_honour_retry_after_with_a_cap(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = groq_tenant(seeder, admin, retries=2)
    sleeps: list[float] = []
    transport = Transport(RateLimitError(retry_after=1.5), OK)
    result = run(svc(app, transport, policy(max_backoff_seconds=2.0), sleeps=sleeps), t)
    assert (
        result.status == "ok" and transport.calls == 2 and sleeps == [1.5]
    )  # Retry-After respetado
    assert runs(admin, t)[-1].attempts == 2
    # Retry-After mayor que la espera permitida: NUNCA se vuelve a llamar antes; se devuelve el error
    # con su retry_after para que la campaña programe la reanudación (sin bloquear la solicitud).
    sleeps.clear()
    transport = Transport(RateLimitError(retry_after=1.5), RateLimitError(retry_after=30.0), OK)
    with pytest.raises(RateLimitError) as exc:
        run(svc(app, transport, policy(max_backoff_seconds=2.0), sleeps=sleeps), t)
    assert transport.calls == 2 and sleeps == [1.5] and exc.value.retry_after == 30.0


def test_server_errors_use_exponential_backoff_and_non_retryable_errors_stop(
    seeder: Seeder,
    admin: Engine,
    app: Engine,
) -> None:
    t = groq_tenant(seeder, admin, retries=2)
    sleeps: list[float] = []
    unavailable = ProviderCallError("UNAVAILABLE", retryable=True)
    assert (
        run(svc(app, Transport(unavailable, unavailable, OK), policy(), sleeps=sleeps), t).status
        == "ok"
    )
    assert sleeps == [0.5, 1.0]
    auth = Transport(ProviderCallError("AUTH"))
    with pytest.raises(LlmError) as exc:
        run(svc(app, auth, policy()), t)
    assert exc.value.code == "AUTH" and auth.calls == 1  # 401: sin reintentos


def test_circuit_breaker_opens_after_consecutive_failures(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = groq_tenant(seeder, admin)
    failing = ProviderCallError("UNAVAILABLE", retryable=True)
    transport = Transport(failing, failing, failing)
    s = svc(app, transport, policy(circuit_failures=2, circuit_cooldown_seconds=60))
    for _ in range(2):
        with pytest.raises(LlmError):
            run(s, t)
    with pytest.raises(LlmError) as exc:
        run(s, t)
    assert exc.value.code == "CIRCUIT_OPEN" and transport.calls == 2
    status = {p["provider"]: p for p in s.provider_status()}
    assert status["groq"]["circuit_open"] is True


def test_concurrency_limit_per_provider(seeder: Seeder, admin: Engine, app: Engine) -> None:
    t = groq_tenant(seeder, admin)
    transport = Transport(delay=0.15)
    s = svc(app, transport, policy(max_concurrency=1))
    threads = [threading.Thread(target=run, args=(s, t)) for _ in range(3)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert transport.calls == 3 and transport.max_active == 1


def test_key_never_appears_in_rows_errors_or_logs(
    seeder: Seeder,
    admin: Engine,
    app: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    t = groq_tenant(seeder, admin)
    leak = RuntimeError(f"401 headers={{'Authorization': 'Bearer {KEY}'}}")
    caplog.set_level(logging.DEBUG)
    with pytest.raises(LlmError) as exc:
        run(svc(app, Transport(leak), policy()), t)
    assert KEY not in str(exc.value) and KEY not in repr(exc.value.args)
    assert KEY not in caplog.text
    with admin.connect() as conn:
        dump = str(
            conn.execute(text("SELECT * FROM llm_runs WHERE tenant_id = :t"), {"t": t.id}).all()
        )
    assert KEY not in dump


class Recording(Transport):
    def __init__(self, *outcomes: Any) -> None:
        super().__init__(*outcomes)
        self.bodies: list[Mapping[str, Any]] = []

    def __call__(
        self, url: str, headers: Mapping[str, str], body: Mapping[str, Any], timeout: float
    ) -> Mapping[str, Any]:
        self.bodies.append(body)
        return super().__call__(url, headers, body, timeout)


def _max_output(admin: Engine, t: Tenant, value: int) -> None:
    with admin.begin() as conn:
        conn.execute(
            text("UPDATE tenant_llm_settings SET max_tokens = :m WHERE tenant_id = :t"),
            {"m": value, "t": t.id},
        )


def test_a_request_that_does_not_fit_the_minute_window_gets_a_smaller_output_cap(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    """Caso real de CIIA2: 4 102 tokens de entrada + 3 991 de salida = 8 093 > 8 000 por minuto.
    Antes se rechazaba siempre como «cuota»; ahora la salida se ajusta a 3 898 y la llamada cabe."""
    t = groq_tenant(seeder, admin)
    _max_output(admin, t, 3991)
    transport = Recording()
    prompt = "x" * (4102 * 4 - 3)  # estimate_tokens -> 4102
    result = run(svc(app, transport, policy(tokens_per_minute=8000)), t, prompt=prompt)
    assert result.status == "ok" and transport.bodies[0]["max_completion_tokens"] == 8000 - 4102
    assert runs(admin, t)[-1].reserved_tokens in (0, 8000)  # reserva dentro del límite


def test_a_request_too_large_even_with_the_minimum_output_is_refused_without_calling(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = groq_tenant(seeder, admin)
    _max_output(admin, t, 3991)
    transport = Recording()
    with pytest.raises(ProviderRequestTooLargeError):
        run(svc(app, transport, policy(tokens_per_minute=8000)), t, prompt="x" * (6000 * 4))
    assert transport.calls == 0  # nunca se llama: esperar no lo arreglaría


def test_the_daily_window_is_reported_as_exhausted_until_midnight(
    seeder: Seeder, admin: Engine, app: Engine
) -> None:
    t = groq_tenant(seeder, admin)
    s = svc(app, Transport(), policy(requests_per_day=1))
    assert run(s, t).status == "ok"
    with pytest.raises(ProviderQuotaError) as exc:
        run(s, t)
    assert exc.value.code == "PROVIDER_QUOTA" and exc.value.window == "day"
    assert 60 < (exc.value.retry_after or 0) <= 86_460
