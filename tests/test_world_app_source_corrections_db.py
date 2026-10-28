"""Source corrections remain visible across clients without reversing business history."""
from datetime import datetime, timedelta, timezone
from copy import deepcopy

import pytest

from memory_service_runtime.governed import checkpoints, control
from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_app_sources_db import _select, _increment, _confirm
from tests.test_world_v03_lifecycle_db import _run


pytestmark = [pytest.mark.db, pytest.mark.owner]


def _prepared(world, item_id):
    w, client = world.w, world.w.clients["ic"]
    task = w.create("owner", "Task", "eo", {"title": "Synthetic source correction", "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    selected = _select(client, task)
    body = _increment(w, task, item_id=item_id, field="new:definition/outcome", value="The original proposed outcome.")
    result = client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)
    assert result.status_code == 200, f"HTTP {result.status_code}"
    return task, selected, result.json()["imports"][0]


def _correct(world, task, source_id):
    return world.w.act("ic", "world_record_event", params={"category": "correction", "subject_refs": [world.w.ref(task)],
        "occurred_at": datetime.now(timezone.utc).isoformat(), "supersedes_event_id": source_id,
        "content": {"text": "Synthetic source correction: the proposed outcome needs review; no Task rollback is requested."}})["event_id"]


def test_a_recorded_source_correction_stales_the_exact_unexecuted_request_and_saves_one_review_item(world):
    task, _selected, imported = _prepared(world, "pending-correction")
    client = world.w.clients["ic"]
    correction_id = _correct(world, task, imported["source_receipt"]["result"]["event_id"])
    path = f"/v1/world-app/sources/imports/{imported['import_id']}"

    impact = client.get(path + "/impact")

    assert impact.status_code == 200, f"HTTP {impact.status_code}"
    observed = impact.json()
    assert observed["source_status"] == "superseded"
    assert observed["changes"][0]["event_ref"] == f"event:{correction_id}"
    assert observed["field_key"] == "new:definition/outcome"
    assert observed["request"]["digest"] == imported["task_request"]["digest"]
    assert observed["request"]["action_key"] == imported["task_request"]["command"]["action"]["idempotency_key"]
    reconciled = client.post(path + "/reconcile", json=observed["reconcile_request"])
    assert reconciled.status_code == 200, f"HTTP {reconciled.status_code}"
    saved = reconciled.json()
    assert saved["effect"] == "stopped_unexecuted_request"
    original = client.get(f"/v1/world-app/work-items/{imported['work_item']['item_id']}").json()["item"]
    assert original["status"] == "stale" and original["request"]["digest"] == imported["task_request"]["digest"]
    pending = client.get(f"/v1/world-app/work-items/{saved['review_work_item']['item_id']}").json()["item"]
    assert pending["status"] == "pending" and pending["source_change"]["field_key"] == "new:definition/outcome"
    assert pending["source_change"]["handler"]["principal_id"] == world.pid["ic"]
    assert pending["pending"]["reason"] == "semantic_conflict"
    assert not next(b for b in world.w.read(task)["business"]["blocks"] if b["id"] == "definition")["components"]
    again = client.post(path + "/reconcile", json=observed["reconcile_request"])
    assert again.status_code == 200, f"HTTP {again.status_code}"
    assert again.json()["review_work_item"] == saved["review_work_item"]
    rejected = client.post(f"/v1/world-app/work-items/{original['item_id']}/submit", json={
        "expected_version": original["version"], "confirmation": _confirm(original["request"])["confirmation"]})
    assert rejected.status_code == 409


def test_a_committed_request_keeps_its_receipt_and_current_changes_when_its_source_is_corrected(world):
    task, _selected, imported = _prepared(world, "committed-correction")
    w, client = world.w, world.w.clients["ic"]
    old_work = client.get(f"/v1/world-app/work-items/{imported['work_item']['item_id']}").json()["item"]
    submitted = client.post(f"/v1/world-app/work-items/{old_work['item_id']}/submit", json={
        "expected_version": old_work["version"], "confirmation": _confirm(old_work["request"])["confirmation"]})
    assert submitted.status_code == 200, f"HTTP {submitted.status_code}"
    committed = submitted.json()["item"]
    receipt = committed["result"]["receipt"]
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"plan": {"components": [
        {"id": "independent-plan", "type": "plan_item", "text": "A later valid activity", "attributes": {
            "finish_date": "2026-11-03", "executor": "Synthetic executor"}, "artifacts": ["https://example.invalid/valid-material"]},
    ]}}}})
    correction_id = _correct(world, task, imported["source_receipt"]["result"]["event_id"])
    before = w.read(task)
    path = f"/v1/world-app/sources/imports/{imported['import_id']}"

    impact = client.get(path + "/impact")

    assert impact.status_code == 200, f"HTTP {impact.status_code}"
    observed = impact.json()
    assert observed["historical_result"]["recorded"] is True
    assert observed["historical_result"]["receipt"]["receipt_id"] == receipt["receipt_id"]
    assert observed["historical_result"]["source_status"] == "superseded"
    assert any(row["code"] == "source_superseded" for row in observed["current_quality"]["findings"])
    assert observed["changes"][0]["event_ref"] == f"event:{correction_id}"
    result = client.post(path + "/reconcile", json=observed["reconcile_request"])
    assert result.status_code == 200, f"HTTP {result.status_code}"
    assert result.json()["effect"] == "review_recorded_action"
    original = client.get(f"/v1/world-app/work-items/{old_work['item_id']}").json()["item"]
    assert original["status"] == "completed" and original["result"]["receipt"]["receipt_id"] == receipt["receipt_id"]
    assert original["submission"] == committed["submission"]
    assert w.read(task) == before
    source_result = client.get(path + "/result")
    assert source_result.status_code == 200
    assert source_result.json()["source_evidence_status"] == "superseded"
    replay = client.post(f"/v1/world-app/work-items/{original['item_id']}/retry", json={"expected_version": original["version"]})
    assert replay.status_code == 200, f"HTTP {replay.status_code}"
    assert replay.json()["item"]["result"]["receipt"]["receipt_id"] == receipt["receipt_id"]
    assert replay.json()["item"]["result"]["source_status"] == "superseded"


