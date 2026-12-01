"""Deterministic editorial review of a content bundle, for any company.

It only looks at diversity, length and narrative structure. Commercial truth is decided by
`marketpilot.claims.verifier`. These findings are shown to the human reviewer; they never approve
nor rewrite anything.
"""

from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import combinations

from marketpilot.agents.schemas import NARRATIVE, ContentBundle, ContentPiece
from marketpilot.claims.textnorm import normalize

SIMILAR_HEADLINE = 0.75
# A call to action that says nothing about the next step.
GENERIC_CTA = frozenset(
    {"mas informacion", "haz clic aqui", "clic aqui", "click aqui", "ver mas", "saber mas", "info"}
)
MAX_IMAGE_WORDS = 45
REPEATED_SENTENCE_WORDS = 6
SIMILAR_SENTENCE = 0.85
MAX_HEADLINE = 90
MAX_SLIDE_HEADLINE = 70
MAX_SLIDE_BODY = 140
MAX_BODY = {"instagram": 450, "facebook": 500, "linkedin": 900, "whatsapp": 400}


@dataclass(frozen=True)
class Note:
    code: str
    pieces: tuple[str, ...]
    detail: str


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, normalize(a), normalize(b)).ratio()


def _headlines(piece: ContentPiece) -> list[str]:
    own = [piece.headline] if piece.headline else []
    # The hook of a carousel may repeat its own headline: that is one headline, not two.
    return own + [s.headline for s in piece.slides if s.headline != piece.headline]


def _sentences(piece: ContentPiece) -> list[str]:
    texts = [piece.body, *(s.body for s in piece.slides)]
    parts = (p.strip(" .¿?¡!") for t in texts for p in t.replace("?", ".").split("."))
    return [p for p in parts if len(p.split()) >= REPEATED_SENTENCE_WORDS]


def review(bundle: ContentBundle) -> list[Note]:
    notes: list[Note] = []
    for piece in bundle.pieces:
        if normalize(piece.cta).strip(" .:!¡") in GENERIC_CTA:
            notes.append(Note("cta_generico", (piece.id,), piece.cta))
        # Only channels whose body is drawn inside the image: a post, not a carousel caption.
        if (
            piece.channel in ("instagram", "facebook")
            and not piece.slides
            and len(piece.body.split()) > MAX_IMAGE_WORDS
        ):
            notes.append(
                Note("texto_denso_en_imagen", (piece.id,), f"{len(piece.body.split())} palabras")
            )
        if piece.headline and len(piece.headline) > MAX_HEADLINE:
            notes.append(Note("titular_largo", (piece.id,), piece.headline))
        limit = MAX_BODY.get(piece.channel)
        if limit and len(piece.body) > limit:
            notes.append(
                Note("texto_largo", (piece.id,), f"{len(piece.body)} de {limit} caracteres")
            )
        if piece.slides:
            if tuple(s.role for s in piece.slides) != NARRATIVE:
                notes.append(Note("secuencia_incompleta", (piece.id,), " → ".join(NARRATIVE)))
            for number, slide in enumerate(piece.slides, 1):
                if len(slide.headline) > MAX_SLIDE_HEADLINE or len(slide.body) > MAX_SLIDE_BODY:
                    notes.append(Note("lamina_larga", (piece.id,), f"lámina {number}"))
        for a, b in combinations(_headlines(piece), 2):
            if _similar(a, b) >= SIMILAR_HEADLINE:
                notes.append(Note("titular_repetido", (piece.id,), b))
    for first, second in combinations(bundle.pieces, 2):
        pair = (first.id, second.id)
        for a in _headlines(first):
            for b in _headlines(second):
                if _similar(a, b) >= SIMILAR_HEADLINE:
                    notes.append(Note("titular_repetido", pair, b))
        for a in _sentences(first):
            if any(_similar(a, b) >= SIMILAR_SENTENCE for b in _sentences(second)):
                notes.append(Note("frase_repetida", pair, a))
        if first.purpose and first.purpose == second.purpose:
            notes.append(Note("funcion_repetida", pair, first.purpose))
        if first.visual_concept and first.visual_concept == second.visual_concept:
            notes.append(Note("concepto_visual_repetido", pair, first.visual_concept))
    return notes
