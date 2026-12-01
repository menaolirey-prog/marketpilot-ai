"""Deterministic PNG templates (Pillow). Text comes ONLY from an approved content piece: it is wrapped
and sized to fit, never rewritten or truncated (if it cannot fit, rendering fails)."""

import io
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

FONTS_DIR = Path(__file__).parent / "fonts"
# family -> (regular file, bold file, variable weight)
FONTS: dict[str, tuple[str, str, bool]] = {
    "inter": ("inter/Inter-VF.ttf", "inter/Inter-VF.ttf", True),
    "montserrat": ("montserrat/Montserrat-VF.ttf", "montserrat/Montserrat-VF.ttf", True),
    "poppins": ("poppins/Poppins-Regular.ttf", "poppins/Poppins-Bold.ttf", False),
    "lora": ("lora/Lora-VF.ttf", "lora/Lora-VF.ttf", True),
    "playfairdisplay": (
        "playfairdisplay/PlayfairDisplay-VF.ttf",
        "playfairdisplay/PlayfairDisplay-VF.ttf",
        True,
    ),
}
SIZES = {
    "post_cuadrado": (1080, 1080),
    "post_vertical": (1080, 1350),
    "anuncio_horizontal": (1200, 628),
    "carrusel": (1080, 1350),
}
MIN_FONT = 28
MIN_CONTRAST = 4.5
MAX_LOGO_PIXELS = 2000
GAP = 34
MAX_PHOTO_INPUT, MIN_PHOTO_SIDE, MAX_PHOTO_BYTES = 6000, 600, 2 * 1024 * 1024


class RenderError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Brand:
    name: str
    background: str
    text_color: str
    accent: str
    font: str
    logo: bytes | None = None


@dataclass(frozen=True)
class Slide:
    headline: str = ""
    body: str = ""
    cta: str = ""
    role: str = ""  # narrative role of a carousel slide; empty for older content
    art: str = ""  # visual concept: vector art for a single piece without photo
    layout: str = ""  # composition chosen by the art director


@dataclass(frozen=True)
class _Block:
    lines: list[str]
    font: ImageFont.FreeTypeFont
    step: int

    @property
    def height(self) -> int:
        return len(self.lines) * self.step


