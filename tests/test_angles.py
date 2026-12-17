"""Fase 15c: tres ángulos de campaña en la estrategia; la persona elige uno. Sin base de datos ni modelos."""

import json
from typing import Any

import pytest
from pydantic import ValidationError

from marketpilot.agents import content, simulated, strategy
from marketpilot.agents.schemas import StrategyPlan
from marketpilot.evaluation.scenarios import scenarios
from marketpilot.llm.base import InvalidOutputError
from marketpilot.llm.providers import strict_schema

CTX = next(s.context for s in scenarios() if s.key == "educacion")


def _plan(**over: Any) -> dict[str, Any]:
    body = simulated.strategy(CTX)
    body.update(over)
    return body


def _parse(body: dict[str, Any]) -> StrategyPlan:
    return strategy.parse(json.dumps(body), CTX)


def test_simulated_strategy_has_three_distinct_angles_and_passes_every_rule() -> None:
    plan = _parse(_plan())
    assert len(plan.angles) == 3 and len({a.name for a in plan.angles}) == 3
    assert all(a.hook.endswith("?") for a in plan.angles)  # pregunta, no promesa
    assert strategy.check(plan, CTX) == []


def test_the_model_cannot_choose_the_angle() -> None:
    assert (
        _parse(_plan(chosen_angle=2)).chosen_angle is None
    )  # se descarta, sin gastar otra llamada


def test_exactly_three_angles_are_required_from_the_agent() -> None:
    wrong: list[list[dict[str, Any]]] = [[], _plan()["angles"][:2]]
    for angles in wrong:
        with pytest.raises(InvalidOutputError) as exc:
            _parse(_plan(angles=angles))
        assert "tres_angulos_requeridos" in exc.value.reasons  # type: ignore[attr-defined]


def test_old_strategies_without_angles_still_validate_and_can_be_edited() -> None:
    body = _plan()
    body.pop("angles")
    body.pop("chosen_angle")
    plan = StrategyPlan.model_validate(body)
    assert plan.angles == [] and plan.chosen_angle is None and strategy.check(plan, CTX) == []


def test_chosen_angle_must_exist_and_stay_in_range() -> None:
    plan = StrategyPlan.model_validate(_plan())
    assert strategy.check(plan.model_copy(update={"chosen_angle": 1}), CTX) == []
    assert "angulo_elegido_inexistente" in strategy.check(
        plan.model_copy(update={"angles": [], "chosen_angle": 0}), CTX
    )
    with pytest.raises(ValidationError):
        StrategyPlan.model_validate(_plan(chosen_angle=3))
    with pytest.raises(ValidationError):
        StrategyPlan.model_validate(_plan(angles=_plan()["angles"] * 2))  # más de tres


def test_angle_texts_are_verified_like_any_public_text() -> None:
    angles = _plan()["angles"]
    angles[0]["hook"] = "¿Quiere un 50 % de descuento garantizado?"
    plan = StrategyPlan.model_validate(_plan(angles=angles))
    problems = strategy.check(plan, CTX)
    assert "cifra_no_sustentada" in problems or "afirmacion_no_respaldada" in problems
    paths = {
        f["ruta"] for f in strategy.claim_findings(plan, CTX) + strategy.figure_findings(plan, CTX)
    }
    assert any(p.startswith("angles[0]") for p in paths)


def test_the_model_never_sees_chosen_angle_but_must_emit_angles() -> None:
    assert "chosen_angle" not in strategy.SCHEMA["properties"]
    strict = strict_schema(strategy.SCHEMA)
    assert "angles" in strict["required"] and "chosen_angle" not in strict["required"]
    assert "angles" in strategy.SYSTEM and strategy.PROMPT_VERSION == "strategy@6"


def test_content_receives_only_the_chosen_angle() -> None:
    plan = StrategyPlan.model_validate(_plan(chosen_angle=1)).model_dump(mode="json")
    compact = content.compact_strategy(plan)
    assert compact is not None
    chosen = compact["angulo_elegido"]
    assert chosen["nombre"] == "Caso práctico" and set(chosen) == {"nombre", "idea", "gancho"}
    blob = json.dumps(compact, ensure_ascii=False)
    assert (
        "Pregunta previa" not in blob and "Error común" not in blob
    )  # los otros dos no se redactan


def test_content_gets_no_angle_when_none_was_chosen_or_the_plan_is_old() -> None:
    plan = StrategyPlan.model_validate(_plan()).model_dump(mode="json")
    assert "angulo_elegido" not in (content.compact_strategy(plan) or {})
    plan["chosen_angle"] = 7  # índice fuera de rango: se ignora, no rompe
    assert "angulo_elegido" not in (content.compact_strategy(plan) or {})
    assert content.PROMPT_VERSION == "content@8" and "angulo_elegido" in content.SYSTEM


def test_simulated_content_opens_every_piece_with_the_chosen_hook_only() -> None:
    from dataclasses import replace

    plan = StrategyPlan.model_validate(_plan(chosen_angle=1)).model_dump(mode="json")
    ctx = replace(CTX, strategy=plan)
    pieces = simulated.content(ctx, inject_unsupported_claim=False)["pieces"]
    hook = plan["angles"][1]["hook"]
    main = [p for p in pieces if p["id"].count("-") == 1]  # una por canal; el resto es el paquete
    assert main and all(p["body"].startswith(hook) for p in main)
    others = [plan["angles"][0]["hook"], plan["angles"][2]["hook"]]
    blob = json.dumps(pieces, ensure_ascii=False)
    assert not any(o in blob for o in others)  # ninguna pieza del paquete cuenta otro ángulo
    plain = simulated.content(CTX, inject_unsupported_claim=False)["pieces"]
    assert not any(
        "¿" in p["body"] for p in plain if p["id"].count("-") == 1
    )  # sin ángulo elegido no se añade nada


def test_one_idea_becomes_reel_carousel_post_and_story_without_repeating_the_text() -> None:
    """Fase 16e: reaprovechar una idea no es copiar el mismo texto entre piezas del mismo canal."""
    import re
    from dataclasses import replace

    from marketpilot.agents.schemas import ContentBundle, piece_texts
    from marketpilot.claims.textnorm import normalize

    plan = StrategyPlan.model_validate(_plan(chosen_angle=1)).model_dump(mode="json")
    bundle = ContentBundle.model_validate(
        simulated.content(replace(CTX, strategy=plan), inject_unsupported_claim=False)
    )
    instagram = [p for p in bundle.pieces if p.channel == "instagram"]
    assert {p.format for p in instagram} >= {"post", "reel", "historia"} and any(
        p.slides for p in instagram
    )
    seen: dict[str, set[str]] = {}
    for piece in instagram:
        for field, text in piece_texts(piece).items():
            if field in ("cta", "hashtags") or field.endswith("_cta"):
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", text):
                key = normalize(sentence).strip(" .¿?!")
                if len(key.split()) >= 3 and "escribenos" not in key and "escribanos" not in key:
                    seen.setdefault(key, set()).add(piece.id)
    assert {k: v for k, v in seen.items() if len(v) > 1} == {}
