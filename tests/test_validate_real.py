"""Procedimiento de validación real: guardas, perfiles y clasificación con transporte FALSO.

Ninguna prueba toca la red: `post_json` se sustituye por un transporte que falla si se usa sin querer.
"""

import io
import json
import socket
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import asdict
from email.message import Message
from typing import Any, ClassVar

import pytest

from marketpilot.agents import simulated
from marketpilot.agents import strategy as strategy_agent
from marketpilot.agents.context import AgentContext
from marketpilot.core.config import ProviderPolicy
from marketpilot.evaluation import validate_real as vr
from marketpilot.evaluation.scenarios import scenarios
from marketpilot.llm import http
from marketpilot.llm.base import InvalidOutputError, LlmRequest, ProviderCallError, RateLimitError
from marketpilot.llm.providers import GeminiProvider, GroqProvider

KEY = "FAKE-KEY-validacion-0000"
POLICY = ProviderPolicy(enabled=True, free_tier_confirmed=True, api_key_env="GROQ_API_KEY",  # pragma: allowlist secret
                        default_model="openai/gpt-oss-120b", verified_source="prueba")  # fmt: skip
GEMINI_POLICY = ProviderPolicy(enabled=True, free_tier_confirmed=True, api_key_env="GEMINI_API_KEY",  # pragma: allowlist secret
                               default_model="gemini-3.8-flash", verified_source="prueba")  # fmt: skip
CTX = next(s.context for s in scenarios() if s.key == "educacion")
GROQ = vr.PROFILES["groq"]


def _ok(text: str) -> dict[str, Any]:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 900, "completion_tokens": 400}}  # fmt: skip


def _gemini_ok(text: str) -> dict[str, Any]:
    return {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 800, "candidatesTokenCount": 500, "thoughtsTokenCount": 200}}  # fmt: skip


def _strategy_json() -> str:
    return simulated.render("strategy", CTX, inject_unsupported_claim=False)


def _content_json(inject: bool) -> str:
    c = AgentContext(CTX.brief, CTX.facts, 1, {}, {"content_attempt": 1})
    return simulated.render("content", c, inject_unsupported_claim=inject)


class Script:
    """Transporte falso: comprueba cada solicitud (modelo, topes, sin herramientas) y responde lo programado."""

    def __init__(self, *outcomes: Any, model: str = "openai/gpt-oss-120b") -> None:
        self.outcomes = list(outcomes)
        self.calls = 0
        self.model = model

    def __call__(
        self, url: str, headers: Mapping[str, str], body: Mapping[str, Any], timeout: float
    ) -> Any:
        self.calls += 1
        text = str(body).lower()
        assert "tools" not in body and "googlesearch" not in text and "code_execution" not in text
        assert self.model in url or body.get("model") == self.model
        limit = body.get(
            "max_completion_tokens", body.get("generationConfig", {}).get("maxOutputTokens")
        )
        assert limit in (3_500, 6_000)
        assert "temperature" not in body.get("generationConfig", {})
        out = self.outcomes.pop(0)
        if isinstance(out, BaseException):
            raise out
        return out


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*a: object, **k: object) -> None:
        raise AssertionError("la red no debe usarse en estas pruebas")

    monkeypatch.setattr("marketpilot.llm.http.post_json", forbidden)
    # Además, ningún socket puede abrirse: cualquier intento de red real falla la prueba.
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    monkeypatch.setenv("GEMINI_API_KEY", KEY)


def run_with(monkeypatch: pytest.MonkeyPatch, script: Script, budget: int = vr.DEFAULT_TOKEN_BUDGET,
             profile: vr.Profile = GROQ, policy: ProviderPolicy = POLICY,
             clock: FakeClock | None = None) -> list[vr.CallResult]:  # fmt: skip
    clock = clock or FakeClock()
    monkeypatch.setattr(
        vr,
        "PROVIDER_FACTORIES",
        {"groq": lambda: GroqProvider(script), "gemini": lambda: GeminiProvider(script)},
    )
    provider = "groq" if profile is GROQ else "gemini"
    return vr.run_provider(provider, policy, profile, budget=budget, sleep=clock.sleep, clock=clock)


