"""The art director: layout by intent, no repetition, same words, and every layout renders."""

import io
import json

import pytest
from PIL import Image

from marketpilot.creative import art_direction as D
from marketpilot.creative import html_render as H
from marketpilot.creative import render as R

ROLES = ("gancho", "problema", "posibilidades", "evaluacion", "cta")


def _piece(ref: str, channel: str, purpose: str, slides: bool = False) -> dict[str, object]:
    return {"id": ref, "channel": channel, "purpose": purpose, "headline": "Un titular", "body": "Texto.",
            "cta": "Escriba", "slides": [{"role": r, "headline": r, "body": ""} for r in ROLES] if slides else []}  # fmt: skip


CAMPAIGN = [_piece("a", "instagram", "atraer"), _piece("b", "instagram", "educar", True),
            _piece("c", "linkedin", "objeciones")]  # fmt: skip


def test_intent_chooses_a_different_composition_for_every_unit() -> None:
    planned = D.plan(CAMPAIGN)
    keys = [k for ref in ("a", "b", "c") for k in planned[ref]]
    assert len(keys) == 7 == len(set(keys))
    assert D.review([(str(i), k) for i, k in enumerate(keys)]) == []
    assert D.plan(CAMPAIGN) == planned
    other = D.plan([_piece("a", "instagram", "convertir"), _piece("c", "linkedin", "interes")])
    assert other["a"] != planned["a"] and other["c"] != planned["c"]


def test_several_pieces_with_the_same_intent_still_differ() -> None:
    pieces = [_piece(str(i), "instagram", "atraer") for i in range(3)]
    assert len({v[0] for v in D.plan(pieces).values()}) == 3


def test_review_detects_repeated_layout_ground_and_image_place() -> None:
    units = [
        ("a", "car-portada-tarjeta"),
        ("b", "car-problema-collage"),
        ("c", "car-problema-collage"),
    ]
    codes = {n["code"] for n in D.review(units)}
    assert codes == {"composicion_repetida", "fondo_consecutivo", "imagen_mismo_lugar"}


@pytest.mark.parametrize("with_photo", [False, True])
def test_every_layout_renders_its_words_inside_the_canvas(with_photo: bool) -> None:
    out = io.BytesIO()
    Image.new("RGB", (600, 600), "#335577").save(out, "JPEG")
    brand = R.Brand("Marca Ficticia", "#ffffff", "#14213d", "#029fc0", "montserrat", None)
    sizes = {"post": (1080, 1080), "carrusel": (1080, 1350), "horizontal": (1200, 628)}
    cta = "Conozca más en https://www.example.invalid/"
    roles = dict(zip(("car-portada-inmersiva", "car-portada-tarjeta", "car-problema-collage",
                      "car-posibilidades-diagrama", "car-evaluacion-pasos", "car-cierre-tipografico", "car-problema-fotocollage"),
                     ("gancho", "gancho", *ROLES[1:], "problema"), strict=True))  # fmt: skip
    problems = []
    with H.studio(brand, 0.5) as studio:
        for key, layout in D.CATALOGUE.items():
            role = roles.get(key, "")
            body = (
                "¿Qué se repite? ¿Qué usa? ¿Quién revisa?"
                if role == "evaluacion"
                else "Un apoyo breve y claro."
            )
            slide = R.Slide("Una idea principal por pieza", body, cta if role in ("", "cta") else "",
                            role, "evaluacion", key)  # fmt: skip
            studio.png(
                "direccion", sizes[layout.kind], slide, None, out.getvalue() if with_photo else None
            )
            bad = studio.page.evaluate(
                "() => [...document.querySelectorAll('.fg header, .fg main > *, .fg footer > *')].filter(e => { "
                "const r = e.getBoundingClientRect(); return r.right > innerWidth + 1 || r.bottom > innerHeight + 1 "
                "|| r.left < -1 || e.scrollWidth > e.clientWidth + 2 }).map(e => e.tagName + '.' + e.className)"
            )
            shown = "".join(
                studio.page.evaluate("document.querySelector('.fg').textContent").split()
            )
            if bad or any("".join(w.split()) not in shown for w in (slide.headline,)):
                problems.append((key, json.dumps(bad)))
    assert problems == []
