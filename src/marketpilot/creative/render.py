"""Deterministic PNG templates (Pillow). Text comes ONLY from an approved content piece: it is wrapped
and sized to fit, never rewritten or truncated (if it cannot fit, rendering fails)."""

import io
import re
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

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


def _fit(slide: Slide, family: str, width: int, height: int, base: int) -> list[_Block]:
    """Largest sizes (headline ~1.8x body) at which every block fits; never below MIN_FONT."""
    for size in range(base, MIN_FONT - 1, -2):
        blocks = []
        for value, factor, bold in ((slide.headline, 1.8, True), (slide.body, 1.0, False)):
            if not value:
                continue
            px = int(size * factor)
            font = _font(family, px, bold)
            lines = _wrap(value, font, width)
            if lines is None:
                break
            blocks.append(_Block(lines, font, int(px * 1.3)))
        else:
            if sum(b.height for b in blocks) + 36 * max(0, len(blocks) - 1) <= height:
                return blocks
    raise RenderError("text_does_not_fit")


def _cta(brand: Brand, value: str, width: int) -> _Block:
    for size in range(40, MIN_FONT - 1, -2):
        font = _font(brand.font, size, True)
        lines = _wrap(value, font, width)
        if lines is not None and len(lines) <= 3:
            return _Block(lines, font, int(size * 1.3))
    raise RenderError("text_does_not_fit")


def render(
    brand: Brand, slide: Slide, fmt: str, template: str, number: tuple[int, int] | None = None
) -> bytes:
    if contrast(brand.text_color, brand.background) < MIN_CONTRAST:
        raise RenderError("low_contrast")
    w, h = SIZES[fmt]
    wide = w > h
    margin = 72 if wide else 88
    img = Image.new("RGB", (w, h), _rgb(brand.background))
    draw = ImageDraw.Draw(img)
    accent = _rgb(brand.accent)
    ink = _rgb(brand.text_color)
    if template == "banda":
        draw.rectangle((0, 0, w, 18), fill=accent)
        draw.rectangle((0, h - 18, w, h), fill=accent)
        draw.ellipse((w - 190, -230, w + 230, 190), fill=accent)
    else:
        draw.rounded_rectangle((28, 28, w - 28, h - 28), radius=36, outline=accent, width=10)
    left = margin
    if brand.logo:
        logo = Image.open(io.BytesIO(brand.logo)).convert("RGBA")
        logo.thumbnail((240, 96))
        img.paste(logo, (left, margin), logo)
        left += logo.width + 24
    draw.text(
        (left, margin + 48), brand.name, font=_font(brand.font, 34, True), fill=ink, anchor="lm"
    )

    cta = _cta(brand, slide.cta, w - 2 * margin - 72) if slide.cta else None
    cta_height = cta.height + 48 if cta else 0
    footer = 56 if number else 0
    area_top = margin + 96 + 40
    area_bottom = h - margin - footer - (cta_height + 32 if cta else 0)
    blocks = _fit(slide, brand.font, w - 2 * margin, area_bottom - area_top, 40 if wide else 48)
    total = sum(b.height for b in blocks) + 36 * max(0, len(blocks) - 1)
    y = area_top + max(0, (area_bottom - area_top - total) // 2)
    for block in blocks:
        for line in block.lines:
            draw.text((margin, y), line, font=block.font, fill=ink)
            y += block.step
        y += 36
    if cta:
        box_w = int(max(cta.font.getlength(line) for line in cta.lines)) + 72
        y0 = h - margin - footer - cta_height
        draw.rounded_rectangle(
            (margin, y0, margin + box_w, y0 + cta_height), radius=24, fill=accent
        )
        label = _rgb(on_accent(brand.accent))
        for i, line in enumerate(cta.lines):
            draw.text((margin + 36, y0 + 24 + i * cta.step), line, font=cta.font, fill=label)
    if number:
        page = f"{number[0]}/{number[1]}"
        draw.text(
            (w - margin, h - margin), page, font=_font(brand.font, 30, True), fill=ink, anchor="rs"
        )
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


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
