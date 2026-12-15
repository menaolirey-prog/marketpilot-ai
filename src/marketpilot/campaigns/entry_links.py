"""Enlaces de entrada a la conversación y código de campaña (Fase 15e).

Cada pieza lleva un enlace para escribir a la empresa (WhatsApp, Instagram o Messenger) y un código de
campaña (`MP-XXXXXX`, derivado del id de la campaña) que viaja en el primer mensaje: así se sabe de qué
campaña vino cada contacto. El enlace SOLO sale de lo que la empresa registró y aprobó en su perfil
(`authorized_links` con host wa.me, ig.me o m.me); nunca se inventa un número o usuario. Se calcula al
leer y no se guarda: nadie puede falsificarlo editando el contenido. Determinista y sin llamadas externas.
"""

import re
from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Literal, TypedDict
from urllib.parse import quote, urlsplit

Kind = Literal["whatsapp", "instagram", "messenger"]
_HOSTS: Mapping[str, Kind] = MappingProxyType(
    {"wa.me": "whatsapp", "ig.me": "instagram", "m.me": "messenger"}
)
_WA_PATH = re.compile(r"^/(\d{6,15})$")
_IG_PATH = re.compile(r"^/m/([A-Za-z0-9._]{1,30})$")
_FB_PATH = re.compile(r"^/([A-Za-z0-9.\-]{1,50})$")
_ORDER: Mapping[str, tuple[Kind, ...]] = MappingProxyType(
    {
        "instagram": ("instagram", "whatsapp", "messenger"),
        "facebook": ("messenger", "whatsapp", "instagram"),
        "whatsapp": ("whatsapp",),
    }
)
_DEFAULT_ORDER: tuple[Kind, ...] = ("whatsapp", "instagram", "messenger")
LABEL: Mapping[Kind, str] = MappingProxyType(
    {"whatsapp": "WhatsApp", "instagram": "Instagram", "messenger": "Messenger"}
)


class EntryLink(TypedDict):
    kind: Kind
    label: str
    url: str
    code: str


def entry_points(links: Iterable[str]) -> dict[Kind, str]:
    """Identificador (número, usuario o página) de cada canal que la empresa registró; el primero gana."""
    found: dict[Kind, str] = {}
    for raw in links:
        parts = urlsplit(raw.strip())
        host = (parts.hostname or "").lower()
        kind = _HOSTS.get(host)
        if parts.scheme != "https" or kind is None or kind in found:
            continue
        pattern = {"whatsapp": _WA_PATH, "instagram": _IG_PATH, "messenger": _FB_PATH}[kind]
        if match := pattern.match(parts.path):
            found[kind] = match.group(1)
    return found


def link_for(channel: str, points: Mapping[Kind, str], code: str) -> EntryLink | None:
    """Enlace de entrada para una pieza de `channel`; None si la empresa no registró ninguno utilizable."""
    for kind in _ORDER.get(channel, _DEFAULT_ORDER):
        if kind not in points:
            continue
        who = points[kind]
        if kind == "whatsapp":
            text = quote(f"Hola, quiero más información. Código: {code}")
            url = f"https://wa.me/{who}?text={text}"
        elif kind == "instagram":
            url = f"https://ig.me/m/{who}?ref={quote(code)}"
        else:
            url = f"https://m.me/{who}?ref={quote(code)}"
        return {"kind": kind, "label": LABEL[kind], "url": url, "code": code}
    return None
