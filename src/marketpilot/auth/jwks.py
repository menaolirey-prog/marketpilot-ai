"""Obtención y caché de claves públicas (JWKS) con rotación segura.

- Solo https (http únicamente hacia loopback fuera de producción, validado en la configuración).
- Sin redirecciones, tiempo límite corto y tamaño máximo de respuesta.
- Solo claves de firma RSA (>= 2048 bits) y EC P-256; el resto se ignora.
- Rotación: caché con TTL; un `kid` desconocido provoca un refresco, pero como máximo uno cada
  `min_refresh_interval` segundos por emisor (evita que tokens basura fuercen peticiones al IdP).
  Si el IdP no responde se siguen usando las claves ya conocidas hasta `max_stale_seconds`.
- Una clave retirada del JWKS deja de aceptarse en cuanto se refresca la caché (como mucho TTL).
"""

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import jwt
from jwt import PyJWK

logger = logging.getLogger("marketpilot.auth.jwks")

Fetcher = Callable[[str], bytes]

MAX_JWKS_BYTES = 256 * 1024
_ALLOWED_ALGS = frozenset({"RS256", "ES256"})


class JwksError(Exception):
    """El JWKS no se pudo obtener o no contiene una clave utilizable."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def http_fetch(url: str, *, timeout: float = 3.0) -> bytes:
    """Descarga acotada (sin redirecciones). Solo http/https; la política de esquema es de la config."""
    if not url.startswith(("https://", "http://")):
        raise JwksError("esquema de URL no permitido")
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers={"Accept": "application/json"})  # noqa: S310
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                raise JwksError(f"HTTP {response.status}")
            data: bytes = response.read(MAX_JWKS_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise JwksError(f"no se pudo descargar el JWKS: {type(exc).__name__}") from exc
    if len(data) > MAX_JWKS_BYTES:
        raise JwksError("JWKS demasiado grande")
    return data


@dataclass
class _Entry:
    keys: dict[str, tuple[Any, str]] = field(default_factory=dict)  # kid -> (clave, familia)
    fetched_at: float = 0.0
    last_attempt: float = float("-inf")


def _parse_keys(raw: bytes) -> dict[str, tuple[Any, str]]:
    try:
        document = json.loads(raw)
        items = document["keys"]
    except (ValueError, KeyError, TypeError) as exc:
        raise JwksError("JWKS mal formado") from exc
    keys: dict[str, tuple[Any, str]] = {}
    if not isinstance(items, list):
        raise JwksError("JWKS mal formado")
    for item in items:
        try:
            if not isinstance(item, dict) or not isinstance(item.get("kid"), str):
                continue
            if item.get("use") not in (None, "sig") or item.get(
                "alg", "RS256"
            ) not in _ALLOWED_ALGS | {
                "RS256",
                "ES256",
            }:
                continue
            kty = item.get("kty")
            if kty == "RSA":
                key = PyJWK(item, algorithm="RS256").key
                if key.key_size < 2048:
                    continue
                keys[item["kid"]] = (key, "RSA")
            elif kty == "EC" and item.get("crv") == "P-256":
                keys[item["kid"]] = (PyJWK(item, algorithm="ES256").key, "EC")
        except (jwt.PyJWTError, ValueError, TypeError, KeyError):
            logger.warning("clave JWKS ignorada (no utilizable)")
    return keys


class JwksCache:
    def __init__(
        self,
        fetcher: Fetcher = http_fetch,
        *,
        ttl_seconds: float = 600.0,
        min_refresh_interval: float = 30.0,
        max_stale_seconds: float = 86400.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetcher
        self._ttl = ttl_seconds
        self._min_interval = min_refresh_interval
        self._max_stale = max_stale_seconds
        self._clock = clock
        self._entries: dict[str, _Entry] = {}
        self._lock = threading.Lock()

    def get_key(self, jwks_uri: str, kid: str) -> tuple[Any, str]:
        """Devuelve (clave, familia 'RSA'|'EC'). JwksError si no existe o no hay forma de obtenerla."""
        with self._lock:
            entry = self._entries.setdefault(jwks_uri, _Entry())
            now = self._clock()
            stale = (now - entry.fetched_at) >= self._ttl
            unknown = kid not in entry.keys
            if (stale or unknown) and (now - entry.last_attempt) >= self._min_interval:
                entry.last_attempt = now
                try:
                    entry.keys = _parse_keys(self._fetch(jwks_uri))
                    entry.fetched_at = now
                except JwksError:
                    logger.warning("fallo al refrescar el JWKS; se usa la caché si es reciente")
                    if now - entry.fetched_at >= self._max_stale:
                        entry.keys = {}
            found = entry.keys.get(kid)
        if found is None:
            raise JwksError("kid desconocido")
        return found
