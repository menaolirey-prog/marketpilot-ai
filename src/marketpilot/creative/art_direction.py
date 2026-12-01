"""Automatic art direction: the intent of each approved piece (and the role of each carousel slide)
chooses a layout from a closed catalogue, avoiding repetition across the campaign.

Deterministic and independent of any model: it reads only `purpose`, slide roles and channel, never
writes text. Every layout also works without a photo (its image slot shows a drawing instead).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Layout:
    key: str
    name: str
    kind: str  # post | carrusel | horizontal
    family: str  # imagen | editorial | ejecutiva | infografica | tipografica
    ground: str  # foto | oscuro | claro | acento
    image: str  # where a photo goes
    without_photo: str


def _l(*values: str) -> Layout:
    return Layout(*values)


CATALOGUE: dict[str, Layout] = {
    x.key: x
    for x in (
        _l("post-inmersiva", "Imagen a sangre", "post", "imagen", "foto", "fondo completo", "diagrama grande sobre tinta"),
        _l("post-protagonista", "Visual protagonista", "post", "infografica", "claro", "dominante arriba", "diagrama dominante"),
        _l("post-recuadro", "Titular con recuadro", "post", "tipografica", "acento", "recuadro pequeño", "icono en recuadro"),
        _l("post-editorial", "Editorial en columnas", "post", "editorial", "claro", "columna derecha", "diagrama en columna"),
        _l("post-infografia", "Infografía con apoyo", "post", "infografica", "oscuro", "miniatura secundaria", "solo diagrama"),
        _l("post-tipografica", "Tipografía e icono", "post", "tipografica", "oscuro", "sin imagen", "icono"),
        _l("car-portada-inmersiva", "Portada a sangre", "carrusel", "imagen", "foto", "fondo completo", "diagrama sobre tinta"),
        _l("car-portada-tarjeta", "Portada en tarjeta", "carrusel", "editorial", "claro", "tarjeta inclinada", "diagrama en tarjeta"),
        _l("car-problema-collage", "Problema en collage", "carrusel", "editorial", "claro", "tarjeta inclinada", "diagrama en tarjeta"),
        _l("car-posibilidades-diagrama", "Diagrama central", "carrusel", "infografica", "oscuro", "miniatura secundaria", "solo diagrama"),
        _l("car-evaluacion-pasos", "Pasos numerados", "carrusel", "infografica", "claro", "sin imagen", "tarjetas numeradas"),
        _l("car-cierre-tipografico", "Cierre tipográfico", "carrusel", "tipografica", "acento", "sin imagen", "icono"),
        _l("hor-ejecutiva", "Ejecutiva con diagrama", "horizontal", "ejecutiva", "oscuro", "columna derecha", "diagrama a la derecha"),
        _l("hor-columna-izquierda", "Imagen a la izquierda", "horizontal", "imagen", "claro", "columna izquierda", "diagrama a la izquierda"),
        _l("hor-editorial", "Editorial con recuadro", "horizontal", "editorial", "claro", "recuadro pequeño", "icono en recuadro"),
        _l("hor-declaracion", "Declaración tipográfica", "horizontal", "tipografica", "acento", "sin imagen", "icono"),
        _l("post-dividida", "Pantalla dividida", "post", "editorial", "oscuro", "mitad izquierda", "diagrama en la mitad"),
        _l("post-collage", "Collage", "post", "collage", "claro", "collage de hasta tres", "collage de dibujo e iconos"),
        _l("car-problema-fotocollage", "Collage de fotos", "carrusel", "collage", "oscuro", "collage de hasta tres", "collage de dibujo e iconos"),
        _l("hor-inmersiva", "Panorámica a sangre", "horizontal", "imagen", "foto", "fondo completo", "diagrama sobre tinta"),
    )
}  # fmt: skip

COLLAGE = frozenset({"post-collage", "car-problema-fotocollage"})
MIRRORABLE = frozenset({"post-dividida", "post-editorial", "post-recuadro", "hor-ejecutiva",
                        "hor-columna-izquierda", "hor-editorial", "hor-declaracion"})  # fmt: skip


def slots(key: str) -> int:
    """How many different photos a layout can place."""
    return 3 if key in COLLAGE else 0 if CATALOGUE[key].image == "sin imagen" else 1


def assign_photos(keys: Sequence[str], count: int) -> list[list[int]]:
    """Photo indexes per unit, in order and WITHOUT repeating any photo inside the piece."""
    out, following = [], 0
    for key in keys:
        take = min(slots(key), count - following)
        out.append(list(range(following, following + take)))
        following += take
    return out


def proposals(kind: str, intent: str, planned: str, has_photo: bool, role: str = "") -> list[str]:
    """Three clearly different layouts for one unit: different family or ground AND different image
    place. The director's own choice comes first when it fits."""
    if kind == "carrusel":
        pool = [k for k, x in CATALOGUE.items() if x.kind == kind and k.startswith("car-portada")]
        pool += ["car-posibilidades-diagrama", "car-problema-collage", "car-problema-fotocollage"]
        pool = [planned, *pool] if role == "gancho" else [planned, *_SLIDE.get(role, ()), *pool]
    else:
        preferred = _SINGLE[kind].get(intent, _SINGLE[kind]["interes"])
        pool = [planned, *preferred, *(k for k, x in CATALOGUE.items() if x.kind == kind)]
    if has_photo:
        with_image = [
            k for k in pool if CATALOGUE[k].image not in ("sin imagen", "miniatura secundaria")
        ]
        order = ("fondo completo", "mitad izquierda", "recuadro pequeño")
        pool = sorted(
            with_image,
            key=lambda k: order.index(CATALOGUE[k].image) if CATALOGUE[k].image in order else 3,
        )
    chosen: list[str] = []
    for key in pool:
        a = CATALOGUE[key]
        if all(a.image != CATALOGUE[c].image and (a.family, a.ground) != (CATALOGUE[c].family, CATALOGUE[c].ground)
               for c in chosen):  # fmt: skip
            chosen.append(key)
        if len(chosen) == 3:
            break
    return chosen


