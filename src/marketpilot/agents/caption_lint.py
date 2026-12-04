"""Deterministic lint of the publishable text per channel, before a person schedules it.

Rules are about form, not reach: nothing here predicts or promises results. FAIL means the text
breaks a hard platform rule or the approved-text policy; WARN is a recommendation to decide on.
Inspired by public, MIT-licensed checklists; the rules and code are our own.
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

# Approximate number of characters shown before "… más" / "…see more" (platform UIs vary).
VISIBLE = {"instagram": 125, "facebook": 125, "linkedin": 210}
HARD_LIMIT = {"instagram": 2200, "facebook": 63206, "linkedin": 3000}
RECOMMENDED_TAGS = {"instagram": 5, "facebook": 3, "linkedin": 3}
GENERIC_TAGS = frozenset(
    {"#viral", "#fyp", "#foryou", "#explorepage", "#explore", "#parati", "#trending"}
)
GREETING = re.compile(r"^\s*(hola|buen[oa]s|hey|saludos|hi|hello)\b", re.IGNORECASE)
URL = re.compile(r"(https?://|www\.)\S+", re.IGNORECASE)
ASKS = re.compile(
    r"\b(escr[ií]be(nos)?|comenta|guarda|comparte|env[ií]a(nos)?|agenda|reserva|inscr[ií]bete|"
    r"visita|descarga|ll[aá]ma(nos)?|responde|m[aá]ndanos|haz clic|reg[ií]strate)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Finding:
    level: str  # FAIL | WARN
    rule: str
    detail: str


def _emoji(ch: str) -> bool:
    return unicodedata.category(ch) == "So" or 0x1F300 <= ord(ch) <= 0x1FAFF


def lint(text: str, channel: str) -> dict[str, Any]:
    channel = channel if channel in VISIBLE else "instagram"
    findings: list[Finding] = []
    stripped = text.strip()
    first = stripped[:1]
    visible = stripped[: VISIBLE[channel]]
    if len(stripped) > HARD_LIMIT[channel]:
        findings.append(
            Finding(
                "FAIL",
                "longitud",
                f"{len(stripped)} caracteres; el máximo de {channel} es {HARD_LIMIT[channel]}",
            )
        )
    if first == "#" or (first and _emoji(first)):
        findings.append(
            Finding(
                "WARN",
                "inicio",
                "empieza con hashtag o emoji: la primera línea visible es la que se lee",
            )
        )
    if GREETING.match(stripped):
        findings.append(
            Finding(
                "WARN",
                "inicio",
                "empieza con un saludo: la parte visible antes de «más» se gasta sin decir nada",
            )
        )
    if channel == "instagram" and URL.search(stripped):
        findings.append(
            Finding(
                "FAIL",
                "enlace",
                "los enlaces en el texto de Instagram no son clicables; usar la biografía o un mensaje",
            )
        )
    tags = re.findall(r"#[\wÀ-ÿ]+", stripped)
    if len(tags) > RECOMMENDED_TAGS[channel]:
        findings.append(
            Finding(
                "WARN",
                "hashtags",
                f"{len(tags)} hashtags; se recomiendan hasta {RECOMMENDED_TAGS[channel]} específicos",
            )
        )
    generic = sorted({t.lower() for t in tags} & GENERIC_TAGS)
    if generic:
        findings.append(
            Finding(
                "WARN",
                "hashtags",
                f"hashtags genéricos que no describen el tema: {', '.join(generic)}",
            )
        )
    asks = {m.group(0).lower() for m in ASKS.finditer(stripped)}
    if not asks:
        findings.append(Finding("WARN", "llamada", "no hay una acción clara para quien lee"))
    elif len(asks) > 2:
        findings.append(
            Finding(
                "WARN",
                "llamada",
                f"varias acciones a la vez ({', '.join(sorted(asks))}); una sola se entiende mejor",
            )
        )
    emojis = sum(_emoji(c) for c in stripped)
    if stripped and emojis * 100 / len(stripped) > 4:
        findings.append(Finding("WARN", "emojis", f"{emojis} emojis en {len(stripped)} caracteres"))
    return {
        "channel": channel,
        "visible": visible,
        "visible_chars": VISIBLE[channel],
        "length": len(stripped),
        "status": "FAIL"
        if any(f.level == "FAIL" for f in findings)
        else "WARN"
        if findings
        else "OK",
        "findings": [f.__dict__ for f in findings],
    }
