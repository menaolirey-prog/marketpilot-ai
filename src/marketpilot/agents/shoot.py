"""Hoja de rodaje de un reel (Fase 16a): lo que una persona necesita para grabarlo con el celular.

Se DERIVA del reel aprobado o en revisión (nunca la escribe el modelo): las frases dichas y el texto en
pantalla salen del guion, que ya pasó por el verificador de afirmaciones; el resto son indicaciones de
producción genéricas, sin cifras comerciales, precios ni promesas. Se calcula al leer, así que siempre
coincide con el guion vigente y, si alguien corrige el guion, la hoja cambia sola.
"""

from collections.abc import Sequence
from types import MappingProxyType
from typing import Any

from marketpilot.agents import reel
from marketpilot.agents.schemas import CalendarEntry, ContentPiece

_SECONDS_PER_WORD = 0.4  # ritmo de habla cómodo para un reel (unas 2,5 palabras por segundo)
MIN_TAKE_SECONDS = 2
_MIDDLE_FRAMING = (
    "Plano medio, de la cintura hacia arriba",
    "Plano detalle de lo que muestra (material, pantalla o apuntes)",
    "Primer plano del rostro, a la altura de los ojos",
)
_MIDDLE_LOOK = (
    "A la cámara",
    "Al material o a la pantalla que muestra",
    "A la cámara",
)
_ROLE = MappingProxyType(
    {
        "gancho": (
            "Primer plano del rostro, a la altura de los ojos",
            "A la cámara, desde la primera palabra",
            "Su rostro y un fondo despejado",
        ),
        "cierre": (
            "Plano medio, cercano y sonriendo",
            "A la cámara",
            "Su rostro y, si puede, el lugar o canal de contacto",
        ),
    }
)
B_ROLL = (
    "Detalle del material o de la pantalla de lo que se ofrece (5 segundos, sin moverse)",
    "Manos tomando notas o usando el material",
    "Plano general del lugar donde trabaja o enseña",
)
AUDIO = {
    "type": "voz_con_musica_suave",
    "note": "Grabe su voz sin música de fondo y elija después, dentro de Instagram o TikTok, un audio "
    "instrumental suave y de uso libre. Evite música con letra encima de su voz.",
}


def _seconds(text: str) -> int:
    return max(MIN_TAKE_SECONDS, round(len(text.split()) * _SECONDS_PER_WORD))


def _take(index: int, total: int, say: str, on_screen: str) -> dict[str, Any]:
    if index == 0:
        role = "gancho"
    elif index == total - 1:
        role = "cierre"
    else:
        role = "desarrollo"
    if role in _ROLE:
        framing, look, show = _ROLE[role]
    else:
        framing = _MIDDLE_FRAMING[(index - 1) % len(_MIDDLE_FRAMING)]
        look = _MIDDLE_LOOK[(index - 1) % len(_MIDDLE_LOOK)]
        show = "Un ejemplo visible de lo que dice (material, pantalla o apuntes)"
    return {
        "n": index + 1, "role": role, "framing": framing, "look_at": look, "show": show,
        "seconds": _seconds(say), "say": say, "on_screen": on_screen,
    }  # fmt: skip


def build(piece: ContentPiece, entry: CalendarEntry | None = None) -> dict[str, Any] | None:
    """Hoja de rodaje del reel, o None si la pieza no es un reel con guion."""
    if piece.format != "reel" or not piece.script:
        return None
    total = len(piece.script)
    takes = [_take(i, total, b.say, b.on_screen) for i, b in enumerate(piece.script)]
    hook = piece.script[0].say
    cover_words = hook.split()[: reel.MAX_SCREEN_WORDS]
    return {
        "piece_id": piece.id,
        "template": piece.reel_template,
        "hook": hook,
        "takes": takes,
        "total_seconds": sum(int(t["seconds"]) for t in takes),
        "b_roll": list(B_ROLL),
        "audio": dict(AUDIO),
        "edit_order": [
            *(f"Toma {t['n']}" for t in takes[:2]),
            "Toma de apoyo 1 (cubre un corte)",
            *(f"Toma {t['n']}" for t in takes[2:-1]),
            "Toma de apoyo 2 (si la necesita)",
            f"Toma {takes[-1]['n']}",
        ],
        "cover": {
            "text": " ".join(cover_words),
            "frame": "Toma 1 (gancho), con el rostro bien iluminado",
        },
        "caption": f"{piece.body}\n\n{piece.cta}",
        "hashtags": list(piece.hashtags),
        "best_day": f"Semana {entry.week}, {entry.day}" if entry else None,
    }


def build_all(
    pieces: Sequence[ContentPiece], calendar: Sequence[CalendarEntry]
) -> dict[str, dict[str, Any]]:
    """Una hoja por cada reel del paquete, por id de pieza."""
    when = {e.piece_id: e for e in calendar}
    sheets = {p.id: build(p, when.get(p.id)) for p in pieces}
    return {pid: sheet for pid, sheet in sheets.items() if sheet is not None}
