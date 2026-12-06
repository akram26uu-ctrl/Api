"""Call-hour arithmetic for the confirmation queue (D8).

Every retry or callback time is moved into the merchant's calling window,
interpreted in Algeria local time, and stored in UTC.
"""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

DEFAULT_TZ = "Africa/Algiers"


def _parse_hhmm(value: str) -> time:
    hours, minutes = value.split(":", 1)
    return time(int(hours), int(minutes))


def as_utc(value: datetime) -> datetime:
    """Naive datetimes are taken as UTC (SQLite returns them naive)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def next_call_window(at: datetime, start: str, end: str, tz: str = DEFAULT_TZ) -> datetime:
    """Return ``at`` if it falls inside [start, end) local time, otherwise the
    start of the next calling window. Always returns an aware UTC datetime."""
    zone = ZoneInfo(tz)
    local = as_utc(at).astimezone(zone)
    start_t, end_t = _parse_hhmm(start), _parse_hhmm(end)
    if start_t <= local.time() < end_t:
        return as_utc(at)
    day = local.date() if local.time() < start_t else local.date() + timedelta(days=1)
    opening = datetime.combine(day, start_t, tzinfo=zone)
    return opening.astimezone(timezone.utc)