@pytest.mark.parametrize("field", ["state/current_state", "task_plan/current-schedule/text"])
def test_late_old_material_cannot_cover_a_later_decision_or_discard_current_state(world, field):
    w, client = world.w, world.w.clients["ic"]
    task = w.create("owner", "Task", "eo", {"title": "Synthetic late source", "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    now = datetime.now(timezone.utc)
    newer = w.act("ic", "world_record_event", params={"category": "other", "subject_refs": [w.ref(task)],
        "occurred_at": (now - timedelta(minutes=10)).isoformat(), "content": {"text": "Synthetic newer decision: Friday."}})["event_id"]
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {
        "task_plan": {"components": [{"id": "current-schedule", "type": "schedule", "text": "Friday", "refs": [f"event:{newer}"]}]},
        "plan": {"components": [{"id": "retained-plan", "type": "plan_item", "text": "A valid activity",
            "attributes": {"finish_date": "2026-11-05", "executor": "Synthetic executor"}}]}}}})
    w.act("ic", "world_refresh_state", params={"payload": {"subject_ref": w.ref(task), "as_of": (now - timedelta(minutes=5)).isoformat(),
        "title": "Synthetic current state", "payload_type": "execution_state", "source_event_refs": [f"event:{newer}"],
        "blocks": {"current_state": {"text": "Current valid progress", "refs": [f"event:{newer}"]},
                   "blockers": {"text": "A retained blocker", "refs": [f"event:{newer}"]},
                   "materials": {"artifacts": ["https://example.invalid/retained-evidence"], "refs": [f"event:{newer}"]}}}})
    selected = _select(client, task)
    before = w.read(task)
    body = _increment(w, task, item_id="late-" + field.replace("/", "-"), field=field,
                      value="Wednesday", classification="fact" if field.startswith("state/") else "decision")
    old_time = now - timedelta(hours=1)
    body["increment"]["items"][0]["occurred_at"] = old_time.isoformat()

    response = client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)

    assert response.status_code == 200, f"HTTP {response.status_code}"
    imported = response.json()["imports"][0]
    assert imported["status"] == "pending" and imported["pending"]["code"] == "source_precedes_current_field"
    assert imported["handler"]["principal_id"] == world.pid["ic"]
    after = w.read(task)
    assert after["business"] == before["business"]
    assert after["records"]["latest_state"] == before["records"]["latest_state"]
    proof = client.get(f"/v1/world-app/sources/imports/{imported['import_id']}/result").json()
    assert datetime.fromisoformat(proof["source_record"]["event"]["occurred_at"].replace("Z", "+00:00")) == old_time
    assert proof["task_verification"] is None


