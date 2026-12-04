"""Minimal, dependency-free PDF writer for quotes: one or more A4 pages of selectable text.

Uses the standard Helvetica fonts with WinAnsiEncoding (covers Spanish: á é í ó ú ñ ü ¿ ¡ €).
Deterministic: the same input produces the same bytes (no creation timestamp, no random ids).
"""

from collections.abc import Sequence
from dataclasses import dataclass

A4 = (595, 842)
MARGIN = 50
# Average Helvetica glyph width as a fraction of the font size, enough to wrap and right-align.
_NARROW = set("iljtf.,;:'|!() ")
_WIDE = set("mwMW@%")


def width(text: str, size: float) -> float:
    total = 0.0
    for ch in text:
        total += 0.28 if ch in _NARROW else 0.85 if ch in _WIDE else 0.66 if ch.isupper() else 0.53
    return total * size


def wrap(text: str, size: float, room: float) -> list[str]:
    lines: list[str] = []
    for para in text.splitlines() or [""]:
        line = ""
        for word in para.split(" "):
            candidate = f"{line} {word}".strip()
            if width(candidate, size) <= room or not line:
                line = candidate
            else:
                lines.append(line)
                line = word
        lines.append(line)
    return lines


def _escape(text: str) -> bytes:
    raw = text.encode("cp1252", errors="replace")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


@dataclass(frozen=True)
class Text:
    x: float
    y: float
    text: str
    size: float = 10
    bold: bool = False


@dataclass(frozen=True)
class Rule:
    x1: float
    y1: float
    x2: float
    y2: float
    gray: float = 0.75


def _page_stream(items: Sequence[Text | Rule]) -> bytes:
    out = []
    for item in items:
        if isinstance(item, Rule):
            out.append(
                f"{item.gray:.2f} G 0.6 w {item.x1:.1f} {item.y1:.1f} m {item.x2:.1f} {item.y2:.1f} l S".encode()
            )
        else:
            font = "F2" if item.bold else "F1"
            out.append(
                b"BT /"
                + font.encode()
                + f" {item.size:.1f} Tf {item.x:.1f} {item.y:.1f} Td (".encode()
                + _escape(item.text)
                + b") Tj ET"
            )
    return b"\n".join(out)


def render(pages: Sequence[Sequence[Text | Rule]], title: str) -> bytes:
    """Builds the PDF file. Object layout: 1 catalog, 2 pages, 3-4 fonts, 5 info, then page pairs."""
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"",  # pages, filled below
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        b"<< /Title (" + _escape(title) + b") /Producer (MarketPilot) >>",
    ]
    kids = []
    for items in pages:
        stream = _page_stream(items)
        page_no = len(objects) + 1
        kids.append(f"{page_no} 0 R")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {A4[0]} {A4[1]}] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {page_no + 1} 0 R >>".encode()
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()
    body = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for n, obj in enumerate(objects, start=1):
        offsets.append(len(body))
        body += f"{n} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(body)
    body += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        body += f"{off:010d} 00000 n \n".encode()
    body += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 5 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(body)


class Layout:
    """Top-down cursor that opens a new page when the current one is full."""

    def __init__(self) -> None:
        self.pages: list[list[Text | Rule]] = [[]]
        self.y: float = A4[1] - MARGIN

    def need(self, height: float) -> None:
        if self.y - height < MARGIN + 20:
            self.pages.append([])
            self.y = A4[1] - MARGIN

    def text(self, x: float, text: str, size: float = 10, bold: bool = False) -> None:
        self.pages[-1].append(Text(x, self.y, text, size, bold))

    def right(self, x_right: float, text: str, size: float = 10, bold: bool = False) -> None:
        self.pages[-1].append(Text(x_right - width(text, size), self.y, text, size, bold))

    def rule(self, gray: float = 0.75) -> None:
        self.pages[-1].append(Rule(MARGIN, self.y, A4[0] - MARGIN, self.y, gray))

    def down(self, by: float) -> None:
        self.y -= by

    def paragraph(
        self, text: str, size: float = 9.5, x: float = MARGIN, room: float | None = None
    ) -> None:
        room = room or (A4[0] - MARGIN - x)
        for line in wrap(text, size, room):
            self.need(size * 1.45)
            self.text(x, line, size)
            self.down(size * 1.45)

    def footer(self, label: str) -> None:
        total = len(self.pages)
        for n, page in enumerate(self.pages, start=1):
            page.append(Text(MARGIN, 30, f"{label} · página {n} de {total}", 8))
