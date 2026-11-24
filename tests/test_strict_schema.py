"""Esquema enviado a Groq en modo estricto y diagnóstico seguro de errores de esquema (sin red)."""

import copy
import json
from typing import Any

import pytest
from pydantic import ValidationError

from marketpilot.agents import content, simulated, strategy
from marketpilot.agents.schemas import StrategyPlan, schema_error_findings
from marketpilot.evaluation.scenarios import scenarios
from marketpilot.llm.base import InvalidOutputError
from marketpilot.llm.providers import strict_schema

AURORA = next(s.context for s in scenarios() if s.key == "educacion")
ALLOWED = {"type", "properties", "required", "additionalProperties", "items", "enum", "anyOf"}


def _objects(node: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if "properties" in node:
            out.append(node)
        for key, value in node.items():
            if key != "properties":
                out += _objects(value)
            else:
                for sub in value.values():
                    out += _objects(sub)
    elif isinstance(node, list):
        for value in node:
            out += _objects(value)
    return out


def _keywords(node: Any) -> set[str]:
    if isinstance(node, list):
        return set().union(*(_keywords(v) for v in node)) if node else set()
    if not isinstance(node, dict):
        return set()
    found = {k for k in node if k != "properties"}
    for key, value in node.items():
        if key == "properties":
            for sub in value.values():
                found |= _keywords(sub)
        else:
            found |= _keywords(value)
    return found


@pytest.mark.parametrize("schema", [strategy.SCHEMA, content.SCHEMA], ids=["strategy", "content"])
def test_strict_schema_meets_groq_requirements(schema: dict[str, Any]) -> None:
    strict = strict_schema(schema)
    objects = _objects(strict)
    assert objects  # hay objetos que comprobar
    for obj in objects:  # documentado: todos requeridos y sin propiedades adicionales
        assert obj["required"] == list(obj["properties"])
        assert obj["additionalProperties"] is False
    assert _keywords(strict) <= ALLOWED  # solo palabras clave documentadas


def test_strict_schema_does_not_modify_the_original() -> None:
    before = copy.deepcopy(strategy.SCHEMA)
    strict_schema(strategy.SCHEMA)
    assert before == strategy.SCHEMA


def test_const_becomes_a_single_value_enum() -> None:
    strict = strict_schema(strategy.SCHEMA)
    assert strict["properties"]["schema_version"] == {"type": "string", "enum": ["strategy.v1"]}
    assert strict["properties"]["budget_basis"]["enum"] == ["propuesta"]


def test_pydantic_still_enforces_the_constraints_dropped_from_the_sent_schema() -> None:
    data = json.loads(simulated.render("strategy", AURORA, inject_unsupported_claim=False))
    data["positioning"]["differentiators"][0] = "x" * 161  # supera 160
    data["segments"] = []  # mínimo 1
    with pytest.raises(InvalidOutputError) as exc:
        strategy.parse(json.dumps(data), AURORA)
    found = exc.value.schema_errors  # type: ignore[attr-defined]
    assert {"ruta": "positioning.differentiators[0]", "tipo": "string_too_long"} in found
    assert {"ruta": "segments", "tipo": "too_short"} in found


def test_schema_diagnostics_never_include_the_value() -> None:
    marker_text = "TEXTO-QUE-NO-DEBE-APARECER " * 10
    data = json.loads(simulated.render("strategy", AURORA, inject_unsupported_claim=False))
    data["summary"] = marker_text * 3
    data["kpis"][0]["unexpected"] = marker_text
    try:
        StrategyPlan.model_validate(data)
    except ValidationError as exc:
        found = schema_error_findings(exc)
    assert found and "TEXTO-QUE-NO-DEBE" not in json.dumps(found)
    assert {f["tipo"] for f in found} == {"string_too_long", "extra_forbidden"}


def test_invalid_json_reports_a_schema_diagnostic_without_text() -> None:
    with pytest.raises(InvalidOutputError) as exc:
        content.parse('{"schema_version": "content_bundle.v1", "pieces": "no-lista"}', AURORA)
    assert exc.value.schema_errors == [  # type: ignore[attr-defined]
        {"ruta": "pieces", "tipo": "list_type"}
    ]


def test_prompts_carry_the_length_rules_dropped_from_the_strict_schema() -> None:
    for module in (strategy, content):
        assert "160 caracteres" in module.SYSTEM and "600 caracteres" in module.SYSTEM
    assert strategy.PROMPT_VERSION == "strategy@4" and content.PROMPT_VERSION == "content@3"


def test_property_names_that_look_like_keywords_are_kept() -> None:
    # Regresión (validación real con Groq, intento 7): un campo llamado "description" desaparecía del
    # esquema enviado y el modelo lo omitía.
    strict = strict_schema(strategy.SCHEMA)
    segment = strict["properties"]["segments"]["items"]
    assert "description" in segment["properties"] and "description" in segment["required"]
    kpi = strict["properties"]["kpis"]["items"]
    assert {"name", "description", "measurement"} <= set(kpi["required"])
    custom = strict_schema(
        {"type": "object", "properties": {"title": {"type": "string", "title": "x"}}}
    )
    assert custom["properties"] == {"title": {"type": "string"}} and custom["required"] == ["title"]
