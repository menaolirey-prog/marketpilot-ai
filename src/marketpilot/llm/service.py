"""Servicio de ejecución LLM por tenant: configuración aislada, cuota atómica, registro completo.

Garantías (plan E3 / ARQUITECTURA §11-12):
- La configuración sale de `tenant_llm_settings` del tenant en cada llamada (sin cachés globales).
- Una fila en `llm_runs` se crea ANTES de la llamada (estado `iniciado`) en la misma transacción que
  reserva la cuota; se completa DESPUÉS. Si el proceso muere, la fila queda `iniciado` y
  `reconcile_interrupted` la cierra y libera la reserva.
- Cuota: reserva con un UPDATE condicional (atómico por fila): bajo concurrencia nunca se excede.
  Con presupuesto agotado/no configurado se rechaza ANTES de salir a la red.
- Idempotencia: misma `idempotency_key` => una sola ejecución (y una sola reserva).
- Privacidad: no se guarda ni se registra el prompt ni la respuesta (solo SHA-256 del prompt, tokens y costos).
  Las excepciones del proveedor se reducen a un código constante: nunca se propaga su mensaje.
- Costo estimado (tokens x tarifa de price_book) y costo REAL (informado por el proveedor) van separados.
"""

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from marketpilot.core.config import ProviderPolicy
from marketpilot.db.tenancy import Actor, tenant_transaction
from marketpilot.llm.base import (
    CircuitOpenError,
    LlmBudgetError,
    LlmConfigError,
    LlmError,
    LlmInProgressError,
    LlmProvider,
    LlmRequest,
    LlmTimeoutError,
    ProviderCallError,
    ProviderQuotaError,
    ProviderRateLimitedError,
    ProviderRequestTooLargeError,
    ToolCallRequest,
    estimate_tokens,
)
from marketpilot.llm.redact import redact_contacts
from marketpilot.llm.registry import (
    PROVIDER_FACTORIES,
    REAL_PROVIDERS,
    ProviderFactory,
    build_llm_client,
)
from marketpilot.llm.secrets import EnvSecretResolver, SecretResolver

logger = logging.getLogger("marketpilot.llm")
_COST_QUANT = Decimal("0.000001")
# Minimum output kept when fitting a request into the per-minute limit (largest observed outputs: ~2 600).
MIN_FIT_OUTPUT = 3000


@dataclass(frozen=True)
class RunResult:
    run_id: uuid.UUID
    status: str
    text: str | None  # solo en memoria del llamador: nunca se persiste ni se registra
    tokens_in: int
    tokens_out: int
    cost_estimate: Decimal
    cost_actual: Decimal | None
    replay: bool = False
    tool_calls: tuple[ToolCallRequest, ...] = ()


def period_of(now: datetime) -> str:
    return now.astimezone(UTC).strftime("%Y-%m")


def _money(value: Decimal) -> Decimal:
    return value.quantize(_COST_QUANT, rounding=ROUND_HALF_UP)


