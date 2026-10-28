"""A seven-workday suggestion follows the person's declared calendar, not a global default."""
from datetime import date

from pydantic import ValidationError
import pytest


def test_personal_calendar_exception_and_timezone_determine_the_suggested_interval():
    from memory_service_runtime.governed.world_app_source_history import suggest_history
    from memory_service_runtime.governed.world_app_sources_models import SourceWorkCalendar

    calendar = SourceWorkCalendar.model_validate({
        "kind": "dated", "reference": "calendar:synthetic-personal", "time_zone": "Asia/Singapore",
        "working_weekdays": [1, 2, 3, 4, 5], "coverage_start": "2026-10-01", "coverage_end": "2026-10-29",
        "exceptions": [{"date": "2026-10-24", "working": True}, {"date": "2026-10-26", "working": False}],
    })
    result = suggest_history(calendar, date(2026, 10, 29))
    assert result["status"] == "suggested"
    assert result["working_dates"] == ["2026-10-21", "2026-10-22", "2026-10-23", "2026-10-24", "2026-10-27", "2026-10-28", "2026-10-29"]
    assert result["history"]["start_at"] == "2026-10-20T16:00:00+00:00"
    assert result["history"]["end_at"] is None
    assert result["history"]["calendar_reference"] == calendar.reference
    assert result["confirmed"] is False


def test_calendar_gaps_do_not_silently_turn_into_weekday_assumptions():
    from memory_service_runtime.governed.world_app_source_history import suggest_history
    from memory_service_runtime.governed.world_app_sources_models import SourceWorkCalendar

    assert suggest_history(None, date(2026, 10, 29))["status"] == "calendar_required"
    calendar = SourceWorkCalendar.model_validate({
        "kind": "dated", "reference": "calendar:synthetic-truncated", "time_zone": "Asia/Singapore",
        "working_weekdays": [1, 2, 3, 4, 5], "coverage_start": "2026-10-28", "coverage_end": "2026-10-29",
    })
    result = suggest_history(calendar, date(2026, 10, 29))
    assert result["status"] == "calendar_coverage_unknown" and result["history"] is None
    with pytest.raises(ValidationError):
        SourceWorkCalendar.model_validate({"kind": "weekly", "reference": "profile:personal-calendar",
                                          "time_zone": "Asia/Singapore", "working_weekdays": [True, 1]})


def test_weekly_calendar_handles_a_daylight_saving_boundary_using_the_persons_timezone():
    from memory_service_runtime.governed.world_app_source_history import suggest_history
    from memory_service_runtime.governed.world_app_sources_models import SourceWorkCalendar

    calendar = SourceWorkCalendar.model_validate({"kind": "weekly", "reference": "profile:personal-calendar",
        "time_zone": "America/New_York", "working_weekdays": [1, 2, 3, 4, 5]})
    result = suggest_history(calendar, date(2026, 11, 3))
    assert result["working_dates"][0] == "2026-10-26"
    assert result["history"]["start_at"] == "2026-10-26T04:00:00+00:00"
