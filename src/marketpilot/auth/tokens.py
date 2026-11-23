"""Verificación de tokens de acceso JWT (RS256/ES256) contra una lista permitida de emisores.

Contrato independiente del proveedor (ADR-0001): el emisor, la audiencia y el JWKS salen de la
configuración; del token solo se acepta la identidad `(iss, sub)` una vez verificado todo lo demás.
Los claims de tenant, rol u organización del token se ignoran: la membresía se resuelve en la BD.
"""

import logging
from collections.abc import Iterable
from typing import Any

import jwt

from marketpilot.auth.jwks import JwksCache, JwksError
from marketpilot.core.config import OidcIssuer
from marketpilot.db.identity import VerifiedIdentity

logger = logging.getLogger("marketpilot.auth.tokens")

ALLOWED_ALGORITHMS = ("RS256", "ES256")
MAX_TOKEN_BYTES = 8192
_FORBIDDEN_HEADERS = frozenset({"jku", "jwk", "x5u", "x5c", "crit"})  # inyección de claves
_KEY_FAMILY = {"RS256": "RSA", "ES256": "EC"}


class AuthError(Exception):
    """Token rechazado. `code` es interno; al cliente solo se le dice expired o invalid."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code

    @property
    def public_code(self) -> str:
        return "token_expired" if self.code == "expired" else "invalid_token"


class TokenVerifier:
    def __init__(
        self,
        issuers: Iterable[OidcIssuer],
        cache: JwksCache,
        *,
        leeway_seconds: int = 30,
    ) -> None:
        self._issuers = {cfg.issuer: cfg for cfg in issuers}
        self._cache = cache
        self._leeway = leeway_seconds

    @property
    def configured(self) -> bool:
        return bool(self._issuers)

    def verify(self, token: str) -> VerifiedIdentity:
        if not token or len(token) > MAX_TOKEN_BYTES or token.count(".") != 2:
            raise AuthError("malformed")
        try:
            header = jwt.get_unverified_header(token)
            unverified = jwt.decode(token, options={"verify_signature": False})
        except jwt.PyJWTError as exc:
            raise AuthError("malformed") from exc

        alg = header.get("alg")
        if alg not in ALLOWED_ALGORITHMS:
            raise AuthError("algorithm")
        if _FORBIDDEN_HEADERS & header.keys():
            raise AuthError("header")
        kid = header.get("kid")
        if not isinstance(kid, str) or not 0 < len(kid) <= 256:
            raise AuthError("kid")

        issuer = unverified.get("iss")
        cfg = self._issuers.get(issuer) if isinstance(issuer, str) else None
        if cfg is None:
            raise AuthError("issuer")

        try:
            key, family = self._cache.get_key(cfg.jwks_uri, kid)
        except JwksError as exc:
            raise AuthError("key") from exc
        if family != _KEY_FAMILY[alg]:
            raise AuthError("key_type")  # confusión de algoritmo/clave

        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=[alg],
                audience=cfg.audience,
                issuer=cfg.issuer,
                leeway=self._leeway,
                options={"require": ["exp", "iss", "sub", "aud"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthError("expired") from exc
        except jwt.InvalidAudienceError as exc:
            raise AuthError("audience") from exc
        except jwt.InvalidIssuerError as exc:
            raise AuthError("issuer") from exc
        except jwt.InvalidTokenError as exc:  # firma, nbf, iat, claims requeridos…
            raise AuthError(type(exc).__name__) from exc

        subject = claims.get("sub")
        if not isinstance(subject, str):
            raise AuthError("subject")
        try:
            return VerifiedIdentity(cfg.issuer, subject)
        except ValueError as exc:
            raise AuthError("subject") from exc