def test_a_new_source_version_also_stops_an_original_fact_intent_before_its_first_business_write(world, monkeypatch):
    w, client, task = world.w, world.w.clients["ic"], world.made["T_assigned"]
    selected = _select(client, task)
    body = _increment(w, task, item_id="source-intent-window", value="The first version.")

    class InterruptedIntent(Exception):
        pass

    def interrupt(name, _payload):
        if name == "world_source_event_intent_saved":
            raise InterruptedIntent()

    monkeypatch.setattr(checkpoints, "checkpoint", interrupt)
    with pytest.raises(InterruptedIntent):
        client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)
    monkeypatch.setattr(checkpoints, "checkpoint", lambda *_args, **_kwargs: None)
    changed = deepcopy(body)
    changed["increment"].update(snapshot_version="snapshot-2", batch_id="batch:source-intent-v2")
    changed["increment"]["items"][0].update(item_version="v2", value="A second version with unverified lineage.")
    before = client.get(f"/v1/world/objects/{task}/events").json()["events"]

    new_version = client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=changed)

    assert new_version.status_code == 200, f"HTTP {new_version.status_code}"
    assert new_version.json()["imports"][0]["status"] == "pending"
    assert new_version.json()["imports"][0]["pending"]["code"] == "source_version_relation_unknown"
    original = client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)
    assert original.status_code == 200, f"HTTP {original.status_code}"
    assert original.json()["imports"][0]["pending"]["code"] == "SOURCE_VERSION_UNRESOLVED"
    assert client.get(f"/v1/world/objects/{task}/events").json()["events"] == before


def test_unverified_source_versions_remain_pending_without_inventing_a_correction_or_withdrawal(world):
    task, selected, imported = _prepared(world, "unknown-correction-lineage")
    w, client = world.w, world.w.clients["ic"]
    body = _increment(w, task, item_id="unknown-correction-lineage", field="new:definition/outcome", value="A changed proposed outcome.")
    body["increment"].update(snapshot_version="snapshot-2", batch_id="batch:unknown-lineage-v2")
    body["increment"]["items"][0]["item_version"] = "v2"
    changed = client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)
    assert changed.status_code == 200, f"HTTP {changed.status_code}"
    assert changed.json()["imports"][0]["status"] == "pending"
    before = client.get(f"/v1/world/objects/{task}/events").json()["events"]
    path = f"/v1/world-app/sources/imports/{imported['import_id']}"
    impact = client.get(path + "/impact").json()
    assert impact["source_status"] == "lineage_unverified" and impact["changes"] == []
    assert impact["unresolved_import"]["import_id"] == changed.json()["imports"][0]["import_id"]
    saved = client.post(path + "/reconcile", json=impact["reconcile_request"])
    assert saved.status_code == 200, f"HTTP {saved.status_code}"
    assert saved.json()["source_status"] == "lineage_unverified"
    pending = client.get(f"/v1/world-app/work-items/{saved.json()['review_work_item']['item_id']}").json()["item"]
    assert pending["source_change"]["changes"] == [] and pending["source_change"]["unresolved_import"]["source_version"] == "v2"
    assert client.get(f"/v1/world/objects/{task}/events").json()["events"] == before
    assert client.post(path + "/reconcile", json={**impact["reconcile_request"], "withdraw": True}).status_code == 422