# Preference order per (kind, intent). The first layout not yet overused wins.
_SINGLE: dict[str, dict[str, tuple[str, ...]]] = {
    "post": {
        "atraer": ("post-protagonista", "post-inmersiva", "post-recuadro"),
        "educar": ("post-infografia", "post-editorial", "post-protagonista"),
        "interes": ("post-recuadro", "post-inmersiva", "post-editorial"),
        "objeciones": ("post-editorial", "post-tipografica", "post-infografia"),
        "convertir": ("post-tipografica", "post-recuadro", "post-inmersiva"),
    },
    "horizontal": {
        "atraer": ("hor-columna-izquierda", "hor-editorial", "hor-ejecutiva"),
        "educar": ("hor-editorial", "hor-ejecutiva", "hor-columna-izquierda"),
        "interes": ("hor-columna-izquierda", "hor-declaracion", "hor-editorial"),
        "objeciones": ("hor-ejecutiva", "hor-editorial", "hor-declaracion"),
        "convertir": ("hor-declaracion", "hor-ejecutiva", "hor-columna-izquierda"),
    },
}
_SLIDE: dict[str, tuple[str, ...]] = {
    "gancho": ("car-portada-inmersiva", "car-portada-tarjeta"),
    "problema": ("car-problema-collage",),
    "posibilidades": ("car-posibilidades-diagrama",),
    "evaluacion": ("car-evaluacion-pasos",),
    "cta": ("car-cierre-tipografico",),
}
_DEFAULT_INTENT = {"linkedin": "objeciones", "anuncios": "convertir"}
MAX_SAME_FAMILY = 3


def kind_of(fmt: str, piece: Mapping[str, Any]) -> str:
    if fmt == "carrusel":
        return "carrusel"
    return "horizontal" if fmt == "anuncio_horizontal" else "post"


def _natural_format(piece: Mapping[str, Any]) -> str:
    if piece.get("slides"):
        return "carrusel"
    return "anuncio_horizontal" if piece.get("channel") == "linkedin" else "post_cuadrado"


