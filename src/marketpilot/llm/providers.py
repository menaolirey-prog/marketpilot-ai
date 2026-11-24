"""Adaptadores reales: Groq (API compatible con OpenAI) y Google Gemini (generateContent).

Solo se usan desde el backend. La clave llega por parámetro desde el servicio (variable de entorno del
operador), vive solo en memoria de la llamada y nunca se incluye en errores ni registros.
"""

from collections.abc import Mapping
from typing import Any

from marketpilot.llm.base import (
    IncompleteOutputError,
    LlmConfigError,
    LlmRequest,
    LlmResponse,
    ProviderCallError,
    ToolCallRequest,
)
from marketpilot.llm.http import Transport, post_json

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


# Modelos de Groq con Structured Outputs en modo ESTRICTO (decodificación restringida: la salida cumple
# el esquema y Groq no devuelve `json_validate_failed`). Fuente: console.groq.com/docs/structured-outputs
# (consultada 2026-11-23). El resto de modelos usa el modo "best-effort" (strict: false).
GROQ_STRICT_MODELS = frozenset({"openai/gpt-oss-20b", "openai/gpt-oss-120b"})
# Requisitos documentados del modo estricto: todos los campos en `required` y
# `additionalProperties: false` en cada objeto. La documentación NO dice si admite restricciones de
# longitud, número de elementos, mínimos, patrones o `const`: se omiten del esquema ENVIADO (falla
# cerrada ante un esquema rechazado). Pydantic las sigue aplicando al validar la respuesta.
_STRICT_DROP = frozenset({"minLength", "maxLength", "minItems", "maxItems", "minimum", "maximum",
                          "exclusiveMinimum", "exclusiveMaximum", "pattern", "format", "default",
                          "title", "description"})  # fmt: skip


def strict_schema(node: Any) -> Any:
    """Esquema compatible con el modo estricto de Groq (sin modificar el original)."""
    if isinstance(node, list):
        return [strict_schema(v) for v in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key == "properties" and isinstance(value, dict):
            # Property NAMES are data (e.g. a field called "description"): never dropped.
            out[key] = {name: strict_schema(sub) for name, sub in value.items()}
        elif key not in _STRICT_DROP and key != "const":
            out[key] = strict_schema(value)
    if "const" in node:
        out["enum"] = [node["const"]]
    if isinstance(out.get("properties"), dict):
        out["required"] = list(out["properties"])
        out["additionalProperties"] = False
    return out


def _int(value: Any) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


class GroqProvider:
    def __init__(self, transport: Transport = post_json) -> None:
        self._transport = transport

    def complete(
        self, request: LlmRequest, *, api_key: str | None, timeout_seconds: float
    ) -> LlmResponse:
        if not api_key:
            raise LlmConfigError("MISSING_API_KEY")
        if request.tools and request.json_schema is not None:
            # Groq no admite herramientas junto con Structured Outputs: llamadas separadas (ADR-0003).
            raise LlmConfigError("TOOLS_WITH_SCHEMA")
        messages: list[dict[str, Any]] = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        if request.messages is not None:
            messages.extend(dict(m) for m in request.messages)
        else:
            messages.append({"role": "user", "content": request.prompt})
        body: dict[str, Any] = {
            "model": request.model,
            "messages": messages,
            "max_completion_tokens": request.max_tokens,
            "temperature": request.temperature,
        }
        if request.tools:
            # Solo herramientas LOCALES ("function"); gpt-oss-120b no admite llamadas en paralelo.
            body["tools"] = [dict(t) for t in request.tools]
            body["tool_choice"] = request.tool_choice
        if request.json_schema is not None:
            # Estricto si el modelo lo admite; si no, "best-effort". En ambos casos la validación
            # definitiva es nuestra (Pydantic + reglas de negocio + verificador).
            strict = request.model in GROQ_STRICT_MODELS
            schema = strict_schema(request.json_schema) if strict else dict(request.json_schema)
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": request.schema_name, "schema": schema, "strict": strict},
            }
        data = self._transport(
            request.endpoint or GROQ_URL,
            {"Authorization": f"Bearer {api_key}"},
            body,
            timeout_seconds,
        )
        try:
            choice = data["choices"][0]
            message = choice["message"]
            text = message.get("content")
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ProviderCallError("BAD_RESPONSE") from None
        if choice.get("finish_reason") == "length":
            raise IncompleteOutputError()
        calls = _tool_calls(message.get("tool_calls")) if request.tools else ()
        if not calls and (not isinstance(text, str) or not text.strip()):
            raise IncompleteOutputError()
        usage: Mapping[str, Any] = data.get("usage") or {}
        return LlmResponse(
            text if isinstance(text, str) else "",
            _int(usage.get("prompt_tokens")),
            _int(usage.get("completion_tokens")),
            None,
            tool_calls=calls,
        )


