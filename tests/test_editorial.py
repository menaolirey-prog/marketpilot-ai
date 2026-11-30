"""Narrative fields: verified like any public text, reviewed for diversity, rendered per role."""

import io

import pytest
from PIL import Image, ImageDraw

from marketpilot.agents import editorial
from marketpilot.agents.schemas import NARRATIVE, ContentBundle, piece_texts
from marketpilot.creative import render as R
from marketpilot.creative.similarity import near_duplicate
from marketpilot.images.prompts import CONCEPT_SCENES, build_prompt


def _piece(ref: str, headline: str, **extra: object) -> dict[str, object]:
    return {"schema_version": "content.v1", "id": ref, "channel": "instagram", "format": "post",
            "variant": 1, "headline": headline, "body": "Texto breve.", "cta": "Escríbanos",
            **extra}  # fmt: skip


def _bundle(*pieces: dict[str, object]) -> ContentBundle:
    return ContentBundle.model_validate(
        {"schema_version": "content_bundle.v1", "pieces": list(pieces)}
    )


TITLES = [
    "¿Por dónde empezar?",
    "El trabajo se acumula",
    "Opciones a considerar",
    "Antes de decidir",
    "Conversemos",
]
SLIDES = [{"role": r, "headline": t, "body": ""} for r, t in zip(NARRATIVE, TITLES, strict=True)]


def test_slide_text_is_visible_text_for_the_verifier() -> None:
    bundle = _bundle(
        _piece("a", "Uno", slides=[{"role": "gancho", "headline": "Oferta", "body": "Gratis hoy"}])
    )
    assert "Gratis hoy" in piece_texts(bundle.pieces[0]).values()


def test_review_flags_repetition_length_and_broken_sequence() -> None:
    sentence = "Revise con su equipo qué tareas se repiten cada semana"
    bundle = _bundle(
        _piece("a", "Evalúe sus tareas repetitivas", body=sentence, purpose="atraer", visual_concept="evaluacion"),
        _piece("b", "Evalúe sus tareas repetitivas hoy", body=sentence + ".", purpose="atraer",
               visual_concept="evaluacion", slides=[{"role": "cta", "headline": "x" * 90, "body": ""}]),
    )  # fmt: skip
    codes = {n.code for n in editorial.review(bundle)}
    assert codes >= {"titular_repetido", "frase_repetida", "funcion_repetida", "concepto_visual_repetido",
                     "secuencia_incompleta", "lamina_larga"}  # fmt: skip


def test_review_accepts_a_distinct_complete_carousel() -> None:
    assert editorial.review(_bundle(_piece("a", "Un titular propio", slides=SLIDES))) == []


def test_narrative_slides_keep_their_words_and_need_the_campaign_template() -> None:
    piece = _bundle(_piece("a", "Uno", slides=SLIDES)).pieces[0].model_dump()
    slides = R.piece_slides(piece, "carrusel", "campana")
    assert [s.role for s in slides] == list(NARRATIVE)
    assert [s.headline for s in slides] == [s["headline"] for s in SLIDES]
    assert [bool(s.cta) for s in slides] == [False] * 4 + [True]
    with pytest.raises(R.RenderError, match="template_without_slides"):
        R.piece_slides(piece, "carrusel", "minimal")


def _picture(shift: int, size: int = 400) -> bytes:
    img = Image.new("RGB", (400, 400), (10, 25, 48))
    ImageDraw.Draw(img).rectangle([shift, 120, shift + 130, 300], fill=(2, 159, 192))
    out = io.BytesIO()
    img.resize((size, size)).save(out, "JPEG")
    return out.getvalue()


def test_near_duplicates_are_detected_but_different_layouts_are_not() -> None:
    assert near_duplicate(_picture(40), _picture(40, 300))
    assert not near_duplicate(_picture(20), _picture(240))


def test_each_concept_has_its_own_scene_without_company_text() -> None:
    prompts = {
        c: build_prompt("ACME Ficticia", "b", "#029fc0", "#0b1930", c) for c in CONCEPT_SCENES
    }
    assert len(set(prompts.values())) == len(CONCEPT_SCENES)
    assert all("ACME" not in p for p in prompts.values())