def intent_of(piece: Mapping[str, Any]) -> str:
    return str(piece.get("purpose") or _DEFAULT_INTENT.get(str(piece.get("channel")), "interes"))


def _pick(options: Sequence[str], used: list[Layout]) -> Layout:
    """Fewest repetitions first: same layout, then same ground as the previous unit, then an
    overused family. Ties keep the preference order of the intent."""

    def cost(item: tuple[int, str]) -> tuple[int, int, int, int]:
        layout = CATALOGUE[item[1]]
        return (
            sum(u.key == layout.key for u in used),
            int(bool(used) and used[-1].ground == layout.ground),
            int(sum(u.family == layout.family for u in used) >= MAX_SAME_FAMILY),
            item[0],
        )

    return CATALOGUE[min(enumerate(options), key=cost)[1]]


def plan(pieces: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    """piece id -> one layout per unit (five for a narrative carousel), in campaign order. The
    result depends only on the approved content, so preview and final render always agree."""
    used: list[Layout] = []
    out: dict[str, list[str]] = {}
    for piece in pieces:
        slides = piece.get("slides") or []
        if slides:
            options = [_SLIDE.get(s["role"], _SLIDE["problema"]) for s in slides]
        else:
            kind = kind_of(_natural_format(piece), piece)
            options = [_SINGLE[kind].get(intent_of(piece), _SINGLE[kind]["interes"])]
        chosen = []
        for choices in options:
            layout = _pick(choices, used)
            used.append(layout)
            chosen.append(layout.key)
        out[str(piece["id"])] = chosen
    return out


def layouts_for(pieces: Sequence[Mapping[str, Any]], piece_ref: str, fmt: str) -> list[str]:
    """Layouts of one piece in the requested format. A format other than the piece's own uses the
    first layout of that kind for the same intent."""
    piece = next(p for p in pieces if p["id"] == piece_ref)
    planned = plan(pieces)[piece_ref]
    if all(CATALOGUE[k].kind == kind_of(fmt, piece) for k in planned):
        return planned
    if fmt == "carrusel":
        return []
    return [_SINGLE[kind_of(fmt, piece)].get(intent_of(piece), ("post-recuadro",))[0]]


def review(units: Sequence[tuple[str, str]]) -> list[dict[str, str]]:
    """Visual repetition in a planned campaign. `units` is (piece id, layout key) in order."""
    notes: list[dict[str, str]] = []
    layouts = [CATALOGUE[key] for _, key in units]
    for key in sorted({x.key for x in layouts}):
        where = [ref for ref, k in units if k == key]
        if len(where) > 1:
            notes.append({"code": "composicion_repetida", "detail": f"{key}: {', '.join(where)}"})
    for i in range(1, len(layouts)):
        a, b = layouts[i - 1], layouts[i]
        if a.ground == b.ground:
            notes.append(
                {
                    "code": "fondo_consecutivo",
                    "detail": f"{units[i - 1][0]} y {units[i][0]}: {b.ground}",
                }
            )
        if a.image == b.image != "sin imagen":
            notes.append(
                {
                    "code": "imagen_mismo_lugar",
                    "detail": f"{units[i - 1][0]} y {units[i][0]}: {b.image}",
                }
            )
    for family in sorted({x.family for x in layouts}):
        count = sum(x.family == family for x in layouts)
        if count > max(MAX_SAME_FAMILY, len(layouts) // 2):
            notes.append(
                {"code": "estilo_dominante", "detail": f"{family}: {count} de {len(layouts)}"}
            )
    return notes


def encode_design(key: str, mirror: bool, focal: tuple[int, int] | None) -> str:
    """How a person's choices are stored with the piece, so a reel repeats them exactly."""
    out = key + (":espejo" if mirror else "")
    return out + (f"@{focal[0]},{focal[1]}" if focal else "")


def decode_design(stored: str) -> tuple[str, bool, tuple[int, int] | None]:
    body, _, point = stored.partition("@")
    key, _, flag = body.partition(":")
    focal = None
    if point:
        x, y = point.split(",")
        focal = (int(x), int(y))
    return key, flag == "espejo", focal