def test_two_agents_share_the_same_correction_and_review_while_current_read_only_and_person_boundaries_hold(world, tmp_path):
    from fastapi.testclient import TestClient
    from memory_service_app.main import app

    task, _selected, imported = _prepared(world, "cross-agent-correction")
    first = world.w.clients["ic"]
    _correct(world, task, imported["source_receipt"]["result"]["event_id"])
    path = f"/v1/world-app/sources/imports/{imported['import_id']}"
    preview = first.get(path + "/impact").json()
    token_file = tmp_path / "source-correction-agent-b.token"
    issued = _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"],
                  label="synthetic-source-correction-agent-b", expires_in_days=1, token_file=str(token_file))
    second = TestClient(app, headers={"Authorization": "Bearer " + token_file.read_text().strip()})
    token_file.unlink()
    observed = second.get(path + "/impact")
    assert observed.status_code == 200
    assert observed.json()["change_digest"] == preview["change_digest"]
    saved = second.post(path + "/reconcile", json=preview["reconcile_request"])
    assert saved.status_code == 200, f"HTTP {saved.status_code}"
    assert first.get(path + "/impact").json()["reconciliation"]["review_work_item"] == saved.json()["review_work_item"]
    reader_file = tmp_path / "source-correction-reader.token"
    _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"], label="synthetic-source-correction-reader",
         expires_in_days=1, token_file=str(reader_file), read_only=True)
    reader = TestClient(app, headers={"Authorization": "Bearer " + reader_file.read_text().strip()})
    reader_file.unlink()
    assert reader.get(path + "/impact").status_code == 200
    assert reader.post(path + "/reconcile", json=preview["reconcile_request"]).status_code == 403
    assert world.w.clients["owner"].get(path + "/impact").status_code == 404
    assert world.w.clients["owner"].post(path + "/reconcile", json=preview["reconcile_request"]).status_code == 404
    assert world.w.clients["agent"].get(path + "/impact").status_code == 403
    _run(control.revoke_credential, scope_id=world.ids["scope_id"], credential_id=issued["credential_id"])
    assert second.get(path + "/impact").status_code == 401
    assert second.post(path + "/reconcile", json=preview["reconcile_request"]).status_code == 401


def test_an_additional_recorded_correction_invalidates_the_earlier_impact_digest(world):
    task, _selected, imported = _prepared(world, "changed-correction-chain")
    client = world.w.clients["ic"]
    first = _correct(world, task, imported["source_receipt"]["result"]["event_id"])
    path = f"/v1/world-app/sources/imports/{imported['import_id']}"
    preview = client.get(path + "/impact").json()
    later = _correct(world, task, first)
    stale = client.post(path + "/reconcile", json=preview["reconcile_request"])
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "SOURCE_CHANGE_CONFLICT"
    latest = client.get(path + "/impact").json()
    assert {row["event_ref"] for row in latest["changes"]} == {f"event:{first}", f"event:{later}"}
    saved = client.post(path + "/reconcile", json=latest["reconcile_request"])
    assert saved.status_code == 200, f"HTTP {saved.status_code}"


