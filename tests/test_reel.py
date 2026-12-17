"""Fase 11: guion de reel con gancho, plantillas de formato y trato (tú o usted). Sin BD ni modelos."""

import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from marketpilot.agents import content, reel, simulated
from marketpilot.agents.context import AgentContext
from marketpilot.agents.schemas import ContentBundle
from marketpilot.claims.verifier import verify
from marketpilot.llm.base import InvalidOutputError
from tests.test_content_package import CTX


def _reel(ctx: AgentContext = CTX) -> dict[str, Any]:
    pieces = simulated.content(ctx, inject_unsupported_claim=False)["pieces"]
    return next(p for p in pieces if p["format"] == "reel")


@pytest.mark.parametrize("template", reel.TEMPLATE_IDS)
@pytest.mark.parametrize("tone", ["cercano", "Profesional, trato de usted"])
def test_every_template_meets_the_reel_rules_in_both_treatments(template: str, tone: str) -> None:
    beats = reel.build(template, "Curso ficticio de Python", tone)
    script = [(b["say"], b["on_screen"]) for b in beats]
    assert reel.rule_problems(script, reel.cta_for(tone)) == []
    assert reel.MIN_SCENES <= len(beats) <= reel.MAX_SCENES
    assert len(beats[0]["say"].split()) <= reel.MAX_HOOK_WORDS
    assert all(len(b["on_screen"].split()) <= reel.MAX_SCREEN_WORDS for b in beats)
    assert not any(ch.isdigit() for b in beats for ch in b["say"] + b["on_screen"])


def test_treatment_follows_the_company_tone() -> None:
    assert reel.uses_usted("Profesional, directo y práctico, tratando de «usted»")
    assert not reel.uses_usted("Cercano y juvenil")
    tu = " ".join(b["say"] for b in reel.build("tutorial_3_pasos", "Consultoría", "cercano"))
    usted = " ".join(b["say"] for b in reel.build("tutorial_3_pasos", "Consultoría", "usted"))
    assert "define" in tu and "defina" in usted and "Escríbenos" in tu and "Escríbanos" in usted


def test_default_template_follows_the_chosen_angle_unless_a_person_picked_one() -> None:
    assert reel.template_for(None, 0) == "pregunta_incomoda"
    assert reel.template_for(None, 2) == "tres_errores"
    assert reel.template_for("pov", 2) == "pov"
    assert reel.template_for("no-existe", None) == reel.BY_ANGLE[0]


def test_simulated_reel_records_its_template_and_passes_the_verifier() -> None:
    piece = _reel()
    assert piece["reel_template"] in reel.TEMPLATE_IDS and len(piece["script"]) >= reel.MIN_SCENES
    plan = {"reel_template": "mito_o_realidad", "chosen_angle": 1, "angles": []}
    assert _reel(replace(CTX, strategy=plan))["reel_template"] == "mito_o_realidad"
    bundle = ContentBundle.model_validate(simulated.content(CTX, inject_unsupported_claim=False))
    assert verify(bundle, CTX.facts).passed


def _rejects(mutate: Callable[[dict[str, Any]], None]) -> list[str]:
    raw = simulated.content(CTX, inject_unsupported_claim=False)
    mutate(next(p for p in raw["pieces"] if p["format"] == "reel"))
    with pytest.raises(InvalidOutputError) as info:
        content.parse(json.dumps(raw, ensure_ascii=False), CTX)
    return info.value.reasons  # type: ignore[attr-defined,no-any-return]


def test_reel_rules_reject_a_long_hook_long_screen_text_few_scenes_or_no_call_to_action() -> None:
    def long_hook(p: dict[str, Any]) -> None:
        p["script"][0]["say"] = "Una pregunta demasiado larga para abrir un reel de forma breve hoy"

    def long_screen(p: dict[str, Any]) -> None:
        p["script"][1]["on_screen"] = "Texto en pantalla que tiene demasiadas palabras seguidas"

    def few(p: dict[str, Any]) -> None:
        p["script"] = p["script"][:4]

    def no_cta(p: dict[str, Any]) -> None:
        p["script"][-1]["say"] = "Gracias por ver."

    assert "reel_gancho_largo" in _rejects(long_hook)
    assert "reel_texto_pantalla_largo" in _rejects(long_screen)
    assert "reel_sin_guion" in _rejects(few)
    assert "reel_sin_llamada" in _rejects(no_cta)


def test_the_prompt_asks_for_the_treatment_the_profile_tone_requires() -> None:
    facts = tuple(
        replace(f, tone="Profesional, tratando de usted") if f.kind == "business_profile" else f
        for f in CTX.facts
    )
    system, _ = content.build_prompt(replace(CTX, facts=facts))
    assert 'trata de "usted"' in system and "{trato" not in system
    assert 'trata de "tú"' in content.build_prompt(CTX)[0]
