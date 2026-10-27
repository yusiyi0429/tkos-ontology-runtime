from datetime import datetime, timedelta, timezone
import os

import pytest

from memory_service_runtime.governed import canon, db
from memory_service_runtime.governed.models import ActionRequest
from memory_service_runtime.governed import control
from tests.test_world_v03_lifecycle_db import _run
from tests.test_world_v03_actions_db import world as seeded_world


pytestmark = [pytest.mark.db, pytest.mark.owner]


@pytest.fixture(scope="module")
def world(seeded_world):
    # Provisioning stays with the migration owner; exercised API calls use the
    # isolated application's non-owner role when supplied by the infra runner.
    patch = pytest.MonkeyPatch()
    db._close_pool()
    if os.environ.get("APP_DATABASE_URL"):
        patch.setenv("DATABASE_URL", os.environ["APP_DATABASE_URL"])
    try:
        yield seeded_world
    finally:
        db._close_pool()
        patch.undo()


def _time(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="microseconds")


def _state(w, task, event_id, text, seconds):
    return {
        "payload": {"subject_ref": w.ref(task), "as_of": _time(seconds), "payload_type": "execution_state",
                    "title": "Synthetic controlled Task state", "source_event_refs": [f"event:{event_id}"],
                    "blocks": {"current_state": {"text": text}}},
        "declaration": {"scene": w.ref(task), "trigger": "Synthetic meeting conclusion",
                        "human_acceptance": {"required": False}},
    }


def _guard(action, baseline, event_id):
    """Build the documented public envelope, including its exact fingerprint."""
    command = {"interface_version": "tkos.task-writeback/0.1", "baseline": baseline,
               "source": {"event_ref": f"event:{event_id}", "conclusion_id": "synthetic-state", "source_version": "synthetic@1",
                          "classification": "fact", "quote": "Synthetic meeting progress.", "locator": None},
               "action": ActionRequest.model_validate(action).model_dump(mode="json")}
    return {**command, "approval_digest": canon.digest(command)}


def test_a_competing_snapshot_is_rejected_even_when_the_task_version_is_unchanged(world):
    w, task = world.w, world.made["T_assigned"]
    event = w.act("agent", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-600),
        "content": {"text": "Synthetic meeting: the interface is ready."},
        "declaration": {"scene": w.ref(task), "trigger": "Synthetic meeting record",
                        "human_acceptance": {"required": False}},
    })["event_id"]
    first = w.act("agent", "world_refresh_state", params=_state(w, task, event, "Baseline", -300))
    business = w.read(task)["business"]
    baseline = {"subject_ref": w.ref(task), "object_version": business["object_version"],
                "snapshot_id": first["object_id"],
                "event_count": len(w.clients["agent"].get(f"/v1/world/objects/{task}/events").json()["events"])}
    request = w.body("world_refresh_state", params=_state(w, task, event, "Prepared against old state", -60))

    other = w.act("agent", "world_refresh_state", params=_state(w, task, event, "Another writer's newer state", -120))
    assert w.read(task)["business"]["object_version"] == business["object_version"]
    response = w.clients["agent"].post("/v1/task-writeback/actions", json=_guard(request, baseline, event))

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "VERSION_CONFLICT"
    read = w.clients["agent"].get(f"/v1/world/objects/{task}/state").json()["snapshot"]
    assert read["object_id"] == other["object_id"]
    assert next(x for x in read["blocks"] if x["id"] == "current_state")["value"]["text"] == "Another writer's newer state"


