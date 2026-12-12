"""Asistente "Nueva campaña" (Fase 15, tramo a): de una frase libre a un brief propuesto.

Determinista y local: NO llama a ningún modelo ni a ningún servicio externo, y nada de lo que escribe la
persona sale de la aplicación. La frase solo sirve para (1) reconocer el producto o servicio del catálogo
AUTORIZADO (KB aprobada y vigente), (2) leer lo que la persona dijo (canales, fecha de inicio, cupos) y
(3) preguntar solo lo que falta. Nunca inventa precios, fechas ni promesas: lo único que pasa al brief es
lo que la persona escribió o lo que ya está en la información autorizada de la empresa.
Sin presupuesto el brief queda SIN presupuesto (piloto en 0): así la estrategia no puede repartir dinero.
"""

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType
from typing import Literal

from marketpilot.claims.textnorm import normalize

AudienceSource = Literal["producto", "empresa", "supuesto"]
Channel = Literal["email", "instagram", "facebook", "linkedin", "whatsapp", "sitio_web", "anuncios"]

_STOP = frozenset(
    [
        "de",
        "del",
        "la",
        "las",
        "el",
        "los",
        "un",
        "una",
        "unos",
        "unas",
        "y",
        "o",
        "a",
        "en",
        "con",
        "para",
        "por",
        "que",
        "al",
        "se",
        "su",
        "sus",
        "mi",
        "mis",
        "lo",
        "necesito",
        "quiero",
        "queremos",
        "vender",
        "venta",
        "promocionar",
        "lanzar",
        "impulsar",
        "campana",
        "curso",
        "programa",
        "servicio",
        "producto",
        "inscripciones",
        "inscribir",
        "matricular",
        "captar",
        "nuevo",
        "nueva",
        "este",
        "esta",
        "ese",
        "esa",
        "mas",
        "muy",
    ]
)
_MONTHS: Mapping[str, int] = MappingProxyType(
    {
        m: i
        for i, m in enumerate(
            [
                "enero",
                "febrero",
                "marzo",
                "abril",
                "mayo",
                "junio",
                "julio",
                "agosto",
                "septiembre",
                "octubre",
                "noviembre",
                "diciembre",
            ],
            1,
        )
    }
)
_CHANNEL_WORDS: tuple[tuple[str, Channel], ...] = (
    (r"\binstagram\b|\big\b", "instagram"),
    (r"\bfacebook\b|\bface\b|\bfb\b", "facebook"),
    (r"\blinkedin\b", "linkedin"),
    (r"\bwhats\s?app\b|\bwsp\b", "whatsapp"),
    (r"\bcorreos?\b|\be-?mails?\b|\bmailing\b|\bnewsletter\b", "email"),
    (r"\bsitio web\b|\bpagina web\b|\bweb\b|\blanding\b", "sitio_web"),
    (r"\banuncios?\b|\bpublicidad\b|\bads\b", "anuncios"),
)
# Suposición declarada cuando la persona no nombra canales (la interfaz la muestra como suposición).
DEFAULT_CHANNELS: tuple[Channel, ...] = ("linkedin", "instagram", "email", "whatsapp")
_ENROLL = re.compile(r"\b(vender|venta|inscrib\w*|matricul\w*|captar|conseguir alumnos|llenar)\b")
_LEADS = re.compile(r"\b(leads?|interesados?|consultas?|contactos?|informacion|brochure|folleto)\b")
_QUOTA = re.compile(r"\b(\d{1,4})\s*(cupos?|vacantes?|plazas?|alumnos?|participantes?)\b")
_ISO = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_DMY = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\b")
_DAY_MONTH = re.compile(
    r"\b(\d{1,2})\s+de\s+(" + "|".join(_MONTHS) + r")(?:\s+(?:de|del)\s+(20\d{2}))?\b"
)
_MATCH_MIN = 0.5  # fracción de palabras del título que debe aparecer en la frase
_MIN_WORDS = 2  # una sola palabra genérica ("negocios") nunca basta para elegir sin preguntar
_CLEAR_LEAD = 0.15  # ventaja mínima sobre la segunda opción para elegir sin preguntar
MAX_TEXT = 1000


@dataclass(frozen=True)
class CatalogItem:
    version_id: str
    kind: str  # product | service
    key: str
    title: str
    target_audience: str = ""
    currency: str | None = None


@dataclass(frozen=True)
class Question:
    key: Literal["product", "start_date", "quota"]
    prompt: str
    required: bool
    options: tuple[str, ...] = ()  # version_id de los candidatos cuando key == "product"


@dataclass(frozen=True)
class Proposal:
    product: CatalogItem | None
    candidates: tuple[CatalogItem, ...]
    name: str
    objective: str
    audience: str
    audience_source: AudienceSource
    channels: tuple[Channel, ...]
    channels_assumed: bool
    start_date: str | None
    quota: int | None
    budget_amount: None  # piloto: sin presupuesto (equivale a 0)
    questions: tuple[Question, ...] = field(default_factory=tuple)

    @property
    def ready(self) -> bool:
        return self.product is not None and not any(q.required for q in self.questions)


def _tokens(value: str) -> frozenset[str]:
    return frozenset(
        t for t in re.findall(r"[a-z0-9]+", normalize(value)) if len(t) >= 3 and t not in _STOP
    )