class LlmService:
    def __init__(
        self,
        engine: Engine,
        *,
        resolver: SecretResolver | None = None,
        factories: Mapping[str, ProviderFactory] = PROVIDER_FACTORIES,
        policies: Mapping[str, ProviderPolicy] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._engine = engine
        self._resolver = resolver or EnvSecretResolver()
        self._factories = factories
        self._policies: Mapping[str, ProviderPolicy] = dict(policies or {})
        self._sleep = sleep
        self._environ = environ if environ is not None else os.environ
        # Estado POR INSTANCIA (no global): semáforos de concurrencia y circuit breaker por proveedor.
        self._lock = threading.Lock()
        self._semaphores: dict[str, threading.BoundedSemaphore] = {}
        self._failures: dict[str, int] = {}
        self._open_until: dict[str, float] = {}

    # ------------------------------------------------------------------ proveedores reales
    def provider_status(self) -> list[dict[str, Any]]:
        """Estado verificable de cada proveedor (sin revelar claves: solo si existe la variable)."""
        out: list[dict[str, Any]] = [{"provider": "mock", "kind": "simulado", "usable": True}]
        for name in sorted(REAL_PROVIDERS):
            policy = self._policies.get(name)
            limits: dict[str, Any] = {}
            if policy:
                limits = {
                    k: getattr(policy, k)
                    for k in (
                        "requests_per_minute",
                        "requests_per_day",
                        "tokens_per_minute",
                        "tokens_per_day",
                        "max_concurrency",
                    )
                }
            out.append(
                {
                    "provider": name,
                    "kind": "real",
                    "enabled": bool(policy and policy.enabled),
                    "free_tier_confirmed": bool(policy and policy.free_tier_confirmed),
                    "key_present": bool(policy and self._environ.get(policy.api_key_env)),
                    "default_model": policy.default_model if policy else None,
                    "verified_source": policy.verified_source if policy else None,
                    "limits": limits,
                    "circuit_open": self._open_until.get(name, 0) > time.monotonic(),
                    "usable": self._usable(name),
                }
            )
        return out

    def _usable(self, provider: str) -> bool:
        policy = self._policies.get(provider)
        return bool(
            policy
            and policy.enabled
            and policy.free_tier_confirmed
            and self._environ.get(policy.api_key_env)
        )

    def _api_key_for(self, cfg: dict[str, Any]) -> str | None:
        provider = cfg["provider"]
        if provider not in REAL_PROVIDERS:
            return self._resolver.resolve(cfg["secret_ref"]) if cfg["secret_ref"] else None
        policy = self._policies.get(provider)
        if policy is None or not policy.enabled or not policy.free_tier_confirmed:
            raise LlmConfigError("PROVIDER_NOT_ENABLED")
        key = self._environ.get(policy.api_key_env)
        if not key:
            raise LlmConfigError("MISSING_API_KEY")
        return key

    def _semaphore(self, provider: str) -> threading.BoundedSemaphore:
        with self._lock:
            if provider not in self._semaphores:
                policy = self._policies.get(provider)
                self._semaphores[provider] = threading.BoundedSemaphore(
                    policy.max_concurrency if policy else 4
                )
            return self._semaphores[provider]

    def _circuit_check(self, provider: str) -> None:
        with self._lock:
            if self._open_until.get(provider, 0) > time.monotonic():
                raise CircuitOpenError()

    def _circuit_record(self, provider: str, ok: bool) -> None:
        policy = self._policies.get(provider)
        if policy is None:
            return
        with self._lock:
            if ok:
                self._failures[provider] = 0
                return
            self._failures[provider] = self._failures.get(provider, 0) + 1
            if self._failures[provider] >= policy.circuit_failures:
                self._open_until[provider] = time.monotonic() + policy.circuit_cooldown_seconds
                self._failures[provider] = 0

    def _fit_output(self, provider: str, input_tokens: int, max_output: int) -> int:
        """A request must fit the provider's REAL per-minute token limit by itself. If input plus the
        configured output does not fit, the output cap is lowered for THIS request (never raised and
        never below MIN_FIT_OUTPUT, above the largest outputs observed); if it still does not fit, the
        request is refused as too large instead of being reported as a temporary quota."""
        policy = self._policies.get(provider)
        limit = (
            policy.tokens_per_minute if policy is not None and provider in REAL_PROVIDERS else None
        )
        if limit is None or input_tokens + max_output <= limit:
            return max_output
        room = limit - input_tokens
        if room < min(MIN_FIT_OUTPUT, max_output):
            raise ProviderRequestTooLargeError()
        logger.info("salida ajustada a %s tokens para caber en %s tokens/min", room, limit)
        return room

    def _reserve_provider_quota(self, provider: str, tokens: int, moment: datetime) -> None:
        """Cuota REAL del proveedor (límites del operador): contadores globales por ventana, atómicos."""
        policy = self._policies.get(provider)
        if policy is None:
            return
        windows = (
            (
                "minute",
                moment.replace(second=0, microsecond=0),
                policy.requests_per_minute,
                policy.tokens_per_minute,
            ),
            (
                "day",
                moment.replace(hour=0, minute=0, second=0, microsecond=0),
                policy.requests_per_day,
                policy.tokens_per_day,
            ),
        )
        with self._engine.begin() as conn:
            for kind, start, max_requests, max_tokens in windows:
                if max_requests is None and max_tokens is None:
                    continue
                if max_tokens is not None and tokens > max_tokens:
                    raise ProviderRequestTooLargeError()  # esperar no sirve: nunca cabe en la ventana
                granted = conn.execute(
                    text(
                        "INSERT INTO llm_provider_usage (provider, window_kind, window_start, requests, tokens) "
                        "VALUES (:p, :k, :s, 1, :t) ON CONFLICT (provider, window_kind, window_start) DO UPDATE SET "
                        "requests = llm_provider_usage.requests + 1, tokens = llm_provider_usage.tokens + :t "
                        "WHERE (CAST(:mr AS integer) IS NULL OR llm_provider_usage.requests + 1 <= :mr) "
                        "AND (CAST(:mt AS bigint) IS NULL OR llm_provider_usage.tokens + :t <= :mt) RETURNING requests"
                    ),
                    {
                        "p": provider,
                        "k": kind,
                        "s": start,
                        "t": tokens,
                        "mr": max_requests,
                        "mt": max_tokens,
                    },
                ).one_or_none()
                if granted is None:  # la transacción revierte cualquier incremento parcial
                    if kind == "minute":
                        reopen = start + timedelta(minutes=1)
                        raise ProviderRateLimitedError((reopen - moment).total_seconds() + 1)
                    reopen = start + timedelta(days=1)
                    raise ProviderQuotaError((reopen - moment).total_seconds() + 60)

    # ------------------------------------------------------------------ API principal
    def run(
        self,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        *,
        agent: str,
        prompt_template: str,
        prompt: str,
        idempotency_key: str | None = None,
        campaign_id: uuid.UUID | None = None,
        now: datetime | None = None,
        system: str | None = None,
        json_schema: Mapping[str, Any] | None = None,
        schema_name: str = "output",
        context: Mapping[str, Any] | None = None,
        messages: Sequence[Mapping[str, Any]] | None = None,
        tools: Sequence[Mapping[str, Any]] | None = None,
        tool_choice: str = "auto",
        max_tokens: int | None = None,
        max_calls: int | None = None,
    ) -> RunResult:
        """`max_tokens`: per-agent output cap; the effective cap is min(tenant setting, this value).
        `max_calls`: hard cap on requests to the provider for this run (1 = no retries at all)."""
        moment = now or datetime.now(UTC)
        # Salida única hacia los proveedores: ningún correo ni teléfono viaja en lo enviado.
        prompt = redact_contacts(prompt)
        system = redact_contacts(system) if system else system
        if messages:
            messages = [
                {**m, "content": redact_contacts(m["content"])}
                if isinstance(m.get("content"), str)
                else m
                for m in messages
            ]
        chat_text = (
            json.dumps([list(messages or ()), list(tools or ())], default=str)
            if messages or tools
            else None
        )
        input_hash = hashlib.sha256(
            ((system or "") + "\n" + prompt + "\n" + (chat_text or "")).encode()
        ).hexdigest()
        # La reserva (presupuesto del tenant y cuota por minuto del proveedor) se estima sobre TODO lo que
        # se envía: prompt de sistema, prompt, conversación, herramientas y esquema JSON.
        schema_text = json.dumps(json_schema) if json_schema else None
        sized = "\n".join(p for p in (system, prompt, schema_text, chat_text) if p)
        start = self._start(
            tenant_id, user_id, agent, prompt_template, sized, input_hash,
            idempotency_key, campaign_id, moment, max_tokens,
        )  # fmt: skip
        if isinstance(start, RunResult):
            return start
        run_id, cfg, price, reserved, reserved_amount = start
        if max_calls is not None and max_calls >= 1:
            cfg["max_retries"] = min(int(cfg["max_retries"]), max_calls - 1)
        extra = {
            "system": system,
            "json_schema": json_schema,
            "schema_name": schema_name,
            "context": dict(context or {}),
            "messages": tuple(messages) if messages is not None else None,
            "tools": tuple(tools) if tools is not None else None,
            "tool_choice": tool_choice,
        }
        try:
            api_key = self._api_key_for(cfg)
            self._circuit_check(cfg["provider"])
            if cfg["provider"] in REAL_PROVIDERS:
                self._reserve_provider_quota(cfg["provider"], reserved, moment)
            response, attempts, latency_ms = self._call(cfg, prompt, api_key, extra)
        except LlmError as exc:
            self._fail(tenant_id, run_id, exc.code, reserved, reserved_amount, moment, price)
            raise
        return self._finish(
            tenant_id,
            run_id,
            cfg,
            price,
            response,
            attempts,
            latency_ms,
            reserved,
            reserved_amount,
            moment,
        )

    def reconcile_interrupted(self, tenant_id: uuid.UUID, older_than_seconds: float = 300.0) -> int:
        """Cierra ejecuciones que quedaron `iniciado` (proceso caído) y libera su reserva de cuota."""
        cutoff = datetime.now(UTC) - timedelta(seconds=older_than_seconds)
        closed = 0
        with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
            rows = conn.execute(
                text(
                    "SELECT id, reserved_tokens, reserved_amount, created_at FROM llm_runs "
                    "WHERE status = 'iniciado' AND created_at < :c FOR UPDATE"
                ),
                {"c": cutoff},
            ).all()
            for row in rows:
                self._release(
                    conn, row.reserved_tokens, row.reserved_amount, period_of(row.created_at)
                )
                conn.execute(
                    text(
                        "UPDATE llm_runs SET status = 'error', error_code = 'INTERRUPTED', "
                        "finished_at = now() WHERE id = :i"
                    ),
                    {"i": row.id},
                )
                closed += 1
        return closed

    # ------------------------------------------------------------------ pasos
    def _start(
        self,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        agent: str,
        prompt_template: str,
        prompt: str,
        input_hash: str,
        idempotency_key: str | None,
        campaign_id: uuid.UUID | None,
        moment: datetime,
        max_tokens_cap: int | None = None,
    ) -> "RunResult | tuple[uuid.UUID, dict[str, Any], Any, int, Decimal]":
        for _ in range(2):
            try:
                return self._start_once(
                    tenant_id, user_id, agent, prompt_template, prompt, input_hash,
                    idempotency_key, campaign_id, moment, max_tokens_cap,
                )  # fmt: skip
            except IntegrityError:
                # Otra ejecución con la misma clave ganó la carrera: se repite y se verá su fila.
                continue
        raise LlmInProgressError()

    def _start_once(
        self,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        agent: str,
        prompt_template: str,
        prompt: str,
        input_hash: str,
        idempotency_key: str | None,
        campaign_id: uuid.UUID | None,
        moment: datetime,
        max_tokens_cap: int | None = None,
    ) -> "RunResult | tuple[uuid.UUID, dict[str, Any], Any, int, Decimal]":
        rejected: str | None = None
        with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
            if idempotency_key is not None:
                existing = conn.execute(
                    text(
                        "SELECT id, status, tokens_in, tokens_out, cost_estimate, cost_actual FROM llm_runs "
                        "WHERE idempotency_key = :k"
                    ),
                    {"k": idempotency_key},
                ).one_or_none()
                if existing is not None:
                    if existing.status == "iniciado":
                        raise LlmInProgressError()
                    return RunResult(
                        existing.id, existing.status, None, existing.tokens_in, existing.tokens_out,
                        existing.cost_estimate, existing.cost_actual, replay=True,
                    )  # fmt: skip
            cfg_row = conn.execute(
                text(
                    "SELECT provider, model, endpoint, secret_ref, max_tokens, timeout_seconds, max_retries "
                    "FROM tenant_llm_settings"
                )
            ).one_or_none()
            if cfg_row is None:
                raise LlmConfigError("NOT_CONFIGURED")
            cfg = cfg_row._asdict()
            if max_tokens_cap is not None and max_tokens_cap > 0:
                # The agent may only LOWER the tenant's limit (smaller quota reservations).
                cfg["max_tokens"] = min(int(cfg["max_tokens"]), int(max_tokens_cap))
            cfg["max_tokens"] = self._fit_output(
                cfg["provider"], estimate_tokens(prompt), int(cfg["max_tokens"])
            )
            price = conn.execute(
                text(
                    "SELECT version, currency, unit_price_in, unit_price_out FROM price_book "
                    "WHERE model = :m AND effective_from <= :t ORDER BY version DESC LIMIT 1"
                ),
                {"m": cfg["model"], "t": moment},
            ).one_or_none()
            if price is None:
                raise LlmConfigError("NO_PRICE")
            reserve = estimate_tokens(prompt) + int(cfg["max_tokens"])
            reserve_amount = _money(
                Decimal(reserve) / 1000 * max(price.unit_price_in, price.unit_price_out)
            )
            run_id = uuid.uuid4()
            conn.execute(
                text(
                    "INSERT INTO llm_runs (id, tenant_id, campaign_id, agent, prompt_template, provider, model, "
                    "idempotency_key, input_hash, reserved_tokens, reserved_amount, price_book_version, currency, "
                    "created_by, created_at) VALUES (:id, :t, :c, :agent, :tpl, :prov, :model, :key, :hash, :r, :ra, "
                    ":ver, :cur, :u, :now)"
                ),
                {
                    "id": run_id, "t": tenant_id, "c": campaign_id, "agent": agent, "tpl": prompt_template,
                    "prov": cfg["provider"], "model": cfg["model"], "key": idempotency_key, "hash": input_hash,
                    "r": reserve, "ra": reserve_amount, "ver": price.version, "cur": price.currency, "u": user_id,
                    "now": moment,
                },
            )  # fmt: skip
            granted = conn.execute(
                text(
                    "UPDATE usage_budgets SET reserved_tokens = reserved_tokens + :r, "
                    "reserved_amount = reserved_amount + :ra "
                    "WHERE period = :p AND (hard_stop = false OR ("
                    "(limit_tokens IS NULL OR used_tokens + reserved_tokens + :r <= limit_tokens) AND "
                    "(limit_amount IS NULL OR used_amount + reserved_amount + :ra <= limit_amount)))"
                ),
                {"r": reserve, "ra": reserve_amount, "p": period_of(moment)},
            ).rowcount
            if granted != 1:
                configured = conn.execute(
                    text("SELECT 1 FROM usage_budgets WHERE period = :p"), {"p": period_of(moment)}
                ).scalar_one_or_none()
                rejected = "BUDGET" if configured else "BUDGET_NOT_CONFIGURED"
                conn.execute(
                    text(
                        "UPDATE llm_runs SET status = 'budget_rejected', error_code = :e, reserved_tokens = 0, "
                        "reserved_amount = 0, finished_at = now() WHERE id = :i"
                    ),
                    {"e": rejected, "i": run_id},
                )
        if rejected:
            logger.info("llm_run %s rechazada: %s", run_id, rejected)
            raise LlmBudgetError(rejected)
        return run_id, cfg, price, reserve, reserve_amount

    def _call(
        self,
        cfg: dict[str, Any],
        prompt: str,
        api_key: str | None,
        extra: Mapping[str, Any] | None = None,
    ) -> tuple[Any, int, int]:
        client: LlmProvider = build_llm_client(cfg["provider"], self._factories)
        request = LlmRequest(
            prompt, int(cfg["max_tokens"]), cfg["model"], cfg["endpoint"], **dict(extra or {})
        )
        provider = cfg["provider"]
        policy = self._policies.get(provider)
        max_backoff = policy.max_backoff_seconds if policy else 0.0
        semaphore = self._semaphore(provider)
        timeout = float(cfg["timeout_seconds"])
        started = time.monotonic()
        last: LlmError | None = None
        for attempts in range(1, int(cfg["max_retries"]) + 2):
            pool = ThreadPoolExecutor(max_workers=1)
            try:
                with semaphore:  # control de concurrencia por proveedor
                    future = pool.submit(
                        client.complete, request, api_key=api_key, timeout_seconds=timeout
                    )
                    response = future.result(timeout=timeout)
                self._circuit_record(provider, True)
                return response, attempts, int((time.monotonic() - started) * 1000)
            except FutureTimeout:
                last = LlmTimeoutError()
            except LlmError as exc:
                last = exc
            except Exception:
                last = ProviderCallError()
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
            if last.retryable:
                self._circuit_record(provider, False)
            if not last.retryable:
                break
            # Backoff exponencial acotado; respeta Retry-After del proveedor si viene (también acotado).
            wait = getattr(last, "retry_after", None)
            if wait is not None and wait > max_backoff:
                break  # never call again before the provider's Retry-After: the caller reschedules
            delay = min(max_backoff, wait if wait is not None else 0.5 * (2 ** (attempts - 1)))
            if delay > 0 and attempts < int(cfg["max_retries"]) + 1:
                self._sleep(delay)
        final = last if last is not None else ProviderCallError()
        final.args = (final.code,)  # sin texto original
        raise final

    def _release(self, conn: Connection, tokens: int, amount: Decimal, period: str) -> None:
        conn.execute(
            text(
                "UPDATE usage_budgets SET reserved_tokens = GREATEST(reserved_tokens - :r, 0), "
                "reserved_amount = GREATEST(reserved_amount - :ra, 0) WHERE period = :p"
            ),
            {"r": tokens, "ra": amount, "p": period},
        )

    def _fail(
        self, tenant_id: uuid.UUID, run_id: uuid.UUID, code: str, reserved: int,
        reserved_amount: Decimal, moment: datetime, price: Any,
    ) -> None:  # fmt: skip
        with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
            self._release(conn, reserved, reserved_amount, period_of(moment))
            conn.execute(
                text(
                    "UPDATE llm_runs SET status = :s, error_code = :e, reserved_tokens = 0, reserved_amount = 0, "
                    "finished_at = now() WHERE id = :i"
                ),
                {"s": "timeout" if code == "TIMEOUT" else "error", "e": code, "i": run_id},
            )
        logger.info("llm_run %s fallida: %s", run_id, code)

    def _finish(
        self, tenant_id: uuid.UUID, run_id: uuid.UUID, cfg: dict[str, Any], price: Any, response: Any,
        attempts: int, latency_ms: int, reserved: int, reserved_amount: Decimal, moment: datetime,
    ) -> RunResult:  # fmt: skip
        cost = _money(
            (
                Decimal(response.tokens_in) * price.unit_price_in
                + Decimal(response.tokens_out) * price.unit_price_out
            )
            / 1000
        )
        with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
            conn.execute(
                text(
                    "UPDATE usage_budgets SET reserved_tokens = GREATEST(reserved_tokens - :r, 0), "
                    "reserved_amount = GREATEST(reserved_amount - :ra, 0), used_tokens = used_tokens + :u, "
                    "used_amount = used_amount + :c WHERE period = :p"
                ),
                {"r": reserved, "ra": reserved_amount, "u": response.tokens_in + response.tokens_out, "c": cost, "p": period_of(moment)},
            )  # fmt: skip
            conn.execute(
                text(
                    "UPDATE llm_runs SET status = 'ok', tokens_in = :ti, tokens_out = :to, cost_estimate = :c, "
                    "cost_actual = :ca, latency_ms = :l, attempts = :a, reserved_tokens = 0, reserved_amount = 0, "
                    "finished_at = now() WHERE id = :i"
                ),
                {"ti": response.tokens_in, "to": response.tokens_out, "c": cost, "ca": response.cost_actual, "l": latency_ms, "a": attempts, "i": run_id},
            )  # fmt: skip
        logger.info("llm_run %s ok tokens=%d", run_id, response.tokens_in + response.tokens_out)
        return RunResult(
            run_id,
            "ok",
            response.text,
            response.tokens_in,
            response.tokens_out,
            cost,
            response.cost_actual,
            tool_calls=tuple(getattr(response, "tool_calls", ()) or ()),
        )
