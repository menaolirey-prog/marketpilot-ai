"""Contexto compacto de la estrategia para Content Agent (sin red, sin LLM, sin BD).

La estrategia completa sigue en la BD; al redactor solo llega lo que necesita, y el prompt cabe en el
tope de entrada de Groq con la estrategia real más larga observada (intento 5, Academia Aurora).
"""

import copy
import json
from typing import Any

from marketpilot.agents import content, simulated
from marketpilot.agents.context import AgentContext
from marketpilot.agents.schemas import StrategyPlan
from marketpilot.claims import verifier
from marketpilot.evaluation import validate_real as vr
from marketpilot.evaluation.scenarios import scenarios

AURORA = next(s.context for s in scenarios() if s.key == "educacion")


def _long_strategy() -> dict[str, Any]:
    """Estrategia válida y larga (todas las secciones llenas), como la del intento 5."""
    data = json.loads(simulated.render("strategy", AURORA, inject_unsupported_claim=False))
    filler = "Texto de prueba para ocupar espacio en la estrategia ficticia de Academia Aurora"
    data["hypotheses"] = [{"statement": filler, "how_to_validate": filler}] * 3
    data["assumptions"] = [filler] * 4
    data["recommendations"] = [filler] * 4
    data["missing_information"] = [filler] * 3
    for line in data["budget_allocation"]:
        line["rationale"] = filler
    for ch in data["channels"]:
        ch["rationale"] = filler
    return StrategyPlan.model_validate(data).model_dump(mode="json")


def test_compact_strategy_keeps_what_the_writer_needs() -> None:
    full = _long_strategy()
    out = content.compact_strategy(full)
    assert out is not None
    assert set(out) == {"resumen", "hechos_verificados", "segmentos", "posicionamiento",
                        "mensajes_de_valor", "canales", "restricciones"}  # fmt: skip
    assert out["resumen"] == full["summary"]
    assert out["posicionamiento"] == full["positioning"]
    assert out["mensajes_de_valor"] == full["value_messages"]  # con sus kb_version_ids
    assert [f["kb_version_id"] for f in out["hechos_verificados"]] == [
        f["kb_version_id"] for f in full["verified_facts"]
    ]
    assert set(out["canales"]) == {c["channel"] for c in full["channels"]}
    assert len(out["restricciones"]) == len(full["risks"])


def test_compact_strategy_drops_what_is_not_written() -> None:
    text = json.dumps(content.compact_strategy(_long_strategy()), ensure_ascii=False)
    assert "Texto de prueba" not in text  # hipótesis, supuestos, recomendaciones, justificaciones
    for key in ("hypotheses", "assumptions", "budget_allocation", "kpis", "recommendations",
                "missing_information", "budget_basis"):  # fmt: skip
        assert key not in text


def test_the_stored_strategy_is_not_modified() -> None:
    full = _long_strategy()
    before = copy.deepcopy(full)
    ctx = AgentContext(AURORA.brief, AURORA.facts, 1, full, {})
    content.build_prompt(ctx)
    assert full == before and ctx.strategy == before


def test_empty_strategy_stays_empty() -> None:
    assert content.compact_strategy(None) is None
    assert content.compact_strategy({}) == {}


def test_content_prompt_fits_the_groq_input_cap_with_a_long_strategy() -> None:
    ctx = AgentContext(AURORA.brief, AURORA.facts, 1, _long_strategy(), {})
    system, prompt = content.build_prompt(ctx)
    need = vr._estimate(system, prompt, content.SCHEMA)  # incluye esquema y margen (INPUT_OVERHEAD)
    groq = vr.PROFILES["groq"]
    assert need <= groq.max_input_tokens - 300  # margen sobre el tope de 3000
    assert groq.max_input_tokens == 3_000  # tope ampliado en la Fase 15c (estrategia con ángulos)


def test_the_verifier_still_rejects_invented_commercial_claims() -> None:
    # El verificador usa la KB autorizada, no la estrategia: compactarla no le quita evidencia.
    ctx = AgentContext(AURORA.brief, AURORA.facts, 1, _long_strategy(), {"content_attempt": 1})
    raw = simulated.render("content", ctx, inject_unsupported_claim=True)
    bundle = content.parse(raw, ctx)
    assert not verifier.verify(bundle, AURORA.facts).passed
    clean = content.parse(
        simulated.render("content", AURORA, inject_unsupported_claim=False), AURORA
    )
    assert verifier.verify(clean, AURORA.facts).passed