def rank_products(text: str, catalog: list[CatalogItem]) -> list[tuple[CatalogItem, float, int]]:
    """Puntúa cada elemento del catálogo: 1.0 si su título completo aparece en la frase; si no, la
    fracción de sus palabras distintivas presentes. Devuelve (elemento, puntaje, palabras en común);
    solo los que superan 0."""
    phrase = normalize(text)
    words = _tokens(text)
    out: list[tuple[CatalogItem, float, int]] = []
    for item in catalog:
        title = normalize(item.title)
        if title and title in phrase:
            out.append((item, 1.0, len(_tokens(item.title))))
            continue
        own = _tokens(item.title) | _tokens(item.key.replace("-", " "))
        if own and (hits := len(own & words)):
            out.append((item, hits / len(_tokens(item.title) or own), hits))
    return sorted(out, key=lambda pair: (-pair[1], pair[0].title))


def pick_channels(text: str) -> list[Channel]:
    phrase = normalize(text)
    found: list[Channel] = []
    for pattern, channel in _CHANNEL_WORDS:
        if re.search(pattern, phrase) and channel not in found:
            found.append(channel)
    return found


def parse_start_date(text: str, today: date) -> str | None:
    """Fecha de inicio ESCRITA por la persona (AAAA-MM-DD, DD/MM/AAAA o '15 de enero'). Sin año: la
    próxima ocurrencia a partir de hoy. Una fecha imposible se ignora."""
    phrase = normalize(text)
    candidates: list[tuple[int, int, int]] = []
    if m := _ISO.search(phrase):
        candidates.append((int(m[1]), int(m[2]), int(m[3])))
    elif m := _DMY.search(phrase):
        candidates.append((int(m[3]), int(m[2]), int(m[1])))
    elif m := _DAY_MONTH.search(phrase):
        month, day = _MONTHS[m[2]], int(m[1])
        if m[3]:
            candidates.append((int(m[3]), month, day))
        else:
            candidates.append((today.year, month, day))
            candidates.append((today.year + 1, month, day))
    for y, mo, d in candidates:
        try:
            value = date(y, mo, d)
        except ValueError:
            continue
        if value >= today or len(candidates) == 1:
            return value.isoformat()
    return None


def parse_quota(text: str) -> int | None:
    m = _QUOTA.search(normalize(text))
    return int(m[1]) if m and int(m[1]) > 0 else None


def _objective(title: str, text: str, start: str | None, quota: int | None) -> str:
    phrase = normalize(text)
    base = (
        f"Generar consultas e interesados para {title}"
        if _LEADS.search(phrase) and not _ENROLL.search(phrase)
        else f"Conseguir inscripciones para {title}"
    )
    extras = []
    if start:
        extras.append(f"inicio el {start}")
    if quota:
        extras.append(f"{quota} cupos")
    return base + (" (" + ", ".join(extras) + ")" if extras else "")


def propose(
    text: str,
    catalog: list[CatalogItem],
    *,
    today: date,
    chosen_version_id: str | None = None,
    start_date: str | None = None,
    quota: int | None = None,
    channels: list[Channel] | None = None,
    profile_audience: str = "",
) -> Proposal:
    """Brief propuesto + preguntas pendientes. `chosen_*` son respuestas de la persona a esas preguntas."""
    text = text.strip()[:MAX_TEXT]
    ranked = rank_products(text, [c for c in catalog if c.kind in ("product", "service")])
    product: CatalogItem | None = None
    if chosen_version_id:
        product = next((c for c in catalog if c.version_id == chosen_version_id), None)
    elif (
        ranked
        and ranked[0][1] >= _MATCH_MIN
        and (ranked[0][1] == 1.0 or ranked[0][2] >= _MIN_WORDS)
    ):
        second = ranked[1][1] if len(ranked) > 1 else 0.0
        if ranked[0][1] - second >= _CLEAR_LEAD:
            product = ranked[0][0]
    candidates = tuple(item for item, _, _ in ranked[:3])
    if product is None and not candidates:
        candidates = tuple(c for c in catalog if c.kind in ("product", "service"))[:3]

    start = start_date or parse_start_date(text, today)
    seats = quota if quota is not None else parse_quota(text)
    said = channels or pick_channels(text)
    chosen_channels: tuple[Channel, ...] = tuple(said) if said else DEFAULT_CHANNELS

    questions: list[Question] = []
    if product is None:
        questions.append(
            Question(
                "product",
                "¿A cuál de estos productos o servicios se refiere?"
                if candidates
                else "No hay productos ni servicios aprobados en la información de la empresa: cárguelos primero.",
                True,
                tuple(c.version_id for c in candidates),
            )
        )
    if start is None:
        questions.append(Question("start_date", "¿Cuál es la fecha de inicio?", False))
    if seats is None:
        questions.append(Question("quota", "¿Cuántos cupos hay disponibles?", False))

    title = product.title if product else "su oferta"
    audience_source: AudienceSource
    # Nunca vacío: una audiencia vacía deja sin descripción al primer segmento de la estrategia.
    if product and product.target_audience.strip():
        audience, audience_source = product.target_audience.strip(), "producto"
    elif product and profile_audience.strip():
        audience, audience_source = profile_audience.strip(), "empresa"
    else:
        audience, audience_source = f"Personas interesadas en {title}", "supuesto"
    return Proposal(
        product=product,
        candidates=candidates,
        name=f"Campaña {title}"[:200],
        objective=_objective(title, text, start, seats),
        audience=audience,
        audience_source=audience_source,
        channels=chosen_channels,
        channels_assumed=not said,
        start_date=start,
        quota=seats,
        budget_amount=None,
        questions=tuple(questions),
    )


def campaign_code(campaign_id: uuid.UUID) -> str:
    """Código corto y estable para saber de qué campaña llegó cada lead (se deriva del id; sin migración)."""
    return "MP-" + campaign_id.hex[:6].upper()
