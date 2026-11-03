"""When and how Life Inbox may speak up (S7).

Settings are per person and stored with their other preferences:
  * heads_up: show heads-ups on Today at all (on by default), and at most `heads_up_max` of them;
  * quiet hours: reminders that fall due inside them are held until the quiet hours end;
  * channels: in-app is always on; browser pop-ups can be turned off; email is off until the
    person turns it on (and the server has email set up).
"""

from __future__ import annotations

import json
from datetime import datetime, time
from typing import Optional

DEFAULTS = {
    "heads_up": False,  # proactive suggestions are opt-in: the person turns them on
    "heads_up_max": 6,
    "quiet_start": None,
    "quiet_end": None,
    "browser": True,
    "email": False,
}
SETTINGS_KEY = "notifications"


def current_settings() -> dict:
    from app import database as db

    raw = db.get_preference_value(SETTINGS_KEY)
    try:
        saved = json.loads(raw) if raw else {}
    except ValueError:
        saved = {}
    return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}


def save_settings(values: dict) -> dict:
    from app import database as db

    merged = {**current_settings(), **{k: v for k, v in values.items() if k in DEFAULTS}}
    db.set_preference(SETTINGS_KEY, json.dumps(merged), "Notification settings", "settings")
    return merged


def _clock(value: Optional[str]) -> Optional[time]:
    try:
        return time.fromisoformat(value) if value else None
    except ValueError:
        return None


def quiet_until(now_local: datetime, settings: dict) -> Optional[str]:
    """If `now_local` is inside quiet hours, the HH:MM they end; otherwise None."""
    start, end = _clock(settings.get("quiet_start")), _clock(settings.get("quiet_end"))
    if not start or not end or start == end:
        return None
    t = now_local.time()
    inside = (start <= t < end) if start < end else (t >= start or t < end)
    return end.strftime("%H:%M") if inside else None
