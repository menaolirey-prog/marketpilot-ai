"""Fase 15d: paquete de contenido (carrusel, reel con guion, historia, seguimiento) y calendario. Sin BD ni modelos."""

import json
from typing import Any

import pytest

from marketpilot.agents import calendar, content, simulated
from marketpilot.agents.schemas import ContentBundle, piece_texts
from marketpilot.claims.verifier import verify
from marketpilot.evaluation.scenarios import scenarios
from marketpilot.llm.base import InvalidOutputError

SCENARIO = next(s for s in scenarios() if s.key == "educacion")
CTX = SCENARIO.context


def _bundle(**ctx_extra: Any) -> ContentBundle:
    ctx = CTX if not ctx_extra else CTX.__class__(**{**CTX.__dict__, **ctx_extra})
    return content.parse(simulated.render("content", ctx, inject_unsupported_claim=False), ctx)


def test_package_has_every_format_for_the_channels_of_the_brief() -> None:
    bundle = _bundle()
    channels = set(CTX.brief.channels)
    formats = {(p.channel, p.format) for p in bundle.pieces}
    if "instagram" in channels:
        assert {("instagram", "post"), ("instagram", "reel"), ("instagram", "historia")} <= formats
        assert any(p.slides for p in bundle.pieces if p.channel == "instagram")
    if "whatsapp" in channels:
        assert ("whatsapp", "seguimiento") in formats
    assert {p.channel for p in bundle.pieces} <= channels  # nada fuera del brief


def test_reel_carries_a_script_and_only_reels_do() -> None:
    bundle = _bundle()
    reels = [p for p in bundle.pieces if p.format == "reel"]
    assert reels and all(len(r.script) >= content.MIN_BEATS for r in reels)
    assert not any(p.script for p in bundle.pieces if p.format != "reel")


def test_the_script_is_verified_like_any_public_text() -> None:
    bundle = _bundle()
    reel = next(p for p in bundle.pieces if p.format == "reel")
    assert "script_1_say" in piece_texts(reel)
    bad = reel.model_copy(update={"script": [reel.script[0].model_copy(update={"say": "¡Solo hoy! 20% de descuento."}), *reel.script[1:]]})  # fmt: skip
    pieces = [bad if p.id == reel.id else p for p in bundle.pieces]
    result = verify(ContentBundle(schema_version="content_bundle.v1", pieces=pieces), CTX.facts)
    assert not result.passed and any(f.field.startswith("script_1") for f in result.findings)


def test_a_reel_without_script_or_a_script_outside_a_reel_is_rejected() -> None:
    raw = json.loads(simulated.render("content", CTX, inject_unsupported_claim=False))
    for piece in raw["pieces"]:
        if piece["format"] == "reel":
            piece["script"] = []
    with pytest.raises(InvalidOutputError) as info:
        content.parse(json.dumps(raw), CTX)
    assert "reel_sin_guion" in info.value.reasons  # type: ignore[attr-defined]
    raw = json.loads(simulated.render("content", CTX, inject_unsupported_claim=False))
    raw["pieces"][0]["script"] = [{"say": "hola", "on_screen": "hola"}]
    with pytest.raises(InvalidOutputError) as info2:
        content.parse(json.dumps(raw), CTX)
    assert "guion_fuera_de_un_reel" in info2.value.reasons  # type: ignore[attr-defined]


def test_calendar_is_derived_covers_every_piece_once_and_spans_two_to_four_weeks() -> None:
    bundle = _bundle()
    ids = [e.piece_id for e in bundle.calendar]
    assert sorted(ids) == sorted(p.id for p in bundle.pieces)
    weeks = {e.week for e in bundle.calendar}
    assert min(weeks) == 1 and calendar.MIN_WEEKS <= max(weeks) <= calendar.MAX_WEEKS
    slots = [(e.week, e.day) for e in bundle.calendar]
    assert len(slots) == len(set(slots))  # nunca dos piezas el mismo día


def test_the_model_cannot_write_the_calendar() -> None:
    raw = json.loads(simulated.render("content", CTX, inject_unsupported_claim=False))
    raw["calendar"] = [{"piece_id": raw["pieces"][0]["id"], "week": 4, "day": "sábado"}]
    bundle = content.parse(json.dumps(raw), CTX)
    assert len(bundle.calendar) == len(bundle.pieces)  # se recalcula; lo escrito se ignora
    assert "calendar" not in content.SCHEMA["properties"]


def test_follow_up_goes_after_the_message_that_originates_it() -> None:
    bundle = _bundle()
    order = {e.piece_id: (e.week, calendar.DAYS.index(e.day)) for e in bundle.calendar}
    follow = [p.id for p in bundle.pieces if p.format == "seguimiento"]
    first = min(order[p.id] for p in bundle.pieces if p.format != "seguimiento")
    assert all(order[f] > first for f in follow)


@pytest.mark.parametrize("count", [1, 3, 6, 9, 13, 21])
def test_calendar_scales_without_collisions(count: int) -> None:
    class P:
        def __init__(self, i: int) -> None:
            self.id, self.format, self.purpose = f"p{i}", "post", None

    entries = calendar.build([P(i) for i in range(count)])
    assert len(entries) == count
    assert len({(e["week"], e["day"]) for e in entries}) == count
    assert calendar.MIN_WEEKS <= max(e["week"] for e in entries) <= calendar.MAX_WEEKS or count < 3


def test_simulated_package_passes_the_claims_verifier() -> None:
    assert verify(_bundle(), CTX.facts).passed
