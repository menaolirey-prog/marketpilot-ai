"""Calendario sugerido del paquete de campaña (Fase 15d): de 2 a 4 semanas, armado por el código.

Determinista y derivado de las piezas: el modelo NO escribe el calendario (así no puede inventar fechas
ni cambiar el orden). Solo usa semanas y días relativos ("semana 1, lunes"); la fecha real la decide la
persona al programar. Orden: primero atraer, después educar, interesar, responder objeciones y convertir;
el seguimiento de WhatsApp va siempre después de la pieza que lo origina.
"""

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

DAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado")
MIN_WEEKS, MAX_WEEKS = 2, 4
_PER_WEEK_TARGET = 4  # piezas por semana que una persona puede publicar sin saturar
_PURPOSE_ORDER: Mapping[str, int] = MappingProxyType(
    {"atraer": 0, "educar": 1, "interes": 2, "objeciones": 3, "convertir": 4}
)
_FORMAT_ORDER: Mapping[str, int] = MappingProxyType(
    {"reel": 0, "post": 1, "historia": 2, "anuncio": 3, "pagina": 4, "correo": 5, "mensaje": 6, "seguimiento": 7}
)  # fmt: skip


def _rank(piece: Any) -> tuple[int, int, int, str]:
    late = 1 if piece.format == "seguimiento" else 0
    return (
        late,
        _PURPOSE_ORDER.get(piece.purpose or "", 1),
        _FORMAT_ORDER.get(piece.format, 3),
        piece.id,
    )


def _days_for(count: int) -> list[str]:
    """`count` días repartidos a lo largo de la semana (sin amontonar piezas en días seguidos)."""
    count = max(1, min(count, len(DAYS)))
    if count == 1:
        return [DAYS[0]]
    span = len(DAYS) - 1 if count == len(DAYS) else len(DAYS) - 2  # evita el sábado si hay margen
    return [DAYS[round(i * span / (count - 1))] for i in range(count)]


def build(pieces: Sequence[Any]) -> list[dict[str, Any]]:
    """Una entrada por pieza: {piece_id, week, day}. Sin piezas, sin calendario."""
    if not pieces:
        return []
    ordered = sorted(pieces, key=_rank)
    weeks = max(MIN_WEEKS, min(MAX_WEEKS, -(-len(ordered) // _PER_WEEK_TARGET)))
    base, extra = divmod(len(ordered), weeks)
    out: list[dict[str, Any]] = []
    index = 0
    for week in range(1, weeks + 1):
        size = base + (1 if week <= extra else 0)
        for day, piece in zip(_days_for(size), ordered[index : index + size], strict=False):
            out.append({"piece_id": piece.id, "week": week, "day": day})
        index += size
    return out
