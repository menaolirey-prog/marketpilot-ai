"""Deterministic opportunities: which dated public items touch what the company is authorised to say.

FACTS are the items (title, source, dates, link). Two separate axes, never mixed:
- corroboration: COUNTED from independent domains (how many sites talk about it);
- relevance for the company: scored ONLY from its authorised information (what it actually offers),
  so a topic every site mentions can still be irrelevant, and a niche one can be central.
The commercial reading and the formats are HYPOTHESES, labelled as such, for a person to judge.
No model is called and nothing is claimed about results.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from marketpilot.claims.textnorm import normalize

WINDOW = timedelta(days=45)
# Headlines about other matters that merely share a word with a topic.
UNRELATED = re.compile(
    r"robot|humanoid|pregnan|embarazo|pedofil|biotech|medic|clinic|health|salud|benchmark|llama\.cpp|fine.?tuning|"
    r"\bgpus?\b|kernel|quantiz|militar|\bwar\b|guerra|elecciones|futbol|videojuego|\bgames?\b|planet|galax|protein"
)


@dataclass(frozen=True)
class Topic:
    key: str
    label: str
    terms: str  # what makes a headline belong to the topic
    service: str  # what must appear in the authorised information
    hook: str
    angle: str
    formats: tuple[str, ...]
    channels: tuple[str, ...]


TOPICS: tuple[Topic, ...] = (
    Topic(
        "automatizacion", "Automatización de tareas con IA",
        r"automati[sz]|workflow|flujos? de trabajo|\bagents?\b|\bagentes?\b|agentic", r"automatiza",
        "¿Qué tarea repetida conviene revisar antes de elegir una herramienta?",
        "Conectar la noticia con la pregunta previa: qué proceso revisar primero",
        ("carrusel", "reel"), ("instagram", "linkedin"),
    ),
    Topic(
        "chatbots", "Asistentes y atención al cliente",
        r"chatbots?|asistentes?|assistants?|customer (service|support)|atencion al cliente|conversational|whatsapp",
        r"chatbot|asistente|atencion al cliente",
        "Un asistente responde. ¿Quién revisa lo que responde?",
        "Explicar qué preguntas puede atender un asistente y cuándo debe intervenir una persona",
        ("carrusel", "post"), ("instagram", "facebook"),
    ),
    Topic(
        "datos", "Analítica y uso de datos",
        r"analytics|analitica|forecast|business intelligence|inteligencia de negocios|data (strategy|quality|governance|platform|analyst|driven|agent)|(calidad|gobierno|analisis|estrategia) de datos", r"analitica|datos|predic",
        "Antes de predecir, conviene saber qué datos existen",
        "Enseñar qué información reunir antes de un análisis",
        ("carrusel", "artículo LinkedIn"), ("linkedin", "instagram"),
    ),
    Topic(
        "formacion", "Capacitación en IA",
        r"capacitacion|formacion (de|en|para|profesional)|\bcursos?\b|upskill|reskill|alfabetizacion|ai literacy|workforce|educacion|\beducation|educators?|teachers?|profesores|docentes|estudiantes|\bstudents?\b|aprender (a usar|ia)|futuro del trabajo|future of work",
        r"capacit|formacion|curso|taller|docente|educa",
        "La herramienta cambia. ¿Y la forma de trabajar del equipo?",
        "Plantear qué necesita aprender un equipo antes de adoptar IA",
        ("post", "artículo LinkedIn"), ("linkedin", "facebook"),
    ),
    Topic(
        "gobierno", "Regulación y uso responsable de la IA",
        r"regula|\bley\b|\blaw\b|ai act|governance|gobernanza|etica\b|ethic|responsible|privacidad|privacy|ai safety|derechos de autor|copyright",
        r"etica|responsable|gobern|regula|privacidad|inteligencia artificial",
        "¿Quién decide qué puede hacer la IA en su organización?",
        "Traducir el debate público en preguntas internas de control, sin asesoría legal",
        ("artículo LinkedIn", "carrusel"), ("linkedin",),
    ),
    Topic(
        "documentos", "Documentos y reportes con IA",
        r"\bdocument|reportes?\b|informes\b|\bpdfs?\b|\bocr\b|paperwork|summari", r"document|report|informe",
        "¿Cuántas veces se escribe el mismo dato en documentos distintos?",
        "Mostrar cómo identificar documentos repetidos, con revisión humana",
        ("carrusel", "reel"), ("instagram", "linkedin"),
    ),
    Topic(
        "generativa", "IA generativa en la empresa",
        r"generativ|\bllms?\b|chatgpt|gemini|\bclaude\b|copilot|\bgpt|modelos? de lenguaje|language models?",
        r"inteligencia artificial|\bia\b|generativ",
        "Un modelo nuevo no responde qué problema resolver",
        "Separar la novedad técnica de la necesidad concreta de la empresa",
        ("post", "reel"), ("instagram", "linkedin"),
    ),
)  # fmt: skip


def signal(items: int, domains: int) -> tuple[str, str]:
    """(level, confidence), counted only from independent domains and items."""
    if domains >= 3 and items >= 4:
        return "tendencia respaldada por varias evidencias", "alta"
    if domains >= 2:
        return "señal emergente", "media"
    return "noticia aislada", "baja"


_STOP = frozenset(
    [
        "para",
        "como",
        "sobre",
        "entre",
        "desde",
        "hasta",
        "donde",
        "cuando",
        "porque",
        "pero",
        "esta",
        "este",
        "estos",
        "estas",
        "tiene",
        "tienen",
        "puede",
        "pueden",
        "hacer",
        "nuevo",
        "nueva",
        "nuevos",
        "nuevas",
        "sobre",
        "with",
        "from",
        "that",
        "this",
        "have",
        "will",
        "your",
        "their",
        "about",
        "into",
        "more",
        "what",
        "when",
        "which",
        "there",
        "these",
        "those",
        "than",
        "then",
        "they",
        "them",
        "been",
        "being",
        "would",
        "could",
        "should",
        "after",
        "before",
        "over",
        "under",
        "while",
        "where",
        "inteligencia",
        "artificial",
        "empresa",
        "empresas",
    ]
)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{5,}", normalize(text)) if w not in _STOP}


def relevance(
    topic: Topic, authorised: Sequence[tuple[str, str]], headlines: Sequence[str]
) -> dict[str, Any]:
    """Commercial relevance, independent of how many sources mention the topic.

    Points come only from the company's authorised information: a service whose NAME matches the
    topic is central (3), one that only mentions it in its description is secondary (1), and words
    the headlines share with what the company offers add context (1 each, max 3)."""
    points: list[dict[str, Any]] = []
    central = [t for t, _ in authorised if re.search(topic.service, normalize(t))]
    secondary = [
        t
        for t, body in authorised
        if t not in central and re.search(topic.service, normalize(body))
    ]
    for t in central[:2]:
        points.append({"points": 3, "reason": f"Servicio autorizado centrado en el tema: {t}"})
    for t in secondary[:2]:
        points.append({"points": 1, "reason": f"Servicio que lo menciona de forma secundaria: {t}"})
    offer = set().union(*(_words(f"{t} {b}") for t, b in authorised)) if authorised else set()
    news = set().union(*(_words(h) for h in headlines)) if headlines else set()
    topic_words = _words(topic.label)
    shared = sorted((offer & news) - topic_words)[:3]
    if shared:
        points.append(
            {
                "points": len(shared),
                "reason": f"Palabras en común con la oferta: {', '.join(shared)}",
            }
        )
    score = sum(p["points"] for p in points)
    level = "alta" if score >= 6 else "media" if score >= 3 else "baja"
    return {"level": level, "score": score, "points": points}


def _domain(item: dict[str, Any]) -> str:
    return urlsplit(item["url"]).hostname or ""


def opportunities(
    items: Sequence[dict[str, Any]], authorised: Sequence[tuple[str, str]], now: datetime
) -> list[dict[str, Any]]:
    """`items`: title, url, summary, published_at, fetched_at, source. `authorised`: (title, text)."""
    recent = sorted(
        (i for i in items if now - WINDOW <= i["published_at"] <= now + timedelta(days=1)),
        key=lambda i: i["published_at"],
        reverse=True,
    )
    out: list[dict[str, Any]] = []
    for topic in TOPICS:
        services = [
            title
            for title, text in authorised
            if re.search(topic.service, normalize(f"{title} {text}"))
        ]
        hits: dict[str, dict[str, Any]] = {}  # the same headline in several sites counts once
        for item in recent:
            head = normalize(item["title"])
            if re.search(topic.terms, head) and not UNRELATED.search(head):
                hits.setdefault(head, item)
        if not services or not hits:
            continue
        found = list(hits.values())
        domains = sorted({_domain(i) for i in found})
        level, confidence = signal(len(found), len(domains))
        fit = relevance(topic, authorised, [i["title"] for i in found])
        first = {d: next(i for i in found if _domain(i) == d) for d in domains}
        varied = sorted(first.values(), key=lambda i: i["published_at"], reverse=True)
        evidence = [*varied, *(i for i in found if i not in varied)][:4]
        out.append(
            {
                "key": topic.key, "topic": topic.label, "signal": level, "confidence": confidence,
                "items": len(found), "domains": domains, "evidence": evidence, "services": services[:4],
                "relevance": fit["level"], "relevance_detail": fit,
                "justification": f"Hipótesis: {topic.angle}. Se relaciona con información autorizada: {', '.join(services[:3])}.",
                "hook": topic.hook, "formats": list(topic.formats), "channels": list(topic.channels),
            }
        )  # fmt: skip
    rank = {"alta": 0, "media": 1, "baja": 2}
    # Relevance for the company first; corroboration only breaks ties.
    return sorted(
        out,
        key=lambda o: (
            rank[o["relevance"]],
            -o["relevance_detail"]["score"],
            rank[o["confidence"]],
        ),
    )
