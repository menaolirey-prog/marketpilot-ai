"""Cloudflare Workers AI, images only. Fixed host, no redirects, bounded response. The token, the
prompt and provider error bodies are never logged or returned: only allow-listed error codes."""

import base64
import binascii
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

API = "https://api.cloudflare.com/client/v4"
MODEL = "@cf/black-forest-labs/flux-1-schnell"
STEPS = 4
# Published rate (2026-11): 4.80 neurons per 512x512 tile and 9.60 per step; the output is 1024x1024.
NEURONS_PER_IMAGE = 58
MAX_RESPONSE = 12 * 1024 * 1024
TIMEOUT_SECONDS = 60
_ACCOUNT = re.compile(r"^[0-9a-f]{32}$")
_PROVIDER_CODES = {3036: "daily_quota_exhausted", 3040: "provider_busy", 5035: "paid_plan_required"}

Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]


class ImageProviderError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _http(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, data=body, headers=headers, method=method)  # noqa: S310
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, response.read(MAX_RESPONSE + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(65536)
    except (OSError, TimeoutError):
        raise ImageProviderError("network") from None


def _error_code(status: int, payload: Any) -> str:
    errors = payload.get("errors") if isinstance(payload, dict) else None
    for item in errors or []:
        known = _PROVIDER_CODES.get(item.get("code", 0)) if isinstance(item, dict) else None
        if known:
            return known
    if status in (401, 403):
        return "invalid_credentials"
    return "provider_rate_limited" if status == 429 else "provider_error"


class CloudflareImages:
    def __init__(self, account_id: str, token: str, transport: Transport = _http) -> None:
        if not _ACCOUNT.match(account_id) or not token.strip():
            raise ImageProviderError("invalid_credentials")
        self._account, self._token, self._send = account_id, token.strip(), transport

    def _call(self, method: str, url: str, body: dict[str, Any] | None = None) -> Any:
        headers = {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}
        data = None if body is None else json.dumps(body).encode()
        status, raw = self._send(method, url, headers, data)
        if len(raw) > MAX_RESPONSE:
            raise ImageProviderError("provider_error")
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = None
        if status != 200 or not isinstance(payload, dict) or not payload.get("success"):
            raise ImageProviderError(_error_code(status, payload))
        return payload.get("result")

    def check(self) -> None:
        """Verifies token, account and Workers AI permission WITHOUT any inference (no neurons)."""
        self._call("GET", f"{API}/accounts/{self._account}/ai/models/search?search=flux-1-schnell")

    def generate(self, prompt: str) -> bytes:
        result = self._call(
            "POST",
            f"{API}/accounts/{self._account}/ai/run/{MODEL}",
            {"prompt": prompt[:2048], "steps": STEPS},
        )
        try:
            return base64.b64decode(result["image"], validate=True)
        except (KeyError, TypeError, binascii.Error):
            raise ImageProviderError("provider_error") from None
