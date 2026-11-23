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
import logging
import time
import uuid
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from marketpilot.db.tenancy import Actor, tenant_transaction
from marketpilot.llm.base import (
    LlmBudgetError,
    LlmConfigError,
    LlmError,
    LlmInProgressError,
    LlmProvider,
    LlmRequest,
    LlmTimeoutError,
    ProviderCallError,
    estimate_tokens,
)
from marketpilot.llm.registry import PROVIDER_FACTORIES, ProviderFactory, build_llm_client
from marketpilot.llm.secrets import EnvSecretResolver, SecretResolver

logger = logging.getLogger("marketpilot.llm")
_COST_QUANT = Decimal("0.000001")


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
    ) -> None:
        self._engine = engine
        self._resolver = resolver or EnvSecretResolver()
        self._factories = factories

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
    ) -> RunResult:
        moment = now or datetime.now(UTC)
        input_hash = hashlib.sha256(prompt.encode()).hexdigest()
        start = self._start(
            tenant_id, user_id, agent, prompt_template, prompt, input_hash,
            idempotency_key, campaign_id, moment,
        )  # fmt: skip
        if isinstance(start, RunResult):
            return start
        run_id, cfg, price, reserved, reserved_amount = start
        api_key = self._resolver.resolve(cfg["secret_ref"]) if cfg["secret_ref"] else None
        try:
            response, attempts, latency_ms = self._call(cfg, prompt, api_key)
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
    ) -> "RunResult | tuple[uuid.UUID, dict[str, Any], Any, int, Decimal]":
        for _ in range(2):
            try:
                return self._start_once(
                    tenant_id, user_id, agent, prompt_template, prompt, input_hash,
                    idempotency_key, campaign_id, moment,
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

    def _call(self, cfg: dict[str, Any], prompt: str, api_key: str | None) -> tuple[Any, int, int]:
        client: LlmProvider = build_llm_client(cfg["provider"], self._factories)
        request = LlmRequest(prompt, int(cfg["max_tokens"]), cfg["model"], cfg["endpoint"])
        timeout = float(cfg["timeout_seconds"])
        started = time.monotonic()
        last: LlmError | None = None
        for attempts in range(1, int(cfg["max_retries"]) + 2):
            pool = ThreadPoolExecutor(max_workers=1)
            try:
                future = pool.submit(
                    client.complete, request, api_key=api_key, timeout_seconds=timeout
                )
                response = future.result(timeout=timeout)
                return response, attempts, int((time.monotonic() - started) * 1000)
            except FutureTimeout:
                last = LlmTimeoutError()
            except LlmError as exc:
                last = exc
            except Exception:
                last = ProviderCallError()
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
            if not last.retryable:
                break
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
        )
