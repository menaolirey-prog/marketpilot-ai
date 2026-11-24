"""E6/E7: adaptadores Groq y Gemini con transporte FALSO (nunca contactan la red).

Verifican el formato de la solicitud, la clave solo en cabeceras, errores tipados (429 con Retry-After,
5xx reintentables, autenticación, salida incompleta/bloqueada) y que la clave no aparece en errores.
"""

import io
import json
import urllib.error
from collections.abc import Mapping
from email.message import Message
from typing import Any

import pytest

from marketpilot.llm import http
from marketpilot.llm.base import (
    IncompleteOutputError,
    InvalidOutputError,
    LlmConfigError,
    LlmRequest,
    LlmTimeoutError,
    ProviderCallError,
    RateLimitError,
)
from marketpilot.llm.providers import GEMINI_URL, GROQ_URL, GeminiProvider, GroqProvider

KEY = "FAKE-KEY-solo-pruebas-0000"
SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}}


class FakeTransport:
    def __init__(self, response: Mapping[str, Any] | Exception) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, str], dict[str, Any], float]] = []

    def __call__(
        self, url: str, headers: Mapping[str, str], body: Mapping[str, Any], timeout: float
    ) -> Mapping[str, Any]:
        self.calls.append((url, dict(headers), dict(body), timeout))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def req(**kw: Any) -> LlmRequest:
    base: dict[str, Any] = {"prompt": "datos", "max_tokens": 900, "model": "openai/gpt-oss-120b", "system": "reglas",
                            "json_schema": SCHEMA, "schema_name": "strategy"}  # fmt: skip
    base.update(kw)
    return LlmRequest(**base)


GROQ_OK = {"choices": [{"message": {"content": '{"a": "b"}'}, "finish_reason": "stop"}],
           "usage": {"prompt_tokens": 12, "completion_tokens": 5}}  # fmt: skip
GEMINI_OK = {"candidates": [{"content": {"parts": [{"text": '{"a": "b"}'}]}, "finishReason": "STOP"}],
             "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 4}}  # fmt: skip


# ------------------------------------------------------------------ Groq
def test_groq_request_format_and_usage() -> None:
    t = FakeTransport(GROQ_OK)
    r = GroqProvider(t).complete(req(), api_key=KEY, timeout_seconds=7)
    url, headers, body, timeout = t.calls[0]
    assert url == GROQ_URL and timeout == 7
    assert headers == {"Authorization": f"Bearer {KEY}"}
    assert body["model"] == "openai/gpt-oss-120b" and body["max_completion_tokens"] == 900
    assert body["messages"] == [
        {"role": "system", "content": "reglas"},
        {"role": "user", "content": "datos"},
    ]
    assert body["response_format"]["type"] == "json_schema"
    # gpt-oss-120b admite el modo ESTRICTO: esquema con todos los campos requeridos y sin extras.
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["response_format"]["json_schema"]["schema"] == {
        "type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"],
        "additionalProperties": False,
    }  # fmt: skip
    assert KEY not in json.dumps(body)
    assert (r.text, r.tokens_in, r.tokens_out) == ('{"a": "b"}', 12, 5)


@pytest.mark.parametrize(
    ("data", "error"),
    [
        (
            {"choices": [{"message": {"content": '{"a"'}, "finish_reason": "length"}]},
            IncompleteOutputError,
        ),
        (
            {"choices": [{"message": {"content": ""}, "finish_reason": "stop"}]},
            IncompleteOutputError,
        ),
        ({"choices": []}, ProviderCallError),
        ({"unexpected": True}, ProviderCallError),
    ],
)
def test_groq_incomplete_or_malformed_responses(
    data: dict[str, Any], error: type[Exception]
) -> None:
    with pytest.raises(error):
        GroqProvider(FakeTransport(data)).complete(req(), api_key=KEY, timeout_seconds=5)


# ------------------------------------------------------------------ Gemini
def test_gemini_request_format_and_usage() -> None:
    t = FakeTransport(GEMINI_OK)
    r = GeminiProvider(t).complete(
        req(model="gemini-flash-ficticio"), api_key=KEY, timeout_seconds=9
    )
    url, headers, body, _ = t.calls[0]
    assert (
        url == GEMINI_URL.format(model="gemini-flash-ficticio") and KEY not in url
    )  # clave fuera de la URL
    assert headers == {"x-goog-api-key": KEY}
    assert body["systemInstruction"] == {"parts": [{"text": "reglas"}]}
    assert body["contents"] == [{"role": "user", "parts": [{"text": "datos"}]}]
    cfg = body["generationConfig"]
    assert cfg["responseMimeType"] == "application/json" and cfg["responseJsonSchema"] == SCHEMA
    assert cfg["maxOutputTokens"] == 900 and "temperature" not in cfg  # desaconsejado en Gemini 3.x
    assert (r.text, r.tokens_in, r.tokens_out) == ('{"a": "b"}', 10, 4)


def test_gemini_counts_thinking_tokens_as_output() -> None:
    data = {
        **GEMINI_OK,
        "usageMetadata": {
            "promptTokenCount": 10,
            "candidatesTokenCount": 4,
            "thoughtsTokenCount": 30,
        },
    }
    r = GeminiProvider(FakeTransport(data)).complete(req(), api_key=KEY, timeout_seconds=5)
    assert (r.tokens_in, r.tokens_out) == (10, 34)