def test_a_committed_state_is_independently_read_back_and_an_identical_retry_reuses_the_receipt(world):
    w, task = world.w, world.made["T_prog"]
    event = w.act("agent", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-600),
        "content": {"text": "Synthetic meeting: the two-person test passed."},
        "declaration": {"scene": w.ref(task), "trigger": "Synthetic meeting record",
                        "human_acceptance": {"required": False}},
    })["event_id"]
    state = w.clients["agent"].get(f"/v1/world/objects/{task}/state").json()["snapshot"]
    baseline = {"subject_ref": w.ref(task), "object_version": w.read(task)["business"]["object_version"],
                "snapshot_id": state["object_id"] if state else None,
                "event_count": len(w.clients["agent"].get(f"/v1/world/objects/{task}/events").json()["events"])}
    request = _guard(w.body("world_refresh_state", params=_state(w, task, event, "Two-person test passed", -1)), baseline, event)

    first = w.clients["agent"].post("/v1/task-writeback/actions", json=request)
    assert first.status_code == 200, first.text
    assert first.json()["readback"] == "verified"
    receipt = first.json()["receipt"]
    again = w.clients["agent"].post("/v1/task-writeback/actions", json=request)
    assert again.status_code == 200, again.text
    assert again.json()["receipt"]["receipt_id"] == receipt["receipt_id"]
    verified = w.clients["ic"].post("/v1/task-writeback/verify", json={"command": request})
    assert verified.status_code == 200, verified.text
    assert verified.json()["readback"] == "verified"
    assert verified.json()["receipt"]["receipt_id"] == receipt["receipt_id"]
    current = w.clients["agent"].get(f"/v1/world/objects/{task}/state").json()["snapshot"]
    assert current["object_id"] == receipt["result"]["object_id"]
    assert next(x for x in current["blocks"] if x["id"] == "current_state")["value"]["text"] == "Two-person test passed"


def test_a_state_delta_preserves_existing_blockers_materials_and_their_sources(world):
    w, task = world.w, world.made["T_unassigned"]
    event = w.act("agent", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-600),
        "content": {"text": "Synthetic meeting progress."},
        "declaration": {"scene": w.ref(task), "trigger": "Synthetic meeting record",
                        "human_acceptance": {"required": False}},
    })["event_id"]
    old = _state(w, task, event, "Earlier progress", -300)
    old["payload"]["blocks"].update({
        "blockers": {"text": "Still waiting for interface B", "refs": [f"event:{event}"]},
        "materials": {"artifacts": ["https://example.invalid/retained-evidence"]},
    })
    snapshot = w.act("agent", "world_refresh_state", params=old)
    baseline = {"subject_ref": w.ref(task), "object_version": w.read(task)["business"]["object_version"],
                "snapshot_id": snapshot["object_id"],
                "event_count": len(w.clients["agent"].get(f"/v1/world/objects/{task}/events").json()["events"])}
    response = w.clients["agent"].post("/v1/task-writeback/actions", json=_guard(w.body("world_refresh_state", params=_state(w, task, event, "New progress", -1)), baseline, event))

    assert response.status_code == 200, response.text
    current = w.clients["agent"].get(f"/v1/world/objects/{task}/state").json()["snapshot"]
    blocks = {x["id"]: x["value"] for x in current["blocks"]}
    assert blocks["blockers"]["text"] == "Still waiting for interface B"
    assert blocks["blockers"]["refs"][0]["ref"] == f"event:{event}"
    assert blocks["materials"]["artifacts"] == ["https://example.invalid/retained-evidence"]


