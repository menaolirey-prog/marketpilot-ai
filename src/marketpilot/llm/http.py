"""Transporte HTTP mínimo para proveedores (solo biblioteca estándar, sin dependencias nuevas).

- Solo https, sin redirecciones, tiempo límite y tamaño máximo de respuesta.
- Los errores se traducen a errores tipados SIN cuerpo ni cabeceras (pueden contener eco de la clave);
  del cuerpo solo se extrae un código tipificado si pertenece a `PROVIDER_ERROR_CODES`.
"""

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from marketpilot import __version__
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
_MODEL_MARKERS = ("model_not_found", "model_decommissioned", "model_permission", "model_terms_required",
                  "does not exist", "is not found for api version", "not supported for generatecontent",
                  "do not have access to model")  # fmt: skip
_SCHEMA_MARKERS = ("json_validate_failed", "does not match the expected schema")
# Lista EXPLÍCITA de códigos tipificados que pueden registrarse (en minúsculas). Fuentes:
# Groq console.groq.com/docs/errors y /docs/model-permissions (403 `permissions_error` con
# `model_permission_blocked_org|project`); `model_terms_required` no está documentado, pero se admite
# por si aparece. Gemini: `error.status` de google.rpc (PERMISSION_DENIED, UNAVAILABLE, ...).
PROVIDER_ERROR_CODES = frozenset({
    # Groq: error.code
    "model_permission_blocked_org", "model_permission_blocked_project", "model_terms_required",
    "invalid_api_key", "model_not_found", "model_decommissioned", "json_validate_failed",
    "rate_limit_exceeded",
    # Groq: error.type
    "permissions_error", "invalid_request_error",
    # Gemini: error.status
    "permission_denied", "unauthenticated", "not_found", "failed_precondition",
    "resource_exhausted", "unavailable", "invalid_argument", "internal", "deadline_exceeded",
})  # fmt: skip

# Identificación del cliente (buena práctica; sustituye al genérico "Python-urllib/3.x"). Sin datos
# del usuario, del equipo ni del entorno.
USER_AGENT = f"MarketPilot/{__version__}"
# Listas permitidas para los metadatos de diagnóstico (`http_metadata`).
_CONTENT_TYPES = frozenset(
    {"application/json", "application/problem+json", "text/html", "text/plain"}
)
_JSON_FIELDS = frozenset({"error", "errors", "message", "detail", "title", "type", "status", "code",
                          "error_code", "error_name", "request_id", "ray_id", "instance"})  # fmt: skip
_REQUEST_ID = re.compile(r"req_[A-Za-z0-9]{8,64}")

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


def provider_error_code(body: str) -> str:
    """Código tipificado del proveedor tomado SOLO de una lista explícita de valores permitidos.

    Groq: `error.code` (o, si no está en la lista, `error.type`); Gemini: `error.status`. Cualquier otro
    valor se reduce a una etiqueta fija: nunca se devuelve texto libre del proveedor (mensaje, eco de
    la petición o de la clave).
    """
    if not body.strip():
        return "respuesta_vacia"
    try:
        data = json.loads(body)
    except ValueError:
        return "respuesta_no_json"  # p. ej. una página HTML de un intermediario de red
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return "json_sin_error"
    for field in ("code", "type", "status"):
        value = error.get(field)
        if isinstance(value, str) and value.lower() in PROVIDER_ERROR_CODES:
            return value.lower()
    return "codigo_no_reconocido"


def http_metadata(headers: Any, body: str) -> dict[str, Any]:
    """Metadatos de diagnóstico SEGUROS de una respuesta de error: solo valores de listas permitidas,
    booleanos o formatos validados. Nunca cabeceras completas, cuerpo, mensajes ni la clave."""

    def header(name: str) -> str | None:
        try:
            value = headers.get(name) if headers is not None else None
        except Exception:
            return None
        return value.strip() if isinstance(value, str) else None

    ctype = (header("content-type") or "").split(";")[0].strip().lower()
    server = (header("server") or "").lower()
    request_id = header("x-request-id")
    meta: dict[str, Any] = {
        "content_type": (ctype if ctype in _CONTENT_TYPES else "otro") if ctype else None,
        "server": ("cloudflare" if server == "cloudflare" else "otro") if server else None,
        "cf_ray": header("cf-ray") is not None,  # solo presencia
        "request_id_presente": request_id is not None,
        # El identificador de solicitud no es un secreto; se guarda solo si tiene el formato esperado.
        "request_id": request_id if request_id and _REQUEST_ID.fullmatch(request_id) else None,
        "json_campos": [],
        "json_otros_campos": 0,
        "cloudflare_error_code": None,
    }
    try:
        data = json.loads(body) if body.strip() else None
    except ValueError:
        data = None
    if isinstance(data, dict):
        keys = [k for k in data if isinstance(k, str)]
        meta["json_campos"] = sorted(k for k in keys if k in _JSON_FIELDS)
        meta["json_otros_campos"] = len(data) - len(meta["json_campos"])
        code = data.get("error_code")
        if isinstance(code, int) and not isinstance(code, bool) and 1000 <= code <= 1999:
            meta["cloudflare_error_code"] = code  # p. ej. 1010 / 1020: reglas de Cloudflare
    return meta


def _classify(exc: urllib.error.HTTPError) -> LlmError:
    """Error tipado y SIN texto del proveedor: distingue cuota, autenticación, modelo y esquema.
    Conserva solo el código HTTP exacto (entero), el código tipificado de la lista permitida y
    metadatos seguros (`http_metadata`)."""
    status = exc.code if isinstance(exc.code, int) else None
    body = _error_text(exc)
    error = _classify_kind(exc, body)
    error.http_status = status
    error.provider_code = provider_error_code(body)
    error.http_meta = http_metadata(exc.headers, body)
    return error


def _classify_kind(exc: urllib.error.HTTPError, body: str) -> LlmError:
    if exc.code == 429:
        return RateLimitError(_retry_after(exc.headers))
    if exc.code >= 500:
        return ProviderCallError("UNAVAILABLE", retryable=True)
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
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            **headers,
        },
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
