"""PNG export of the React/CSS templates with a local headless Chromium.

Chromium always runs with its own sandbox (fail closed: no sandbox, no render) and does not inherit
secrets from the environment. The page has no network (every request is aborted), receives only validated data (React escapes all
text; images are re-encoded bytes sent as data URLs) and runs one render at a time per process.
"""

import base64
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from marketpilot.creative import captions, focus
from marketpilot.creative.reel import available_memory_mb
from marketpilot.creative.render import (
    FONTS,
    FONTS_DIR,
    MIN_CONTRAST,
    Brand,
    RenderError,
    Slide,
    contrast,
    on_accent,
)

WEB_DIR = Path(__file__).parent / "web"
TEMPLATES = frozenset({"editorial", "comercial", "minimal", "infografica", "campana", "direccion"})
MIN_AVAILABLE_MB = 350
WAIT_SECONDS = 60
_LOCK = threading.Lock()


def photo_for(
    template: str, photo: bytes | None, number: int, slide: Slide, total: int
) -> bytes | None:
    """The photo goes on the single piece or the cover. Older campaign carousels also close with
    it; narrative carousels never repeat their main image."""
    closes = template == "campana" and number == total and not slide.role
    if template == "direccion":
        # The photo is used by ONE unit: the first whose layout has a place for it.
        return photo if number == 1 else None
    return photo if number == 1 or closes else None


def _data_url(raw: bytes, kind: str) -> str:
    return f"data:{kind};base64,{base64.b64encode(raw).decode()}"


def _document(family: str) -> str:
    if not (WEB_DIR / "render.js").is_file():
        raise RenderError("html_renderer_not_built")
    regular, heavy, variable = FONTS[family]
    faces = [(regular, "100 900")] if variable else [(regular, "400"), (heavy, "700")]
    fonts = "".join(
        f"@font-face{{font-family:'PieceFont';font-weight:{weight};"
        f"src:url({_data_url((FONTS_DIR / name).read_bytes(), 'font/ttf')})}}"
        for name, weight in faces
    )
    css = (WEB_DIR / "render.css").read_text(encoding="utf-8")
    script = (WEB_DIR / "render.js").read_text(encoding="utf-8").replace("</script", "<\\/script")
    return (
        "<!doctype html><meta charset='utf-8'><style>html,body{margin:0;background:transparent}"
        f"{fonts}{css}</style><div id='root'></div><script>{script}</script>"
    )


def browser_env() -> dict[str, str | float | bool]:
    """The process environment without application settings, database URLs, passwords or keys."""
    secret = ("KEY", "SECRET", "TOKEN", "PASSWORD", "DATABASE")
    return {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(("MARKETPILOT_", "MP_", "POSTGRES_", "CLOUDFLARE_"))
        and not any(word in name.upper() for word in secret)
    }


class Studio:
    """One browser page reused for every slide and layer of a single render."""

    def __init__(self, page: Any, brand: Brand) -> None:
        self.page = page
        self.brand = brand
        self.subjects: list[focus.Focus] = []
        self.caption_box: Any = None

    def png(
        self,
        template: str,
        size: tuple[int, int],
        slide: Slide,
        number: tuple[int, int] | None = None,
        photo: bytes | list[bytes] | None = None,
        layer: str = "all",
        mirror: bool = False,
        focal: tuple[float, float] | None = None,
        captions: bool = False,
        video_scale: float = 2 / 3,
    ) -> bytes:
        width, height = size
        self.page.set_viewport_size({"width": width, "height": height})
        b = self.brand
        photos = [photo] if isinstance(photo, bytes) else list(photo or [])
        # Crop centre per photo: automatic, except a focal point a person set for the first one.
        self.subjects = [focus.analyse(raw) for raw in photos]
        centres = [[f.x, f.y] for f in self.subjects]
        if focal is not None and centres:
            centres[0] = [focal[0], focal[1]]
        data = {
            "focus": centres,
            "template": template,
            "width": width,
            "height": height,
            "brand": {
                "name": b.name,
                "background": b.background,
                "text": b.text_color,
                "accent": b.accent,
                "onAccent": on_accent(b.accent),
                "accentText": b.text_color
                if contrast(b.text_color, b.accent) >= MIN_CONTRAST
                else on_accent(b.accent),
                "logo": _data_url(b.logo, "image/png") if b.logo else None,
            },
            "slide": asdict(slide),
            "number": list(number) if number else None,
            "photo": _data_url(photos[0], "image/jpeg") if photos else None,
            "photos": [_data_url(raw, "image/jpeg") for raw in photos],
            "mirror": mirror,
            "captions": captions,
            "layer": layer,
        }
        if not self.page.evaluate("d => window.renderPiece(d)", data):
            raise RenderError("text_does_not_fit")
        self.caption_box = self._paragraph(video_scale) if captions else None
        return bytes(
            self.page.screenshot(type="png", omit_background=layer == "fg", scale="device")
        )

    def _paragraph(self, scale: float) -> Any:
        """Where the body paragraph sits (video pixels) so a caption can take its place. None when
        the scene has no paragraph (cards, call to action only)."""
        found = self.page.evaluate(
            """() => {
              const p = document.querySelector('.fg main p.body:not(.kicker):not(.url-pill)');
              if (!p) return null;
              const r = p.getBoundingClientRect(), css = getComputedStyle(p);
              return { x: r.left, y: r.top, w: r.width, h: r.height, size: parseFloat(css.fontSize),
                       align: css.textAlign, colour: css.color.match(/[\\d.]+/g).slice(0, 3).map(Number) };
            }"""
        )
        if not found:
            return None
        return captions.Box(
            round(found["x"] * scale), round(found["y"] * scale), round(found["w"] * scale),
            round(found["h"] * scale), found["size"] * scale, found["align"], tuple(round(c) for c in found["colour"]),
        )  # fmt: skip


@contextmanager
def studio(brand: Brand, scale: float = 1.0) -> Iterator[Studio]:
    """scale: output pixels per design pixel (2/3 turns the 1080 canvas into 720p)."""
    if contrast(brand.text_color, brand.background) < MIN_CONTRAST:
        raise RenderError("low_contrast")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    document = _document(brand.font)
    if not _LOCK.acquire(timeout=WAIT_SECONDS):
        raise RenderError("renderer_busy")
    try:
        free = available_memory_mb()
        if free is not None and free < MIN_AVAILABLE_MB:
            raise RenderError("insufficient_memory")
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    channel=os.environ.get("MARKETPILOT_CHROMIUM_CHANNEL") or None,
                    chromium_sandbox=True,
                    env=browser_env(),
                    args=["--disable-gpu", "--disable-dev-shm-usage"],
                    timeout=30_000,
                )
                try:
                    context = browser.new_context(
                        device_scale_factor=scale, service_workers="block", accept_downloads=False
                    )
                    context.route("**/*", lambda route: route.abort())
                    page = context.new_page()
                    page.set_default_timeout(30_000)
                    page.set_content(document)
                    yield Studio(page, brand)
                finally:
                    browser.close()
        except PlaywrightError:
            raise RenderError("render_failed") from None
    finally:
        _LOCK.release()