def test_a_person_reviews_one_exact_criterion_change_then_the_next_task_read_shows_it(world):
    w, task = world.w, world.made["T_prog"]
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"definition": {"components": [
        {"id": "receipt-criterion", "type": "acceptance_criterion", "text": "Synthetic: test passes."},
    ]}}}})
    w.act("ic", "world_confirm_task_plan", task)
    event = w.act("ic", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-50),
        "content": {"text": "Synthetic decision: require a readable acceptance receipt."},
    })["event_id"]
    before = w.read(task)
    criterion = next(c for b in before["business"]["blocks"] if b["id"] == "definition"
                     for c in b["components"] if c["type"] == "acceptance_criterion")
    prepared = w.clients["ic"].post("/v1/task-writeback/prepare", json={
        "task_id": task,
        "source": {"event_ref": f"event:{event}", "conclusion_id": "criterion-1", "source_version": "minutes@1",
                   "classification": "decision", "quote": "Require a readable acceptance receipt."},
        "change": {"kind": "component", "block_id": "definition", "component_id": criterion["id"],
                   "changes": {"text": "Synthetic: a readable acceptance receipt is required."}},
    })
    assert prepared.status_code == 200, prepared.text
    card = prepared.json()
    assert card["status"] == "requires_confirmation"
    assert card["before"]["text"] == criterion["text"]
    assert card["required_handler"]["principal_id"] == world.pid["ic"]
    command = card["command"]
    written = w.clients["ic"].post("/v1/task-writeback/actions", json=command)
    assert written.status_code == 200, written.text
    assert written.json()["readback"] == "verified"
    assert written.json()["status"] == "written_awaiting_governance"
    read = w.clients["ic"].get(f"/v1/task-writeback/tasks/{task}").json()
    after = next(c for b in read["task"]["business"]["blocks"] if b["id"] == "definition"
                 for c in b["components"] if c["id"] == criterion["id"])
    assert after["text"] == "Synthetic: a readable acceptance receipt is required."
    assert f"event:{event}" in [r["ref"] for r in after["refs"]]
    assert read["task"]["business"]["pending_change"] is not None
    assert w.clients["ic"].post("/v1/task-writeback/actions", json=command).json()["receipt"]["receipt_id"] == written.json()["receipt"]["receipt_id"]


def test_a_reader_verifies_the_exact_personal_change_without_replaying_as_the_person(world):
    from copy import deepcopy

    w, task = world.w, world.made["T_prog"]
    event = w.act("ic", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-0.1),
        "content": {"text": "Synthetic decision: a second readable criterion."},
    })["event_id"]
    prepared = w.clients["ic"].post("/v1/task-writeback/prepare", json={
        "task_id": task,
        "source": {"event_ref": f"event:{event}", "conclusion_id": "verify-1", "source_version": "minutes@1",
                   "classification": "decision", "quote": "A second readable criterion."},
        "change": {"kind": "component", "block_id": "definition", "component_id": "verify-criterion",
                   "create_type": "acceptance_criterion", "changes": {"text": "A second readable criterion."}},
    })
    assert prepared.status_code == 200, prepared.text
    command = prepared.json()["command"]
    applied = w.clients["ic"].post("/v1/task-writeback/actions", json=command)
    assert applied.status_code == 200, applied.text
    receipt_id = applied.json()["receipt"]["receipt_id"]
    verified = w.clients["agent"].post("/v1/task-writeback/verify", json={"command": command, "receipt_id": receipt_id})
    assert verified.status_code == 200, verified.text
    assert verified.json()["readback"] == "verified"
    assert verified.json()["receipt"]["actor_id"] == world.pid["ic"]
    discovered = w.clients["agent"].post("/v1/task-writeback/verify", json={"command": command})
    assert discovered.status_code == 200, discovered.text
    assert discovered.json()["receipt"]["receipt_id"] == receipt_id
    different = deepcopy(command)
    different["action"]["idempotency_key"] += "-different"
    different["approval_digest"] = canon.digest({k: v for k, v in different.items() if k != "approval_digest"})
    refused = w.clients["agent"].post("/v1/task-writeback/verify", json={"command": different, "receipt_id": receipt_id})
    assert refused.status_code == 409


def test_a_late_old_conclusion_cannot_replace_a_component_based_on_a_later_decision(world):
    w, task = world.w, world.made["T_assigned"]
    latest = w.act("ic", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-120),
        "content": {"text": "Synthetic later decision: Friday."},
    })["event_id"]
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"task_plan": {"components": [
        {"id": "schedule-1", "type": "schedule", "text": "Friday", "refs": [f"event:{latest}"]},
    ]}}}})
    old = w.act("ic", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-600),
        "content": {"text": "Synthetic older decision: Wednesday."},
    })["event_id"]
    answer = w.clients["ic"].post("/v1/task-writeback/prepare", json={
        "task_id": task,
        "source": {"event_ref": f"event:{old}", "conclusion_id": "old-schedule", "source_version": "old-minutes@1",
                   "classification": "decision", "quote": "Wednesday"},
        "change": {"kind": "component", "block_id": "task_plan", "component_id": "schedule-1",
                   "changes": {"text": "Wednesday"}},
    })
    assert answer.status_code == 200, answer.text
    assert answer.json()["status"] == "conflict"
    assert answer.json()["command"] is None
    assert answer.json()["reason"] == "source_precedes_current_field"


