"""Fase 16a: hoja de rodaje derivada del guion del reel. Sin BD ni modelos."""

from typing import Any

from marketpilot.agents import reel, shoot
from marketpilot.agents.schemas import ContentBundle
from marketpilot.claims.verifier import verify
from tests.test_content_package import CTX, _bundle


def _sheet() -> tuple[ContentBundle, dict[str, dict[str, Any]]]:
    bundle = _bundle()
    return bundle, shoot.build_all(bundle.pieces, bundle.calendar)


def test_only_reels_get_a_sheet_and_every_reel_gets_one() -> None:
    bundle, sheets = _sheet()
    reels = {p.id for p in bundle.pieces if p.format == "reel"}
    assert reels and set(sheets) == reels
    assert all(shoot.build(p) is None for p in bundle.pieces if p.format != "reel")


def test_the_sheet_follows_the_script_and_adds_the_shooting_notes() -> None:
    bundle = _bundle()
    piece = next(p for p in bundle.pieces if p.format == "reel")
    entry = next(e for e in bundle.calendar if e.piece_id == piece.id)
    sheet = shoot.build(piece, entry)
    assert sheet is not None
    assert [t["say"] for t in sheet["takes"]] == [b.say for b in piece.script]
    assert [t["on_screen"] for t in sheet["takes"]] == [b.on_screen for b in piece.script]
    assert sheet["hook"] == piece.script[0].say
    assert sheet["takes"][0]["role"] == "gancho" and sheet["takes"][-1]["role"] == "cierre"
    assert all(
        t["framing"] and t["look_at"] and t["show"] and t["seconds"] >= 2 for t in sheet["takes"]
    )
    assert sheet["total_seconds"] == sum(t["seconds"] for t in sheet["takes"])
    assert len(sheet["b_roll"]) >= 3 and "Instagram o TikTok" in sheet["audio"]["note"]
    assert len(sheet["cover"]["text"].split()) <= reel.MAX_SCREEN_WORDS
    assert sheet["best_day"] == f"Semana {entry.week}, {entry.day}"
    assert sheet["caption"].endswith(piece.cta) and sheet["hashtags"] == piece.hashtags
    assert (
        sheet["edit_order"][0] == "Toma 1"
        and sheet["edit_order"][-1] == f"Toma {len(piece.script)}"
    )


def test_the_sheet_changes_with_the_script_and_adds_no_commercial_claims() -> None:
    bundle = _bundle()
    piece = next(p for p in bundle.pieces if p.format == "reel")
    edited = piece.model_copy(
        update={
            "script": [*piece.script[:-1], piece.script[-1].model_copy(update={"say": piece.cta})]
        }
    )
    sheet = shoot.build(edited)
    assert sheet is not None and sheet["takes"][-1]["say"] == piece.cta
    # Todo lo que la hoja dice al público (dicho, pantalla, portada, texto de la publicación) ya está en la pieza verificada.
    assert verify(bundle, CTX.facts).passed
    assert shoot.build(piece.model_copy(update={"script": []})) is None


def test_weekly_plan_has_five_to_seven_distinct_verified_reels() -> None:
    from marketpilot.agents import weekly

    offer = next(f for f in CTX.facts if f.kind in ("product", "service"))
    for tone in ("", "Profesional, trato de usted"):
        for count in (3, 5, 6, 7, 12):  # fuera de 5 a 7 se ajusta
            items = weekly.pieces(
                title=offer.title, tone=tone, ref=offer.version_id, first="pov", count=count
            )
            assert len(items) == max(5, min(7, count))
            assert items[0].reel_template == "pov" and len({p.reel_template for p in items}) == len(
                items
            )
            assert len({p.script[0].say for p in items}) == len(items)  # ganchos distintos
            assert verify(weekly.bundle(items), CTX.facts).passed
            sheets = weekly.sheets(items)
            assert len(sheets) == len(items) and all(
                s["best_day"].startswith("Semana 1,") for s in sheets
            )
            assert [s["best_day"] for s in sheets] == sorted(
                (s["best_day"] for s in sheets),
                key=lambda d: ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado").index(
                    d.split(", ")[1]
                ),
            )


def test_weekly_plan_texts_never_trip_the_claims_verifier_in_any_template() -> None:
    from marketpilot.agents import reel, weekly

    offer = next(f for f in CTX.facts if f.kind in ("product", "service"))
    for template in reel.TEMPLATE_IDS:
        items = weekly.pieces(
            title=offer.title, tone="", ref=offer.version_id, first=template, count=7
        )
        assert items[0].reel_template == template
        assert verify(weekly.bundle(items), CTX.facts).passed, template