@pytest.mark.parametrize(
    ("data", "error"),
    [
        ({"candidates": [{"content": {"parts": [{"text": '{"a'}]}, "finishReason": "MAX_TOKENS"}]}, IncompleteOutputError),
        ({"candidates": [{"content": {"parts": [{"text": "x"}]}, "finishReason": "SAFETY"}]}, ProviderCallError),
        ({"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]}, IncompleteOutputError),
        ({"promptFeedback": {"blockReason": "SAFETY"}}, ProviderCallError),
    ],
)  # fmt: skip
def test_gemini_incomplete_blocked_or_malformed(
    data: dict[str, Any], error: type[Exception]
) -> None:
    with pytest.raises(error):
        GeminiProvider(FakeTransport(data)).complete(req(), api_key=KEY, timeout_seconds=5)


@pytest.mark.parametrize("provider", [GroqProvider, GeminiProvider])
def test_missing_key_never_calls_the_network(provider: Any) -> None:
    t = FakeTransport(GROQ_OK)
    with pytest.raises(LlmConfigError) as exc:
        provider(t).complete(req(), api_key=None, timeout_seconds=5)
    assert exc.value.code == "MISSING_API_KEY" and t.calls == []


# ------------------------------------------------------------------ transporte HTTP (urlopen simulado)
class _Opener:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.requests: list[Any] = []

    def open(self, request: Any, timeout: float) -> Any:
        self.requests.append(request)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return io.BytesIO(self.outcome)


def _http_error(
    code: int, retry_after: str | None = None, message: str = ""
) -> urllib.error.HTTPError:
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    body = io.BytesIO(f'{{"error": "{message} echo Bearer {KEY}"}}'.encode())
    return urllib.error.HTTPError("https://x.invalid", code, "err", headers, body)


def _post(
    monkeypatch: pytest.MonkeyPatch, outcome: Any, url: str = "https://api.example.invalid/v1"
) -> Any:
    opener = _Opener(outcome)
    monkeypatch.setattr("marketpilot.llm.http.urllib.request.build_opener", lambda *a: opener)
    return http.post_json(url, {"Authorization": f"Bearer {KEY}"}, {"a": 1}, 3), opener


def test_http_success_and_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    data, opener = _post(monkeypatch, b'{"ok": true}')
    assert data == {"ok": True}
    assert opener.requests[0].get_method() == "POST"
    assert opener.requests[0].get_header("Content-type") == "application/json"


@pytest.mark.parametrize(
    ("outcome", "error", "code", "retryable"),
    [
        (_http_error(429, "7"), RateLimitError, "RATE_LIMITED", True),
        (_http_error(401), ProviderCallError, "AUTH", False),
        (_http_error(403), ProviderCallError, "AUTH", False),
        (_http_error(400), ProviderCallError, "BAD_REQUEST", False),
        (_http_error(503), ProviderCallError, "UNAVAILABLE", True),
        (_http_error(404), ProviderCallError, "MODEL_NOT_AUTHORIZED", False),
        (
            _http_error(400, message="model_not_found: The model does not exist"),
            ProviderCallError,
            "MODEL_NOT_AUTHORIZED",
            False,
        ),
        (
            _http_error(403, message="model_permission_blocked_org"),
            ProviderCallError,
            "MODEL_NOT_AUTHORIZED",
            False,
        ),
        (
            _http_error(400, message="API_KEY_INVALID API key not valid"),
            ProviderCallError,
            "AUTH",
            False,
        ),
        (
            _http_error(400, message="json_validate_failed"),
            InvalidOutputError,
            "INVALID_OUTPUT",
            False,
        ),
        (TimeoutError(), LlmTimeoutError, "TIMEOUT", True),
        (urllib.error.URLError("dns"), ProviderCallError, "NETWORK", True),
        (b"<html>no json</html>", ProviderCallError, "BAD_RESPONSE", False),
        (b"[1, 2]", ProviderCallError, "BAD_RESPONSE", False),
    ],
)
def test_http_errors_are_typed_and_never_carry_the_key(
    monkeypatch: pytest.MonkeyPatch,
    outcome: Any,
    error: type[Exception],
    code: str,
    retryable: bool,
) -> None:
    with pytest.raises(error) as exc:
        _post(monkeypatch, outcome)
    assert exc.value.code == code and exc.value.retryable == retryable  # type: ignore[attr-defined]
    assert KEY not in str(exc.value) and KEY not in repr(exc.value)
    # Sin cadena hacia la excepción original (que contiene la respuesta del proveedor).
    assert exc.value.__cause__ is None
    assert exc.value.__context__ is None or exc.value.__suppress_context__


def test_http_retry_after_is_parsed_and_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(RateLimitError) as exc:
        _post(monkeypatch, _http_error(429, "7"))
    assert exc.value.retry_after == 7.0
    with pytest.raises(RateLimitError) as exc:
        _post(monkeypatch, _http_error(429, "99999"))
    assert exc.value.retry_after == 120.0


def test_http_rejects_plain_http_and_oversized_responses(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ProviderCallError) as exc:
        _post(monkeypatch, b"{}", url="http://api.example.invalid")
    assert exc.value.code == "INSECURE_ENDPOINT"
    with pytest.raises(ProviderCallError) as exc:
        _post(monkeypatch, b"{" + b" " * (http.MAX_RESPONSE_BYTES + 1) + b"}")
    assert exc.value.code == "RESPONSE_TOO_LARGE"


def test_groq_models_without_strict_mode_keep_best_effort_and_the_original_schema() -> None:
    t = FakeTransport(GROQ_OK)
    GroqProvider(t).complete(req(model="otro-modelo"), api_key=KEY, timeout_seconds=7)
    fmt = t.calls[0][2]["response_format"]["json_schema"]
    assert fmt["strict"] is False and fmt["schema"] == SCHEMA
