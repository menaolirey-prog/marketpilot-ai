"""HTML templates and motion reels (no database). Needs the built bundle and a local Chromium."""

import io
import shutil

import pytest
from PIL import Image

from marketpilot.creative import html_render as H
from marketpilot.creative import motion
from marketpilot.creative import render as R

pytestmark = pytest.mark.skipif(
    not (H.WEB_DIR / "render.js").is_file(), reason="run: npm run build:creative"
)
BRAND = R.Brand("Academia Aurora (ficticia)", "#fdfaf3", "#14213d", "#d9480f", "poppins")
BODY = "Curso inventado de introducción. Dura 8 semanas ficticias. Incluye un proyecto inventado."


def _photo() -> bytes:
    out = io.BytesIO()
    Image.radial_gradient("L").resize((900, 900)).convert("RGB").save(out, "JPEG")
    return R.clean_photo(out.getvalue())[0]


@pytest.mark.parametrize("template", sorted(H.TEMPLATES))
def test_every_format_exports_with_and_without_photo(template: str) -> None:
    photo = _photo()
    with H.studio(BRAND, 0.5) as studio:
        for fmt, (width, height) in R.SIZES.items():
            slides = R.slides_for(fmt, "Curso ficticio", BODY, "Escríbenos.")
            for i, slide in enumerate(slides, 1):
                number = (i, len(slides)) if fmt == "carrusel" else None
                for picture in (None, photo if i == 1 else None):
                    png = studio.png(template, (width, height), slide, number, picture)
                    with Image.open(io.BytesIO(png)) as img:
                        assert img.size == (width // 2, height // 2)


def test_the_browser_does_not_inherit_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GROQ_API_KEY", "MP_APP_PASSWORD", "MARKETPILOT_DATABASE_URL"):
        monkeypatch.setenv(name, "x")
    assert not {"GROQ_API_KEY", "MP_APP_PASSWORD", "MARKETPILOT_DATABASE_URL"} & set(
        H.browser_env()
    )


def test_text_that_does_not_fit_is_rejected_never_cut() -> None:
    with H.studio(BRAND, 0.5) as studio, pytest.raises(R.RenderError, match="text_does_not_fit"):
        studio.png("editorial", (1080, 1080), R.Slide("T", "palabra " * 500, "Ver"))


@pytest.mark.parametrize("template", sorted(H.TEMPLATES))
def test_a_web_address_is_never_split_across_lines(template: str) -> None:
    cta = "Conozca más en https://www.example.invalid/programas/"
    with H.studio(BRAND, 0.5) as studio:
        for slide, size in (
            (R.Slide(cta=cta), (1080, 1350)),
            (R.Slide("Título", "", cta), (1200, 628)),
        ):
            studio.png(template, size, slide)
            lines, overflow = studio.page.evaluate(
                "() => { const u = document.querySelector('.url'); const r = u.getBoundingClientRect(); "
                "return [Math.round(r.height / parseFloat(getComputedStyle(u).lineHeight)), r.right - window.innerWidth]; }"
            )
            assert lines <= 1 and overflow <= 0


@pytest.mark.parametrize("template", ["infografica", "campana"])
def test_redesigned_templates_show_the_approved_words_unchanged(template: str) -> None:
    body = "Casos ilustrativos, no ejecutados: reportes y documentos. Clasificación de información."
    cta = "Conozca más en https://www.example.invalid/"
    cases = [R.Slide("¿Qué tareas podría automatizar?"), R.Slide(body=body),
             R.Slide(body="Chatbots de atención al cliente."), R.Slide(cta=cta),
             R.Slide("Título de la pieza", body, cta)]  # fmt: skip
    with H.studio(BRAND, 0.5) as studio:
        for i, slide in enumerate(cases, 1):
            studio.png(template, (1080, 1350), slide, (min(i, 4), 5))
            shown = studio.page.evaluate(
                "document.querySelector('.fg main').textContent + ' ' + document.querySelector('.fg footer').textContent"
            )
            plain = "".join(shown.split())
            for text in (slide.headline, slide.body, slide.cta):
                for part in text.split(": "):
                    assert "".join(part.split()) in plain, (i, part)


def test_narrative_slides_fit_with_a_different_drawing_each() -> None:
    cta = "Conozca más en https://www.example.invalid/"
    drawings = []
    with H.studio(BRAND, 0.5) as studio:
        roles = ("gancho", "problema", "posibilidades", "evaluacion", "cta")
        for i, role in enumerate(roles, 1):
            slide = R.Slide(
                "Una idea principal por lámina",
                "Un apoyo breve.",
                cta if role == "cta" else "",
                role,
            )
            studio.png("campana", (1080, 1350), slide, (i, 5))
            drawing, overflow = studio.page.evaluate(
                "() => [document.querySelector('.fg .art')?.innerHTML ?? '', "
                "[...document.querySelectorAll('.fg main > *, .fg footer')].some(e => e.getBoundingClientRect().bottom > innerHeight + 1)]"
            )
            assert not overflow, role
            if drawing:
                drawings.append(drawing)
    assert len(drawings) == 4 and len(set(drawings)) == 4


def test_single_pieces_never_reuse_carousel_drawings_and_the_button_fits() -> None:
    cta = "Plantee su caso a partir de https://www.example.invalid/"
    drawings: list[str] = []
    with H.studio(BRAND, 0.5) as studio:
        singles = (("clasificacion", (1080, 1080)), ("evaluacion", (1200, 628)))
        slides = [(R.Slide("Un titular propio", "", cta, "", art), size) for art, size in singles]
        for role in ("problema", "posibilidades", "evaluacion"):
            slides.append((R.Slide("Una idea", "Un apoyo.", "", role), (1080, 1350)))
        for slide, size in slides:
            studio.png("campana", size, slide)
            drawing, spills = studio.page.evaluate(
                "() => { const c = document.querySelector('.cta'); return [document.querySelector('.fg .art').innerHTML, "
                "!!c && (c.scrollWidth > c.clientWidth + 1 || c.getBoundingClientRect().right > innerWidth)] }"
            )
            assert not spills
            drawings.append(drawing)
    assert len(set(drawings)) == len(drawings)


def test_markup_in_approved_text_is_drawn_as_text() -> None:
    with H.studio(BRAND, 0.5) as studio:
        studio.png("minimal", (1080, 1080), R.Slide("<img src=x> <b>hola</b>"))
        assert studio.page.evaluate("document.images.length") == 0


def test_text_layer_is_transparent_for_motion() -> None:
    with H.studio(BRAND, 0.5) as studio:
        png = studio.png("editorial", (1080, 1920), R.Slide("Título"), (1, 5), None, "fg")
    with Image.open(io.BytesIO(png)) as img:
        assert img.convert("RGBA").getchannel("A").getpixel((5, 5)) == 0


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_motion_reel_is_a_valid_vertical_video() -> None:
    slides = R.slides_for("carrusel", "Curso ficticio", BODY, "Escríbenos.")
    layers = {}
    for layer, scale in (("bg", 4 / 3), ("fg", 2 / 3)):
        with H.studio(BRAND, scale) as studio:
            layers[layer] = [
                studio.png("comercial", (1080, 1920), s, (i, 5), None, layer)
                for i, s in enumerate(slides, 1)
            ]
    video, duration_ms = motion.render_motion_reel(
        list(zip(layers["bg"], layers["fg"], strict=True)),
        [s.headline + s.body + s.cta for s in slides],
    )
    assert video[4:8] == b"ftyp" and 15_000 <= duration_ms <= 30_000
