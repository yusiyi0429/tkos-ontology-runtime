"""Suggestions use a reported personal calendar; only the exact later choice is authorized."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .world_app_sources_models import SourceWorkCalendar


def suggest_history(calendar: SourceWorkCalendar | None, today: date) -> dict:
    result = {"confirmed": False, "history": None, "working_dates": [],
              "calendar_basis": "reported_personal_calendar_requires_review"}
    if calendar is None:
        return {**result, "status": "calendar_required"}
    exceptions = {entry.date: entry.working for entry in calendar.exceptions}
    working = []
    day = today
    for _ in range(366):
        if calendar.kind == "dated" and not calendar.coverage_start <= day <= calendar.coverage_end:
            return {**result, "status": "calendar_coverage_unknown"}
        if exceptions.get(day, day.isoweekday() in calendar.working_weekdays):
            working.append(day)
        if len(working) == 7:
            start = datetime.combine(day, time.min, ZoneInfo(calendar.time_zone)).astimezone(timezone.utc)
            return {**result, "status": "suggested", "working_dates": [value.isoformat() for value in reversed(working)],
                    "history": {"start_at": start.isoformat(), "end_at": None,
                                "time_zone": calendar.time_zone, "calendar_reference": calendar.reference}}
        day -= timedelta(days=1)
    return {**result, "status": "calendar_coverage_unknown"}
