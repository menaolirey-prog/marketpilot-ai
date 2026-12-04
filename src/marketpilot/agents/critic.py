"""Five deterministic critical readings of a content bundle, ranked hooks and a spoken reel script.

The method (five readers, hook scoring, artificial-writing patterns) is inspired by the ideas in
`content-engine` (MIT) and `create-viral-content`; no text or code is copied. Nothing here promises
reach, rewrites approved content or adds claims: hooks and scripts only reuse approved sentences.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from marketpilot.agents.schemas import CarouselSlide, ContentBundle, ContentPiece, piece_texts
from marketpilot.claims.textnorm import normalize

ARTIFICIAL = (
    r"en el mundo actual", r"en la era (digital|de la)", r"hoy mas que nunca", r"revolucionari",
    r"potenci(a|e) (tu|su)", r"desbloque", r"al siguiente nivel", r"no solo .{1,60} sino",
    r"sin duda", r"en conclusion", r"es importante (destacar|senalar)", r"descubr(a|e) como",
    r"soluciones integrales", r"de vanguardia", r"sinergi",
    r"transform(a|e) (tu|su) (negocio|empresa|organizacion)",
)  # fmt: skip
ABSOLUTE = r"\b(siempre|nunca|cualquier|garantiza\w*|el mejor|la mejor|unic[oa])\b"
FILLER = r"\b(realmente|simplemente|basicamente|bastante|de manera|a traves de|con el fin de)\b"
GENERIC_OPENING = (
    r"^(conozca|descubra|aproveche|bienvenid|sabias que|sabia que|te presentamos|le presentamos)"
)


@dataclass(frozen=True)
class Remark:
    reader: str  # esceptico | experto | desliza | competidor | editor
    piece: str
    detail: str


@dataclass(frozen=True)
class Hook:
    text: str
    score: int  # 0-9: curiosity + specificity + brevity, 0-3 each
    reason: str
    source: str


def _opening(piece: ContentPiece) -> str:
    if piece.slides:
        return piece.slides[0].headline
    return piece.headline or piece.body.split(".")[0]


def score(text: str) -> tuple[int, str]:
    plain, words = normalize(text), text.split()
    curiosity = 1
    if re.search(r"\b(antes|pero|esconde|en vez|sin)\b", plain):
        curiosity = 2
    if "?" in text:
        curiosity = 3
    if re.search(GENERIC_OPENING, plain):
        curiosity = 0
    specificity = min(3, sum(len(w.strip(".,¿?¡!:")) >= 7 for w in words))
    brevity = max(0, 3 - max(0, len(words) - 5) // 4)
    reason = f"curiosidad {curiosity}/3 · concreción {specificity}/3 · brevedad {brevity}/3"
    return curiosity + specificity + brevity, reason


def hooks(piece: ContentPiece) -> list[Hook]:
    """Every approved sentence that could open the piece, best first. No sentence is invented."""
    found: dict[str, Hook] = {}
    for field, text in piece_texts(piece).items():
        if field in ("hashtags", "cta"):
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            clean = sentence.strip().rstrip(".")
            if 3 <= len(clean.split()) <= 18 and "http" not in clean:
                value, reason = score(clean)
                found.setdefault(normalize(clean), Hook(clean, value, reason, field))
    return sorted(found.values(), key=lambda h: -h.score)[:6]


def review(bundle: ContentBundle) -> list[Remark]:
    out: list[Remark] = []
    openings: dict[str, str] = {}
    for piece in bundle.pieces:

        def add(reader: str, detail: str, name: str = piece.id) -> None:
            out.append(Remark(reader, name, detail))

        texts = piece_texts(piece)
        whole = normalize(" ".join(texts.values()))
        opening = _opening(piece)
        value, reason = score(opening)
        if not piece.kb_refs and not piece.claims:
            add(
                "esceptico",
                "No cita información autorizada: ¿por qué debería importarle a quien lee?",
            )
        absolute = re.search(ABSOLUTE, whole)
        if absolute:
            add("experto", f"Afirmación absoluta que conviene matizar: «{absolute.group(0)}»")
        if value < 6:
            add(
                "desliza",
                f"La primera línea puede no detener a nadie ({value}/9: {reason}): «{opening}»",
            )
        start = " ".join(normalize(opening).split()[:3])
        if start in openings:
            add("competidor", f"Empieza igual que {openings[start]}")
        openings.setdefault(start, piece.id)
        for pattern in ARTIFICIAL:
            hit = re.search(pattern, whole)
            if hit:
                add("competidor", f"Suena a texto genérico: «{hit.group(0)}»")
        filler = len(re.findall(FILLER, whole))
        if filler >= 3:
            add("editor", f"{filler} muletillas que se pueden quitar")
        longest = max(len(s.split()) for t in texts.values() for s in re.split(r"[.!?]", t))
        if longest > 28:
            add("editor", f"Frase de {longest} palabras: conviene partirla")
    return out


def _closed(text: str) -> str:
    text = text.strip()
    return text if not text or text[-1] in ".!?/" else text + "."


def reel_script(slides: Sequence[CarouselSlide], cta: str) -> list[str]:
    """Spoken version, one block per slide, with ONLY approved sentences: it opens with the shortest
    approved question and closes with the next step. A person can edit it before generating."""
    questions = [q for s in slides for q in re.findall(r"¿[^?]+\?", f"{s.headline} {s.body}")]
    script: list[str] = []
    for index, slide in enumerate(slides):
        parts = [_closed(slide.headline), _closed(slide.body)]
        if index == 0 and questions:
            parts.insert(0, min(questions, key=len))
        if index == len(slides) - 1:
            parts.append(_closed(cta))
        script.append(" ".join(p for p in parts if p))
    return script