def test_a_dependency_card_adds_one_task_and_readback_keeps_the_previous_dependency(world):
    w, task = world.w, world.made["T_assigned"]
    previous, added = world.made["T_unassigned"], world.made["T_deliv"]
    w.act("ic", "world_relate", task, {"field": "depends_on", "refs": [w.ref(previous)]})
    event = w.act("ic", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-10),
        "content": {"text": "Synthetic: also wait for the second task."},
    })["event_id"]
    response = w.clients["ic"].post("/v1/task-writeback/prepare", json={
        "task_id": task,
        "source": {"event_ref": f"event:{event}", "conclusion_id": "dependency-1", "source_version": "minutes@1",
                   "classification": "decision", "quote": "Also wait for the second task."},
        "change": {"kind": "depends_on", "add": [w.ref(added)]},
    })
    assert response.status_code == 200, response.text
    assert response.json()["after"] == [w.ref(previous), w.ref(added)]
    applied = w.clients["ic"].post("/v1/task-writeback/actions", json=response.json()["command"])
    assert applied.status_code == 200, applied.text
    assert applied.json()["readback"] == "verified"
    view = w.read(task)
    assert next(r["value"] for r in view["business"]["relations"] if r["field"] == "depends_on")[1]["object_id"] == added


def test_a_fact_card_refreshes_one_state_field_without_losing_other_known_state_or_closing_the_task(world):
    w = world.w
    task = w.act("owner", "world_create_object", params={
        "domain_id": world.ids["domains"]["eo"], "object_type": "Task",
        "payload": {"title": "Synthetic meeting progress Task", "parent_ref": w.ref(world.made["M_prog"]), "blocks": {}},
    })["object_id"]
    old_event = w.act("agent", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-600),
        "content": {"text": "Synthetic: interface B is still missing."},
        "declaration": {"scene": w.ref(task), "trigger": "Synthetic earlier meeting",
                        "human_acceptance": {"required": False}},
    })["event_id"]
    previous = _state(w, task, old_event, "Earlier progress", -300)
    previous["payload"]["blocks"].update({
        "blockers": {"text": "Still waiting for interface B", "refs": [f"event:{old_event}"]},
        "materials": {"artifacts": ["https://example.invalid/retained-evidence"]},
    })
    w.act("agent", "world_refresh_state", params=previous)
    event = w.act("agent", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-1),
        "content": {"text": "Synthetic self-report: interface is implemented; acceptance is pending."},
        "declaration": {"scene": w.ref(task), "trigger": "Synthetic meeting",
                        "human_acceptance": {"required": False}},
    })["event_id"]
    request = {
        "task_id": task,
        "source": {"event_ref": f"event:{event}", "conclusion_id": "progress-1", "source_version": "minutes@1",
                   "classification": "fact", "quote": "Interface is implemented; acceptance is pending."},
        "change": {"kind": "state", "block_id": "current_state", "value": {"text": "Implemented; acceptance pending."}},
    }
    response = w.clients["agent"].post("/v1/task-writeback/prepare", json=request)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ready_under_current_authority"
    command = response.json()["command"]
    result = w.clients["agent"].post("/v1/task-writeback/actions", json=command)
    assert result.status_code == 200, result.text
    assert result.json()["readback"] == "verified"
    read = w.clients["agent"].get(f"/v1/task-writeback/tasks/{task}").json()
    assert read["task"]["records"]["lifecycle"]["status"] == "unassigned"
    blocks = {b["id"]: b["value"] for b in read["task"]["records"]["latest_state"]["blocks"]}
    assert blocks["blockers"]["text"] == "Still waiting for interface B"
    assert blocks["materials"]["artifacts"] == ["https://example.invalid/retained-evidence"]
    assert next(item for item in read["freshness"] if item["path"] == "state/current_state")["sources"][0]["event_ref"] == f"event:{event}"
    duplicate = w.clients["agent"].post("/v1/task-writeback/prepare", json=request)
    assert duplicate.json()["status"] == "already_present"
    assert duplicate.json()["command"] is None


