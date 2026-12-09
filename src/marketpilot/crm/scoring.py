"""Explainable lead scoring and next step. Deterministic: every point comes with the evidence behind it.

Only what the company recorded is used (stage, channel, consent, what the customer wrote, dates).
Nothing sensitive is inferred about the person. The result is a suggestion for a human, never an
automatic contact.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from marketpilot.claims.textnorm import normalize

STAGES = ("nuevo", "calificado", "propuesta", "negociacion", "ganado", "perdido")
OPEN = STAGES[:4]

# What a customer's own words show (Spanish, normalised without accents).
INTENTS: tuple[tuple[str, str, int], ...] = (
    ("precio", r"precio|cuanto cuesta|costo|cotiza|tarifa|presupuesto", 20),
    ("compra", r"inscrib|contratar|comprar|quiero empezar|como pago|forma de pago|reservar", 25),
    ("reunion", r"reunion|llamada|agendar|cita|videollamada|hablar con", 20),
    ("informacion", r"informacion|detalles|temario|programa|modalidad|horario|duracion", 10),
    (
        "objecion",
        r"caro|no tengo tiempo|lo pienso|despues|mas adelante|no estoy seguro|competencia",
        0,
    ),
    ("queja", r"queja|reclamo|molest|mal servicio|no funciona", 0),
)


# Objection types and what a person can do with AUTHORISED information. Nothing here invents a
# discount, a testimonial or a result: when the answer is not in the knowledge base, a person decides.
OBJECTIONS: tuple[tuple[str, str, str], ...] = (
    ("precio", r"\bcaro\b|muy alto|fuera de (mi )?presupuesto|no me alcanza|descuento|mas barato",
     "Responder con el precio y las condiciones autorizadas; no ofrecer descuentos que no estén autorizados."),
    ("tiempo", r"no tengo tiempo|muy ocupad|no puedo en ese horario|otro horario",
     "Proponer horarios realmente libres de la agenda interna o la modalidad autorizada."),
    ("aplazar", r"lo pienso|lo voy a pensar|despues|mas adelante|luego te (digo|aviso)|no por ahora",
     "Acordar una fecha de seguimiento y registrarla; no insistir antes."),
    ("confianza", r"no estoy segur|no conozco|es confiable|referencias|garantia|funciona de verdad",
     "Compartir solo información verificable de la base de conocimiento; no usar testimonios ni cifras no autorizadas."),
    ("competencia", r"competencia|otra (empresa|opcion|propuesta)|ya tengo (proveedor|otro)|me ofrecieron",
     "Derivar a una persona: comparar con terceros requiere criterio humano."),
)  # fmt: skip


def objections(messages: Sequence[str]) -> list[tuple[str, str, str]]:
    """(type, the customer's words, what a person can do)."""
    found: list[tuple[str, str, str]] = []
    for name, pattern, guidance in OBJECTIONS:
        for message in messages:
            if re.search(pattern, normalize(message)):
                found.append((name, message[:120], guidance))
                break
    return found


@dataclass(frozen=True)
class Point:
    points: int
    reason: str


@dataclass(frozen=True)
class Assessment:
    score: int  # 0-100
    level: str  # frio | tibio | caliente
    intents: tuple[str, ...]
    points: tuple[Point, ...]
    next_step: str
    objections: tuple[tuple[str, str, str], ...] = ()


def intents(messages: Sequence[str]) -> list[tuple[str, int, str]]:
    """(intent, points, the customer's words that show it)."""
    found: list[tuple[str, int, str]] = []
    for name, pattern, value in INTENTS:
        for message in messages:
            hit = re.search(pattern, normalize(message))
            if hit:
                found.append((name, value, message[:120]))
                break
    return found


def assess(
    *,
    stage: str,
    has_phone: bool,
    has_email: bool,
    consent: str,
    customer_messages: Sequence[str],
    last_activity: datetime | None,
    pending_followups: int,
    now: datetime | None = None,
) -> Assessment:
    now = now or datetime.now(UTC)
    points: list[Point] = []
    stage_points = {"nuevo": 0, "calificado": 15, "propuesta": 25, "negociacion": 35}
    if stage_points.get(stage):
        points.append(Point(stage_points[stage], f"Etapa registrada: {stage}"))
    if has_phone or has_email:
        points.append(Point(5, "Tiene un medio de contacto registrado"))
    if consent == "otorgado":
        points.append(Point(10, "Consentimiento de contacto registrado"))
    seen = intents(customer_messages)
    for name, value, words in seen:
        if value:
            points.append(Point(value, f"Intención «{name}» en sus palabras: «{words}»"))
    if last_activity and now - last_activity <= timedelta(days=7):
        points.append(Point(10, "Actividad en los últimos 7 días"))
    elif last_activity and now - last_activity > timedelta(days=30):
        points.append(Point(-15, "Sin actividad hace más de 30 días"))
    names = tuple(n for n, _v, _w in seen)
    found_objections = objections(customer_messages)
    score = max(0, min(100, sum(p.points for p in points)))
    level = "caliente" if score >= 55 else "tibio" if score >= 25 else "frio"
    if stage in ("ganado", "perdido"):
        step = "Oportunidad cerrada: no requiere seguimiento comercial."
    elif "queja" in names:
        step = "Derivar a una persona para atender la queja antes de cualquier oferta."
    elif consent == "rechazado":
        step = "No contactar: la persona rechazó el contacto."
    elif "reunion" in names:
        step = "Proponer una reunión con horarios disponibles (requiere confirmación humana)."
    elif "precio" in names or "compra" in names:
        step = (
            "Enviar la información de precio o condiciones autorizada en la base de conocimiento."
        )
    elif "objecion" in names or found_objections:
        step = (
            found_objections[0][2]
            if found_objections
            else "Responder la objeción con información autorizada y proponer un siguiente paso concreto."
        )
    elif pending_followups:
        step = "Completar el seguimiento pendiente."
    else:
        step = "Programar un seguimiento y registrar qué necesita la persona."
    if consent != "otorgado" and stage not in ("ganado", "perdido") and consent != "rechazado":
        step += " Antes de escribir por iniciativa propia, confirmar el consentimiento."
    return Assessment(score, level, names, tuple(points), step, tuple(found_objections))
