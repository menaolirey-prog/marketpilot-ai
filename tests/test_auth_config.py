"""Configuración OIDC y descarga HTTP real del JWKS (servidor local en 127.0.0.1). Sin base de datos."""

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, ClassVar

import pytest
from pydantic import ValidationError

from marketpilot.auth.jwks import MAX_JWKS_BYTES, JwksCache, JwksError, http_fetch
from marketpilot.auth.tokens import TokenVerifier
from marketpilot.core.config import Environment, OidcIssuer, Settings

from .authkit import FakeIdp, rsa_key

DB = "postgresql+psycopg://u:ci-only-ephemeral-xxxxxxxx@127.0.0.1:1/x"
ISSUER = "https://idp.example.invalid"


def make(env: Environment = Environment.TEST, **kw: Any) -> Settings:
    return Settings(_env_file=None, env=env, database_url=DB, **({"auth_database_url": DB} | kw))


def issuer(**kw: Any) -> OidcIssuer:
    base = {"issuer": ISSUER, "audience": "api", "jwks_uri": f"{ISSUER}/jwks.json"}
    return OidcIssuer(**(base | kw))


def test_valid_https_configuration_and_defaults() -> None:
    settings = make(oidc_issuers=(issuer(),))
    assert (
        settings.jwt_leeway_seconds == 30
        and settings.oidc_issuers[0].scope == "openid profile email"
    )
    assert Settings(_env_file=None, database_url=DB).oidc_issuers == ()


@pytest.mark.parametrize(
    "bad",
    [
        {"issuer": "http://idp.example.invalid"},  # el emisor siempre https
        {"issuer": "https://"},
        {"jwks_uri": "http://idp.example.invalid/jwks.json"},  # http no loopback
        {"jwks_uri": "ftp://idp.example.invalid/jwks.json"},
        {"jwks_uri": "https://idp .example.invalid/jwks.json"},
        {"audience": ""},
        {"token_endpoint": "http://idp.example.invalid/token"},
    ],
)
def test_insecure_or_malformed_oidc_settings_are_rejected(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        make(oidc_issuers=(issuer(**bad),))


def test_http_loopback_jwks_is_allowed_only_outside_production() -> None:
    local = issuer(jwks_uri="http://127.0.0.1:9/jwks.json")
    make(oidc_issuers=(local,))
    with pytest.raises(ValidationError):
        make(Environment.PRODUCTION, oidc_issuers=(local,))
    make(Environment.PRODUCTION, oidc_issuers=(issuer(),))  # https sí


def test_duplicate_issuers_and_missing_auth_database_are_rejected() -> None:
    with pytest.raises(ValidationError):
        make(oidc_issuers=(issuer(), issuer(audience="otra")))
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url=DB, oidc_issuers=(issuer(),))
    with pytest.raises(ValidationError):
        make(auth_database_url="postgresql+psycopg://u:REPLACE_ME@h/x")
    with pytest.raises(ValidationError):
        make(jwt_leeway_seconds=9999)


# ------------------------------------------------------------------ descarga HTTP real
class _Handler(BaseHTTPRequestHandler):
    routes: ClassVar[dict[str, tuple[int, bytes, dict[str, str]]]] = {}

    def do_GET(self) -> None:
        status, body, headers = self.routes.get(self.path, (404, b"", {}))
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def server() -> Iterator[tuple[str, dict[str, Any]]]:
    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    _Handler.routes = {}
    yield f"http://127.0.0.1:{httpd.server_address[1]}", _Handler.routes
    httpd.shutdown()
    httpd.server_close()


def test_http_fetch_end_to_end_with_a_real_local_jwks(server: tuple[str, dict[str, Any]]) -> None:
    base, routes = server
    idp = FakeIdp(ISSUER, jwks_uri=f"{base}/jwks.json")
    idp.add_key("k1", rsa_key(slot=21), "RS256")
    routes["/jwks.json"] = (200, idp.jwks(), {"Content-Type": "application/json"})
    cfg = OidcIssuer(issuer=ISSUER, audience=idp.audience, jwks_uri=idp.jwks_uri)
    verifier = TokenVerifier([cfg], JwksCache(http_fetch))
    assert verifier.verify(idp.mint("persona")).subject == "persona"


def test_http_fetch_rejects_redirects_errors_and_oversized_bodies(
    server: tuple[str, dict[str, Any]],
) -> None:
    base, routes = server
    routes["/redir"] = (302, b"", {"Location": "http://169.254.169.254/latest/meta-data"})
    routes["/big"] = (200, b"x" * (MAX_JWKS_BYTES + 10), {})
    routes["/err"] = (500, b"boom", {})
    for path in ("/redir", "/big", "/err", "/missing"):
        with pytest.raises(JwksError):
            http_fetch(f"{base}{path}")
    with pytest.raises(JwksError):
        http_fetch("file:///etc/passwd")
    with pytest.raises(JwksError):
        http_fetch("http://127.0.0.1:1/unreachable", timeout=0.5)


def test_malformed_jwks_documents_yield_no_keys(server: tuple[str, dict[str, Any]]) -> None:
    base, routes = server
    for body in (
        b"no es json",
        b"{}",
        b'{"keys": 3}',
        b'{"keys": [1, {"kid": 5}, {"kty": "oct", "kid": "a", "k": "AAAA"}]}',
    ):
        routes["/jwks.json"] = (200, body, {})
        cache = JwksCache(http_fetch)
        with pytest.raises(JwksError):
            cache.get_key(f"{base}/jwks.json", "a")
