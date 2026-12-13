"""Universal Date and Time Validation Layer.

Deterministic calendar and clock validation for natural language timing expressions.
Prevents impossible dates (e.g., 45th November 2028, 31st February) and invalid times (e.g., 25:30)
from creating invalid tasks, reminders, or deadlines.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo


@dataclass
class DateValidationResult:
    is_valid: bool
    has_date: bool
    has_time: bool
    original_expression: str
    resolved_date: Optional[date] = None
    resolved_time: Optional[time] = None
    resolved_datetime_iso: Optional[str] = None
    is_ambiguous: bool = False
    clarification_prompt: Optional[str] = None
    error_message: Optional[str] = None
    confidence: str = "none"  # high | medium | low | none
    normalized_phrase: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)


_MONTH_NAME_TO_INT = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_WEEKDAY_NAME_TO_INT = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

# Regex to capture month with day, including impossible days like 45th
_MONTHS_PATTERN = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"

# "45th November 2028", "15 Nov", "3rd of March 2027"
_DAY_MONTH_YEAR = re.compile(
    rf"\b(?P<day>\d{{1,3}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<month>{_MONTHS_PATTERN})\b(?:\s*,?\s*(?P<year>\d{{4}}))?",
    re.I,
)

# "November 45, 2028", "March 15th"
_MONTH_DAY_YEAR = re.compile(
    rf"\b(?P<month>{_MONTHS_PATTERN})\s+(?P<day>\d{{1,3}})(?:st|nd|rd|th)?\b(?:\s*,?\s*(?P<year>\d{{4}}))?",
    re.I,
)

# Numeric ISO format YYYY-MM-DD
_ISO_DATE = re.compile(r"\b(?P<year>\d{4})-(?P<month>\d{1,2})-(?P<day>\d{1,2})\b")

# Numeric date: DD/MM/YYYY or MM/DD/YYYY
_NUMERIC_DATE = re.compile(r"\b(?P<p1>\d{1,2})[/-](?P<p2>\d{1,2})(?:[/-](?P<year>\d{2,4}))\b")

# Time patterns: "25:30", "8 PM", "8:30 am", "14:00"
_TIME_PATTERN = re.compile(
    r"\b(?:at\s+)?(?P<h>\d{1,2}):(?P<m>\d{2})(?:\s*(?P<ap>[ap]\.?m\.?))?\b"
    r"|\b(?:at\s+)?(?P<h_bare>\d{1,2})\s*(?P<ap_bare>[ap]\.?m\.?)\b",
    re.I,
)


class DateValidationService:
    """Universal date and time validation service."""

    @classmethod
    def validate_date_time_expression(
        cls,
        text: str,
        *,
        reference_date: Optional[date] = None,
        tz: Optional[ZoneInfo] = None,
    ) -> DateValidationResult:
        """Validate and resolve any date or time expression found in the text."""
        from app.attention.dates import configured_timezone, today_in_configured_tz

        zone = tz or configured_timezone()
        ref = reference_date or today_in_configured_tz()

        if not text or not text.strip():
            return DateValidationResult(
                is_valid=True,
                has_date=False,
                has_time=False,
                original_expression="",
                confidence="none",
            )

        trimmed = text.strip()

        # Step 1: Check clock time first
        time_result, clean_text = cls._extract_and_validate_time(trimmed)
        if time_result and not time_result["is_valid"]:
            return DateValidationResult(
                is_valid=False,
                has_date=False,
                has_time=True,
                original_expression=time_result["raw_expr"],
                error_message=time_result["error"],
                confidence="none",
            )

        resolved_time = time_result["time"] if time_result else None

        # Step 2: Extract date expression
        date_res = cls._extract_and_validate_date(clean_text, ref=ref)
        if date_res is not None:
            if not date_res["is_valid"]:
                return DateValidationResult(
                    is_valid=False,
                    has_date=True,
                    has_time=resolved_time is not None,
                    original_expression=date_res["raw_expr"],
                    error_message=date_res["error"],
                    clarification_prompt=date_res.get("clarification"),
                    confidence="none",
                )

            # Date is valid
            resolved_date = date_res["date"]
            iso_str = resolved_date.isoformat()
            if resolved_time:
                dt = datetime.combine(resolved_date, resolved_time, zone)
                iso_str = dt.isoformat()

            return DateValidationResult(
                is_valid=True,
                has_date=True,
                has_time=resolved_time is not None,
                original_expression=date_res["raw_expr"],
                resolved_date=resolved_date,
                resolved_time=resolved_time,
                resolved_datetime_iso=iso_str,
                is_ambiguous=date_res.get("is_ambiguous", False),
                clarification_prompt=date_res.get("clarification"),
                confidence=date_res.get("confidence", "high"),
                normalized_phrase=date_res.get("normalized_phrase"),
                details=date_res,
            )

        # Step 3: No specific date found, but time found
        if resolved_time:
            # Default to today (or tomorrow if time already passed)
            now_dt = datetime.now(zone)
            target_date = ref
            if now_dt.time() > resolved_time:
                target_date = ref + timedelta(days=1)
            dt = datetime.combine(target_date, resolved_time, zone)
            return DateValidationResult(
                is_valid=True,
                has_date=True,
                has_time=True,
                original_expression=time_result["raw_expr"],
                resolved_date=target_date,
                resolved_time=resolved_time,
                resolved_datetime_iso=dt.isoformat(),
                confidence="medium",
                normalized_phrase=f"at {resolved_time.strftime('%I:%M %p')}",
            )

        # Neither date nor time found
        return DateValidationResult(
            is_valid=True,
            has_date=False,
            has_time=False,
            original_expression="",
            confidence="none",
        )

    @classmethod
    def _extract_and_validate_time(cls, text: str) -> Tuple[Optional[Dict[str, Any]], str]:
        """Extract and validate clock times (e.g. '25:30', '8 PM', '23:59')."""
        match = _TIME_PATTERN.search(text)
        if not match:
            return None, text

        raw_expr = match.group(0).strip()
        clean_text = text[:match.start()] + " " + text[match.end():]

        if match.group("h_bare"):
            # e.g. "8 PM"
            hour = int(match.group("h_bare"))
            minute = 0
            ap = match.group("ap_bare").lower().replace(".", "")
            if hour < 1 or hour > 12:
                return {
                    "is_valid": False,
                    "raw_expr": raw_expr,
                    "error": f"The time '{raw_expr}' is invalid. 12-hour clock hours must be between 1 and 12.",
                }, clean_text
            if ap == "pm" and hour != 12:
                hour += 12
            elif ap == "am" and hour == 12:
                hour = 0
            return {
                "is_valid": True,
                "raw_expr": raw_expr,
                "time": time(hour, minute),
            }, clean_text

        # e.g. "25:30" or "8:30 pm"
        hour = int(match.group("h"))
        minute = int(match.group("m"))
        ap = (match.group("ap") or "").lower().replace(".", "")

        if ap:
            if hour < 1 or hour > 12 or minute > 59:
                return {
                    "is_valid": False,
                    "raw_expr": raw_expr,
                    "error": f"The time '{raw_expr}' is invalid. Hours must be 1-12 and minutes 0-59 for 12-hour times.",
                }, clean_text
            if ap == "pm" and hour != 12:
                hour += 12
            elif ap == "am" and hour == 12:
                hour = 0
        else:
            if hour < 0 or hour > 23 or minute < 0 or minute > 59:
                return {
                    "is_valid": False,
                    "raw_expr": raw_expr,
                    "error": f"The time '{raw_expr}' is invalid. Hours must be 0-23 and minutes 0-59.",
                }, clean_text

        return {
            "is_valid": True,
            "raw_expr": raw_expr,
            "time": time(hour, minute),
        }, clean_text

    @classmethod
    def _extract_and_validate_date(cls, text: str, ref: date) -> Optional[Dict[str, Any]]:
        """Extract and strictly validate calendar dates."""
        lower = text.lower()

        # Check relative dates first
        if re.search(r"\btoday\b", lower):
            return {
                "is_valid": True,
                "raw_expr": "today",
                "date": ref,
                "confidence": "high",
                "normalized_phrase": "today",
            }
        if re.search(r"\btomorrow\b", lower):
            return {
                "is_valid": True,
                "raw_expr": "tomorrow",
                "date": ref + timedelta(days=1),
                "confidence": "high",
                "normalized_phrase": "tomorrow",
            }
        if re.search(r"\byesterday\b", lower):
            return {
                "is_valid": True,
                "raw_expr": "yesterday",
                "date": ref - timedelta(days=1),
                "confidence": "high",
                "normalized_phrase": "yesterday",
            }
        if "this weekend" in lower or "weekend" in lower:
            days_ahead = (5 - ref.weekday()) % 7
            due = ref + timedelta(days=days_ahead)
            return {
                "is_valid": True,
                "raw_expr": "this weekend",
                "date": due,
                "confidence": "medium",
                "normalized_phrase": due.strftime("%A, %d %B"),
            }

        in_days_m = re.search(r"\bin\s+(\d+)\s+days?\b", lower)
        if in_days_m:
            days = int(in_days_m.group(1))
            due = ref + timedelta(days=days)
            return {
                "is_valid": True,
                "raw_expr": in_days_m.group(0),
                "date": due,
                "confidence": "high",
                "normalized_phrase": due.strftime("%A, %d %B"),
            }

        # Check Day-Month-Year (e.g. "45th November 2028", "15th November 2028")
        dmy_match = _DAY_MONTH_YEAR.search(text)
        if dmy_match:
            day_raw = int(dmy_match.group("day"))
            month_name = dmy_match.group("month").lower()
            month = _MONTH_NAME_TO_INT[month_name]
            year = int(dmy_match.group("year")) if dmy_match.group("year") else ref.year
            raw_expr = dmy_match.group(0).strip()
            return cls._validate_calendar_components(year, month, day_raw, raw_expr, ref, year_explicit=bool(dmy_match.group("year")))

        # Check Month-Day-Year (e.g. "November 45, 2028")
        mdy_match = _MONTH_DAY_YEAR.search(text)
        if mdy_match:
            day_raw = int(mdy_match.group("day"))
            month_name = mdy_match.group("month").lower()
            month = _MONTH_NAME_TO_INT[month_name]
            year = int(mdy_match.group("year")) if mdy_match.group("year") else ref.year
            raw_expr = mdy_match.group(0).strip()
            return cls._validate_calendar_components(year, month, day_raw, raw_expr, ref, year_explicit=bool(mdy_match.group("year")))

        # Check ISO date YYYY-MM-DD
        iso_match = _ISO_DATE.search(text)
        if iso_match:
            year = int(iso_match.group("year"))
            month = int(iso_match.group("month"))
            day = int(iso_match.group("day"))
            raw_expr = iso_match.group(0).strip()
            return cls._validate_calendar_components(year, month, day, raw_expr, ref, year_explicit=True)

        # Check numeric date DD/MM/YYYY or MM/DD/YYYY
        num_match = _NUMERIC_DATE.search(text)
        if num_match:
            p1 = int(num_match.group("p1"))
            p2 = int(num_match.group("p2"))
            yr_str = num_match.group("year")
            year = int(yr_str) if len(yr_str) == 4 else 2000 + int(yr_str)
            raw_expr = num_match.group(0).strip()

            # Ambiguous check: both <= 12
            if 1 <= p1 <= 12 and 1 <= p2 <= 12 and p1 != p2:
                # Default to DD/MM outside US
                valid_ddmm = cls._validate_calendar_components(year, p2, p1, raw_expr, ref, year_explicit=True)
                valid_ddmm["is_ambiguous"] = True
                valid_ddmm["clarification"] = (
                    f"Do you mean {p1} {calendar.month_name[p2]} or {p2} {calendar.month_name[p1]}?"
                )
                return valid_ddmm

            # If p1 > 12 -> must be day (p1 = day, p2 = month)
            if p1 > 12:
                return cls._validate_calendar_components(year, p2, p1, raw_expr, ref, year_explicit=True)
            # If p2 > 12 -> must be day (p2 = day, p1 = month)
            if p2 > 12:
                return cls._validate_calendar_components(year, p1, p2, raw_expr, ref, year_explicit=True)

        # Check weekdays: "next Friday", "Friday"
        weekday_match = re.search(
            r"\b(next\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
            lower,
        )
        if weekday_match:
            is_next = bool(weekday_match.group(1))
            day_name = weekday_match.group(2)
            target_dow = _WEEKDAY_NAME_TO_INT[day_name]
            cur_dow = ref.weekday()
            raw_expr = weekday_match.group(0)

            days_ahead = (target_dow - cur_dow) % 7
            if is_next:
                days_ahead = days_ahead + 7 if days_ahead > 0 else 7
            elif days_ahead == 0:
                # Today is the same weekday: ask clarification or resolve to next week
                due = ref + timedelta(days=7)
                return {
                    "is_valid": True,
                    "raw_expr": raw_expr,
                    "date": due,
                    "is_ambiguous": True,
                    "clarification": f"Do you mean today or next {day_name.capitalize()} ({due.strftime('%d %B')})?",
                    "confidence": "medium",
                    "normalized_phrase": due.strftime("%A, %d %B"),
                }

            due = ref + timedelta(days=days_ahead)
            return {
                "is_valid": True,
                "raw_expr": raw_expr,
                "date": due,
                "confidence": "high" if not is_next else "medium",
                "normalized_phrase": due.strftime("%A, %d %B"),
            }

        return None

    @classmethod
    def _validate_calendar_components(
        cls,
        year: int,
        month: int,
        day: int,
        raw_expr: str,
        ref: date,
        year_explicit: bool = True,
    ) -> Dict[str, Any]:
        """Strict calendar limits validator."""
        if month < 1 or month > 12:
            return {
                "is_valid": False,
                "raw_expr": raw_expr,
                "error": f"Month {month} does not exist in the calendar.",
            }

        month_name = calendar.month_name[month]
        max_days = calendar.monthrange(year, month)[1]

        # Check if day is impossible
        if day < 1 or day > max_days:
            if month == 2:
                if calendar.isleap(year):
                    reason = f"{year} is a leap year, but February only has 29 days (got {day})."
                else:
                    reason = f"{year} is not a leap year; February only has 28 days (got {day})."
            else:
                reason = f"{month_name} only has {max_days} days (got {day})."

            return {
                "is_valid": False,
                "raw_expr": raw_expr,
                "error": f"The date {raw_expr} doesn't exist. {reason} Which date did you mean?",
                "clarification": f"The date {raw_expr} doesn't exist. Which date did you mean?",
            }

        try:
            resolved = date(year, month, day)
        except ValueError as err:
            return {
                "is_valid": False,
                "raw_expr": raw_expr,
                "error": f"The date {raw_expr} doesn't exist. Which date did you mean?",
            }

        if not year_explicit and resolved < ref:
            # If year wasn't specified and date is in the past, roll forward to next year
            resolved = date(year + 1, month, day)

        return {
            "is_valid": True,
            "raw_expr": raw_expr,
            "date": resolved,
            "confidence": "high" if year_explicit else "medium",
            "normalized_phrase": resolved.strftime("%d %B %Y"),
        }