# ------------------------------------------------------------------ guardas
@pytest.mark.parametrize(
    ("authorized", "env", "policy", "key", "reason"),
    [
        (False, "1", POLICY, KEY, "modo seco"),
        (True, None, POLICY, KEY, "MARKETPILOT_RUN_EXTERNAL_LLM_TESTS"),
        (True, "1", None, KEY, "política no habilitada"),
        (
            True,
            "1",
            POLICY.model_copy(update={"free_tier_confirmed": False}),
            KEY,
            "nivel gratuito sin confirmar",
        ),
        (True, "1", POLICY, None, "falta la variable GROQ_API_KEY"),
    ],
)
def test_guards_block_real_calls_unless_every_condition_holds(
    monkeypatch: pytest.MonkeyPatch,
    authorized: bool,
    env: str | None,
    policy: ProviderPolicy | None,
    key: str | None,
    reason: str,
) -> None:
    if env is None:
        monkeypatch.delenv("MARKETPILOT_RUN_EXTERNAL_LLM_TESTS", raising=False)
    else:
        monkeypatch.setenv("MARKETPILOT_RUN_EXTERNAL_LLM_TESTS", env)
    if key is None:
        monkeypatch.delenv("GROQ_API_KEY", raising=False)
    ok, why = vr.guard("groq", {"groq": policy} if policy else {}, authorized)
    assert not ok and reason in why and KEY not in why


def test_everything_works_without_keys_as_a_dry_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("MARKETPILOT_RUN_EXTERNAL_LLM_TESTS", "1")

    class NoPolicies:
        llm_providers: ClassVar[dict[str, ProviderPolicy]] = {}

    monkeypatch.setattr(vr, "ProviderSettings", NoPolicies)
    assert vr.main(["--providers", "groq,gemini", "--authorize-real-calls"]) == 0
    out = capsys.readouterr().out
    assert "Modo seco" in out and "openai/gpt-oss-120b" in out and "gemini-3.8-flash" in out
    assert "**groq**: política no habilitada" in out and "**gemini**: política no habilitada" in out


def test_profiles_are_independent_and_fit_their_per_minute_cap() -> None:
    assert (
        vr.PROFILES["groq"].model == "openai/gpt-oss-120b"
        and vr.PROFILES["gemini"].model == "gemini-3.8-flash"
    )
    for profile in vr.PROFILES.values():
        assert profile.max_input_tokens + profile.max_output_tokens <= (
            profile.tokens_per_minute or 10**9
        )
    assert (
        vr.effective_tpm(GROQ, POLICY.model_copy(update={"tokens_per_minute": 6_000})) == 6_000
    )  # el más estricto


def test_policy_with_a_different_model_never_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script()
    results = run_with(
        monkeypatch,
        script,
        policy=POLICY.model_copy(update={"default_model": "openai/gpt-oss-20b"}),
    )
    assert [r.outcome for r in results] == ["no_habilitado"] and script.calls == 0


# ------------------------------------------------------------------ resultados
def test_valid_strategy_and_blocked_content_with_real_tokens_and_tpm_pacing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    script = Script(_ok(_strategy_json()), _ok(_content_json(inject=True)))
    results = run_with(monkeypatch, script, clock=clock)
    assert [(r.agent, r.outcome) for r in results] == [
        ("strategy", "disponible_valido"),
        ("content", "afirmacion_bloqueada"),
    ]
    assert script.calls == 2 and all((r.tokens_in, r.tokens_out) == (900, 400) for r in results)
    assert results[1].findings and results[1].spanish["veredicto"] == "español"
    # Dos solicitudes de ~4K+~4.6K tokens no caben en 8K/min: la segunda espera a que se libere el minuto.
    assert (
        clock.sleeps
        and 59 <= clock.sleeps[0] <= 61
        and results[1].waited_seconds == clock.sleeps[0]
    )


def test_gemini_profile_counts_thinking_and_passes_the_verifier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = Script(
        _gemini_ok(_strategy_json()),
        _gemini_ok(_content_json(inject=False)),
        model="gemini-3.8-flash",
    )
    results = run_with(monkeypatch, script, profile=vr.PROFILES["gemini"], policy=GEMINI_POLICY)
    assert [r.outcome for r in results] == ["disponible_valido", "disponible_valido"]
    assert results[0].tokens_out == 700 and not results[1].findings


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (RateLimitError(retry_after=30), "cuota_agotada"),
        (ProviderCallError("MODEL_NOT_AUTHORIZED"), "modelo_no_autorizado"),
        (ProviderCallError("AUTH"), "autenticacion"),
    ],
)
def test_blocking_errors_stop_without_retries_or_fallback(
    monkeypatch: pytest.MonkeyPatch, error: Exception, outcome: str
) -> None:
    script = Script(error, _ok(_content_json(inject=False)))
    results = run_with(monkeypatch, script)
    assert [(r.agent, r.outcome) for r in results] == [
        ("strategy", outcome),
        ("content", "omitido"),
    ]
    assert script.calls == 1


