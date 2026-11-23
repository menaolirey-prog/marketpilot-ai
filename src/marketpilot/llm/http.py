"""Transporte HTTP mínimo para proveedores (solo biblioteca estándar, sin dependencias nuevas).

- Solo https, sin redirecciones, tiempo límite y tamaño máximo de respuesta.
- Los errores se traducen a errores tipados SIN cuerpo ni cabeceras (pueden contener eco de la clave).
"""

import json
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from marketpilot.llm.base import (
    InvalidOutputError,
    LlmError,
    LlmTimeoutError,
    ProviderCallError,
    RateLimitError,
)

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_ERROR_BODY_BYTES = 8 * 1024
# Marcadores documentados en los errores de Groq/Gemini. Solo se compara contra ellos: el cuerpo
# (que podría contener eco de la petición) nunca se propaga ni se registra.
_AUTH_MARKERS = ("invalid_api_key", "api_key_invalid", "api key not valid", "invalid api key")
_MODEL_MARKERS = ("model_not_found", "model_decommissioned", "model_permission", "does not exist",
                  "is not found for api version", "not supported for generatecontent", "do not have access to model")  # fmt: skip
_SCHEMA_MARKERS = ("json_validate_failed", "does not match the expected schema")

Transport = Callable[[str, Mapping[str, str], Mapping[str, Any], float], Mapping[str, Any]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _retry_after(headers: Any) -> float | None:
    value = headers.get("retry-after") if headers is not None else None
    try:
        return max(0.0, min(float(value), 120.0)) if value is not None else None
    except (TypeError, ValueError):
        return None


def _error_text(exc: urllib.error.HTTPError) -> str:
    try:
        return exc.read(_ERROR_BODY_BYTES).decode("utf-8", "replace").lower()
    except Exception:
        return ""


def _classify(exc: urllib.error.HTTPError) -> LlmError:
    """Error tipado y SIN texto del proveedor: distingue cuota, autenticación, modelo y esquema.
    Conserva solo el código HTTP exacto (entero) para el diagnóstico."""
    status = exc.code if isinstance(exc.code, int) else None
    error = _classify_kind(exc)
    error.http_status = status
    return error


def _classify_kind(exc: urllib.error.HTTPError) -> LlmError:
    if exc.code == 429:
        return RateLimitError(_retry_after(exc.headers))
    if exc.code >= 500:
        return ProviderCallError("UNAVAILABLE", retryable=True)
    body = _error_text(exc)
    if exc.code == 401 or any(m in body for m in _AUTH_MARKERS):
        return ProviderCallError("AUTH")
    if exc.code == 404 or any(m in body for m in _MODEL_MARKERS):
        return ProviderCallError("MODEL_NOT_AUTHORIZED")
    if exc.code == 403:
        return ProviderCallError("AUTH")
    if any(m in body for m in _SCHEMA_MARKERS):
        return InvalidOutputError()
    if exc.code in (400, 422):
        return ProviderCallError("BAD_REQUEST")
    return ProviderCallError()


def post_json(
    url: str, headers: Mapping[str, str], body: Mapping[str, Any], timeout: float
) -> Mapping[str, Any]:
    if not url.startswith("https://"):
        raise ProviderCallError("INSECURE_ENDPOINT")
    data = json.dumps(body).encode()
    request = urllib.request.Request(  # noqa: S310 - esquema validado arriba
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json", **headers},
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise _classify(exc) from None
    except TimeoutError:
        raise LlmTimeoutError() from None
    except urllib.error.URLError as exc:  # sin el motivo textual: solo el tipo
        if isinstance(exc.reason, TimeoutError):
            raise LlmTimeoutError() from None
        raise ProviderCallError("NETWORK", retryable=True) from None
    except OSError:
        raise ProviderCallError("NETWORK", retryable=True) from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ProviderCallError("RESPONSE_TOO_LARGE")
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise ProviderCallError("BAD_RESPONSE") from None
    if not isinstance(parsed, dict):
        raise ProviderCallError("BAD_RESPONSE")
    return parsed
