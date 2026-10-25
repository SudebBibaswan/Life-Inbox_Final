"""UTC instants only. Dates and offset-free legacy values are not instants."""
from datetime import datetime, timezone


def utc_now():
    return datetime.now(timezone.utc)


def utc_now_iso():
    return utc_now().isoformat()


def parse_instant(value):
    if not isinstance(value, str) or len(value) <= 10:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def display_timezone():
    from app import database as db
    from app.attention.dates import configured_timezone
    from zoneinfo import ZoneInfo
    name = db.get_personal_preferences().get("display_timezone")
    try:
        return str(ZoneInfo(name)) if name else str(configured_timezone())
    except (ValueError, TypeError, KeyError):
        return str(configured_timezone())