def test_current_authority_and_exact_approval_are_required_even_for_a_saved_or_replayed_card(world, tmp_path):
    from copy import deepcopy
    from fastapi.testclient import TestClient
    from memory_service_app.main import app

    w = world.w
    task = w.act("owner", "world_create_object", params={
        "domain_id": world.ids["domains"]["eo"], "object_type": "Task",
        "payload": {"title": "Synthetic authorization Task", "parent_ref": w.ref(world.made["M_prog"]),
                    "blocks": {"definition": {"components": [{"id": "out", "type": "outcome", "text": "Old output"}]}}},
    })["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    source = w.act("ic", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-1),
        "content": {"text": "Synthetic agreed output."},
    })["event_id"]
    request = {"task_id": task,
               "source": {"event_ref": f"event:{source}", "conclusion_id": "output", "source_version": "minutes@1",
                          "classification": "decision", "quote": "New output"},
               "change": {"kind": "component", "block_id": "definition", "component_id": "out", "changes": {"text": "New output"}}}
    path = tmp_path / "synthetic-read-only.token"
    _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"], label="Synthetic reader",
         expires_in_days=1, token_file=str(path), read_only=True)
    reader = TestClient(app, headers={"Authorization": f"Bearer {path.read_text().strip()}"})
    read_prepared = reader.post("/v1/task-writeback/prepare", json=request)
    assert read_prepared.status_code == 200, read_prepared.text
    command = read_prepared.json()["command"]
    denied = reader.post("/v1/task-writeback/actions", json=command)
    assert (denied.status_code, denied.json()["error"]["code"]) == (403, "READ_ONLY_CREDENTIAL")
    from memory_service_runtime.governed import canon
    from memory_service_runtime.governed.models import ActionRequest
    agent_command = deepcopy(command)
    agent_command["action"]["params"]["declaration"] = {
        "scene": w.ref(task), "trigger": "Synthetic exact same proposal as an Agent",
        "human_acceptance": {"required": True, "acceptor": world.pid["ic"]},
    }
    agent_command["action"] = ActionRequest.model_validate(agent_command["action"]).model_dump(mode="json")
    agent_command["approval_digest"] = canon.digest({k: v for k, v in agent_command.items() if k != "approval_digest"})
    agent_denied = w.clients["agent"].post("/v1/task-writeback/actions", json=agent_command)
    assert agent_denied.status_code == 403, agent_denied.text
    changed = deepcopy(command)
    changed["action"]["params"]["payload"]["blocks"]["definition"]["components"][0]["text"] = "Unapproved other output"
    assert w.clients["ic"].post("/v1/task-writeback/actions", json=changed).status_code == 422
    written = w.clients["ic"].post("/v1/task-writeback/actions", json=command)
    assert written.status_code == 200, written.text
    assert written.json()["readback"] == "verified"
    replay_denied = reader.post("/v1/task-writeback/actions", json=command)
    assert (replay_denied.status_code, replay_denied.json()["error"]["code"]) == (403, "READ_ONLY_CREDENTIAL")
    proof = reader.post("/v1/task-writeback/verify", json={"command": command})
    assert proof.status_code == 200, proof.text
    assert proof.json()["readback"] == "verified"
    assert proof.json()["receipt"]["receipt_id"] == written.json()["receipt"]["receipt_id"]

    correction = w.act("ic", "world_record_event", params={
        "category": "correction", "subject_refs": [w.ref(task)], "occurred_at": _time(-1),
        "supersedes_event_id": source, "content": {"text": "Synthetic correction: original meeting conclusion was not final."},
    })["event_id"]
    replay = w.clients["ic"].post("/v1/task-writeback/actions", json=command)
    assert replay.json()["receipt"]["receipt_id"] == written.json()["receipt"]["receipt_id"]
    assert replay.json()["status"] == "written_source_superseded"
    assert replay.json()["source_status"] == "superseded"
    rejected = w.clients["ic"].post("/v1/task-writeback/prepare", json=request)
    assert rejected.json()["status"] == "source_superseded"
    assert rejected.json()["command"] is None
    read = reader.get(f"/v1/task-writeback/tasks/{task}").json()
    assert next(f for f in read["freshness"] if f["path"] == "definition/out")["sources"][0]["corrected_by"] == [correction]


