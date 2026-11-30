"""Near-duplicate detection of images with a difference hash (Pillow only).

It catches copies, re-encodes, resizes and small retouches. It does NOT judge whether two different
pictures look alike in concept: that stays a human call.
"""

import io

from PIL import Image

SIZE = 16
# Out of SIZE*SIZE = 256 bits.
NEAR_DUPLICATE_BITS = 26


def fingerprint(raw: bytes) -> int:
    with Image.open(io.BytesIO(raw)) as img:
        grey = img.convert("L").resize((SIZE + 1, SIZE), Image.Resampling.LANCZOS)
        pixels = grey.tobytes()
    value = 0
    for row in range(SIZE):
        for col in range(SIZE):
            left = pixels[row * (SIZE + 1) + col]
            value = (value << 1) | (left > pixels[row * (SIZE + 1) + col + 1])
    return value


def near_duplicate(a: bytes, b: bytes) -> bool:
    return (fingerprint(a) ^ fingerprint(b)).bit_count() <= NEAR_DUPLICATE_BITS
