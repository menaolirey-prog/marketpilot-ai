"""Removes contact data from everything sent to a language model. Stored records are never changed."""

import re

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# International numbers (+ and at least 8 digits) and numbers introduced as a phone or WhatsApp.
_PHONE = re.compile(r"\+\d(?:[ .()-]?\d){7,}")
_LABELLED = re.compile(
    r"(?i)\b((?:whatsapp|tel[eé]fono|tel\.|celular|m[oó]vil)\s*:?\s*)\d(?:[ .()-]?\d){6,}"
)


def redact_contacts(value: str) -> str:
    value = _EMAIL.sub("[correo omitido]", value)
    value = _PHONE.sub("[teléfono omitido]", value)
    return _LABELLED.sub(r"\1[teléfono omitido]", value)
