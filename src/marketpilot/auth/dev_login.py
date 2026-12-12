"""Entrada de DESARROLLO local para la empresa demo (Academia Aurora), solo para el navegador automático.

No es un login alternativo de producto: es un emisor OIDC local y efímero. La clave se genera en memoria
al arrancar, el token pasa por el MISMO verificador (firma, emisor, audiencia, expiración) y la
membresía sigue saliendo de la base de datos. Garantías:
 - solo con MARKETPILOT_DEV_LOGIN=1 y entorno `development` (la configuración lo exige al arrancar);
 - nunca dentro de un contenedor (la configuración lo rechaza si detecta uno);
 - el endpoint solo atiende conexiones y encabezados Host de loopback (127.0.0.1, localhost, ::1);
 - solo emite tokens para la identidad demo de la semilla (`demo-owner` por defecto), nunca para el cliente.
"""

import json
import os
import time
from pathlib import Path
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import APIRouter, HTTPException, Request
from jwt.algorithms import RSAAlgorithm
from pydantic import BaseModel

from marketpilot.auth.jwks import Fetcher, JwksError, http_fetch
from marketpilot.core.config import OidcIssuer

DEV_ISSUER = "https://dev-login.marketpilot.invalid"
DEV_AUDIENCE = "marketpilot-api"
DEV_JWKS_URI = f"{DEV_ISSUER}/.well-known/jwks.json"
DEV_SUBJECT = "demo-owner"
DEV_TTL_SECONDS = 3600
_KID = "dev-login-1"
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def running_in_container() -> bool:
    return Path("/.dockerenv").exists() or os.environ.get("MARKETPILOT_IN_CONTAINER") == "1"


def dev_issuer() -> OidcIssuer:
    return OidcIssuer(issuer=DEV_ISSUER, audience=DEV_AUDIENCE, jwks_uri=DEV_JWKS_URI)


class DevIdp:
    """Emisor efímero: una clave RSA por proceso, nunca escrita en disco."""

    def __init__(self) -> None:
        self._private = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def jwks(self) -> bytes:
        jwk: dict[str, Any] = json.loads(RSAAlgorithm.to_jwk(self._private.public_key()))
        return json.dumps({"keys": [{**jwk, "kid": _KID, "use": "sig", "alg": "RS256"}]}).encode()

    def mint(self, subject: str = DEV_SUBJECT) -> tuple[str, int]:
        now = int(time.time())
        claims = {
            "iss": DEV_ISSUER,
            "aud": DEV_AUDIENCE,
            "sub": subject,
            "iat": now - 5,
            "exp": now + DEV_TTL_SECONDS,
        }
        token = jwt.encode(claims, self._private, algorithm="RS256", headers={"kid": _KID})
        return token, DEV_TTL_SECONDS

    def fetcher(self, upstream: Fetcher = http_fetch) -> Fetcher:
        def fetch(url: str) -> bytes:
            if url == DEV_JWKS_URI:
                return self.jwks()
            if url.startswith(DEV_ISSUER):
                raise JwksError("URL de desarrollo desconocida")
            return upstream(url)

        return fetch


class DevTokenOut(BaseModel):
    access_token: str
    expires_in: int


router = APIRouter(prefix="/v1/dev")


def _is_loopback_host(value: str) -> bool:
    host = value.strip()
    if host.startswith("["):  # [::1]:puerto
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:  # nombre:puerto
        host = host.split(":", 1)[0]
    return host in _LOOPBACK


@router.post("/login", response_model=DevTokenOut)
def dev_login(request: Request) -> DevTokenOut:
    idp: DevIdp | None = getattr(request.app.state, "dev_idp", None)
    client = request.client.host if request.client else ""
    # El proxy de Vite llega desde loopback y conserva el encabezado Host local.
    if (
        idp is None
        or client not in _LOOPBACK
        or not _is_loopback_host(request.headers.get("host", ""))
    ):
        raise HTTPException(status_code=404, detail="not_found")
    token, ttl = idp.mint()
    return DevTokenOut(access_token=token, expires_in=ttl)
