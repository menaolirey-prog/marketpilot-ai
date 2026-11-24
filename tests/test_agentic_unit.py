"""Block 1 unit tests (no database, no network): provider tool mapping, tool contracts, limiter,
Research grounding validation, Sales reply verification and the DEMO simulator."""

import json
import uuid
from typing import Any

import pytest
from fastapi import HTTPException

from marketpilot.agentic.toolset import TOOLS
from marketpilot.agentic.trace import sanitize
from marketpilot.agents import research, sales, simulated_tools
from marketpilot.api.ratelimit import AgentLimiter
from marketpilot.evaluation.scenarios import scenarios
from marketpilot.llm.base import LlmConfigError, LlmRequest, ProviderCallError
from marketpilot.llm.providers import GeminiProvider, GroqProvider

AURORA = next(s.context for s in scenarios() if s.key == "educacion")
KEY = "FAKE-KEY-solo-pruebas"


class Transport:
    def __init__(self, response: dict[str, Any]) -> None:
        self.response = response
        self.body: dict[str, Any] = {}

    def __call__(self, url: str, headers: Any, body: Any, timeout: float) -> Any:
        self.body = dict(body)
        return self.response


def req(**kw: Any) -> LlmRequest:
    base: dict[str, Any] = {"prompt": "p", "max_tokens": 100, "model": "openai/gpt-oss-120b"}
    base.update(kw)
    return LlmRequest(**base)


TOOL_DEFS = tuple(TOOLS[n].provider_definition() for n in ("kb_search", "get_offer"))


# ------------------------------------------------------------------ provider mapping
def test_groq_sends_local_tools_and_parses_tool_calls() -> None:
    t = Transport({"choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [
        {"id": "call_1", "type": "function", "function": {"name": "kb_search",
                                                          "arguments": '{"query": "curso"}'}}]}}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 7}})  # fmt: skip
    messages = ({"role": "user", "content": "hola"},)
    r = GroqProvider(t).complete(
        req(messages=messages, tools=TOOL_DEFS), api_key=KEY, timeout_seconds=5
    )
    assert t.body["tools"] == list(TOOL_DEFS) and t.body["tool_choice"] == "auto"
    assert t.body["messages"] == [{"role": "user", "content": "hola"}]
    assert "response_format" not in t.body and "parallel_tool_calls" not in t.body
    assert [(c.id, c.name, json.loads(c.arguments)) for c in r.tool_calls] == [
        ("call_1", "kb_search", {"query": "curso"})
    ]
    assert (r.text, r.tokens_in, r.tokens_out) == ("", 50, 7)


def test_groq_never_combines_tools_with_structured_outputs() -> None:
    with pytest.raises(LlmConfigError) as exc:
        GroqProvider(Transport({})).complete(
            req(tools=TOOL_DEFS, json_schema={"type": "object"}), api_key=KEY, timeout_seconds=5
        )
    assert exc.value.code == "TOOLS_WITH_SCHEMA"


@pytest.mark.parametrize(
    "calls",
    [[{"id": 1, "function": {"name": "x", "arguments": "{}"}}], [{"id": "a"}], "nope",
     [{"id": "a", "function": {"name": "x", "arguments": "{}"}}] * 9],
)  # fmt: skip
def test_malformed_tool_calls_are_rejected(calls: Any) -> None:
    t = Transport({"choices": [{"message": {"content": None, "tool_calls": calls}}]})
    with pytest.raises(ProviderCallError):
        GroqProvider(t).complete(req(tools=TOOL_DEFS), api_key=KEY, timeout_seconds=5)


def test_gemini_rejects_tools_explicitly_without_fallback() -> None:
    with pytest.raises(LlmConfigError) as exc:
        GeminiProvider(Transport({})).complete(req(tools=TOOL_DEFS), api_key=KEY, timeout_seconds=5)
    assert exc.value.code == "TOOLS_NOT_SUPPORTED"


# ------------------------------------------------------------------ tool contracts
def test_tool_definitions_are_strict_and_never_expose_tenant_or_actor() -> None:
    for spec in TOOLS.values():
        params = spec.provider_definition()["function"]["parameters"]
        assert params["additionalProperties"] is False
        assert not {"tenant_id", "tenant", "user_id", "actor", "conversation_id"} & set(
            params["properties"]
        )
    assert TOOLS["request_human_handoff"].effect == "write"
    assert TOOLS["request_human_handoff"].agents == frozenset({"sales"})
    with pytest.raises(ValueError):
        TOOLS["kb_search"].args_model.model_validate({"query": "x", "tenant_id": str(uuid.uuid4())})


