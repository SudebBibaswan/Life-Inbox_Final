"""Honest connection status and owner-scoped calendar file export."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

router = APIRouter(prefix="/api/integrations", tags=["apps"])


@router.get("/apps")
def apps(request: Request):
    from app import assistant_ai as ai
    from app.integrations.email_alerts import alert_status
    email = alert_status()
    return {"email": {"provider": "brevo", "server_configured": email["server_configured"],
                       "enabled": bool((email["preferences"] or {}).get("enabled")) and email["provider"] == "brevo"},
            "gmail": {"connected": email["connected"], "provider": email.get("provider", "gmail"), "enabled": bool((email["preferences"] or {}).get("enabled")),
                      "attempts_today": email["attempts_today"], "daily_cap": email["daily_cap"]},
            "calendar": {"mode": "file_export", "live_connected": False}, "ai": ai.status(request)}


def event_data(commitment_id, local_time, timezone_name):
    from app import database as db
    item = db.get_commitment(commitment_id)
    if item is None:
        raise HTTPException(404, "Commitment not found.")
    if item["status"] != "open" or not item["due_on"]:
        raise HTTPException(400, "Confirm a plan and choose a date before exporting it.")
    try:
        zone = ZoneInfo(timezone_name)
        naive = datetime.strptime(item["due_on"] + " " + local_time, "%Y-%m-%d %H:%M")
        local = naive.replace(tzinfo=zone)
        utc = local.astimezone(timezone.utc)
        if utc.astimezone(zone).replace(tzinfo=None) != naive:
            raise ValueError("Time does not exist during the clock change")
    except Exception:
        raise HTTPException(422, "Choose a valid time and timezone. This time may not exist during a clock change.") from None
    return item, local, utc


@router.get("/calendar-file/{commitment_id}/preview")
def preview(commitment_id: int, local_time: str = Query("09:00", max_length=5), timezone_name: str = Query("UTC", max_length=80)):
    item, local, utc = event_data(commitment_id, local_time, timezone_name)
    return {"title": item["title"], "local_start": local.isoformat(), "utc_start": utc.isoformat(),
            "mode": "file_export", "external_write": False}


def escape(text):
    return text.replace("\\", "\\\\").replace("\r", "").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")


def folded(line):
    result, current = [], ""
    for char in line:
        if len((current + char).encode("utf-8")) > 73:
            result.append(current)
            current = " " + char
        else:
            current += char
    result.append(current)
    return "\r\n".join(result)


@router.get("/calendar-file/{commitment_id}")
def calendar_file(commitment_id: int, local_time: str = Query("09:00", max_length=5),
                  timezone_name: str = Query("UTC", max_length=80), alarm_minutes: int = Query(30, ge=0, le=1440)):
    from app import database as db
    item, local, utc = event_data(commitment_id, local_time, timezone_name)
    owner = db.require_owner_id()
    stamp = lambda value: value.strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Life Inbox//Personal reminders//EN", "CALSCALE:GREGORIAN",
        "BEGIN:VEVENT", f"UID:life-inbox-{owner}-{item['id']}@local", "DTSTAMP:" + stamp(datetime.now(timezone.utc)),
        "DTSTART:" + stamp(utc), "DTEND:" + stamp(utc + timedelta(minutes=30)),
        "SUMMARY:" + escape(item["title"]), "DESCRIPTION:" + escape(
            "From Life Inbox. " + item["context"] + "\nFile export only: later changes in Life Inbox will not sync."),
        "STATUS:CONFIRMED", "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Life Inbox reminder",
        "TRIGGER:" + (f"-PT{alarm_minutes}M" if alarm_minutes else "PT0S"), "END:VALARM", "END:VEVENT", "END:VCALENDAR"]
    return Response("\r\n".join(folded(line) for line in lines) + "\r\n", media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="life-inbox-{commitment_id}.ics"', "Cache-Control": "no-store"})
