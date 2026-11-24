"""Proveedor SIMULADO y determinista (solo pruebas y demostración; no contacta ninguna red).

La conducta se programa por instancia con `MockStep` (nunca por el texto del prompt, para que ningún
contenido pueda provocar fallos ni órdenes). Sin `script`, responde siempre bien.
"""

import hashlib
import json
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from marketpilot.llm.base import (
    IncompleteOutputError,
    LlmRequest,
    LlmResponse,
    LlmTimeoutError,
    ProviderCallError,
    RateLimitError,
    estimate_tokens,
)


@dataclass(frozen=True)
class MockStep:
    kind: Literal[
        "ok", "error", "transient", "timeout", "echo_error", "slow", "rate_limited", "incomplete",
        "invalid_json", "injected_output",
    ] = "ok"  # fmt: skip
    delay: float = 0.0
    payload: str | None = (
        None  # solo `injected_output`: salida literal (pruebas de salidas maliciosas)
    )


class MockProvider:
    def __init__(
        self, script: Sequence[MockStep] = (), *, required_key: str | None = None,
        inject_unsupported_claim: bool = True,
    ) -> None:  # fmt: skip
        self._script = list(script)
        self._required_key = required_key
        self._inject_unsupported_claim = inject_unsupported_claim
        self.calls = 0  # solo contador de pruebas: cuántas veces "salió a la red"

    def complete(
        self, request: LlmRequest, *, api_key: str | None, timeout_seconds: float
    ) -> LlmResponse:
        self.calls += 1
        step = self._script.pop(0) if self._script else MockStep()
        if step.delay:
            time.sleep(step.delay)
        if self._required_key is not None and api_key != self._required_key:
            raise ProviderCallError("AUTH")
        if step.kind == "timeout":
            raise LlmTimeoutError()
        if step.kind == "transient":
            raise ProviderCallError("UNAVAILABLE", retryable=True)
        if step.kind == "error":
            raise ProviderCallError()
        if step.kind == "rate_limited":
            raise RateLimitError(retry_after=1.0)
        if step.kind == "incomplete":
            raise IncompleteOutputError()
        if step.kind == "echo_error":  # el proveedor "devuelve" cabeceras con la clave
            raise RuntimeError(f"401 Unauthorized headers={{'Authorization': 'Bearer {api_key}'}}")
        agent = request.context.get("agent")
        agent_ctx = request.context.get("agent_context")
        if agent in ("sales", "research") and step.kind == "ok":
            from marketpilot.agents.simulated_tools import simulate  # import diferido: evita ciclos

            sim_text, calls = simulate(request)
            sized = request.prompt + json.dumps(list(request.messages or ()), default=str)
            return LlmResponse(
                text=sim_text,
                tokens_in=estimate_tokens(sized),
                tokens_out=min(request.max_tokens, estimate_tokens(sim_text) + 8 * len(calls)),
                cost_actual=None,
                tool_calls=calls,
            )
        if step.kind == "invalid_json" and agent:
            text_out = '{"schema_version": "strategy.v1", "summary": '  # JSON truncado
        elif step.kind == "injected_output" and agent:
            text_out = step.payload or "{}"
        elif agent in ("strategy", "content") and agent_ctx is not None:
            from marketpilot.agents.simulated import (
                render,
            )  # import diferido: evita ciclo de módulos

            text_out = render(
                agent, agent_ctx, inject_unsupported_claim=self._inject_unsupported_claim
            )
        else:
            text_out = (
                f"[respuesta simulada {hashlib.sha256(request.prompt.encode()).hexdigest()[:12]}]"
            )
        return LlmResponse(
            text=text_out,
            tokens_in=estimate_tokens(request.prompt),
            tokens_out=min(request.max_tokens, estimate_tokens(text_out) if agent else 16),
            cost_actual=None,
        )