def _tool_calls(raw: Any) -> tuple[ToolCallRequest, ...]:
    """Llamadas propuestas por el modelo (sin ejecutarlas). Formato inválido -> BAD_RESPONSE."""
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > 8:
        raise ProviderCallError("BAD_RESPONSE")
    out = []
    for item in raw:
        fn = item.get("function") if isinstance(item, dict) else None
        if not isinstance(fn, dict):
            raise ProviderCallError("BAD_RESPONSE")
        call_id, name, args = item.get("id"), fn.get("name"), fn.get("arguments")
        if not (isinstance(call_id, str) and isinstance(name, str) and isinstance(args, str)):
            raise ProviderCallError("BAD_RESPONSE")
        out.append(ToolCallRequest(call_id, name, args))
    return tuple(out)


class GeminiProvider:
    def __init__(self, transport: Transport = post_json) -> None:
        self._transport = transport

    def complete(
        self, request: LlmRequest, *, api_key: str | None, timeout_seconds: float
    ) -> LlmResponse:
        if not api_key:
            raise LlmConfigError("MISSING_API_KEY")
        if request.tools or request.messages is not None:
            # Herramientas no habilitadas para Gemini en esta versión: error explícito (sin fallback).
            raise LlmConfigError("TOOLS_NOT_SUPPORTED")
        # Sin `temperature`: en los modelos Gemini 3.x es un parámetro desaconsejado (se usa el valor
        # por defecto). `maxOutputTokens` incluye los tokens de razonamiento ("thinking").
        config: dict[str, Any] = {"maxOutputTokens": request.max_tokens}
        if request.json_schema is not None:
            config["responseMimeType"] = "application/json"
            config["responseJsonSchema"] = dict(request.json_schema)
        body: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": request.prompt}]}],
            "generationConfig": config,
        }
        if request.system:
            body["systemInstruction"] = {"parts": [{"text": request.system}]}
        url = request.endpoint or GEMINI_URL.format(model=request.model)
        # La clave va en cabecera (no en la URL) para que no quede en registros de acceso.
        data = self._transport(url, {"x-goog-api-key": api_key}, body, timeout_seconds)
        try:
            candidate = data["candidates"][0]
            parts = candidate["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        except (KeyError, IndexError, TypeError):
            raise ProviderCallError("BAD_RESPONSE") from None
        reason = candidate.get("finishReason")
        if reason not in (None, "STOP", "MAX_TOKENS"):
            raise ProviderCallError(
                "BLOCKED_OR_FAILED"
            )  # SAFETY, RECITATION, etc.: no se usa la salida
        if reason == "MAX_TOKENS" or not text.strip():
            raise IncompleteOutputError()
        usage: Mapping[str, Any] = data.get("usageMetadata") or {}
        # Los tokens de razonamiento se facturan/cuentan como salida.
        out_tokens = _int(usage.get("candidatesTokenCount")) + _int(usage.get("thoughtsTokenCount"))
        return LlmResponse(text, _int(usage.get("promptTokenCount")), out_tokens, None)
