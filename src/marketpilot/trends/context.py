"""Lectura de tendencias para una empresa (dentro de su transacción con RLS) y recorte para la estrategia."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, text

from marketpilot.agents.context import KbFact
from marketpilot.trends import analysis

MAX_ITEMS = 1500
_ITEMS_SQL = text(
    "SELECT i.title, i.url, i.summary, i.published_at, i.fetched_at, f.title AS source "
    "FROM trend_items i JOIN trend_feeds f ON f.id = i.feed_id "
    "WHERE i.published_at > :since ORDER BY i.published_at DESC LIMIT :limit"
)


def _pair(f: KbFact) -> tuple[str, str]:
    return f.title, " ".join([f.description, *f.features, f.value_proposition])


def authorised_pairs(facts: Sequence[KbFact]) -> list[tuple[str, str]]:
    """(título, texto) de TODA la información autorizada (como ya usaba la pantalla de tendencias)."""
    return [_pair(f) for f in facts]


def catalog_pairs(facts: Sequence[KbFact]) -> list[tuple[str, str]]:
    """Solo productos y servicios: el perfil del negocio no es una oferta y no genera un tema."""
    return [_pair(f) for f in facts if f.kind in ("product", "service")]


def ranked_opportunities(
    conn: Connection, facts: Sequence[KbFact], now: datetime
) -> list[dict[str, Any]]:
    rows = conn.execute(_ITEMS_SQL, {"since": now - analysis.WINDOW, "limit": MAX_ITEMS}).all()
    return analysis.opportunities(
        [dict(r._mapping) for r in rows], authorised_pairs(facts), now, catalog=catalog_pairs(facts)
    )


def strategy_data(
    conn: Connection, facts: Sequence[KbFact], now: datetime, limit: int = 3
) -> list[dict[str, Any]]:
    """Las 3 mejores oportunidades de la empresa como DATOS para el agente de estrategia."""
    return analysis.for_strategy(ranked_opportunities(conn, facts, now), limit)
