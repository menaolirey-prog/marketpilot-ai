"""Transporte HTTP mínimo para proveedores (solo biblioteca estándar, sin dependencias nuevas).

- Solo https, sin redirecciones, tiempo límite y tamaño máximo de respuesta.
- Los errores se traducen a errores tipados SIN cuerpo ni cabeceras (pueden contener eco de la clave).
"""

import json
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from marketpilot.llm.base import LlmTimeoutError, ProviderCallError, RateLimitError

MAX_RESPONSE_BYTES = 2 * 1024 * 1024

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
        if exc.code == 429:
            raise RateLimitError(_retry_after(exc.headers)) from None
        if exc.code in (401, 403):
            raise ProviderCallError("AUTH") from None
        if exc.code in (400, 404, 422):
            raise ProviderCallError("BAD_REQUEST") from None
        if exc.code >= 500:
            raise ProviderCallError("UNAVAILABLE", retryable=True) from None
        raise ProviderCallError() from None
    except TimeoutError:
        raise LlmTimeoutError() from None
    except (urllib.error.URLError, OSError):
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
