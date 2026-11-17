"""本机采集选择的接收关与读目标（ADR-0024 决定四）：原先由组件宿主在送出前把，现在在 world 接收时把。

拒绝原因的 code 沿用组件 `packages/world-capture-host/extraction.mjs` 的 inspect；目标视图照 `targets.mjs`。
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from memory_service_runtime.governed import world_app_source_capture as capture
from memory_service_runtime.governed.world_app_sources_models import SourceItem


NOW = datetime(2026, 11, 17, 4, 0, tzinfo=timezone.utc)
TASK = str(uuid4())
MISSION = str(uuid4())


def _item(**changes):
    body = {"item_id": f"entry-{'a' * 64}", "item_version": "b" * 64, "classification": "fact",
            "target_ref": f"{TASK}@3", "field_key": "state/current_state",
            "value": "【c-1】Synthetic check passed.", "quote": "Synthetic check passed.",
            "occurred_at": (NOW - timedelta(hours=1)).isoformat()}
    body.update(changes)
    return SourceItem.model_validate({key: value for key, value in body.items() if value is not None})


CRITERIA = {TASK: ["c-1", "c-2"], MISSION: []}


@pytest.mark.parametrize("changes, code", [
    ({"occurred_at": None}, "occurred_at_missing"),
    ({"occurred_at": (NOW + timedelta(minutes=5)).isoformat()}, "invalid_increment"),
    ({"target_ref": None}, "target_not_selected"),
    ({"target_ref": f"{uuid4()}@1"}, "target_not_selected"),
    ({"value": "Synthetic check passed without its criterion."}, "criterion_unlinked"),
    ({"value": "【c-9】Synthetic check passed."}, "criterion_unlinked"),
    ({"value": []}, "criterion_unlinked"),
    ({"quote": "user: please run it\nassistant: done"}, "conversation_copy"),
    ({"value": ["【c-1】用户：跑一下", "助手：跑完了\n用户：好"]}, "conversation_copy"),
    ({"quote": "Saved under /Users/someone/project/notes.md"}, "local_path"),
    ({"value": "【c-2】Wrote C:\\work\\out.txt"}, "local_path"),
    ({"field_key": "~/notes"}, "local_path"),
])
def test_an_unfit_local_capture_item_is_refused_with_the_components_reason(changes, code):
    assert capture.rejection(_item(**changes), CRITERIA, NOW) == code


@pytest.mark.parametrize("changes", [
    {},
    {"value": ["【c-2】First part.", "Second part."]},
    {"target_ref": f"{MISSION}@1", "field_key": "record/progress", "value": "A Mission fact without criteria."},
    {"quote": "user: one line only"},
    {"quote": "Ran /usr/bin/jq on the synthetic file."},
])
def test_a_fit_item_passes(changes):
    assert capture.rejection(_item(**changes), CRITERIA, NOW) is None


def test_only_local_capture_sources_are_guarded():
    assert capture.is_local_capture("local-capture-claude-device1")
    assert capture.is_local_capture("local-capture-codex-device1")
    assert not capture.is_local_capture("capture:one")
    assert not capture.is_local_capture("work:report-one")


def _object(kind="Task", blocks=None, progress=None):
    return {"object_id": TASK, "business": {"object_id": TASK, "object_type": kind, "version": 4, "title": "Synthetic task",
                                            "blocks": blocks or []},
            "records": {"latest_state": progress and {"blocks": [{"id": "progress", "components": [
                {"attributes": {"entries": progress}}]}]}}}


def test_criteria_are_the_outcome_criterion_milestone_and_plan_components_with_text():
    blocks = [{"id": "definition", "components": [
        {"id": "o-1", "type": "outcome", "text": "Outcome."},
        {"id": "c-1", "type": "acceptance_criterion", "text": "x" * 700},
        {"id": "s-1", "type": "scope_boundary", "text": "Out of scope."},
        {"id": "c-2", "type": "acceptance_criterion", "text": "   "},
        {"id": "", "type": "milestone", "text": "No id."},
    ]}, {"id": "plan", "components": [{"id": "p-1", "type": "plan_item", "text": "Plan."},
                                      {"id": "m-1", "type": "milestone", "text": "Milestone."}]}]
    assert capture.criteria_of(_object(blocks=blocks)) == [
        {"id": "o-1", "kind": "outcome", "text": "Outcome."},
        {"id": "c-1", "kind": "acceptance_criterion", "text": "x" * 600},
        {"id": "p-1", "kind": "plan_item", "text": "Plan."},
        {"id": "m-1", "kind": "milestone", "text": "Milestone."},
    ]


def test_recorded_facts_keep_their_source_kind_and_skip_withdrawn_or_older_ones():
    since = NOW - timedelta(days=1)
    at = lambda hours: (NOW - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")
    evidence = '{"format": "world-source-evidence/0.1", "value": ["【c-1】Passed.", "Merged."]}'
    events = [
        {"occurred_at": at(30), "content": {"text": "Too old."}, "withdrawn_by": []},
        {"occurred_at": at(5), "content": {"text": "Withdrawn."}, "withdrawn_by": ["e"]},
        {"occurred_at": at(4), "content": {"text": evidence}, "withdrawn_by": []},
        {"occurred_at": at(3), "content": {"text": "【日进展 11/16】" + "d" * 5000}, "withdrawn_by": []},
        {"occurred_at": at(2), "content": {"text": "An ordinary note."}, "withdrawn_by": []},
        {"occurred_at": at(1), "content": {"text": '{"format": "world-source-evidence/0.1", "value": "  "}'}, "withdrawn_by": []},
        {"occurred_at": at(1), "content": None, "withdrawn_by": []},
    ]
    progress = [{"at": at(6), "text": "Snapshot progress."}, {"at": at(40), "text": "Old snapshot."}]
    recorded = capture.recorded_of(_object(progress=progress), events, since)
    assert [(fact["source"], fact["text"][:20]) for fact in recorded] == [
        ("snapshot", "Snapshot progress."), ("capture", "【c-1】Passed.；Merged."), ("daily", "【日进展 11/16】" + "d" * 9),
        ("other", "An ordinary note.")]
    assert len(recorded[2]["text"]) == 4000
    assert recorded[0]["occurred_at"] == (NOW - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def test_recorded_facts_keep_the_latest_forty_per_target_and_share_one_budget():
    since = NOW - timedelta(days=1)
    events = [{"occurred_at": (NOW - timedelta(minutes=minutes)).isoformat(), "content": {"text": f"fact {minutes:02d} " + "z" * 1000},
               "withdrawn_by": []} for minutes in range(60)]
    one = capture.recorded_of(_object(), events, since)
    assert len(one) == 40 and one[-1]["text"].startswith("fact 00")
    targets = [{"ref": "a", "recorded": one}, {"ref": "b", "recorded": None}, {"ref": "c", "recorded": one[-5:]}]
    kept = capture.within_budget(targets)
    assert sum(len(fact["text"]) for target in kept for fact in target["recorded"] or []) <= 20000
    assert kept[1]["recorded"] is None
    assert kept[0]["recorded"][-1] == one[-1] and kept[2]["recorded"] == one[-5:]


def test_a_refusal_names_each_item_in_the_error_body():
    from memory_service_runtime.governed.errors import GovernedError

    error = GovernedError("SOURCE_ITEMS_REJECTED", "Refused.", status=422,
                          details={"rejected": [{"item_id": "entry-1", "item_version": "v", "code": "local_path"}]})
    assert error.body() == {"error": {"code": "SOURCE_ITEMS_REJECTED", "message": "Refused.",
                                      "rejected": [{"item_id": "entry-1", "item_version": "v", "code": "local_path"}]}}
    assert GovernedError("NOT_FOUND").body() == {"error": {"code": "NOT_FOUND", "message": "The requested record is unavailable."}}
