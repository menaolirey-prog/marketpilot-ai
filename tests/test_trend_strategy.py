"""Fase 15b: temas desde el catálogo de cada empresa y mejores oportunidades como DATOS para la estrategia."""

import dataclasses
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from marketpilot.agents import strategy
from marketpilot.evaluation.scenarios import scenarios
from marketpilot.trends import analysis
from marketpilot.trends import context as trend_context

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
CTX = next(s.context for s in scenarios() if s.key == "educacion")
CATALOG = [
    ("Curso de Python para analistas", "Aprenda Python con casos"),
    ("Diplomado ejecutivo", "Solo palabras genéricas"),  # sin palabra distintiva: no genera tema
]


def _news(n: int, host: str, title: str, days: int = 1) -> dict[str, Any]:
    return {
        "title": title, "url": f"https://{host}/{n}", "summary": "",
        "published_at": NOW - timedelta(days=days), "fetched_at": NOW, "source": host,
    }  # fmt: skip


def _python_news() -> list[dict[str, Any]]:
    return [
        _news(i, f"s{i % 3}.example", f"Python lanza una nueva versión con mejoras {i}")
        for i in range(5)
    ]


def test_topics_come_from_the_catalog_and_skip_generic_names() -> None:
    topics = analysis.catalog_topics(CATALOG)
    assert [t.label for t in topics] == ["Curso de Python para analistas"]
    t = topics[0]
    assert t.key.startswith("cat-") and t.hook.endswith("?")  # pregunta, no afirmación
    assert "Hipótesis" not in t.angle and "Python" in t.angle


def test_duplicate_catalog_names_make_one_topic() -> None:
    assert len(analysis.catalog_topics([CATALOG[0], CATALOG[0]])) == 1


def test_catalog_topic_becomes_an_opportunity_only_when_news_mention_it() -> None:
    found = analysis.opportunities(_python_news(), CATALOG, NOW, catalog=CATALOG)
    mine = [o for o in found if o["origin"] == "catalogo"]
    assert len(mine) == 1 and mine[0]["topic"] == "Curso de Python para analistas"
    assert mine[0]["relevance"] in ("media", "alta") and mine[0]["angle"]
    unrelated = [_news(1, "a.example", "Elecciones en otro país")]
    assert analysis.opportunities(unrelated, CATALOG, NOW, catalog=CATALOG) == []


def test_without_catalog_behaviour_is_unchanged() -> None:
    assert [
        o for o in analysis.opportunities(_python_news(), CATALOG, NOW) if o["origin"] == "catalogo"
    ] == []


def test_strategy_data_is_compact_capped_and_carries_no_headlines_or_links() -> None:
    news = _python_news()
    ranked = analysis.opportunities(news, CATALOG, NOW, catalog=CATALOG)
    data = analysis.for_strategy(ranked * 3, limit=3)
    assert len(data) == 3
    blob = json.dumps(data, ensure_ascii=False)
    assert "https://" not in blob and "versión con mejoras" not in blob  # sin titulares ni enlaces
    assert set(data[0]) == {
        "tema", "origen", "angulo", "gancho", "formatos", "canales", "senal", "relevancia",
        "fuentes_independientes", "oferta_relacionada",
    }  # fmt: skip
    assert data[0]["fuentes_independientes"] == 3


def test_business_profile_is_not_an_offering_for_topics() -> None:
    from marketpilot.agents.context import KbFact

    def fact(kind: str, title: str) -> KbFact:
        return KbFact("v", "e", kind, "k", 1, title, "desc", None, None, (), "", (), None)

    facts = [fact("business_profile", "Academia Aurora Python"), fact("service", "Curso de Python")]
    assert [t for t, _ in trend_context.catalog_pairs(facts)] == ["Curso de Python"]
    assert len(trend_context.authorised_pairs(facts)) == 2  # comportamiento previo de la pantalla


def test_prompt_includes_trend_data_only_when_present_and_marks_it_as_data() -> None:
    system, user = strategy.build_prompt(CTX)
    assert "OPORTUNIDADES_TENDENCIA" not in json.loads(user.split(":\n", 1)[1])
    assert (
        "OPORTUNIDADES_TENDENCIA (si existe): DATOS" in system
        and "no hechos de la empresa" in system
    )
    data = analysis.for_strategy(
        analysis.opportunities(_python_news(), CATALOG, NOW, catalog=CATALOG)
    )
    with_trends = dataclasses.replace(CTX, extra={**CTX.extra, "trend_opportunities": data})
    _, user2 = strategy.build_prompt(with_trends)
    payload = json.loads(user2.split(":\n", 1)[1])
    assert payload["OPORTUNIDADES_TENDENCIA"] == data
    assert payload["BRIEF"] == json.loads(user.split(":\n", 1)[1])["BRIEF"]  # el brief no cambia