def _rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def contrast(a: str, b: str) -> float:
    """WCAG 2.x contrast ratio."""

    def lum(color: str) -> float:
        parts = [c / 255 for c in _rgb(color)]
        r, g, bl = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl

    high, low = sorted((lum(a), lum(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def on_accent(accent: str) -> str:
    return max(("#ffffff", "#111111"), key=lambda c: contrast(c, accent))


def clean_logo(raw: bytes) -> bytes:
    """Validates an uploaded PNG logo and re-encodes it (drops metadata and trailing payloads)."""
    try:
        with Image.open(io.BytesIO(raw), formats=["PNG"]) as img:
            if max(img.size) > MAX_LOGO_PIXELS:
                raise RenderError("logo_too_large")
            rgba = img.convert("RGBA")
    except RenderError:
        raise
    except Exception:
        raise RenderError("logo_invalid_png") from None
    out = io.BytesIO()
    rgba.save(out, "PNG", optimize=True)
    return out.getvalue()


def _font(family: str, size: int, bold: bool) -> ImageFont.FreeTypeFont:
    regular, heavy, variable = FONTS[family]
    path = str(FONTS_DIR / (heavy if bold else regular))
    font = ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.BASIC)
    if variable:
        axes = font.get_variation_axes()
        values = [float(a["default"] or 0) for a in axes]
        for i, axis in enumerate(axes):
            if axis.get("name") in (b"Weight", "Weight"):
                values[i] = 700.0 if bold else 400.0
        font.set_variation_by_axes(values)
    return font


def _wrap(text: str, font: ImageFont.FreeTypeFont, width: int) -> list[str] | None:
    lines: list[str] = []
    line = ""
    for word in text.split():
        if font.getlength(word) > width:
            return None
        candidate = f"{line} {word}".strip()
        if font.getlength(candidate) <= width:
            line = candidate
        else:
            lines.append(line)
            line = word
    return [*lines, line] if line else lines


def _fit(
    slide: Slide, family: str, width: int, height: int, base: int, factor: float
) -> list[_Block]:
    """Largest sizes (headline = factor x body) at which every block fits; never below MIN_FONT."""
    for size in range(base, MIN_FONT - 1, -2):
        blocks = []
        for value, scale, bold in ((slide.headline, factor, True), (slide.body, 1.0, False)):
            if not value:
                continue
            px = int(size * scale)
            font = _font(family, px, bold)
            lines = _wrap(value, font, width)
            if lines is None:
                break
            blocks.append(_Block(lines, font, int(px * (1.18 if bold else 1.42))))
        else:
            if sum(b.height for b in blocks) + GAP * max(0, len(blocks) - 1) <= height:
                return blocks
    raise RenderError("text_does_not_fit")


def _cta(brand: Brand, value: str, width: int) -> _Block:
    for size in range(38, MIN_FONT - 1, -2):
        font = _font(brand.font, size, True)
        lines = _wrap(value, font, width)
        if lines is not None and len(lines) <= 3:
            return _Block(lines, font, int(size * 1.32))
    raise RenderError("text_does_not_fit")


def within_limit(png: bytes, limit: int) -> bytes:
    """Photographic pieces can exceed the stored size limit: reduce the palette, keep the pixels."""
    if len(png) <= limit:
        return png
    with Image.open(io.BytesIO(png), formats=["PNG"]) as img:
        reduced = img.convert("RGB").quantize(colors=256, dither=Image.Dither.FLOYDSTEINBERG)
    out = io.BytesIO()
    reduced.save(out, "PNG", optimize=True)
    if out.tell() > limit:
        raise RenderError("piece_too_large")
    return out.getvalue()


def clean_photo(raw: bytes) -> tuple[bytes, int, int]:
    """Validates a JPEG/PNG photo, applies orientation and re-encodes it as JPEG without metadata."""
    try:
        with Image.open(io.BytesIO(raw), formats=["PNG", "JPEG"]) as img:
            if max(img.size) > MAX_PHOTO_INPUT or min(img.size) < MIN_PHOTO_SIDE:
                raise RenderError("photo_bad_size")
            upright = ImageOps.exif_transpose(img).convert("RGB")
    except RenderError:
        raise
    except Exception:
        raise RenderError("photo_invalid") from None
    upright.thumbnail((2000, 2000))
    out = io.BytesIO()
    upright.save(out, "JPEG", quality=86, optimize=True)
    if out.tell() > MAX_PHOTO_BYTES:
        raise RenderError("photo_bad_size")
    return out.getvalue(), upright.width, upright.height


def _logo(img: Image.Image, brand: Brand, x: int, y: int, box: tuple[int, int], dark: bool) -> int:
    """Official logo, never recoloured; on dark layouts it sits on a white plate. Returns height."""
    draw = ImageDraw.Draw(img)
    if not brand.logo:
        ink = _rgb(brand.background if dark else brand.text_color)
        draw.text((x, y + 28), brand.name, font=_font(brand.font, 38, True), fill=ink, anchor="lm")
        return 56
    logo = Image.open(io.BytesIO(brand.logo)).convert("RGBA")
    logo.thumbnail(box)
    pad = 18 if dark else 0
    if dark:
        draw.rounded_rectangle(
            (x, y, x + logo.width + 2 * pad, y + logo.height + 2 * pad),
            radius=14,
            fill=(255, 255, 255),
        )
    img.paste(logo, (x + pad, y + pad), logo)
    return logo.height + 2 * pad


def render(
    brand: Brand,
    slide: Slide,
    fmt: str,
    template: str,
    number: tuple[int, int] | None = None,
    photo: bytes | None = None,
) -> bytes:
    if contrast(brand.text_color, brand.background) < MIN_CONTRAST:
        raise RenderError("low_contrast")
    w, h = SIZES[fmt]
    wide = w > h
    # Closing slide (only the call to action): always a dark cover with the CTA as the headline.
    closing = bool(slide.cta) and not slide.headline and not slide.body
    if closing:
        slide, template = Slide(headline=slide.cta), "marco"
    dark = template == "marco"
    margin = 64 if wide else 88
    paper = _rgb(brand.text_color if dark else brand.background)
    ink = _rgb(brand.background if dark else brand.text_color)
    accent = _rgb(brand.accent)
    label = _rgb(on_accent(brand.accent))
    img = Image.new("RGB", (w, h), paper)
    draw = ImageDraw.Draw(img)

    cover = bool(slide.headline) and not slide.body and not slide.cta
    footer_h = (150 if wide else 210) if slide.cta else (28 if wide else 44)
    text_w = w - 2 * margin
    photo_bottom = 0
    if photo is not None:
        picture = Image.open(io.BytesIO(photo)).convert("RGB")
        if wide:
            panel = int(w * 0.40)
            img.paste(ImageOps.fit(picture, (panel, h)), (w - panel, 0))
            draw.rectangle((w - panel - 10, 0, w - panel, h), fill=accent)
            text_w = w - panel - 10 - 2 * margin
        else:
            top, tall = (190 if h < 1200 else 220), int(h * 0.30)
            img.paste(ImageOps.fit(picture, (w, tall)), (0, top))
            draw.rectangle((0, top + tall, w, top + tall + 10), fill=accent)
            photo_bottom = top + tall + 10

    logo_h = _logo(img, brand, margin, 40 if wide else 56, (300, 100) if wide else (390, 128), dark)
    area_top = max((40 if wide else 56) + logo_h + (28 if wide else 56), photo_bottom + 40)

    # Footer: solid band with the call to action (the only coloured block that carries text).
    panel_w = int(w * 0.40) + 10 if wide and photo is not None else 0
    footer_top = h - footer_h
    if slide.cta:
        cta = _cta(brand, slide.cta, w - panel_w - 2 * margin - 64)
        box_h = cta.height + 36
        footer_h = max(footer_h, box_h + 48)
        footer_top = h - footer_h
        band = _rgb("#ffffff") if dark else _rgb(brand.text_color)
        draw.rectangle((0, footer_top, w - panel_w, h), fill=band if not dark else paper)
        box_w = int(max(cta.font.getlength(line) for line in cta.lines)) + 64
        y0 = footer_top + (footer_h - box_h) // 2
        draw.rounded_rectangle((margin, y0, margin + box_w, y0 + box_h), radius=16, fill=accent)
        for i, line in enumerate(cta.lines):
            draw.text((margin + 32, y0 + 18 + i * cta.step), line, font=cta.font, fill=label)
    else:
        draw.rectangle((0, h - (14 if wide else 20), w - panel_w, h), fill=accent)

    kicker = 0
    if number and not cover and slide.body:
        kicker = 96
    area_bottom = footer_top - (24 if wide else 48)
    rule = 40
    if slide.headline or slide.body:
        base = 40 if wide else (62 if slide.body and not slide.headline else 50)
        factor = 2.1 if cover else 1.75
        available = area_bottom - area_top - rule - kicker
        blocks = _fit(slide, brand.font, text_w, available, base, factor)
        total = rule + kicker + sum(b.height for b in blocks) + GAP * max(0, len(blocks) - 1)
        y = area_top + max(0, int((area_bottom - area_top - total) * 0.42))
        if kicker and number:
            page = f"{number[0]:02d}"
            draw.text((margin, y), page, font=_font(brand.font, 72, True), fill=accent)
            y += kicker
        draw.rectangle((margin, y, margin + 112, y + 10), fill=accent)
        y += rule
        for block in blocks:
            for line in block.lines:
                draw.text((margin, y), line, font=block.font, fill=ink)
                y += block.step
            y += GAP
    if number:
        page = f"{number[0]}/{number[1]}"
        on_band = bool(slide.cta) and not dark
        colour = _rgb(brand.background) if on_band else ink
        y_num = h - footer_h // 2 if slide.cta else h - (56 if wide else 72)
        draw.text(
            (w - margin, y_num), page, font=_font(brand.font, 30, True), fill=colour, anchor="rm"
        )
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def piece_slides(piece: dict[str, Any], fmt: str, template: str) -> list[Slide]:
    """Slides of an approved piece: its own narrative slides, or its sentences split in order."""
    narrative = piece.get("slides") or []
    if fmt == "carrusel" and narrative:
        if template not in ("campana", "direccion"):
            raise RenderError("template_without_slides")
        cta = str(piece.get("cta", ""))
        return [
            Slide(s["headline"], s.get("body", ""), cta if s["role"] == "cta" else "", s["role"])
            for s in narrative
        ]
    slides = slides_for(
        fmt, piece.get("headline") or piece.get("subject") or "", piece.get("body", ""),
        piece.get("cta", ""),
    )  # fmt: skip
    concept = str(piece.get("visual_concept") or "")
    return slides if fmt == "carrusel" else [replace(s, art=concept) for s in slides]


def directed(slides: list[Slide], layouts: list[str], concept: str) -> list[Slide]:
    """Attaches the art director's layout to each slide (one per slide, same order)."""
    if len(layouts) != len(slides):
        raise RenderError("no_layout_for_format")
    return [
        replace(s, layout=k, art=s.art or concept) for s, k in zip(slides, layouts, strict=True)
    ]


def slides_for(fmt: str, headline: str, body: str, cta: str) -> list[Slide]:
    """Splits an APPROVED piece into slides using its own sentences, verbatim and in order."""
    if fmt == "anuncio_horizontal":
        return [Slide(headline=headline or (sentences(body) or [""])[0], cta=cta)]
    if fmt != "carrusel":
        return [Slide(headline=headline, body=body, cta=cta)]
    parts = sentences(body)
    if not headline or len(parts) < 3:
        raise RenderError("not_enough_text_for_carousel")
    size, extra = divmod(len(parts), 3)
    middle, start = [], 0
    for i in range(3):
        end = start + size + (1 if i < extra else 0)
        middle.append(Slide(body=" ".join(parts[start:end])))
        start = end
    return [Slide(headline=headline), *middle, Slide(cta=cta)]
