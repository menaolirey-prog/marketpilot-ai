"""Caption lint per channel, typed objections with safe guidance, and real free slots."""

from datetime import UTC, datetime, timedelta

from marketpilot.agents import caption_lint
from marketpilot.crm import agenda, scoring


def test_lint_fails_hard_rules_and_only_warns_on_recommendations() -> None:
    ok = caption_lint.lint(
        "Tres preguntas antes de automatizar.\n\nEscríbenos para la guía.\n\n#IA #Pymes",
        "instagram",
    )
    assert ok["status"] == "OK" and ok["visible"].startswith("Tres preguntas")
    bad = caption_lint.lint("Hola! Mira https://x.example #viral " + "#t " * 8, "instagram")
    rules = {(f["level"], f["rule"]) for f in bad["findings"]}
    assert (
        ("FAIL", "enlace") in rules
        and ("WARN", "inicio") in rules
        and ("WARN", "hashtags") in rules
    )
    assert caption_lint.lint("Enlace https://x.example. Escríbenos.", "linkedin")["status"] == "OK"
    assert caption_lint.lint("x" * 3001, "linkedin")["status"] == "FAIL"


def test_objections_are_typed_and_guidance_never_invents_offers() -> None:
    found = scoring.objections(["Me parece caro", "Lo voy a pensar", "Ya tengo proveedor"])
    assert [n for n, _w, _g in found] == ["precio", "aplazar", "competencia"]
    assert "no ofrecer descuentos" in found[0][2] and "persona" in found[2][2]
    a = scoring.assess(stage="calificado", has_phone=True, has_email=False, consent="otorgado",
                       customer_messages=["No tengo tiempo esta semana"], last_activity=None, pending_followups=0)  # fmt: skip
    assert a.objections[0][0] == "tiempo" and "agenda" in a.next_step


def test_free_slots_skip_busy_times_weekends_and_the_next_hour() -> None:
    monday = datetime(2026, 12, 7, 8, 0, tzinfo=UTC)  # 08:00 UTC = 02:00 in UTC-6
    busy = [(datetime(2026, 12, 7, 15, 0, tzinfo=UTC), datetime(2026, 12, 7, 16, 0, tzinfo=UTC))]
    slots = agenda.free_slots(busy, monday, days=6, minutes=60, utc_offset_minutes=-360, limit=50)
    assert slots[0] == datetime(2026, 12, 7, 15, 0, tzinfo=UTC) + timedelta(
        hours=1
    )  # 09:00 local is busy
    assert all(s.astimezone(UTC).weekday() < 5 for s in slots)
    assert not any(b0 < s + timedelta(hours=1) and s < b1 for s in slots for b0, b1 in busy)
    late = datetime(2026, 12, 7, 23, 30, tzinfo=UTC)  # 17:30 local
    assert agenda.free_slots([], late, days=0, utc_offset_minutes=-360) == []