def test_two_state_writers_with_the_same_baseline_cannot_both_commit(world):
    from concurrent.futures import ThreadPoolExecutor

    w, task = world.w, world.made["T_assigned"]
    event = w.act("agent", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-1),
        "content": {"text": "Synthetic competing state writers."},
        "declaration": {"scene": w.ref(task), "trigger": "Synthetic", "human_acceptance": {"required": False}},
    })["event_id"]
    baseline = w.clients["agent"].get(f"/v1/task-writeback/tasks/{task}").json()["baseline"]
    bodies = [_guard(w.body("world_refresh_state", params=_state(w, task, event, text, offset)), baseline, event)
              for text, offset in [("Writer A", -0.2), ("Writer B", -0.1)]]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda body: w.clients["agent"].post("/v1/task-writeback/actions", json=body), bodies))
    assert sorted(answer.status_code for answer in responses) == [200, 409]
    winner = next(answer.json() for answer in responses if answer.status_code == 200)
    current = w.clients["agent"].get(f"/v1/task-writeback/tasks/{task}").json()
    assert current["task"]["records"]["latest_state"]["object_id"] == winner["receipt"]["result"]["object_id"]


def test_a_progress_component_delta_is_validated_after_composition_and_keeps_its_evidence(world):
    w, task = world.w, world.made["T_deliv"]
    old_event = w.act("agent", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-600), "content": {"text": "Synthetic old evidence."},
        "declaration": {"scene": w.ref(task), "trigger": "Synthetic", "human_acceptance": {"required": False}},
    })["event_id"]
    state = _state(w, task, old_event, "Previous", -300)
    state["payload"]["blocks"]["progress"] = {"components": [
        {"id": "p1", "type": "progress_item", "text": "Old progress", "artifacts": ["https://example.invalid/original"]},
    ]}
    w.act("agent", "world_refresh_state", params=state)
    new_event = w.act("agent", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-1), "content": {"text": "Synthetic revised progress."},
        "declaration": {"scene": w.ref(task), "trigger": "Synthetic", "human_acceptance": {"required": False}},
    })["event_id"]
    prepared = w.clients["agent"].post("/v1/task-writeback/prepare", json={
        "task_id": task,
        "source": {"event_ref": f"event:{new_event}", "conclusion_id": "progress-component", "source_version": "minutes@2",
                   "classification": "fact", "quote": "Revised progress"},
        "change": {"kind": "state", "block_id": "progress", "value": {"components": [{"id": "p1", "text": "Revised progress"}]}},
    })
    assert prepared.status_code == 200, prepared.text
    result = w.clients["agent"].post("/v1/task-writeback/actions", json=prepared.json()["command"])
    assert result.status_code == 200, result.text
    assert result.json()["readback"] == "verified"
    snapshot = w.clients["agent"].get(f"/v1/world/objects/{task}/state").json()["snapshot"]
    progress = next(b["value"] for b in snapshot["blocks"] if b["id"] == "progress")["components"][0]
    assert progress["text"] == "Revised progress"
    assert progress["artifacts"] == ["https://example.invalid/original"]


