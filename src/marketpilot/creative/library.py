"""Rules of the visual library for any company: licence metadata, resolution and deterministic
photo suggestion. Nothing here downloads from the internet or judges an image's content: licence
truth, watermarks and visual fit are declared by a person and confirmed by another one."""

import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from marketpilot.claims.textnorm import normalize

BANK_HOSTS = {"pexels": "pexels.com", "unsplash": "unsplash.com", "pixabay": "pixabay.com"}
MIN_IMPORT_SHORT_SIDE = 1080


class LibraryError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def check_details(details: Mapping[str, Any], width: int, height: int) -> None:
    """What an imported photograph must declare before it can even be reviewed."""
    if not details["commercial_use"]:
        raise LibraryError("photo_license_not_commercial")
    if not details["no_watermark"]:
        raise LibraryError("photo_has_watermark")
    if min(width, height) < MIN_IMPORT_SHORT_SIDE:
        raise LibraryError("photo_low_resolution")
    host = BANK_HOSTS.get(str(details["source"]))
    if host:
        url = urlsplit(str(details["source_url"]))
        name = (url.hostname or "").lower()
        if url.scheme != "https" or not (name == host or name.endswith("." + host)):
            raise LibraryError("photo_source_url_mismatch")
        if not str(details["author"]).strip():
            raise LibraryError("photo_author_required")


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", normalize(text)) if len(w) > 3}


def suggest(
    piece: Mapping[str, Any], photos: Sequence[Mapping[str, Any]], campaign_id: str, used: set[str]
) -> list[dict[str, Any]]:
    """Ranks USABLE photos by the words their tags share with the approved piece. A photo already
    used as a main image in the campaign goes down; without any shared word nothing is suggested."""
    wanted = _words(
        " ".join(
            [str(piece.get(k) or "") for k in ("headline", "body", "visual_concept")]
            + [f"{s.get('headline', '')} {s.get('body', '')}" for s in piece.get("slides") or []]
        )
    )
    out: list[tuple[int, str, dict[str, Any]]] = []
    for photo in photos:
        shared = sorted(
            wanted
            & _words(
                " ".join(str(photo.get(k) or "") for k in ("title", "topic", "sector", "style"))
            )
        )
        if not shared:
            continue
        repeated = str(photo["id"]) in used
        score = (
            len(shared)
            + (1 if str(photo.get("campaign_id")) == campaign_id else 0)
            - (10 if repeated else 0)
        )
        found = {
            "id": str(photo["id"]),
            "score": score,
            "shared_words": shared,
            "already_used": repeated,
        }
        out.append((-score, str(photo["id"]), found))
    return [item for *_, item in sorted(out, key=lambda x: x[:2])][:5]
