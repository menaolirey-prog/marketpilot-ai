"""Pure calculations for the commercial dashboard.

Every figure is labelled by origin: «observado» (real records), «simulado» (synthetic conversations,
DEMO publications) or listed as unavailable with the reason. There are no forecasts: a conversion is
a ratio of counted records, and a ratio over fewer than MIN_SAMPLE records is flagged as such.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

FUNNEL = ("nuevo", "calificado", "propuesta", "negociacion", "ganado")
MIN_SAMPLE = 5
ORIGINS = ("observado", "simulado")
_STAGE_NOTE = re.compile(r"^Etapa: (\w+) → (\w+)")


def origin(synthetic: bool) -> str:
    return "simulado" if synthetic else "observado"


def stages_from_notes(notes: Iterable[str]) -> list[str]:
    """Stages an opportunity passed through, read from its own «cambio_etapa» history notes."""
    seen: list[str] = []
    for note in notes:
        m = _STAGE_NOTE.match(note)
        if m:
            seen.extend(m.groups())
    return seen


def furthest(current: str, history: Iterable[str]) -> int:
    """Index in FUNNEL of the furthest stage reached (a lost deal keeps the stage it had reached)."""
    ranks = [FUNNEL.index(s) for s in (current, *history) if s in FUNNEL]
    return max(ranks, default=0)


def ratio(part: int, whole: int) -> dict[str, Any]:
    return {
        "parte": part,
        "total": whole,
        "porcentaje": None if whole == 0 else round(100 * part / whole, 1),
        "muestra_insuficiente": whole < MIN_SAMPLE,
    }


@dataclass
class Opp:
    stage: str
    synthetic: bool
    history: list[str] = field(default_factory=list)
    value: Decimal | None = None
    currency: str | None = None
    lost_reason: str | None = None


def funnel(opps: Iterable[Opp]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    grouped: dict[str, list[Opp]] = {o: [] for o in ORIGINS}
    for o in opps:
        grouped[origin(o.synthetic)].append(o)
    for name, items in grouped.items():
        reached = [0] * len(FUNNEL)
        for o in items:
            for i in range(furthest(o.stage, o.history) + 1):
                reached[i] += 1
        won = sum(o.stage == "ganado" for o in items)
        lost = sum(o.stage == "perdido" for o in items)
        reasons: dict[str, int] = {}
        for o in items:
            if o.lost_reason:
                reasons[o.lost_reason] = reasons.get(o.lost_reason, 0) + 1
        out[name] = {
            "oportunidades": len(items),
            "alcanzaron": dict(zip(FUNNEL, reached, strict=True)),
            "conversion": [
                {"de": FUNNEL[i], "a": FUNNEL[i + 1], **ratio(reached[i + 1], reached[i])}
                for i in range(len(FUNNEL) - 1)
            ],
            "tasa_cierre": ratio(won, won + lost),
            "abiertas": len(items) - won - lost,
            "motivos_perdida": sorted(reasons.items(), key=lambda kv: -kv[1]),
        }
    return out


def money(opps: Iterable[Opp]) -> dict[str, Any]:
    """Sums by currency, never converted and never weighted by probability."""
    out: dict[str, dict[str, Any]] = {
        o: {"abierto": {}, "ganado": {}, "sin_valor": 0, "monedas": []} for o in ORIGINS
    }
    for o in opps:
        bucket = out[origin(o.synthetic)]
        if o.stage == "perdido":
            continue
        if o.value is None or o.currency is None:
            bucket["sin_valor"] += 1
            continue
        key = "ganado" if o.stage == "ganado" else "abierto"
        bucket[key][o.currency] = str(Decimal(bucket[key].get(o.currency, "0")) + o.value)
    for bucket in out.values():
        bucket["monedas"] = sorted({*bucket["abierto"], *bucket["ganado"]})
    return out


def split(rows: Iterable[Mapping[str, Any]], key: str = "synthetic") -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = {o: [] for o in ORIGINS}
    for r in rows:
        grouped[origin(bool(r[key]))].append(r)
    return grouped
