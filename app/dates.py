"""IST dates and the TMS re-attempt window: today to 3 days ahead, never a Sunday."""
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
SLOTS = ("morning", "afternoon", "evening")
SLOT_ENDS = {"morning": 12, "afternoon": 17, "evening": 21}  # hour (IST) after which "today" is too late


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def ist_now() -> datetime:
    return utcnow().astimezone(IST)


def date_problem(day: date, slot: str | None, now: datetime) -> str | None:
    """Why this day/slot cannot be booked, or None if it can."""
    ahead = (day - now.date()).days
    if day.weekday() == 6:
        return "sunday"
    if ahead < 0 or ahead > 3:
        return "window"
    if ahead == 0 and now.hour >= SLOT_ENDS[slot or "evening"]:
        return "past"
    return None


def valid_days(now: datetime) -> list[date]:
    days = [now.date() + timedelta(days=i) for i in range(4)]
    return [d for d in days if date_problem(d, None, now) is None]
