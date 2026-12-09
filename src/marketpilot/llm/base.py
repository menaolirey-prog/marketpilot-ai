"""Contrato de proveedores LLM y errores tipados. Sin estado global."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol


class LlmError(Exception):
    """Error de ejecución LLM. Solo `code` (constante) y `http_status` (entero) son seguros de registrar
    y devolver: nunca se guarda el cuerpo, las cabeceras, el prompt ni la clave."""

    code = "LLM_ERROR"
    retryable = False
    http_status: int | None = None  # código HTTP exacto del proveedor (p. ej. 503), si lo hubo
    # Código tipificado del proveedor, SOLO de la lista permitida de `llm.http` o una etiqueta fija.
    provider_code: str | None = None
    # Metadatos HTTP seguros (listas permitidas / booleanos) de `llm.http.http_metadata`.
    http_meta: Mapping[str, Any] | None = None

    def __init__(
        self,
        code: str | None = None,
        *,
        retryable: bool | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(code or self.code)
        if code:
            self.code = code
        if retryable is not None:
            self.retryable = retryable
        if http_status is not None:
            self.http_status = http_status


class LlmTimeoutError(LlmError):
    code = "TIMEOUT"
    retryable = True


class ProviderCallError(LlmError):
    code = "PROVIDER_ERROR"


class RateLimitError(LlmError):
    """HTTP 429 del proveedor (límite de SU nivel), distinto del presupuesto interno."""

    code = "RATE_LIMITED"
    retryable = True

    def __init__(self, retry_after: float | None = None) -> None:
        super().__init__()
        self.retry_after = retry_after


class ProviderQuotaError(LlmError):
    """Cuota DIARIA del proveedor (RPD/TPD, límites del operador) agotada: no se llama.
    `retry_after`: segundos hasta que se reabre la ventana (medianoche UTC)."""

    code = "PROVIDER_QUOTA"

    def __init__(self, retry_after: float | None = None, window: str = "day") -> None:
        super().__init__()
        self.retry_after = retry_after
        self.window = window


class ProviderRateLimitedError(ProviderQuotaError):
    """Ventana POR MINUTO del proveedor (RPM/TPM) llena: es TEMPORAL, se reabre en `retry_after` s."""

    code = "PROVIDER_RATE_LIMITED"

    def __init__(self, retry_after: float | None = None) -> None:
        super().__init__(retry_after, "minute")


class ProviderRequestTooLargeError(LlmError):
    """La solicitud por sí sola supera el límite de tokens por minuto del proveedor, incluso con la
    salida reducida al mínimo útil: esperar no sirve (no se programa reintento)."""

    code = "PROVIDER_REQUEST_TOO_LARGE"


class CircuitOpenError(LlmError):
    code = "CIRCUIT_OPEN"


class InvalidOutputError(LlmError):
    """La respuesta no es JSON válido o no cumple el esquema/reglas del agente."""

    code = "INVALID_OUTPUT"


class IncompleteOutputError(LlmError):
    """La respuesta quedó truncada (límite de tokens) o vacía."""

    code = "INCOMPLETE_OUTPUT"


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
    system: str | None = None
    # Esquema JSON de la salida (salida estructurada). None = texto libre.
    json_schema: Mapping[str, Any] | None = None
    schema_name: str = "output"
    temperature: float = 0.2
    # Datos estructurados del agente. Los proveedores reales NO los envían (ya van en el prompt);
    # solo el simulador los usa para responder de forma determinista.
    context: Mapping[str, Any] = field(default_factory=dict)
    # Conversación con herramientas (formato chat). Si existe, sustituye a `prompt` como entrada.
    messages: tuple[Mapping[str, Any], ...] | None = None
    # Herramientas LOCALES ofrecidas al modelo (formato "function"). Nunca herramientas integradas
    # del proveedor. No se combinan con `json_schema` en la misma solicitud (ADR-0003).
    tools: tuple[Mapping[str, Any], ...] | None = None
    tool_choice: str = "auto"


@dataclass(frozen=True)
class ToolCallRequest:
    """Llamada a herramienta PROPUESTA por el modelo: no se ejecuta sin pasar por el ejecutor."""

    id: str
    name: str
    arguments: str  # JSON en texto, tal como lo devuelve el proveedor


@dataclass(frozen=True)
class LlmResponse:
    text: str
    tokens_in: int
    tokens_out: int
    cost_actual: Decimal | None = None  # costo REAL que informa el proveedor (si lo hace)
    tool_calls: tuple[ToolCallRequest, ...] = ()


class LlmProvider(Protocol):
    def complete(
        self, request: LlmRequest, *, api_key: str | None, timeout_seconds: float
    ) -> LlmResponse: ...


def estimate_tokens(text: str) -> int:
    """Estimación conservadora y determinista (~4 caracteres por token)."""
    return max(1, (len(text) + 3) // 4)
