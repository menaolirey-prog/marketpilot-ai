"""Proveedor SIMULADO y determinista (solo pruebas y demostración; no contacta ninguna red).

La conducta se programa por instancia con `MockStep` (nunca por el texto del prompt, para que ningún
contenido pueda provocar fallos ni órdenes). Sin `script`, responde siempre bien.
"""

import hashlib
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from marketpilot.llm.base import (
    LlmRequest,
    LlmResponse,
    LlmTimeoutError,
    ProviderCallError,
    estimate_tokens,
)


@dataclass(frozen=True)
class MockStep:
    kind: Literal["ok", "error", "transient", "timeout", "echo_error", "slow"] = "ok"
    delay: float = 0.0


class MockProvider:
    def __init__(self, script: Sequence[MockStep] = (), *, required_key: str | None = None) -> None:
        self._script = list(script)
        self._required_key = required_key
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
        if step.kind == "echo_error":  # el proveedor "devuelve" cabeceras con la clave
            raise RuntimeError(f"401 Unauthorized headers={{'Authorization': 'Bearer {api_key}'}}")
        digest = hashlib.sha256(request.prompt.encode()).hexdigest()
        return LlmResponse(
            text=f"[respuesta simulada {digest[:12]}]",
            tokens_in=estimate_tokens(request.prompt),
            tokens_out=min(request.max_tokens, 16),
            cost_actual=None,
        )
