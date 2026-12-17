"""Plan semanal de reels (Fase 16f): de 5 a 7 hojas de rodaje para la semana, a partir de la campaña activa.

Determinista y sin llamadas al modelo: cada reel usa una plantilla de formato distinta (la elegida por la
persona primero, el resto por puntaje de gancho), el nombre de la oferta aprobada y el trato del perfil.
Los textos son los mismos de las plantillas del guion (sin cifras, precios ni promesas) y pasan por el
verificador de afirmaciones como cualquier texto público; son BORRADORES: nada se publica ni se aprueba solo.
"""

from typing import Any

from marketpilot.agents import critic, reel, shoot
from marketpilot.agents.calendar import _days_for
from marketpilot.agents.schemas import CalendarEntry, ContentBundle, ContentPiece, ReelBeat

MIN_REELS, MAX_REELS = 5, 7


def _sentence(text: str) -> str:
    return text if text[-1:] in ".?!" else text + "."


def pieces(
    *, title: str, tone: str, ref: str, first: str, count: int = MIN_REELS
) -> list[ContentPiece]:
    """`count` reels (entre 5 y 7), cada uno con una plantilla de formato distinta; `first` va al principio."""
    count = max(MIN_REELS, min(MAX_REELS, count))
    ranked = [
        str(o["template"])
        for o in critic.reel_hook_options(title, tone, limit=len(reel.TEMPLATE_IDS))
    ]
    order = [first, *(t for t in ranked if t != first)] if first in reel.TEMPLATE_IDS else ranked
    out: list[ContentPiece] = []
    for template in order[:count]:
        beats = reel.build(template, title, tone)
        out.append(
            ContentPiece(
                schema_version="content.v1",
                id=f"semana-{template}",
                channel="instagram",
                format="reel",
                variant=1,
                body=_sentence(beats[0]["say"]),
                cta=reel.cta_for(tone),
                kb_refs=[ref],
                purpose="atraer",
                script=[ReelBeat(**b) for b in beats],
                reel_template=template,
            )
        )
    return out


def bundle(items: list[ContentPiece]) -> ContentBundle:
    return ContentBundle(schema_version="content_bundle.v1", pieces=items)


def sheets(items: list[ContentPiece]) -> list[dict[str, Any]]:
    """Hoja de rodaje por reel, con un día distinto de la semana (semana 1, repartido de lunes a sábado)."""
    days = _days_for(len(items))  # con 7 reels, el séptimo comparte día con el último
    out: list[dict[str, Any]] = []
    for index, piece in enumerate(items):
        entry = CalendarEntry(piece_id=piece.id, week=1, day=days[min(index, len(days) - 1)])
        sheet = shoot.build(piece, entry)
        if sheet is not None:
            out.append(sheet)
    return out
