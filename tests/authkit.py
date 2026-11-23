"""Emisor OIDC FALSO solo para pruebas: claves, JWKS y tokens locales (sin red, sin proveedor real)."""

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from marketpilot.auth.jwks import JwksError
from marketpilot.core.config import Environment, OidcIssuer, Settings

_RSA_CACHE: dict[Any, Any] = {}


def rsa_key(bits: int = 2048, slot: int = 0) -> Any:
    key = (bits, slot)
    if key not in _RSA_CACHE:
        _RSA_CACHE[key] = rsa.generate_private_key(public_exponent=65537, key_size=bits)
    return _RSA_CACHE[key]


def ec_key() -> Any:
    if "ec" not in _RSA_CACHE:
        _RSA_CACHE["ec"] = ec.generate_private_key(ec.SECP256R1())
    return _RSA_CACHE["ec"]


@dataclass
class FakeIdp:
    issuer: str
    audience: str = "marketpilot-api"
    jwks_uri: str = ""
    keys: dict[str, tuple[Any, str]] = field(default_factory=dict)  # kid -> (privada, alg)

    def __post_init__(self) -> None:
        if not self.jwks_uri:
            self.jwks_uri = f"{self.issuer}/.well-known/jwks.json"

    def add_key(self, kid: str, private: Any, alg: str = "RS256") -> None:
        self.keys[kid] = (private, alg)

    def jwks(self) -> bytes:
        items: list[dict[str, Any]] = []
        for kid, (private, alg) in self.keys.items():
            public = private.public_key()
            algo = RSAAlgorithm if alg.startswith("RS") else ECAlgorithm
            jwk = json.loads(algo.to_jwk(public))
            items.append({**jwk, "kid": kid, "use": "sig", "alg": alg})
        return json.dumps({"keys": items}).encode()

    def mint(
        self,
        subject: str | None,
        *,
        kid: str | None = None,
        alg: str | None = None,
        key: Any = None,
        exp_in: float = 300,
        nbf_in: float | None = None,
        iat_in: float | None = None,
        aud: Any = "default",
        iss: Any = "default",
        extra: dict[str, Any] | None = None,
        headers: dict[str, Any] | None = None,
        drop: tuple[str, ...] = (),
    ) -> str:
        kid = kid or next(iter(self.keys))
        private, key_alg = self.keys.get(kid, (None, "RS256"))
        alg = alg or key_alg
        now = time.time()
        claims: dict[str, Any] = {
            "iss": self.issuer if iss == "default" else iss,
            "aud": self.audience if aud == "default" else aud,
            "sub": subject,
            "exp": int(now + exp_in),
            "iat": int(now - 5 if iat_in is None else now + iat_in),
        }
        if nbf_in is not None:
            claims["nbf"] = int(now + nbf_in)
        claims.update(extra or {})
        for name in drop:
            claims.pop(name, None)
        header = {"kid": kid, **(headers or {})}
        signing = key if key is not None else private
        return jwt.encode(claims, signing, algorithm=alg, headers=header)


class FakeJwksFetcher:
    """Sirve el JWKS de cada emisor desde memoria y cuenta las descargas."""

    def __init__(self, *idps: FakeIdp) -> None:
        self.idps = {idp.jwks_uri: idp for idp in idps}
        self.calls = 0
        self.failing = False

    def __call__(self, url: str) -> bytes:
        self.calls += 1
        if self.failing or url not in self.idps:
            raise JwksError("caído")
        return self.idps[url].jwks()


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def new_subject() -> str:
    return f"sub-{uuid.uuid4().hex}"


def oidc(idp: FakeIdp) -> OidcIssuer:
    return OidcIssuer(issuer=idp.issuer, audience=idp.audience, jwks_uri=idp.jwks_uri)


def auth_settings(
    app_url: str, auth_url: str, *idps: FakeIdp, env: Environment = Environment.TEST
) -> Settings:
    return Settings(
        _env_file=None,
        env=env,
        database_url=app_url,
        auth_database_url=auth_url,
        oidc_issuers=tuple(oidc(i) for i in idps),
    )