def test_trace_details_are_sanitised_and_bounded() -> None:
    assert sanitize({"a": "x" * 500})["a"] == "x" * 200
    assert sanitize({"big": ["y" * 200] * 200}) == {"big": ["y" * 200] * 20}
    assert sanitize({f"k{i}": ["z" * 200] * 20 for i in range(30)}) == {"truncated": True}


# ------------------------------------------------------------------ limiter
def test_limiter_per_user_per_tenant_and_concurrency() -> None:
    now = [0.0]
    lim = AgentLimiter(per_user=2, per_tenant=3, concurrent_per_tenant=1, clock=lambda: now[0])
    t, u1, u2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    for _ in range(2):
        with lim.slot(t, u1):
            pass
    with pytest.raises(HTTPException) as exc, lim.slot(t, u1):
        pass
    assert exc.value.status_code == 429 and exc.value.detail == "rate_limited"
    with lim.slot(t, u2), pytest.raises(HTTPException) as busy, lim.slot(t, uuid.uuid4()):
        pass
    assert busy.value.detail in ("agent_busy", "rate_limited")
    now[0] = 61.0  # la ventana se libera
    with lim.slot(t, u1):
        pass


# ------------------------------------------------------------------ Research grounding
SRC: dict[str, Any] = {"id": str(uuid.uuid4()), "competitor": "Escuela Delta", "content": "Escuela Delta ofrece bootcamps "
       "intensivos de programación. Sus clases son nocturnas.", "synthetic": True}  # fmt: skip


def _report(**over: Any) -> research.ResearchReport:
    body: dict[str, Any] = {"schema_version": "research.v1", "summary": "s", "opportunities": [],
                            "missing_information": [], "competitors": [{"name": "Escuela Delta",
                            "messages": [], "value_propositions": [{"statement": "Bootcamps",
                            "source_id": SRC["id"], "evidence": "ofrece bootcamps intensivos"}]}]}  # fmt: skip
    body.update(over)
    return research.ResearchReport.model_validate(body)


def test_research_validation_accepts_verbatim_evidence() -> None:
    assert research.validate(_report(), {SRC["id"]: SRC}, set()) == []


def test_research_validation_flags_fabrication() -> None:
    bad = _report(competitors=[{"name": "Academia Fantasma", "messages": [], "value_propositions": [
        {"statement": "x", "source_id": SRC["id"], "evidence": "garantiza empleo"},
        {"statement": "y", "source_id": str(uuid.uuid4()), "evidence": "x"}]}],
        opportunities=[{"statement": "o", "rationale": "r", "source_ids": [],
                        "kb_version_ids": [str(uuid.uuid4())]}])  # fmt: skip
    problems = research.validate(bad, {SRC["id"]: SRC}, set())
    assert "competitors[0].name:competidor_sin_fuente" in problems
    assert "competitors[0].value_propositions[0]:evidencia_no_literal" in problems
    assert "competitors[0].value_propositions[1]:fuente_no_aportada" in problems
    assert "opportunities[0]:kb_no_autorizada" in problems


def test_demo_research_report_passes_its_own_validation() -> None:
    body = simulated_tools.research_report({"sources": [SRC], "own_offers": []})
    assert (
        research.validate(research.ResearchReport.model_validate(body), {SRC["id"]: SRC}, set())
        == []
    )


# ------------------------------------------------------------------ Sales reply checks
def test_sales_reply_verification_uses_det2() -> None:
    course = next(f for f in AURORA.facts if f.price_amount is not None)
    ok = f"{course.title}: precio registrado {course.price_amount} USD."
    assert sales.verify_reply(ok, [course.version_id], AURORA.facts) == []
    bad = sales.verify_reply("Solo hoy 50% de descuento y empleo garantizado.", [], AURORA.facts)
    assert {f["category"] for f in bad} >= {"urgencia", "porcentaje", "descuento"}


def test_demo_sales_tool_turn_routes_to_handoff_or_search() -> None:
    handoff = simulated_tools.simulate(req(tools=TOOL_DEFS, context={"agent": "sales"},
                                           messages=({"role": "user", "content": "Tengo una queja"},)))  # fmt: skip
    assert handoff[1][0].name == "request_human_handoff"
    assert json.loads(handoff[1][0].arguments)["reason"] == "queja"
    search = simulated_tools.simulate(req(tools=TOOL_DEFS, context={"agent": "sales"},
                                          messages=({"role": "user", "content": "Precio del curso"},)))  # fmt: skip
    assert search[1][0].name == "kb_search"
    done = simulated_tools.simulate(req(tools=TOOL_DEFS, context={"agent": "sales"},
                                        messages=({"role": "tool", "content": "{}"},)))  # fmt: skip
    assert done[1] == ()
