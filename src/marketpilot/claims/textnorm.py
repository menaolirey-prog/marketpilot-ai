"""Normalización de texto en español y lectura de cifras (compartido por agentes y verificador)."""

import re
import unicodedata
from decimal import Decimal, InvalidOperation

_NUMBER = re.compile(
    r"(?<![\w.,])\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?(?![\d])|(?<![\w.,])\d+(?:[.,]\d+)?(?![\d])"
)


# Guiones tipográficos que los modelos usan en fechas/rangos (U+2010..U+2013 y signo menos U+2212):
# se leen como "-". El guion largo (U+2014) se mantiene: es puntuación, no parte de cifras.
_DASHES = str.maketrans(dict.fromkeys(map(chr, (0x2010, 0x2011, 0x2012, 0x2013, 0x2212)), "-"))


def normalize(text: str) -> str:
    """Minúsculas, sin tildes, espacios simples (ñ -> n), guiones tipográficos -> "-". Determinista."""
    decomposed = unicodedata.normalize("NFKD", text.lower().translate(_DASHES))
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", stripped).strip()


def parse_amount(raw: str) -> Decimal | None:
    """'1.234,56' | '1,234.56' | '111.11' | '111,11' | '1.000' -> Decimal."""
    token = raw.strip()
    if "." in token and "," in token:
        decimal_sep = "." if token.rfind(".") > token.rfind(",") else ","
        thousands = "," if decimal_sep == "." else "."
        token = token.replace(thousands, "").replace(decimal_sep, ".")
    elif "," in token or "." in token:
        sep = "," if "," in token else "."
        head, _, tail = token.rpartition(sep)
        if len(tail) == 3 and token.count(sep) >= 1 and head.replace(sep, "").isdigit():
            token = token.replace(sep, "")  # separador de miles
        else:
            token = head.replace(sep, "") + "." + tail
    try:
        return Decimal(token)
    except InvalidOperation:
        return None


def find_numbers(text: str) -> list[tuple[int, int, Decimal]]:
    """Cifras con su posición en el texto (sobre el texto recibido)."""
    out = []
    for m in _NUMBER.finditer(text):
        value = parse_amount(m.group(0))
        if value is not None:
            out.append((m.start(), m.end(), value))
    return out


def number_set(text: str) -> set[Decimal]:
    return {v.normalize() for _, _, v in find_numbers(text)}
