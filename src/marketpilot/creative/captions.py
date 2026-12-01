"""Caption images for a reel. A caption takes the exact place of the body paragraph it replaces, so
it cannot cover the logo, the headline or the call to action by construction."""

import io
from dataclasses import dataclass

from PIL import Image, ImageDraw

from marketpilot.creative.render import Brand, _font, _rgb

MIN_HIGHLIGHT = 7  # letters: shorter words are never the "important" one
GROWTH = 1.25  # captions are larger than the paragraph they replace
MIN_SIZE = 30


@dataclass(frozen=True)
class Box:
    """Where the paragraph sits, in video pixels, and how it was styled."""

    x: int
    y: int
    width: int
    height: int
    size: float
    align: str  # left | center | right | start
    colour: tuple[int, int, int]


def highlight_index(words: list[str]) -> int | None:
    """The longest word, if long enough to carry the idea. Deterministic and light on the screen."""
    best = max(range(len(words)), key=lambda i: len(words[i].strip(".,;:!?¿¡«»")), default=None)
    if best is None or len(words[best].strip(".,;:!?¿¡«»")) < MIN_HIGHLIGHT:
        return None
    return best


def _lines(
    draw: ImageDraw.ImageDraw, words: list[str], font: object, width: int
) -> list[list[int]]:
    lines: list[list[int]] = [[]]
    for i in range(len(words)):
        trial = " ".join(words[j] for j in [*lines[-1], i])
        if lines[-1] and draw.textlength(trial, font=font) > width:  # type: ignore[arg-type]
            lines.append([])
        lines[-1].append(i)
    return lines


def caption_png(text: str, box: Box, brand: Brand) -> bytes:
    """Transparent PNG of exactly the paragraph's box, text in the paragraph's own colour and one
    word in the brand accent."""
    words = text.split()
    mark = highlight_index(words)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    size = max(MIN_SIZE, round(box.size * GROWTH))
    while True:
        font = _font(brand.font, size, True)
        lines = _lines(probe, words, font, box.width)
        step = round(size * 1.18)
        if (len(lines) * step <= box.height or size <= MIN_SIZE) and len(lines) <= 4:
            break
        size = max(MIN_SIZE, round(size * 0.92))
    image = Image.new("RGBA", (box.width, box.height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    top = max(0, (box.height - len(lines) * step) // 2) if len(lines) * step < box.height else 0
    accent = _rgb(brand.accent)
    for row, indexes in enumerate(lines):
        line = " ".join(words[i] for i in indexes)
        length = draw.textlength(line, font=font)
        left = {"center": (box.width - length) / 2, "right": box.width - length}.get(box.align, 0)
        pen = left
        for i in indexes:
            piece = words[i] + (" " if i != indexes[-1] else "")
            draw.text(
                (pen, top + row * step),
                piece,
                font=font,
                fill=(*(accent if i == mark else box.colour), 255),
            )
            pen += draw.textlength(piece, font=font)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()
