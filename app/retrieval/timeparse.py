"""Understand a few plain time phrases in a question ("last month", "in October").

Deterministic and local. Only phrases that clearly mean *when it was saved* are
read, so "what is due today" is not treated as a date filter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

_MONTHS = {
    name: index
    for index, name in enumerate(
        ["january", "february", "march", "april", "may", "june", "july",
         "august", "september", "october", "november", "december"],
        start=1,
    )
}
_SHORT = {name[:3]: index for name, index in _MONTHS.items()}


@dataclass(frozen=True)
class TimeWindow:
    after: str   # inclusive, YYYY-MM-DD
    before: str  # exclusive, YYYY-MM-DD
    label: str


def _month_start(year: int, month: int) -> date:
    return date(year, month, 1)


def _next_month(day: date) -> date:
    return date(day.year + (day.month == 12), day.month % 12 + 1, 1)


def parse_time_window(question: str, *, today: date) -> Optional[TimeWindow]:
    text = (question or "").lower()
    tomorrow = today + timedelta(days=1)

    if re.search(r"\byesterday\b", text):
        return TimeWindow((today - timedelta(days=1)).isoformat(), today.isoformat(), "yesterday")

    if re.search(r"\blast week\b", text):
        this_monday = today - timedelta(days=today.weekday())
        return TimeWindow((this_monday - timedelta(days=7)).isoformat(), this_monday.isoformat(), "last week")

    if re.search(r"\blast month\b", text):
        first_this = _month_start(today.year, today.month)
        last_month_end = first_this
        last_month_start = _month_start(first_this.year - (first_this.month == 1), (first_this.month - 2) % 12 + 1)
        return TimeWindow(last_month_start.isoformat(), last_month_end.isoformat(), "last month")

    if re.search(r"\blast year\b", text):
        return TimeWindow(date(today.year - 1, 1, 1).isoformat(), date(today.year, 1, 1).isoformat(), "last year")

    match = re.search(r"\b(?:in\s+the\s+)?(?:past|last)\s+(\d{1,3})\s+(day|days|week|weeks|month|months)\b", text)
    if match:
        count = int(match.group(1))
        unit = match.group(2)
        days = count * (30 if unit.startswith("month") else 7 if unit.startswith("week") else 1)
        label = f"the last {count} {unit}"
        return TimeWindow((today - timedelta(days=days)).isoformat(), tomorrow.isoformat(), label)

    match = re.search(r"\bin\s+(" + "|".join(_MONTHS) + r"|" + "|".join(_SHORT) + r")\b(?:\s+(\d{4}))?", text)
    if match:
        word = match.group(1)
        month = _MONTHS.get(word) or _SHORT.get(word[:3])
        if month:
            if match.group(2):
                year = int(match.group(2))
                if not 1900 <= year <= 2200:
                    return None
            else:
                year = today.year if month <= today.month else today.year - 1
            start = _month_start(year, month)
            return TimeWindow(start.isoformat(), _next_month(start).isoformat(), f"{word.capitalize()} {year}")

    return None
