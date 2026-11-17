"""本机待处理原因：等待提炼的条目带版本，其他原因的回执序列化保持原样以便原报告重放。
回执的待处理清单可以只列一部分（至少一条），条数照实报；缺口清单仍要列全到 200 条。"""
import pytest
from pydantic import ValidationError

from memory_service_runtime.governed.world_app_source_runs_models import LocalPending, SourceRun

VERSION = "a" * 64


def test_extraction_pending_carries_its_item_version_and_other_reasons_serialize_unchanged():
    waiting = LocalPending.model_validate({"item_id": "entry-1", "reason": "extraction_pending", "item_version": VERSION})
    assert waiting.model_dump(mode="json") == {"item_id": "entry-1", "reason": "extraction_pending", "item_version": VERSION}
    assert LocalPending.model_validate({"item_id": "entry-1", "reason": "time_unknown"}).model_dump(mode="json") == {
        "item_id": "entry-1", "reason": "time_unknown"}


@pytest.mark.parametrize("value", [
    {"item_id": "entry-1", "reason": "extraction_pending"},
    {"item_id": "entry-1", "reason": "time_unknown", "item_version": VERSION},
])
def test_item_version_is_required_exactly_for_extraction_pending(value):
    with pytest.raises(ValidationError):
        LocalPending.model_validate(value)


AT = "2026-11-17T10:00:00Z"


def _waiting(n):
    return [{"item_id": f"entry-{i}", "reason": "extraction_pending", "item_version": VERSION} for i in range(n)]


def _run(**changes):
    return {"request_key": "run-20261117T100000Z-0000abcd", "selection_version": 1, "trigger": "source_change",
            "observed_at": AT, "started_at": AT, "finished_at": AT, "coverage_status": "partial",
            "coverage_code": "coverage_incomplete", "discovered_files": 3, "read_files": 3, "read_bytes": 100,
            "issue_count": 1, "issues": [{"code": "extraction_pending"}], "pending_count": 2256, "pending": _waiting(200),
            "planned_batches": 0, "accepted_batches": 0, "delivery_status": "accepted_with_gaps", "import_count": 0,
            "import_ids": [], **changes}


@pytest.mark.parametrize("listed", [1, 20, 200])
def test_a_run_may_list_only_the_first_pending_items_while_reporting_the_complete_count(listed):
    run = SourceRun.model_validate(_run(pending=_waiting(listed)))
    assert run.pending_count == 2256 and len(run.pending) == listed


@pytest.mark.parametrize("changes", [
    {"pending": []},
    {"pending": _waiting(201)},
    {"pending_count": 3, "pending": _waiting(4)},
    {"pending_count": 0, "pending": _waiting(1)},
    {"issue_count": 2},
])
def test_a_run_still_names_a_pending_reason_and_never_lists_more_than_it_counts(changes):
    with pytest.raises(ValidationError):
        SourceRun.model_validate(_run(**changes))
