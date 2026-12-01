"""Automatic focal point and subject box of a photo (Pillow only, deterministic).

Saliency = local detail plus how much a pixel stands out from the typical brightness. It finds
bright or detailed subjects on calmer backgrounds. It does NOT recognise faces or objects: on busy
photos it can miss what matters, so a person can always set the focal point by hand.
"""

import io
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageFilter

GRID = 48
# Share of the saliency mass left outside the subject box on each side.
_TAIL = 0.06


@dataclass(frozen=True)
class Focus:
    x: float  # 0..1 from the left
    y: float  # 0..1 from the top
    box: tuple[float, float, float, float]  # left, top, right, bottom of the main subject, 0..1


def _span(profile: list[float]) -> tuple[float, float]:
    total, running, low, high = sum(profile), 0.0, 0.0, 1.0
    found_low = False
    for i, value in enumerate(profile):
        running += value
        if not found_low and running >= total * _TAIL:
            low, found_low = i / len(profile), True
        if running >= total * (1 - _TAIL):
            high = (i + 1) / len(profile)
            break
    return low, high


def analyse(raw: bytes) -> Focus:
    with Image.open(io.BytesIO(raw)) as img:
        grey = img.convert("L").resize((GRID, GRID), Image.Resampling.BILINEAR)
    typical = sorted(grey.tobytes())[GRID * GRID // 2]
    stands_out = grey.point(lambda v: abs(v - typical))
    detail = grey.filter(ImageFilter.FIND_EDGES)
    # The edge filter always lights up the frame of the image: ignore a one-cell border.
    inner = Image.new("L", (GRID, GRID), 0)
    inner.paste(detail.crop((1, 1, GRID - 1, GRID - 1)), (1, 1))
    weights = ImageChops.add(stands_out, inner).tobytes()
    # Squared and above the mean: only what is clearly salient pulls the focus.
    mean = sum(weights) / len(weights)
    mass = [max(0.0, w - mean) ** 2 for w in weights]
    total = sum(mass)
    if total == 0:
        return Focus(0.5, 0.5, (0.0, 0.0, 1.0, 1.0))
    columns = [sum(mass[x + y * GRID] for y in range(GRID)) for x in range(GRID)]
    rows = [sum(mass[x + y * GRID] for x in range(GRID)) for y in range(GRID)]
    x = sum((i + 0.5) / GRID * v for i, v in enumerate(columns)) / total
    y = sum((i + 0.5) / GRID * v for i, v in enumerate(rows)) / total
    (left, right), (top, bottom) = _span(columns), _span(rows)
    return Focus(round(x, 3), round(y, 3), (left, top, right, bottom))


def covered(
    box: tuple[float, float, float, float], window: tuple[float, float, float, float]
) -> float:
    """Share of the subject box that stays inside the visible window of the crop (0..1)."""
    width = max(0.0, min(box[2], window[2]) - max(box[0], window[0]))
    height = max(0.0, min(box[3], window[3]) - max(box[1], window[1]))
    area = (box[2] - box[0]) * (box[3] - box[1])
    return 1.0 if area <= 0 else width * height / area
