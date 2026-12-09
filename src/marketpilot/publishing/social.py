"""Shared plumbing for the official social APIs (Meta Graph, LinkedIn): transport, errors, tokens.

- The transport only talks HTTPS to an allow-list of official hosts; nothing else is reachable.
- Errors are reduced to a short code and a «transient» flag; raw responses are never stored.
- Access tokens are sealed with AES-GCM (key from MARKETPILOT_SECRET_SOCIAL_TOKEN_KEY, 32 bytes
  base64) and bound to their tenant and connection, so a copied ciphertext is useless elsewhere.
"""

import base64
import http.client
import json
import os
import secrets
import ssl
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlencode, urlsplit

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

OFFICIAL_HOSTS = frozenset(
    {"graph.facebook.com", "rupload.facebook.com", "api.linkedin.com", "www.linkedin.com"}
)
KEY_ENV = "MARKETPILOT_SECRET_SOCIAL_TOKEN_KEY"
TIMEOUT = 30
MAX_RESPONSE = 2 * 1024 * 1024


class SocialError(Exception):
    """`code` is safe to store and show; `transient` says whether retrying may help."""

    def __init__(self, code: str, transient: bool = False) -> None:
        super().__init__(code)
        self.code = code[:80]
        self.transient = transient


@dataclass(frozen=True)
class Reply:
    status: int
    body: Any
    headers: Mapping[str, str] = field(default_factory=dict)


class Transport(Protocol):
    def __call__(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        form: Mapping[str, Any] | None = None,
        data: bytes | None = None,
    ) -> Reply: ...


def https_transport(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    params: Mapping[str, Any] | None = None,
    json_body: Any = None,
    form: Mapping[str, Any] | None = None,
    data: bytes | None = None,
) -> Reply:
    """Real transport: HTTPS, official hosts only, bounded time and size, no redirects."""
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.hostname not in OFFICIAL_HOSTS
        or parts.port not in (None, 443)
    ):
        raise SocialError("host_not_allowed")
    path = parts.path + ("?" + parts.query if parts.query else "")
    if params:
        path += ("&" if "?" in path else "?") + urlencode(params)
    send = dict(headers or {})
    body: bytes | None = data
    if json_body is not None:
        body = json.dumps(json_body).encode()
        send["Content-Type"] = "application/json"
    elif form is not None:
        body = urlencode(form).encode()
        send["Content-Type"] = "application/x-www-form-urlencoded"
    conn = http.client.HTTPSConnection(
        parts.hostname, 443, timeout=TIMEOUT, context=ssl.create_default_context()
    )
    try:
        conn.request(method, path, body=body, headers=send)
        response = conn.getresponse()
        raw = response.read(MAX_RESPONSE + 1)
    except (OSError, http.client.HTTPException):
        raise SocialError("network_error", transient=True) from None
    finally:
        conn.close()
    if len(raw) > MAX_RESPONSE:
        raise SocialError("response_too_large")
    try:
        parsed: Any = json.loads(raw) if raw else None
    except ValueError:
        parsed = None
    return Reply(response.status, parsed, {k.lower(): v for k, v in response.getheaders()})


# ---- tokens ----------------------------------------------------------------------------------


def token_key() -> bytes | None:
    raw = os.environ.get(KEY_ENV, "").strip()
    if not raw:
        return None
    try:
        key = base64.b64decode(raw, validate=True)
    except ValueError:
        return None
    return key if len(key) == 32 else None


def _aad(tenant_id: uuid.UUID, connection_id: uuid.UUID) -> bytes:
    return f"{tenant_id}:{connection_id}".encode()


def seal(token: str, tenant_id: uuid.UUID, connection_id: uuid.UUID, key: bytes) -> bytes:
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, token.encode(), _aad(tenant_id, connection_id))


def unseal(blob: bytes, tenant_id: uuid.UUID, connection_id: uuid.UUID, key: bytes) -> str:
    try:
        return AESGCM(key).decrypt(blob[:12], blob[12:], _aad(tenant_id, connection_id)).decode()
    except Exception:
        raise SocialError("token_unreadable") from None


# ---- content ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Media:
    kind: str  # "image" | "video"
    data: bytes
    content_type: str
    public_url: str | None = None  # Instagram fetches media from a public HTTPS URL


@dataclass(frozen=True)
class Post:
    text: str
    media: tuple[Media, ...]


LIMITS = {"instagram": 2200, "facebook": 63206, "linkedin": 3000}


def caption(piece: Mapping[str, Any], channel: str) -> str:
    """The approved text, unchanged: body, call to action and hashtags. Never rewritten."""
    parts = [str(piece.get("body") or "").strip(), str(piece.get("cta") or "").strip()]
    tags = " ".join(piece.get("hashtags") or [])
    text = "\n\n".join(p for p in [*parts, tags] if p)
    if len(text) > LIMITS[channel]:
        raise SocialError("caption_too_long")
    if channel == "instagram" and len(piece.get("hashtags") or []) > 30:
        raise SocialError("too_many_hashtags")
    return text


def api_error(reply: Reply, provider: str) -> SocialError:
    """Maps an error reply to a code. Rate limits and server errors are transient."""
    if reply.status in (429, 500, 502, 503, 504):
        return SocialError(f"{provider}_unavailable_{reply.status}", transient=True)
    code = None
    if isinstance(reply.body, dict):
        err = reply.body.get("error")
        if isinstance(err, dict):  # Graph API
            code = err.get("code")
            if code in (4, 17, 32, 613):
                return SocialError(f"{provider}_rate_limited", transient=True)
            if code == 190:
                return SocialError(f"{provider}_token_expired")
            if code in (10, 200, 230):
                return SocialError(f"{provider}_permission_missing")
        elif isinstance(reply.body.get("serviceErrorCode"), int):  # LinkedIn
            code = reply.body["serviceErrorCode"]
    if reply.status == 401:
        return SocialError(f"{provider}_token_expired")
    if reply.status == 403:
        return SocialError(f"{provider}_permission_missing")
    return SocialError(f"{provider}_error_{reply.status}" + (f"_{code}" if code else ""))
