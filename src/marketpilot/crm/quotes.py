"""Quote maths and the PDF document. Prices come from the authorised catalogue unless marked manual."""

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from marketpilot.crm import pdf

CENT = Decimal("0.01")
STATUS_LABEL = {
    "borrador": "BORRADOR · pendiente de aprobación interna · no enviar",
    "aprobada": "Aprobada internamente",
    "enviada": "Enviada al cliente",
    "aceptada": "Aceptada por el cliente",
    "rechazada": "Rechazada por el cliente",
    "reemplazada": "REEMPLAZADA por una versión posterior · no válida",
}


@dataclass(frozen=True)
class Line:
    description: str
    quantity: Decimal
    unit_price: Decimal
    kb_version_id: str | None  # None = manual price, needs to be visible to the approver

    @property
    def amount(self) -> Decimal:
        return (self.quantity * self.unit_price).quantize(CENT, ROUND_HALF_UP)


@dataclass(frozen=True)
class Totals:
    subtotal: Decimal
    tax: Decimal
    total: Decimal


def totals(lines: list[Line], tax_rate: Decimal | None) -> Totals:
    subtotal = sum((line.amount for line in lines), Decimal("0")).quantize(CENT)
    tax = (
        Decimal("0.00")
        if tax_rate is None
        else (subtotal * tax_rate / 100).quantize(CENT, ROUND_HALF_UP)
    )
    return Totals(subtotal, tax, subtotal + tax)


def items_json(lines: list[Line]) -> list[dict[str, Any]]:
    return [
        {**asdict(line), "quantity": str(line.quantity), "unit_price": str(line.unit_price),
         "amount": str(line.amount)}
        for line in lines
    ]  # fmt: skip


def fingerprint(content: dict[str, Any]) -> str:
    canonical = json.dumps(content, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def code(number: int, year: int) -> str:
    return f"COT-{year}-{number:04d}"


def _fmt(amount: Decimal | str, currency: str) -> str:
    value = Decimal(amount)
    whole, frac = f"{value:,.2f}".split(".")
    return f"{whole.replace(',', '.')},{frac} {currency}"


def document(quote: dict[str, Any], company: str, client: str, organization: str,
             conditions: list[str]) -> bytes:  # fmt: skip
    """Renders the stored (immutable) quote; the status line shows whether it may be sent."""
    cur = quote["currency"]
    label = f"{code(quote['number'], quote['created_at'].year)} · versión {quote['version']}"
    lay = pdf.Layout()
    right = pdf.A4[0] - pdf.MARGIN
    lay.text(pdf.MARGIN, company, 16, bold=True)
    lay.right(right, "Cotización", 16, bold=True)
    lay.down(20)
    lay.right(right, label, 10)
    lay.down(14)
    lay.right(
        right,
        f"Fecha: {quote['created_at']:%d/%m/%Y} · Válida hasta: {quote['valid_until']:%d/%m/%Y}",
        9,
    )
    lay.down(18)
    status = STATUS_LABEL[quote["status"]]
    lay.text(
        pdf.MARGIN, f"Estado: {status}", 9.5, bold=quote["status"] in ("borrador", "reemplazada")
    )
    lay.down(24)
    lay.text(pdf.MARGIN, "Para", 9, bold=True)
    lay.down(13)
    lay.text(pdf.MARGIN, client, 11)
    if organization:
        lay.down(13)
        lay.text(pdf.MARGIN, organization, 9.5)
    lay.down(26)

    cols = (pdf.MARGIN, 330, 410, right)
    lay.text(cols[0], "Concepto", 9, bold=True)
    lay.right(cols[1] + 40, "Cantidad", 9, bold=True)
    lay.right(cols[2] + 70, "Precio unitario", 9, bold=True)
    lay.right(cols[3], "Importe", 9, bold=True)
    lay.down(6)
    lay.rule(0.4)
    lay.down(14)
    for item in quote["items"]:
        lines = pdf.wrap(item["description"], 9.5, cols[1] - cols[0] - 10)
        lay.need(14 * len(lines) + 6)
        lay.right(cols[1] + 40, f"{Decimal(item['quantity']).normalize():f}", 9.5)
        lay.right(cols[2] + 70, _fmt(item["unit_price"], cur), 9.5)
        lay.right(cols[3], _fmt(item["amount"], cur), 9.5)
        for n, text in enumerate(lines):
            lay.text(
                cols[0],
                text + (" *" if n == len(lines) - 1 and not item["kb_version_id"] else ""),
                9.5,
            )
            lay.down(13)
        lay.down(3)
        lay.rule(0.85)
        lay.down(13)

    lay.need(70)
    for name, value, bold in (
        ("Subtotal", quote["subtotal"], False),
        (f"Impuestos ({Decimal(quote['tax_rate']).normalize():f} %)" if quote["tax_rate"] is not None
         else "Impuestos", quote["tax"], False),
        ("Total", quote["total"], True),
    ):  # fmt: skip
        if name == "Impuestos" and quote["tax_rate"] is None:
            lay.right(cols[2] + 70, "No incluye impuestos", 9.5)
        else:
            lay.right(cols[2] + 70, name, 10 if bold else 9.5, bold)
            lay.right(cols[3], _fmt(value, cur), 10 if bold else 9.5, bold)
        lay.down(15)
    if any(not item["kb_version_id"] for item in quote["items"]):
        lay.down(4)
        lay.paragraph("* Precio indicado manualmente (no proviene del catálogo autorizado).", 8.5)
    if conditions:
        lay.down(10)
        lay.need(30)
        lay.text(pdf.MARGIN, "Condiciones", 10, bold=True)
        lay.down(15)
        for c in conditions:
            lay.paragraph(c, 9)
    if quote["notes"]:
        lay.down(10)
        lay.need(30)
        lay.text(pdf.MARGIN, "Notas", 10, bold=True)
        lay.down(15)
        lay.paragraph(quote["notes"], 9)
    lay.footer(f"{company} · {label} · huella {quote['sha256'][:12]} · no es una factura")
    return pdf.render(lay.pages, f"Cotización {label}")


def default_valid_until(today: date, days: int = 15) -> date:
    return date.fromordinal(today.toordinal() + days)
