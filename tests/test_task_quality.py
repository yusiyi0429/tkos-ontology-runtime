from datetime import datetime, timezone

from memory_service_runtime.governed.task_quality import inspect_task


def test_a_referenced_correction_closes_the_source_gap_without_freshening_older_unrelated_content():
    task = {"business": {"attributes": {"responsible": "owner"}, "pending_change": None,
                         "blocks": [{"id": "definition", "components": []}, {"id": "task_plan", "components": []},
                                    {"id": "plan", "components": []}]},
            "records": {"lifecycle": {"status": "in_progress"}, "latest_state": None}}
    events = [{"event_id": "old", "action": "world_record_event", "corrected_by": ["correction"], "withdrawn_by": [], "supersedes_event_id": None},
              {"event_id": "correction", "action": "world_record_event", "corrected_by": [], "withdrawn_by": [], "supersedes_event_id": "old"},
              {"event_id": "unrelated", "action": "world_record_event", "corrected_by": [], "withdrawn_by": [], "supersedes_event_id": None}]
    fields = [{"path": "definition/result", "sources": [
        {"event_ref": "event:old", "occurred_at": "2026-10-20T00:00:00Z", "corrected_by": ["correction"], "withdrawn_by": []},
        {"event_ref": "event:correction", "occurred_at": "2026-10-27T00:00:00Z", "corrected_by": [], "withdrawn_by": []}]},
        {"path": "state/progress/earlier", "sources": [
            {"event_ref": "event:unrelated", "occurred_at": "2026-10-20T00:00:00Z", "corrected_by": [], "withdrawn_by": []}]}]
    report = inspect_task(task, fields, events, observed_at=datetime(2026, 10, 27, 1, tzinfo=timezone.utc), max_age_hours=24)
    assert not any(item["code"] == "source_superseded" and item["path"] == "definition/result" for item in report["findings"])
    assert any(item["code"] == "stale_source" and item["path"] == "state/progress/earlier" for item in report["findings"])


def test_materials_without_progress_do_not_remove_the_unknown_progress_finding():
    task = {"business": {"attributes": {"responsible": "owner"}, "pending_change": None,
                         "blocks": [{"id": "definition", "components": []}, {"id": "task_plan", "components": []},
                                    {"id": "plan", "components": []}]},
            "records": {"lifecycle": {"status": "in_progress"}, "latest_state": {
                "source_event_refs": [], "blocks": [{"id": "current_state", "value": None}, {"id": "blockers", "value": None},
                                                       {"id": "materials", "value": {"artifacts": ["https://example.invalid/receipt"]}}]}}}
    result = inspect_task(task, [], [], observed_at=datetime(2026, 10, 27, tzinfo=timezone.utc), max_age_hours=24)
    assert any(item["code"] == "state_unknown" for item in result["findings"])