def test_the_personal_client_runs_against_an_independent_api_process_and_a_second_read_uses_the_new_field(world, tmp_path, monkeypatch):
    import json
    import socket
    import subprocess
    import sys
    import time
    import httpx
    from tkos_world_cli.task_writeback import main

    w = world.w
    task = w.act("owner", "world_create_object", params={
        "domain_id": world.ids["domains"]["eo"], "object_type": "Task",
        "payload": {"title": "Synthetic HTTP Task", "parent_ref": w.ref(world.made["M_prog"]), "blocks": {}},
    })["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    event = w.act("ic", "world_record_event", params={
        "category": "meeting", "subject_refs": [w.ref(task)], "occurred_at": _time(-1),
        "content": {"text": "Synthetic decision: add a readable receipt criterion."},
    })["event_id"]
    source, saved = tmp_path / "http-source.json", tmp_path / "http-operation.json"
    source.write_text(json.dumps({"task_id": task,
        "source": {"event_ref": f"event:{event}", "conclusion_id": "http-criterion", "source_version": "synthetic-minutes@1",
                   "classification": "decision", "quote": "Add a readable receipt criterion."},
        "change": {"kind": "component", "block_id": "definition", "component_id": "receipt-http",
                   "create_type": "acceptance_criterion", "changes": {"text": "A readable receipt is required."}},
    }))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        child_env = {key: value for key, value in os.environ.items() if key not in {"MIGRATION_DATABASE_URL", "TEST_ADMIN_DATABASE_URL"}}
        child_env["DATABASE_URL"] = os.environ.get("APP_DATABASE_URL", os.environ["DATABASE_URL"])
        with subprocess.Popen([sys.executable, "-m", "uvicorn", "memory_service_app.main:app", "--fd", str(listener.fileno()),
                               "--log-level", "error"], env=child_env, pass_fds=(listener.fileno(),),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
            try:
                authorization = w.clients["ic"].headers["Authorization"]
                with httpx.Client(base_url=base, headers={"Authorization": authorization}, timeout=0.3) as http:
                    for _ in range(40):
                        try:
                            if http.get("/v1/whoami").status_code == 200:
                                break
                        except httpx.RequestError:
                            pass
                        time.sleep(0.05)
                    else:
                        pytest.fail("The isolated API did not become ready.")
                    monkeypatch.setenv("TKOS_WORLD_API_URL", base)
                    monkeypatch.setenv("TKOS_WORLD_TOKEN", authorization.removeprefix("Bearer "))
                    assert main(["prepare", str(source), "--save", str(saved)]) == 0
                    digest = json.loads(saved.read_text())["card"]["command"]["approval_digest"]
                    args = ["apply", str(saved), "--approve", digest, "--confirmed", "Agree to this one receipt criterion."]
                    assert main(args) == 0
                    receipt_id = json.loads(saved.read_text())["result"]["receipt"]["receipt_id"]
                    assert main(args) == 0
                    assert json.loads(saved.read_text())["result"]["receipt"]["receipt_id"] == receipt_id
                    current = http.get(f"/v1/task-writeback/tasks/{task}").json()
                    criterion = next(c for b in current["task"]["business"]["blocks"] if b["id"] == "definition"
                                     for c in b["components"] if c["id"] == "receipt-http")
                    assert criterion["text"] == "A readable receipt is required."
                    assert criterion["refs"][0]["ref"] == f"event:{event}"
            finally:
                process.terminate()
                process.wait(timeout=10)


def test_task_quality_names_missing_fields_and_does_not_invent_a_freshness_policy(world):
    w, task = world.w, world.made["T_unassigned"]
    answer = w.clients["ic"].get(f"/v1/task-writeback/tasks/{task}")
    assert answer.status_code == 200, answer.text
    quality = answer.json()["quality"]
    codes = {finding["code"] for finding in quality["findings"]}
    assert {"missing_responsible", "missing_outcome", "missing_acceptance", "freshness_policy_unset"} <= codes
    assert quality["policy"]["max_age_hours"] is None
    assert quality["ruleset"] == "task-quality/0.1"
    assert any(field["target"] == {"kind": "component", "block_id": "definition", "component_id": None,
                                   "create_type": "outcome", "attribute": None} for field in quality["fields"])
    assert not any(finding["kind"] == "stale" for finding in quality["findings"])
    checked = w.clients["ic"].get(f"/v1/task-writeback/tasks/{task}?max_age_hours=24")
    assert checked.json()["quality"]["policy"]["max_age_hours"] == 24
    assert "freshness_policy_unset" not in {f["code"] for f in checked.json()["quality"]["findings"]}