def test_a_429_stops_the_whole_run_and_never_tries_the_other_provider(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    script = Script(RateLimitError(retry_after=30))
    monkeypatch.setenv("MARKETPILOT_RUN_EXTERNAL_LLM_TESTS", "1")

    def other_provider() -> Any:
        raise AssertionError("no debe usarse otro proveedor")

    monkeypatch.setattr(
        vr, "PROVIDER_FACTORIES", {"groq": lambda: GroqProvider(script), "gemini": other_provider}
    )

    class BothPolicies:
        llm_providers: ClassVar[dict[str, ProviderPolicy]] = {
            "groq": POLICY,
            "gemini": GEMINI_POLICY,
        }

    monkeypatch.setattr(vr, "ProviderSettings", BothPolicies)
    assert vr.main(["--providers", "groq,gemini", "--authorize-real-calls"]) == 0
    out = capsys.readouterr().out
    assert "cuota_agotada" in out and "se detuvo por 429 en groq" in out and script.calls == 1


def test_structurally_invalid_responses_are_classified(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(_ok(_strategy_json()), InvalidOutputError())
    results = run_with(monkeypatch, script, clock=FakeClock())
    assert [r.outcome for r in results] == ["disponible_valido", "estructura_invalida"]
    assert script.calls == 2


def test_internal_budget_stops_before_calling(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script()
    results = run_with(monkeypatch, script, budget=1000)
    assert [r.outcome for r in results] == ["presupuesto_excedido", "omitido"] and script.calls == 0


def test_spanish_check_flags_english_output() -> None:
    english = (
        "The best course for you and your team, with the most useful projects of the year and more"
    )
    assert vr.spanish_check([english] * 3)["veredicto"] == "revisar"


# ------------------------------------------------- la estrategia falla -> el contenido NO se ejecuta
# Estas pruebas recorren el transporte REAL (`post_json` + clasificación HTTP) con un `opener` falso:
# ningún socket se abre. El cuerpo de error simula un eco de la clave y del prompt para comprobar que
# nunca llega al informe.
GEMINI = vr.PROFILES["gemini"]
REAL_POST_JSON = http.post_json  # referencia tomada al importar, antes del fixture que la anula
ECHO = f"ECO-DEL-CUERPO {KEY} prompt=Academia Aurora"


class FakeOpener:
    """Sustituye a `urllib.request.build_opener(...)`: responde lo programado y cuenta solicitudes."""

    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    def __call__(self, *handlers: object) -> "FakeOpener":
        return self

    def open(self, request: urllib.request.Request, timeout: float) -> Any:
        self.calls += 1
        assert request.full_url.startswith(
            ("https://generativelanguage.googleapis.com/", "https://api.groq.com/")
        )
        out = self.outcomes.pop(0)
        if isinstance(out, int):
            out = (out, ECHO)
        if isinstance(out, tuple):  # (estado HTTP, cuerpo de error[, cabeceras])
            headers = Message()
            for name, value in (out[2] if len(out) > 2 else {}).items():
                headers[name] = value
            raise urllib.error.HTTPError(request.full_url, out[0], "error", headers,
                                         io.BytesIO(out[1].encode()))  # fmt: skip
        if isinstance(out, BaseException):
            raise out
        return io.BytesIO(json.dumps(out).encode())


def run_http(monkeypatch: pytest.MonkeyPatch, opener: FakeOpener) -> list[vr.CallResult]:
    monkeypatch.setattr(urllib.request, "build_opener", opener)
    monkeypatch.setattr(
        vr, "PROVIDER_FACTORIES", {"gemini": lambda: GeminiProvider(REAL_POST_JSON)}
    )
    return vr.run_provider("gemini", GEMINI_POLICY, GEMINI, budget=vr.DEFAULT_TOKEN_BUDGET,
                           sleep=FakeClock().sleep, clock=FakeClock())  # fmt: skip


def assert_content_never_ran(results: list[vr.CallResult], opener: FakeOpener) -> None:
    assert opener.calls == 1  # solo la estrategia consumió una solicitud
    assert [r.agent for r in results] == ["strategy", "content"]
    content = results[1]
    assert content.outcome == "omitido" and "sin StrategyPlan válido" in content.detail
    assert (content.latency_ms, content.tokens_in, content.tokens_out) == (0, 0, 0)


def assert_no_leaks(results: list[vr.CallResult]) -> None:
    text = vr.report(results, {}, []) + json.dumps([asdict(r) for r in results], ensure_ascii=False)
    system, prompt = strategy_agent.build_prompt(CTX)
    assert KEY not in text and "ECO-DEL-CUERPO" not in text
    assert system[:80] not in text and prompt[:80] not in text  # ni el prompt
    assert "candidates" not in text  # ni la respuesta del proveedor


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_http_5xx_in_strategy_stops_the_provider_and_records_the_exact_code(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    opener = FakeOpener(status, _gemini_ok(_content_json(inject=False)))
    results = run_http(monkeypatch, opener)
    assert_content_never_ran(results, opener)
    strategy = results[0]
    assert (strategy.outcome, strategy.http_status) == ("error", status)
    # Clasificación segura conservada; el cuerpo simulado no es JSON -> etiqueta fija.
    assert strategy.detail == f"UNAVAILABLE (HTTP {status}, respuesta_no_json)"
    report = vr.report(results, {}, [])
    assert f"| error | {status} | UNAVAILABLE (HTTP {status}, respuesta_no_json) |" in report
    assert "## Interrupciones" in report and "Content Agent no se ejecutó (0 solicitudes)" in report
    assert asdict(strategy)["http_status"] == status  # también en el JSON
    assert_no_leaks(results)


def test_invalid_strategy_json_stops_the_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = FakeOpener(_gemini_ok('{"schema_version": "strategy.v1"'), _gemini_ok("{}"))
    results = run_http(monkeypatch, opener)
    assert_content_never_ran(results, opener)
    assert results[0].outcome == "estructura_invalida" and results[0].http_status is None
    assert "estructura_invalida" in results[1].detail
    assert_no_leaks(results)


def test_strategy_rejected_by_the_rules_stops_the_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    plan = json.loads(_strategy_json())
    plan["summary"] = (
        plan["summary"] + " Garantizamos 97 % de empleo en 3 meses."
    )  # cifra inventada
    opener = FakeOpener(_gemini_ok(json.dumps(plan)), _gemini_ok("{}"))
    results = run_http(monkeypatch, opener)
    assert_content_never_ran(results, opener)
    assert (
        results[0].outcome == "estructura_invalida" and "cifra_no_sustentada" in results[0].detail
    )


@pytest.mark.parametrize("error", [TimeoutError(), urllib.error.URLError(TimeoutError())])
def test_strategy_timeout_stops_the_provider(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    opener = FakeOpener(error, _gemini_ok("{}"))
    results = run_http(monkeypatch, opener)
    assert_content_never_ran(results, opener)
    assert (results[0].outcome, results[0].detail, results[0].http_status) == (
        "error",
        "TIMEOUT",
        None,
    )


def test_strategy_network_error_stops_the_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = FakeOpener(urllib.error.URLError(f"no route {KEY}"), _gemini_ok("{}"))
    results = run_http(monkeypatch, opener)
    assert_content_never_ran(results, opener)
    assert results[0].detail == "NETWORK"
    assert_no_leaks(results)


def test_valid_strategy_lets_content_run(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = FakeOpener(_gemini_ok(_strategy_json()), _gemini_ok(_content_json(inject=False)))
    results = run_http(monkeypatch, opener)
    assert opener.calls == 2
    assert [(r.agent, r.outcome) for r in results] == [
        ("strategy", "disponible_valido"),
        ("content", "disponible_valido"),
    ]
    assert all(r.http_status is None for r in results)
    assert "## Interrupciones" not in vr.report(results, {}, [])
    assert_no_leaks(results)


@pytest.mark.parametrize(
    ("status", "code"),
    [(500, "UNAVAILABLE"), (503, "UNAVAILABLE"), (429, "RATE_LIMITED"), (401, "AUTH"),
     (404, "MODEL_NOT_AUTHORIZED"), (400, "BAD_REQUEST")],
)  # fmt: skip
def test_http_errors_keep_only_the_code_and_the_exact_status(status: int, code: str) -> None:
    exc = urllib.error.HTTPError(
        "https://x.invalid", status, "e", Message(), io.BytesIO(ECHO.encode())
    )
    error = http._classify(exc)
    assert (error.code, error.http_status) == (code, status)
    assert KEY not in repr(error) and KEY not in str(error) and "ECO" not in str(vars(error))


# --------------------------------------------- códigos tipificados del proveedor (lista permitida)
def _groq_error(code: object, type_: object = "permissions_error") -> str:
    # Mensaje con eco de la clave y del prompt: nunca debe salir del clasificador.
    return json.dumps({"error": {"message": ECHO, "type": type_, "code": code}})


def run_http_groq(monkeypatch: pytest.MonkeyPatch, opener: FakeOpener) -> list[vr.CallResult]:
    monkeypatch.setattr(urllib.request, "build_opener", opener)
    monkeypatch.setattr(vr, "PROVIDER_FACTORIES", {"groq": lambda: GroqProvider(REAL_POST_JSON)})
    return vr.run_provider("groq", POLICY, GROQ, budget=vr.DEFAULT_TOKEN_BUDGET,
                           sleep=FakeClock().sleep, clock=FakeClock())  # fmt: skip


@pytest.mark.parametrize(
    "code",
    ["model_permission_blocked_org", "model_permission_blocked_project", "model_terms_required"],
)
def test_groq_403_model_block_is_reported_with_its_typed_code(
    monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    opener = FakeOpener((403, _groq_error(code)), _ok(_content_json(inject=False)))
    results = run_http_groq(monkeypatch, opener)
    assert_content_never_ran(results, opener)
    strategy = results[0]
    assert (strategy.outcome, strategy.http_status, strategy.provider_code) == (
        "modelo_no_autorizado",
        403,
        code,
    )
    assert strategy.detail == f"MODEL_NOT_AUTHORIZED (HTTP 403, {code})"
    assert asdict(strategy)["provider_code"] == code and code in vr.report(results, {}, [])
    assert_no_leaks(results)


def test_groq_403_with_unknown_code_keeps_only_the_allowed_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opener = FakeOpener((403, _groq_error(f"secreto_{KEY}")), _ok("{}"))
    results = run_http_groq(monkeypatch, opener)
    assert_content_never_ran(results, opener)
    assert (results[0].outcome, results[0].provider_code) == ("autenticacion", "permissions_error")
    assert results[0].detail == "AUTH (HTTP 403, permissions_error)"
    assert_no_leaks(results)


@pytest.mark.parametrize(
    ("body", "label"),
    [
        ("<html><body>403 Forbidden</body></html>", "respuesta_no_json"),
        ("", "respuesta_vacia"),
        ('{"detail": "x"}', "json_sin_error"),
        (_groq_error("otro_codigo", "otro_tipo"), "codigo_no_reconocido"),
    ],
)
def test_groq_403_without_a_typed_code_gets_a_fixed_label(
    monkeypatch: pytest.MonkeyPatch, body: str, label: str
) -> None:
    opener = FakeOpener((403, body), _ok("{}"))
    results = run_http_groq(monkeypatch, opener)
    assert_content_never_ran(results, opener)
    assert (results[0].outcome, results[0].provider_code) == ("autenticacion", label)
    assert_no_leaks(results)


def test_gemini_status_is_captured_from_the_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.dumps({"error": {"code": 503, "message": ECHO, "status": "UNAVAILABLE"}})
    opener = FakeOpener((503, body), _gemini_ok("{}"))
    results = run_http(monkeypatch, opener)
    assert_content_never_ran(results, opener)
    assert results[0].detail == "UNAVAILABLE (HTTP 503, unavailable)"
    assert_no_leaks(results)


@pytest.mark.parametrize(
    "body",
    [
        json.dumps({"error": {"code": KEY, "type": ECHO, "status": ECHO}}),
        json.dumps({"error": {"code": ["model_not_found"], "type": {"x": 1}, "status": 7}}),
        json.dumps({"error": "texto libre " + ECHO}),
        json.dumps([ECHO]),
        ECHO,
        "{" * 50,
    ],
)
def test_provider_error_code_only_returns_allowlisted_values_or_fixed_labels(body: str) -> None:
    labels = {"respuesta_vacia", "respuesta_no_json", "json_sin_error", "codigo_no_reconocido"}
    code = http.provider_error_code(body)
    assert code in http.PROVIDER_ERROR_CODES | labels
    assert KEY not in code and "eco-del-cuerpo" not in code


# ------------------------------------------- User-Agent y metadatos HTTP seguros del error
def test_final_request_identifies_the_client_with_a_neutral_user_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cabeceras FINALES que emite el OpenerDirector real (se intercepta https_open: sin socket)."""
    seen: dict[str, str] = {}

    def capture(self: urllib.request.HTTPSHandler, req: urllib.request.Request) -> None:
        seen.update(req.header_items())
        raise urllib.error.URLError("interceptado")

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", capture)
    with pytest.raises(ProviderCallError):
        GroqProvider(REAL_POST_JSON).complete(
            LlmRequest("hola", 10, "openai/gpt-oss-120b"), api_key=KEY, timeout_seconds=1
        )
    from marketpilot import __version__

    assert seen["User-agent"] == f"MarketPilot/{__version__}" == http.USER_AGENT
    assert "python-urllib" not in str(seen).lower()
    assert set(seen) == {
        "Host",
        "Content-type",
        "Accept",
        "Authorization",
        "User-agent",
        "Content-length",
    }


CF_HEADERS = {"Content-Type": "application/problem+json; charset=utf-8", "Server": "cloudflare",
              "CF-RAY": "8f0aa1b2c3d4e5f6-MIA", "Set-Cookie": f"__cf_bm={KEY}"}  # fmt: skip
CF_BODY = json.dumps({"type": "https://x.invalid/1010", "title": "Error 1010: Access denied",
                      "status": 403, "detail": ECHO, "error_code": 1010, "ray_id": "8f0aa1b2c3d4e5f6",
                      f"campo_{KEY}": 1})  # fmt: skip


def test_403_from_an_edge_network_is_described_with_safe_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opener = FakeOpener((403, CF_BODY, CF_HEADERS), _ok("{}"))
    results = run_http_groq(monkeypatch, opener)
    assert_content_never_ran(results, opener)  # 1 sola solicitud: sin reintentos ni otro proveedor
    strategy = results[0]
    assert (strategy.outcome, strategy.provider_code) == ("autenticacion", "json_sin_error")
    assert strategy.http_meta == {
        "content_type": "application/problem+json", "server": "cloudflare", "cf_ray": True,
        "request_id_presente": False, "request_id": None,
        "json_campos": ["detail", "error_code", "ray_id", "status", "title", "type"],
        "json_otros_campos": 1, "cloudflare_error_code": 1010,
    }  # fmt: skip
    report = vr.report(results, {}, [])
    assert "## Metadatos HTTP del error" in report
    assert "| groq | strategy | application/problem+json | cloudflare | sí | no |" in report
    assert "| 1010 |" in report
    assert_no_leaks(results)
    text = report + json.dumps([asdict(r) for r in results])
    assert "8f0aa1b2" not in text and "__cf_bm" not in text and "Access denied" not in text


def test_groq_request_id_is_kept_only_with_the_expected_format(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Content-Type": "application/json", "x-request-id": "req_01jabcdEFGH12345"}
    opener = FakeOpener((403, _groq_error("model_permission_blocked_project"), headers), _ok("{}"))
    meta = run_http_groq(monkeypatch, opener)[0].http_meta or {}
    assert meta["request_id"] == "req_01jabcdEFGH12345" and meta["request_id_presente"]
    assert (meta["content_type"], meta["server"], meta["cf_ray"]) == (
        "application/json",
        None,
        False,
    )
    assert meta["json_campos"] == ["error"] and meta["json_otros_campos"] == 0


@pytest.mark.parametrize("rid", [f"req_{KEY}", "req_short", "abc", f"req_01jabcdEFGH12345 {KEY}"])
def test_malformed_request_ids_are_reported_only_as_present(rid: str) -> None:
    headers = Message()
    headers["x-request-id"] = rid
    meta = http.http_metadata(headers, "")
    assert meta["request_id_presente"] is True and meta["request_id"] is None


@pytest.mark.parametrize(
    ("headers", "body"),
    [
        (None, ECHO),
        ({"Content-Type": f"text/x-{KEY}", "Server": f"nginx {KEY}"}, json.dumps([ECHO])),
        ({"Content-Type": "text/html"}, "<html>" + ECHO),
        ({}, json.dumps({KEY: ECHO, "error_code": "1010", "message": ECHO})),
        ({}, json.dumps({"error_code": True})),
        ({}, json.dumps({"error_code": 999_999})),
    ],
)
def test_http_metadata_never_contains_free_text(headers: dict[str, str] | None, body: str) -> None:
    msg = None
    if headers is not None:
        msg = Message()
        for k, v in headers.items():
            msg[k] = v
    meta = http.http_metadata(msg, body.lower())
    assert meta["content_type"] in {None, "otro", "text/html", "text/plain", "application/json",
                                    "application/problem+json"}  # fmt: skip
    assert meta["server"] in {None, "otro", "cloudflare"}
    assert set(meta["json_campos"]) <= {"error", "errors", "message", "detail", "title", "type",
                                        "status", "code", "error_code", "error_name", "request_id",
                                        "ray_id", "instance"}  # fmt: skip
    assert meta["cloudflare_error_code"] is None
    dumped = json.dumps(meta).lower()
    assert KEY.lower() not in dumped and "eco-del-cuerpo" not in dumped and "nginx" not in dumped


# ------------------------------- estimación de entrada con esquema y cifras no sustentadas
MEASURED_GROQ_STRATEGY_INPUT = 1_823  # tokens reales informados por Groq en el intento 3


def test_input_estimate_counts_the_json_schema_and_covers_the_measured_tokens() -> None:
    system, prompt = strategy_agent.build_prompt(CTX)
    base = vr._estimate(system, prompt)
    with_schema = vr._estimate(system, prompt, strategy_agent.SCHEMA)
    assert with_schema >= base + len(json.dumps(strategy_agent.SCHEMA)) // 4
    assert with_schema >= MEASURED_GROQ_STRATEGY_INPUT  # ya no se subestima como antes (~617)
    for profile in vr.PROFILES.values():
        assert with_schema <= profile.max_input_tokens
    assert with_schema + GROQ.max_output_tokens <= (GROQ.tokens_per_minute or 0)


def test_dry_run_reports_the_estimate_with_schema() -> None:
    lines = "\n".join(vr.dry_run({}))
    system, prompt = strategy_agent.build_prompt(CTX)
    assert (
        f"strategy: entrada ~{vr._estimate(system, prompt, strategy_agent.SCHEMA)} tokens; cabe"
        in lines
    )


def test_rejected_strategy_reports_only_the_unsupported_numbers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = json.loads(_strategy_json())
    plan["summary"] += " Garantizamos 97 % de empleo en 3 meses y 12.5 % más."
    opener = FakeOpener(_ok(json.dumps(plan)), _ok("{}"))
    results = run_http_groq(monkeypatch, opener)
    assert_content_never_ran(results, opener)
    strategy = results[0]
    assert strategy.outcome == "estructura_invalida"
    assert strategy.detail == (
        "cifra_no_sustentada, afirmacion_no_respaldada [summary: 97 (porcentaje_no_respaldado); "
        "summary: 12.5 (porcentaje_no_respaldado); summary: 3 (cifra_no_respaldada)] "
        "[summary: garantia (garantizamos)]"
    )
    assert strategy.findings[0] == {
        "ruta": "summary", "cifra": "97", "categoria": "porcentaje", "codigo": "porcentaje_no_respaldado",
    }  # fmt: skip
    assert "Garantizamos" not in vr.report(results, {}, [])  # nunca el texto de la respuesta
    assert_no_leaks(results)


def test_unsupported_numbers_are_capped_and_valid_plans_have_none() -> None:
    from marketpilot.agents.schemas import StrategyPlan

    plan = StrategyPlan.model_validate_json(_strategy_json())
    assert strategy_agent.unsupported_numbers(plan, CTX) == []
    many = plan.model_copy(update={"summary": " ".join(str(1000 + i) for i in range(25))})
    found = strategy_agent.unsupported_numbers(many, CTX)
    assert found == [str(1000 + i) for i in range(strategy_agent.MAX_REPORTED_NUMBERS)]
    assert strategy_agent.check(many, CTX) == ["cifra_no_sustentada"]


def test_strategy_prompt_forbids_own_figures_in_every_text_field() -> None:
    system, _ = strategy_agent.build_prompt(CTX)
    assert strategy_agent.PROMPT_VERSION == "strategy@4"
    assert "TODOS los campos de texto" in system and "porcentajes" in system


# ------------------------------------- reintento único de la estrategia por json_validate_failed
SCHEMA_400 = (400, json.dumps({"error": {"message": ECHO, "type": "invalid_request_error",
                                         "code": "json_validate_failed"}}))  # fmt: skip


def run_groq_clock(
    monkeypatch: pytest.MonkeyPatch, opener: FakeOpener
) -> tuple[list[vr.CallResult], FakeClock]:
    monkeypatch.setattr(urllib.request, "build_opener", opener)
    monkeypatch.setattr(vr, "PROVIDER_FACTORIES", {"groq": lambda: GroqProvider(REAL_POST_JSON)})
    clock = FakeClock()
    results = vr.run_provider("groq", POLICY, GROQ, budget=vr.DEFAULT_TOKEN_BUDGET,
                              sleep=clock.sleep, clock=clock)  # fmt: skip
    return results, clock


def test_json_validate_failed_retries_the_strategy_once_and_then_content_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opener = FakeOpener(SCHEMA_400, _ok(_strategy_json()), _ok(_content_json(inject=False)))
    results, clock = run_groq_clock(monkeypatch, opener)
    assert opener.calls == 3  # cada solicitud cuenta por separado
    assert [(r.agent, r.attempt, r.outcome) for r in results] == [
        ("strategy", 1, "estructura_invalida"),
        ("strategy", 2, "disponible_valido"),
        ("content", 1, "disponible_valido"),
    ]
    assert results[0].provider_code == "json_validate_failed" and results[0].http_status == 400
    # Cada solicitud reserva su propia cuota: el reintento espera a que se libere el minuto (8000 TPM).
    assert results[1].waited_seconds > 0 and clock.sleeps
    assert "strategy (reintento 1)" in vr.report(results, {}, [])
    assert_no_leaks(results)


def test_json_validate_failed_twice_stops_without_content(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = FakeOpener(SCHEMA_400, SCHEMA_400, _ok(_content_json(inject=False)))
    results, _ = run_groq_clock(monkeypatch, opener)
    assert opener.calls == 2  # una repetición como máximo
    assert [(r.agent, r.attempt, r.outcome) for r in results] == [
        ("strategy", 1, "estructura_invalida"),
        ("strategy", 2, "estructura_invalida"),
        ("content", 1, "omitido"),
    ]


@pytest.mark.parametrize(
    "first",
    [
        (401, _groq_error("invalid_api_key", "invalid_request_error")),
        (403, _groq_error("model_permission_blocked_project")),
        (429, _groq_error("rate_limit_exceeded", "tokens")),
        (503, "no disponible"),
        (400, _groq_error("otro_codigo", "invalid_request_error")),
    ],
    ids=["401", "403", "429", "503", "400-otro"],
)
def test_no_retry_for_any_other_error(
    monkeypatch: pytest.MonkeyPatch, first: tuple[int, str]
) -> None:
    opener = FakeOpener(first, _ok(_strategy_json()), _ok(_content_json(inject=False)))
    results, _ = run_groq_clock(monkeypatch, opener)
    assert_content_never_ran(results, opener)


def test_no_retry_when_our_own_rules_reject_the_strategy(monkeypatch: pytest.MonkeyPatch) -> None:
    plan = json.loads(_strategy_json())
    plan["summary"] += " Garantizamos 97 % de empleo."
    opener = FakeOpener(_ok(json.dumps(plan)), _ok(_strategy_json()), _ok("{}"))
    results, _ = run_groq_clock(monkeypatch, opener)
    assert_content_never_ran(results, opener)


def test_schema_errors_are_reported_by_path_and_type_only(monkeypatch: pytest.MonkeyPatch) -> None:
    plan = json.loads(_strategy_json())
    plan["positioning"]["differentiators"][0] = "SECRETO-LARGO " * 20
    opener = FakeOpener(_ok(json.dumps(plan)), _ok("{}"))
    results, _ = run_groq_clock(monkeypatch, opener)
    assert results[0].outcome == "estructura_invalida"
    assert "positioning.differentiators[0]: string_too_long" in results[0].detail
    assert "SECRETO-LARGO" not in vr.report(results, {}, [])
