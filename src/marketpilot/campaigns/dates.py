"""Real dates for the suggested calendar of a one-step campaign. Deterministic: no model writes dates."""

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

from marketpilot.agents.calendar import DAYS


def suggested_dates(
    calendar: Sequence[Any], today: date, event_date: date | None = None
) -> dict[str, date]:
    """piece id -> day. The first week starts next Monday. If the offer starts (`event_date`) before the
    plan ends, the pieces keep their order but are spread between tomorrow and the day before it."""
    monday = today + timedelta(days=7 - today.weekday())
    ordered = sorted(calendar, key=lambda e: (e.week, DAYS.index(e.day)))
    planned = [
        (e.piece_id, monday + timedelta(weeks=e.week - 1, days=DAYS.index(e.day))) for e in ordered
    ]
    if not planned or event_date is None or planned[-1][1] < event_date:
        return dict(planned)
    first = today + timedelta(days=1)
    span = max((event_date - timedelta(days=1) - first).days, 0)
    steps = max(len(planned) - 1, 1)
    return {ref: first + timedelta(days=i * span // steps) for i, (ref, _) in enumerate(planned)}
