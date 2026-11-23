"""Procedimiento de validación real: guardas y clasificación de resultados con transporte FALSO.

Ninguna prueba toca la red: `post_json` se sustituye por un transporte que falla si se usa sin querer.
"""

from collections.abc import Mapping
from typing import Any

import pytest

from marketpilot.agents import simulated
from marketpilot.agents.context import AgentContext
from marketpilot.core.config import ProviderPolicy
from marketpilot.evaluation import validate_real as vr
from marketpilot.evaluation.scenarios import scenarios
from marketpilot.llm.base import InvalidOutputError, ProviderCallError, RateLimitError
from marketpilot.llm.providers import GroqProvider

KEY = "FAKE-KEY-validacion-0000"
POLICY = ProviderPolicy(enabled=True, free_tier_confirmed=True, api_key_env="GROQ_API_KEY",  # pragma: allowlist secret
                        default_model="openai/gpt-oss-120b", verified_source="prueba")  # fmt: skip
CTX = next(s.context for s in scenarios() if s.key == "educacion")


def _ok(text: str) -> dict[str, Any]:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 900, "completion_tokens": 400}}  # fmt: skip


def _strategy_json() -> str:
    return simulated.render("strategy", CTX, inject_unsupported_claim=False)


def _content_json(inject: bool) -> str:
    c = AgentContext(CTX.brief, CTX.facts, 1, {}, {"content_attempt": 1})
    return simulated.render("content", c, inject_unsupported_claim=inject)


class Script:
    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    def __call__(
        self, url: str, headers: Mapping[str, str], body: Mapping[str, Any], timeout: float
    ) -> Any:
        self.calls += 1
        assert timeout == 90 and "temperature" not in body.get("generationConfig", {})
        out = self.outcomes.pop(0)
        if isinstance(out, BaseException):
            raise out
        return out


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*a: object, **k: object) -> None:
        raise AssertionError("la red no debe usarse en estas pruebas")

    monkeypatch.setattr("marketpilot.llm.http.post_json", forbidden)
    monkeypatch.setenv("GROQ_API_KEY", KEY)


def run_with(
    monkeypatch: pytest.MonkeyPatch, script: Script, budget: int = vr.DEFAULT_TOKEN_BUDGET
) -> list[vr.CallResult]:
    monkeypatch.setattr(vr, "PROVIDER_FACTORIES", {"groq": lambda: GroqProvider(script)})
    return vr.run_provider(
        "groq", POLICY, max_output=vr.DEFAULT_MAX_OUTPUT_TOKENS, timeout=90, budget=budget
    )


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


def test_cli_without_authorization_is_a_dry_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MARKETPILOT_RUN_EXTERNAL_LLM_TESTS", "1")
    assert vr.main(["--providers", "groq,gemini"]) == 0
    out = capsys.readouterr().out
    assert "Modo seco" in out and "**groq**" in out and KEY not in out


def test_valid_strategy_and_blocked_content_with_real_token_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = Script(_ok(_strategy_json()), _ok(_content_json(inject=True)))
    results = run_with(monkeypatch, script)
    assert [(r.agent, r.outcome) for r in results] == [
        ("strategy", "disponible_valido"),
        ("content", "afirmacion_bloqueada"),
    ]
    assert script.calls == 2 and all((r.tokens_in, r.tokens_out) == (900, 400) for r in results)
    assert results[1].findings and results[1].spanish["veredicto"] == "español"


def test_valid_content_passes_the_mandatory_verifier(monkeypatch: pytest.MonkeyPatch) -> None:
    results = run_with(monkeypatch, Script(_ok(_strategy_json()), _ok(_content_json(inject=False))))
    assert [r.outcome for r in results] == [
        "disponible_valido",
        "disponible_valido",
    ] and not results[1].findings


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
    assert [(r.agent, r.outcome) for r in results] == [("strategy", outcome)] and script.calls == 1


def test_structurally_invalid_responses_are_classified(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(_ok('{"schema_version": "strategy.v1"'), InvalidOutputError())
    results = run_with(monkeypatch, script)
    assert [r.outcome for r in results] == ["estructura_invalida", "estructura_invalida"]


def test_internal_budget_stops_before_calling(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script()
    results = run_with(monkeypatch, script, budget=1000)
    assert [r.outcome for r in results] == ["presupuesto_excedido"] and script.calls == 0


def test_spanish_check_flags_english_output() -> None:
    assert (
        vr.spanish_check(
            [
                "The best course for you and your team, with the most useful projects of the year and more"
            ]
            * 3
        )["veredicto"]
        == "revisar"
    )
