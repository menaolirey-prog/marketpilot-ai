"""Contrato de proveedores LLM y errores tipados. Sin estado global."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


class LlmError(Exception):
    """Error de ejecución LLM. Solo `code` (constante) es seguro de registrar y devolver."""

    code = "LLM_ERROR"
    retryable = False

    def __init__(self, code: str | None = None, *, retryable: bool | None = None) -> None:
        super().__init__(code or self.code)
        if code:
            self.code = code
        if retryable is not None:
            self.retryable = retryable


class LlmTimeoutError(LlmError):
    code = "TIMEOUT"
    retryable = True


class ProviderCallError(LlmError):
    code = "PROVIDER_ERROR"


class LlmBudgetError(LlmError):
    """Presupuesto agotado o no configurado: se rechaza ANTES de llamar al proveedor."""

    code = "BUDGET"


class LlmConfigError(LlmError):
    code = "NOT_CONFIGURED"


class LlmInProgressError(LlmError):
    code = "IN_PROGRESS"


@dataclass(frozen=True)
class LlmRequest:
    prompt: str
    max_tokens: int
    model: str
    endpoint: str | None = None


@dataclass(frozen=True)
class LlmResponse:
    text: str
    tokens_in: int
    tokens_out: int
    cost_actual: Decimal | None = None  # costo REAL que informa el proveedor (si lo hace)


class LlmProvider(Protocol):
    def complete(
        self, request: LlmRequest, *, api_key: str | None, timeout_seconds: float
    ) -> LlmResponse: ...


def estimate_tokens(text: str) -> int:
    """Estimación conservadora y determinista (~4 caracteres por token)."""
    return max(1, (len(text) + 3) // 4)
