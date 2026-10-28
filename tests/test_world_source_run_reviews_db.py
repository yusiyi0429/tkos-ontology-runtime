"""A real completed request closes only its own source/Task/field review."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_app_sources_db import _prepared_definition, _select, _increment, _confirm
from tests.test_world_source_runs_db import _report


pytestmark = [pytest.mark.db, pytest.mark.owner]


def _complete(api, item, request):
    response = api.post(f"/v1/world-app/work-items/{item['item_id']}/submit", json={
        "expected_version": item["version"], "confirmation": _confirm(request)["confirmation"]})
    assert response.status_code == 200, f"HTTP {response.status_code}"
    completed = response.json()["item"]
    assert completed["status"] == "completed" and completed["result"]["readback"] == "verified"
    return completed


def _review(world, task, imported):
    api, w = world.w.clients["ic"], world.w
    if imported.get("work_item"):
        _complete(api, imported["work_item"], imported["task_request"])
    else:
        assert imported["status"] == "completed"
    corrected = w.act("ic", "world_record_event", params={"category": "correction", "subject_refs": [w.ref(task)],
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "supersedes_event_id": imported["source_receipt"]["result"]["event_id"],
        "content": {"text": "Synthetic correction: review this exact Task field using the corrected source."}})["event_id"]
    path = f"/v1/world-app/sources/imports/{imported['import_id']}"
    impact = api.get(path + "/impact")
    assert impact.status_code == 200, f"HTTP {impact.status_code}"
    reconciled = api.post(path + "/reconcile", json=impact.json()["reconcile_request"])
    assert reconciled.status_code == 200, f"HTTP {reconciled.status_code}"
    return corrected, reconciled.json()["review_work_item"]


def _attach_and_complete(api, review, request):
    response = api.post(f"/v1/world-app/work-items/{review['item_id']}/request", json={
        "expected_version": review["version"], "request": request})
    assert response.status_code == 200, f"HTTP {response.status_code}"
    return _complete(api, response.json()["item"], request)


def _request(api, task, event, change):
    response = api.post("/v1/world-app/task-changes/prepare", json={"task_id": task,
        "source": {"event_ref": f"event:{event}", "conclusion_id": "review-corrected-field", "source_version": "reviewed-v2",
                   "classification": "decision", "quote": "Review this exact Task field using the corrected source."},
        "change": change})
    assert response.status_code == 200, f"HTTP {response.status_code}"
    assert response.json()["request"] is not None
    return response.json()["request"]


@pytest.mark.parametrize("kind", ["other_task", "other_field", "other_basis", "matching", "same_text"])
def test_only_a_matching_completed_request_closes_the_corrected_source_gap(world, kind):
    api, w = world.w.clients["ic"], world.w
    task, selected, _body, imported = _prepared_definition(world, f"review-binding-{uuid4()}")
    corrected, review = _review(world, task, imported)
    component = imported["task_request"]["command"]["action"]["params"]["payload"]["blocks"]["definition"]["components"][0]
    if kind == "other_task":
        _other_task, _other_selection, _body, other = _prepared_definition(world, f"review-wrong-task-{uuid4()}")
        request = other["task_request"]
    else:
        evidence = corrected
        if kind == "other_basis":
            evidence = w.act("ic", "world_record_event", params={"category": "other", "subject_refs": [w.ref(task)],
                "occurred_at": datetime.now(timezone.utc).isoformat(),
                "content": {"text": "Synthetic unrelated evidence; this does not correct the original source."}})["event_id"]
        change = {"kind": "component", "block_id": "definition", "component_id": component["id"],
                  "changes": {"text": component["text"] if kind == "same_text" else "The newly reviewed and corrected outcome."}}
        if kind == "other_field":
            change.update(component_id="unrelated-criterion", create_type="acceptance_criterion")
        request = _request(api, task, evidence, change)
    completed = _attach_and_complete(api, review, request)
    events, business = api.get(f"/v1/world/objects/{task}/events").json(), w.read(task)["business"]
    path = f"/v1/world-app/sources/{selected['selection_id']}/runs"
    current = api.get(path).json()["business"]["unresolved"]
    if kind in {"matching", "same_text"}:
        assert current == []
    else:
        assert len(current) == 1 and current[0]["next_step"] == "review_source_change"
        assert current[0]["source_review"]["status"] == "completed"
        assert current[0]["source_review_verification"]["status"] == "current_source_verification_incomplete"
    day = api.post(path, json=_report())
    assert day.status_code == 200, f"HTTP {day.status_code}"
    assert day.json()["run"]["business_check"]["unresolved"] == current
    assert api.get(f"/v1/world-app/work-items/{review['item_id']}").json()["item"]["version"] == completed["version"]
    assert api.get(f"/v1/world/objects/{task}/events").json() == events and w.read(task)["business"] == business


@pytest.mark.parametrize("attribute", ["start_date", "finish_date", "same_finish_date"])
def test_another_attribute_of_the_same_component_does_not_resolve_the_affected_date(world, attribute):
    api, w = world.w.clients["ic"], world.w
    task = w.create("owner", "Task", "eo", {"title": "Synthetic exact date review", "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"plan": {"components": [
        {"id": "step-a", "type": "plan_item", "text": "Synthetic activity",
         "attributes": {"start_date": "2026-10-29", "finish_date": "2026-10-30"}},
    ]}}}})
    selected = _select(api, task)
    response = api.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=_increment(
        w, task, item_id=f"date-review-{uuid4()}", field="plan/step-a/finish_date", value="2026-11-03", classification="decision"))
    assert response.status_code == 200, f"HTTP {response.status_code}"
    imported = response.json()["imports"][0]
    corrected, review = _review(world, task, imported)
    changed_attribute = "finish_date" if attribute == "same_finish_date" else attribute
    value = "2026-11-03" if attribute == "same_finish_date" else "2026-11-05" if attribute == "finish_date" else "2026-11-01"
    request = _request(api, task, corrected, {"kind": "component", "block_id": "plan", "component_id": "step-a",
        "changes": {"attributes": {changed_attribute: value}}})
    _attach_and_complete(api, review, request)
    path = f"/v1/world-app/sources/{selected['selection_id']}/runs"
    current = api.get(path).json()["business"]["unresolved"]
    assert (current == []) is (attribute != "start_date")
    if current:
        assert current[0]["next_step"] == "review_source_change"
        assert current[0]["source_review_verification"]["status"] == "current_source_verification_incomplete"


@pytest.mark.parametrize("block_id", ["blockers", "current_state"])
def test_state_review_closes_only_the_affected_state_block(world, block_id):
    api, w, task = world.w.clients["ic"], world.w, world.made["T_prog"]
    selected = _select(api, task)
    response = api.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=_increment(
        w, task, item_id=f"state-review-{uuid4()}", value="A synthetic progress state before correction."))
    assert response.status_code == 200, f"HTTP {response.status_code}"
    imported = response.json()["imports"][0]
    corrected, review = _review(world, task, imported)
    request = _request(api, task, corrected, {"kind": "state", "block_id": block_id,
        "value": {"text": "The newly checked state from corrected evidence."}})
    _attach_and_complete(api, review, request)
    path = f"/v1/world-app/sources/{selected['selection_id']}/runs"
    current = api.get(path).json()["business"]["unresolved"]
    assert (current == []) is (block_id == "current_state")
    if current:
        assert current[0]["source_review_verification"]["reason"] == "review_field_mismatch"


@pytest.mark.parametrize("matching", [False, True])
def test_dependency_review_keeps_its_exact_relation_position(world, matching):
    api, w = world.w.clients["ic"], world.w
    task, before, after = [w.create("owner", "Task", "eo", {"title": f"Synthetic dependency review {name}",
        "parent_ref": w.ref(world.made["M_est"])})["object_id"] for name in ("subject", "before", "after")]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    selected = _select(api, task)
    response = api.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=_increment(
        w, task, item_id=f"dependency-review-{uuid4()}", field="depends_on", value=[w.ref(before)], classification="decision"))
    assert response.status_code == 200, f"HTTP {response.status_code}"
    corrected, review = _review(world, task, response.json()["imports"][0])
    change = {"kind": "depends_on", "add": [w.ref(after)]} if matching else {
        "kind": "component", "block_id": "definition", "component_id": "unrelated-outcome", "create_type": "outcome",
        "changes": {"text": "A separate valid outcome change."}}
    _attach_and_complete(api, review, _request(api, task, corrected, change))
    path = f"/v1/world-app/sources/{selected['selection_id']}/runs"
    current = api.get(path).json()["business"]["unresolved"]
    assert (current == []) is matching
    if current:
        assert current[0]["source_review_verification"]["reason"] == "review_field_mismatch"
