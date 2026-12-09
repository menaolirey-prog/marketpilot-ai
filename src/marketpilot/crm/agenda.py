"""Free slots from the internal agenda, to propose times that really exist. Nothing is booked here."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, timezone


def free_slots(
    busy: Sequence[tuple[datetime, datetime]],
    now: datetime,
    *,
    days: int = 7,
    minutes: int = 30,
    start_hour: int = 9,
    end_hour: int = 18,
    utc_offset_minutes: int = 0,
    weekdays_only: bool = True,
    limit: int = 12,
) -> list[datetime]:
    """Start times (UTC) of free slots inside working hours of the given UTC offset.

    A slot is free when it does not overlap any busy interval. Slots start at least one hour from now.
    """
    tz = timezone(timedelta(minutes=utc_offset_minutes))
    local_now = now.astimezone(tz)
    earliest = now + timedelta(hours=1)
    step = timedelta(minutes=minutes)
    out: list[datetime] = []
    for d in range(days + 1):
        day = (local_now + timedelta(days=d)).date()
        if weekdays_only and day.weekday() >= 5:
            continue
        cursor = datetime(day.year, day.month, day.day, start_hour, tzinfo=tz)
        close = datetime(day.year, day.month, day.day, end_hour, tzinfo=tz)
        while cursor + step <= close:
            start, end = cursor, cursor + step
            if start >= earliest and not any(b0 < end and start < b1 for b0, b1 in busy):
                out.append(start.astimezone(UTC))
                if len(out) >= limit:
                    return out
            cursor += step
    return out