def test_an_earlier_lost_reconciliation_result_survives_a_later_reconciliation_and_an_agent_change(world, tmp_path):
    from fastapi.testclient import TestClient
    from memory_service_app.main import app

    task, _selected, imported = _prepared(world, "historical-reconciliation-recovery")
    client = world.w.clients["ic"]
    first_change = _correct(world, task, imported["source_receipt"]["result"]["event_id"])
    path = f"/v1/world-app/sources/imports/{imported['import_id']}"
    first_request = client.get(path + "/impact").json()["reconcile_request"]
    # The first caller retains the original request but discards its response body.
    assert client.post(path + "/reconcile", json=first_request).status_code == 200
    _correct(world, task, first_change)
    later = client.get(path + "/impact").json()
    first_result = later["reconciliation"]
    second_request = later["reconcile_request"]
    reconciled = client.post(path + "/reconcile", json=second_request)
    assert reconciled.status_code == 200, f"HTTP {reconciled.status_code}"
    second_result = reconciled.json()
    assert first_result["review_work_item"]["item_id"] != second_result["review_work_item"]["item_id"]
    before = client.get(path + "/impact").json()
    events = client.get(f"/v1/world/objects/{task}/events").json()["events"]
    token_file = tmp_path / "historical-reconciliation-agent-b.token"
    issued = _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"],
                  label="synthetic-historical-reconciliation-agent-b", expires_in_days=1, token_file=str(token_file))
    second = TestClient(app, headers={"Authorization": "Bearer " + token_file.read_text().strip()})
    token_file.unlink()

    recovered = second.post(path + "/reconcile", json=first_request)

    assert recovered.status_code == 200, f"HTTP {recovered.status_code}"
    assert recovered.json() == first_result
    after = second.get(path + "/impact").json()
    for key in ("import_version", "change_digest", "changes", "reconciliation", "review_work_item"):
        assert after[key] == before[key]
    assert after["reconciliation"] == second_result
    assert after["review_work_item"]["item_id"] == second_result["review_work_item"]["item_id"]
    for original in (first_request, second_request):
        changed = second.post(path + "/reconcile", json={**original, "change_digest": "b" * 64})
        assert changed.status_code == 409 and changed.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert client.get(f"/v1/world/objects/{task}/events").json()["events"] == events
    assert world.w.clients["owner"].post(path + "/reconcile", json=first_request).status_code == 404
    _run(control.revoke_credential, scope_id=world.ids["scope_id"], credential_id=issued["credential_id"])
    assert second.post(path + "/reconcile", json=first_request).status_code == 401


def test_a_corrected_source_can_be_prepared_again_only_as_a_new_request_with_a_new_decision(world):
    task, _selected, imported = _prepared(world, "reprepared-correction")
    client = world.w.clients["ic"]
    corrected = _correct(world, task, imported["source_receipt"]["result"]["event_id"])
    path = f"/v1/world-app/sources/imports/{imported['import_id']}"
    impact = client.get(path + "/impact").json()
    reconciled = client.post(path + "/reconcile", json=impact["reconcile_request"])
    assert reconciled.status_code == 200
    review = reconciled.json()["review_work_item"]
    component = imported["task_request"]["command"]["action"]["params"]["payload"]["blocks"]["definition"]["components"][0]
    prepared = client.post("/v1/world-app/task-changes/prepare", json={"task_id": task,
        "source": {"event_ref": f"event:{corrected}", "conclusion_id": "reviewed-corrected-outcome", "source_version": "reviewed-v2",
                   "classification": "decision", "quote": "The proposed outcome needs review."},
        "change": {"kind": "component", "block_id": "definition", "component_id": component["id"], "create_type": "outcome",
                   "changes": {"text": "The newly reviewed outcome."}}})
    assert prepared.status_code == 200, f"HTTP {prepared.status_code}"
    request = prepared.json()["request"]
    assert request["digest"] != imported["task_request"]["digest"]
    assert request["command"]["action"]["idempotency_key"] != imported["task_request"]["command"]["action"]["idempotency_key"]
    attached = client.post(f"/v1/world-app/work-items/{review['item_id']}/request", json={
        "expected_version": review["version"], "request": request})
    assert attached.status_code == 200, f"HTTP {attached.status_code}"
    held = attached.json()["item"]
    stale_decision = client.post(f"/v1/world-app/work-items/{held['item_id']}/submit", json={
        "expected_version": held["version"], "confirmation": _confirm(imported["task_request"])["confirmation"]})
    assert stale_decision.status_code == 422
    written = client.post(f"/v1/world-app/work-items/{held['item_id']}/submit", json={
        "expected_version": held["version"], "confirmation": _confirm(request)["confirmation"]})
    assert written.status_code == 200, f"HTTP {written.status_code}"
    current = client.get(path + "/impact").json()
    assert current["review_work_item"]["status"] == "completed"
    assert current["review_work_item"]["item_id"] == review["item_id"]
    old = client.get(f"/v1/world-app/work-items/{imported['work_item']['item_id']}").json()["item"]
    assert old["status"] == "stale" and old["request"]["digest"] == imported["task_request"]["digest"]


