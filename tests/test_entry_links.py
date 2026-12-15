"""Fase 15e: enlaces de entrada (wa.me, ig.me, m.me) y código de campaña. Sin BD ni red."""

import uuid

from marketpilot.campaigns import entry_links as E
from marketpilot.campaigns.intake import campaign_code

CODE = campaign_code(uuid.UUID("a1b2c3d4-0000-4000-8000-000000000000"))
LINKS = [
    "https://wa.me/51999111222",
    "https://ig.me/m/academia.aurora",
    "https://m.me/academia.aurora",
    "https://aurora.example.invalid/info",
]


def test_code_is_short_stable_and_derived_from_the_campaign() -> None:
    assert CODE == "MP-A1B2C3" and campaign_code(uuid.UUID(int=1)) != CODE


def test_only_registered_https_entry_points_are_used() -> None:
    assert E.entry_points(LINKS) == {
        "whatsapp": "51999111222",
        "instagram": "academia.aurora",
        "messenger": "academia.aurora",
    }
    bad = ["http://wa.me/51999111222", "https://wa.me/abc", "https://evil.example/wa.me/519991112", "https://wa.me.evil.example/51999111222", "https://ig.me/academia", "https://wa.me/51999111222/x"]  # fmt: skip
    assert E.entry_points(bad) == {}


def _kind(channel: str, links: list[str]) -> str | None:
    link = E.link_for(channel, E.entry_points(links), CODE)
    return None if link is None else link["kind"]


def test_each_channel_prefers_its_own_conversation_and_falls_back() -> None:
    assert _kind("instagram", LINKS) == "instagram"
    assert _kind("facebook", LINKS) == "messenger"
    assert _kind("email", LINKS) == "whatsapp"
    assert _kind("instagram", LINKS[:1]) == "whatsapp"
    assert _kind("whatsapp", LINKS[1:]) is None


def test_the_code_travels_in_every_link_and_nothing_else_is_invented() -> None:
    pts = E.entry_points(LINKS)
    wa = E.link_for("whatsapp", pts, CODE)
    assert wa is not None and "MP-A1B2C3" in wa["url"] and wa["url"].startswith("https://wa.me/51999111222?text=")  # fmt: skip
    ig = E.link_for("instagram", pts, CODE)
    assert ig is not None and ig["url"] == "https://ig.me/m/academia.aurora?ref=MP-A1B2C3"
    assert E.link_for("linkedin", {}, CODE) is None  # sin enlaces registrados no hay enlace
