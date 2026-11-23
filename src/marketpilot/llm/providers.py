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
)
from marketpilot.llm.http import Transport, post_json

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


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
        messages: list[dict[str, str]] = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.append({"role": "user", "content": request.prompt})
        body: dict[str, Any] = {
            "model": request.model,
            "messages": messages,
            "max_completion_tokens": request.max_tokens,
            "temperature": request.temperature,
        }
        if request.json_schema is not None:
            # Modo "best-effort": el esquema guía la salida; la validación definitiva es nuestra (Pydantic).
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": request.schema_name,
                    "schema": dict(request.json_schema),
                    "strict": False,
                },
            }
        data = self._transport(
            request.endpoint or GROQ_URL,
            {"Authorization": f"Bearer {api_key}"},
            body,
            timeout_seconds,
        )
        try:
            choice = data["choices"][0]
            text = choice["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ProviderCallError("BAD_RESPONSE") from None
        if choice.get("finish_reason") == "length":
            raise IncompleteOutputError()
        if not isinstance(text, str) or not text.strip():
            raise IncompleteOutputError()
        usage: Mapping[str, Any] = data.get("usage") or {}
        return LlmResponse(
            text, _int(usage.get("prompt_tokens")), _int(usage.get("completion_tokens")), None
        )


class GeminiProvider:
    def __init__(self, transport: Transport = post_json) -> None:
        self._transport = transport

    def complete(
        self, request: LlmRequest, *, api_key: str | None, timeout_seconds: float
    ) -> LlmResponse:
        if not api_key:
            raise LlmConfigError("MISSING_API_KEY")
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