def test_one_correction_traces_and_stops_both_exact_requests_that_reused_the_same_source_fact(world):
    task, _selected, first = _prepared(world, "shared-correction-source")
    w, client = world.w, world.w.clients["ic"]
    second_choice = _select(client, task)
    body = {"selection_version": 1, "increment": {"source_id": "work:report-one", "snapshot_version": "snapshot-1",
        "batch_id": "batch:second-selection", "source_ready_at": first["source_ready_at"], "items": [first["item"]]}}
    reused = client.post(f"/v1/world-app/sources/{second_choice['selection_id']}/imports", json=body)
    assert reused.status_code == 200, f"HTTP {reused.status_code}"
    second = reused.json()["imports"][0]
    assert second["source_receipt"]["result"]["event_id"] == first["source_receipt"]["result"]["event_id"]
    assert second["task_request"]["digest"] != first["task_request"]["digest"]
    _correct(world, task, first["source_receipt"]["result"]["event_id"])
    path = f"/v1/world-app/sources/imports/{first['import_id']}"

    impact = client.get(path + "/impact").json()

    assert {row["import_id"] for row in impact["related_requests"]} == {first["import_id"], second["import_id"]}
    assert {row["request_digest"] for row in impact["related_requests"]} == {first["task_request"]["digest"], second["task_request"]["digest"]}
    result = client.post(path + "/reconcile", json=impact["reconcile_request"])
    assert result.status_code == 200, f"HTTP {result.status_code}"
    for imported in (first, second):
        original = client.get(f"/v1/world-app/work-items/{imported['work_item']['item_id']}").json()["item"]
        assert original["status"] == "stale"
        current = client.get(f"/v1/world-app/sources/imports/{imported['import_id']}/impact").json()
        assert current["review_work_item"]["item_id"] == result.json()["review_work_item"]["item_id"]
    assert not next(b for b in w.read(task)["business"]["blocks"] if b["id"] == "definition")["components"]


def test_reconciling_a_real_correction_does_not_approve_an_unlinked_later_source_version(world):
    w, client = world.w, world.w.clients["ic"]
    task = w.create("owner", "Task", "eo", {"title": "Synthetic unlinked corrected version", "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    selected = _select(client, task)
    body = _increment(w, task, item_id="unlinked-after-correction", value="The original progress fact.")
    first = client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)
    assert first.status_code == 200 and first.json()["imports"][0]["status"] == "completed"
    imported = first.json()["imports"][0]
    _correct(world, task, imported["source_receipt"]["result"]["event_id"])
    path = f"/v1/world-app/sources/imports/{imported['import_id']}"
    impact = client.get(path + "/impact").json()
    reconciled = client.post(path + "/reconcile", json=impact["reconcile_request"])
    assert reconciled.status_code == 200
    before = w.read(task)["records"]["latest_state"]
    events = client.get(f"/v1/world/objects/{task}/events").json()["events"]
    changed = deepcopy(body)
    changed["increment"].update(snapshot_version="snapshot-2", batch_id="batch:unlinked-after-correction-v2")
    changed["increment"]["items"][0].update(item_version="v2", value="An unlinked replacement progress fact.")

    new_version = client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=changed)

    assert new_version.status_code == 200, f"HTTP {new_version.status_code}"
    assert new_version.json()["imports"][0]["status"] == "pending"
    assert new_version.json()["imports"][0]["pending"]["code"] == "source_version_relation_unknown"
    assert client.get(f"/v1/world/objects/{task}/events").json()["events"] == events
    assert w.read(task)["records"]["latest_state"] == before
