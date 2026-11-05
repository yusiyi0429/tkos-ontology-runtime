"""An application result supplies its exact existing read-only verification command."""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_app_db import candidate  # noqa: F401
from tests.test_world_app_sources_db import source_router, _prepared_definition, _confirm, _select, _increment  # noqa: F401
from tests.test_world_v03_lifecycle_db import _run
from memory_service_runtime.governed import canon, control


pytestmark = [pytest.mark.db, pytest.mark.owner]


def test_application_receipt_can_be_verified_by_an_authorized_independent_reader(world, candidate, tmp_path):
    from fastapi.testclient import TestClient
    from memory_service_app.main import app

    path = tmp_path / "reader.token"
    _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["owner"],
         label="Synthetic independent application reader", expires_in_days=1, read_only=True, token_file=str(path))
    reader = TestClient(app, headers={"Authorization": f"Bearer {path.read_text().strip()}"})
    path.unlink()
    human = world.w.clients["ic"]
    written = human.post("/v1/world-app/task-changes/actions", json=candidate.submission)
    assert written.status_code == 200
    assert written.json()["readback"] == "verified"
    legacy = reader.post("/v1/task-writeback/verify", json={"command": candidate.card["command"]})
    assert legacy.status_code == 200 and legacy.json()["recorded"] is False
    command = written.json()["verification_command"]
    observed = reader.post("/v1/task-writeback/verify", json={
        "command": command, "receipt_id": written.json()["receipt"]["receipt_id"]})
    assert observed.status_code == 200
    assert observed.json()["recorded"] is True and observed.json()["readback"] == "verified"
    recovered = human.post("/v1/world-app/task-changes/verify", json={"submission": candidate.submission})
    assert recovered.status_code == 200 and recovered.json()["verification_command"] == command
    changed = deepcopy(command)
    changed["action"]["reason"] += " altered"
    denied = reader.post("/v1/task-writeback/verify", json={
        "command": changed, "receipt_id": written.json()["receipt"]["receipt_id"]})
    assert denied.status_code in {409, 422}


def test_application_verification_binds_the_actual_receipt_to_the_original_prepared_change(world, candidate):
    human = world.w.clients["ic"]
    written = human.post("/v1/world-app/task-changes/actions", json=candidate.submission)
    assert written.status_code == 200
    command = written.json()["verification_command"]
    body = {"command": command, "expected_command": candidate.card["command"]}
    observed = human.post("/v1/task-writeback/verify", json=body)
    assert observed.status_code == 200
    assert observed.json()["recorded"] is True and observed.json()["readback"] == "verified"
    for part in ("source", "baseline", "field"):
        changed = deepcopy(candidate.card["command"])
        if part == "source":
            changed["source"]["source_version"] = "another-version"
        elif part == "baseline":
            changed["baseline"]["event_count"] += 1
        else:
            changed["action"]["params"]["payload"]["blocks"]["definition"]["components"][0]["text"] = "Another outcome"
        changed["approval_digest"] = canon.digest({key: value for key, value in changed.items() if key != "approval_digest"})
        refused = human.post("/v1/task-writeback/verify", json={**body, "expected_command": changed})
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "RECEIPT_MISMATCH"


def test_a_source_new_component_mapping_is_verified_by_a_different_person_without_disclosing_private_sources(world, tmp_path):
    from fastapi.testclient import TestClient
    from memory_service_app.main import app

    task, selected, body, record = _prepared_definition(world, "synthetic-chat-proposal")
    human = world.w.clients["ic"]
    managed = record["task_request"]
    card = human.post("/v1/task-writeback/prepare", json={
        "task_id": task, "source": managed["command"]["source"],
        "change": {"kind": "component", "block_id": "definition", "component_id": "repair-original",
                   "create_type": "outcome", "changes": {"text": "A concrete proposed outcome."}}}).json()
    assert card["before"] is None
    submission = _confirm(managed)
    written = human.post("/v1/world-app/task-changes/actions", json=submission)
    assert written.status_code == 200
    path = tmp_path / "source-reader.token"
    _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["owner"],
         label="Synthetic independent source receipt reader", expires_in_days=1, read_only=True, token_file=str(path))
    reader = TestClient(app, headers={"Authorization": f"Bearer {path.read_text().strip()}"})
    path.unlink()
    assert reader.get(f"/v1/world-app/sources/{selected['selection_id']}").status_code == 404
    request = {"command": written.json()["verification_command"], "expected_command": card["command"]}
    observed = reader.post("/v1/task-writeback/verify", json=request)
    assert observed.status_code == 200
    assert observed.json()["recorded"] is True and observed.json()["readback"] == "verified"
    assert "mapping_digest" not in observed.json() and "mapping" not in observed.json()
    replay = human.post("/v1/world-app/task-changes/actions", json=submission)
    assert replay.status_code == 200 and replay.json()["receipt"]["receipt_id"] == written.json()["receipt"]["receipt_id"]
    recovered = human.post("/v1/world-app/task-changes/verify", json={"submission": submission})
    assert recovered.status_code == 200 and recovered.json()["recorded"] is True
    for receipt_id in (str(uuid4()), record["source_receipt"]["receipt_id"]):
        refused = reader.post("/v1/task-writeback/verify", json={**request, "receipt_id": receipt_id})
        assert refused.status_code in {404, 409}
    forged = deepcopy(request)
    forged["command"]["action"]["reason"] += " forged"
    forged["command"]["approval_digest"] = canon.digest({key: value for key, value in forged["command"].items() if key != "approval_digest"})
    refused = reader.post("/v1/task-writeback/verify", json={**forged, "receipt_id": written.json()["receipt"]["receipt_id"]})
    assert refused.status_code == 409
    from tests.test_world_event_search_db import _provision, SPEC_B
    _, tokens = _provision(tmp_path, "receipt-other", SPEC_B)
    outsider = TestClient(app, headers={"Authorization": f"Bearer {tokens['ceo']}"})
    assert outsider.post("/v1/task-writeback/verify", json=request).status_code in {403, 404}
    world.w.act("ic", "world_record_event", params={"category": "correction", "subject_refs": [world.w.ref(task)],
        "occurred_at": datetime.now(timezone.utc).isoformat(), "supersedes_event_id": record["source_receipt"]["result"]["event_id"],
        "content": {"text": "Synthetic source correction; original claim must be rechecked."}})
    changed = reader.post("/v1/task-writeback/verify", json=request)
    assert changed.status_code == 200 and changed.json()["source_status"] == "superseded"
    assert changed.json()["status"] == "written_source_superseded"


@pytest.mark.parametrize("path", ["direct", "source_collision"])
def test_a_successful_same_value_overwrite_cannot_claim_a_new_component_proposal(world, path):
    w, human = world.w, world.w.clients["ic"]
    item_id = f"synthetic-collision-{path}"
    existing_id = "source-" + canon.digest({"item": item_id, "field": "new:definition/outcome"})[:32]
    task = w.create("owner", "Task", "eo", {"title": "Synthetic retained component", "parent_ref": w.ref(world.made["M_est"]),
        "blocks": {"definition": {"components": [{"id": existing_id, "type": "outcome", "text": "Retain this original result."}]}}})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    if path == "source_collision":
        selected = _select(human, task)
        imported = human.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=_increment(
            w, task, item_id=item_id, field="new:definition/outcome", value="The same proposed result.", classification="decision"))
        assert imported.status_code == 200
        request = imported.json()["imports"][0]["task_request"]
    else:
        event = w.act("ic", "world_record_event", params={"category": "other", "subject_refs": [w.ref(task)],
            "occurred_at": datetime.now(timezone.utc).isoformat(), "content": {"text": "The same proposed result."}})["event_id"]
        request = human.post("/v1/world-app/task-changes/prepare", json={"task_id": task,
            "source": {"event_ref": f"event:{event}", "conclusion_id": item_id, "source_version": "v1",
                       "classification": "decision", "quote": "The same proposed result."},
            "change": {"kind": "component", "block_id": "definition", "component_id": existing_id,
                       "changes": {"text": "The same proposed result."}}}).json()["request"]
    original = human.post("/v1/task-writeback/prepare", json={"task_id": task, "source": request["command"]["source"],
        "change": {"kind": "component", "block_id": "definition", "component_id": "repair-new",
                   "create_type": "outcome", "changes": {"text": "The same proposed result."}}}).json()
    assert original["before"] is None
    written = human.post("/v1/world-app/task-changes/actions", json=_confirm(request))
    assert written.status_code == 200 and written.json()["readback"] == "verified"
    proof = human.post("/v1/task-writeback/verify", json={"command": written.json()["verification_command"], "expected_command": original["command"]})
    assert proof.status_code == 409 and proof.json()["error"]["code"] == "RECEIPT_MISMATCH"


@pytest.mark.parametrize("path", ["direct", "source"])
def test_state_repreparation_keeps_business_fields_exact_while_reading_the_actual_composition_time(world, path):
    w, human = world.w, world.w.clients["ic"]
    task = w.create("owner", "Task", "eo", {"title": "Synthetic state receipt", "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    quote = "The activity is scheduled for 2026-10-31."
    item_id = "state-" + path
    event = w.act("ic", "world_record_event", params={"category": "other", "subject_refs": [w.ref(task)],
        "occurred_at": datetime.now(timezone.utc).isoformat(), "content": {"text": canon.canonicalize({
            "taskRepair": item_id, "taskId": task, "source": {"version": "v1", "quote": quote},
            "proposedChange": {"field": "当前进展", "value": quote}, "classification": "fact"}).decode()}})["event_id"]
    incoming = {"task_id": task, "source": {"event_ref": f"event:{event}", "conclusion_id": item_id,
        "source_version": "v1", "classification": "fact", "quote": quote, "locator": None},
        "change": {"kind": "state", "block_id": "current_state", "value": {"text": quote}}}
    original = human.post("/v1/task-writeback/prepare", json=incoming).json()["command"]
    if path == "direct":
        reviewed = human.post("/v1/world-app/task-changes/prepare", json=incoming).json()["request"]
        submitted = human.post("/v1/world-app/task-changes/actions", json=_confirm(reviewed))
        assert submitted.status_code == 200
        written = submitted.json()
        command = written["verification_command"]
    else:
        selected = _select(human, task)
        body = _increment(w, task, item_id=item_id, field="state/current_state", value=quote)
        item = body["increment"]["items"][0]
        events = human.get(f"/v1/world/objects/{task}/events").json()["events"]
        source = next(row for row in events if row["event_id"] == event)
        item.update(quote=quote, locator=None, source_event_ref=f"event:{event}", occurred_at=source["occurred_at"])
        imported = human.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)
        assert imported.status_code == 200 and imported.json()["imports"][0]["status"] == "completed"
        record = imported.json()["imports"][0]
        written = record["result"]
        command = written["verification_command"]
        assert command == record["task_request"]["command"]
    assert command["action"]["params"]["payload"]["as_of"] != original["action"]["params"]["payload"]["as_of"]
    body = {"command": command, "expected_command": original}
    observed = w.clients["owner"].post("/v1/task-writeback/verify", json=body)
    assert observed.status_code == 200
    assert observed.json()["recorded"] is True and observed.json()["readback"] == "verified"
    state = human.get(f"/v1/task-writeback/tasks/{task}").json()["task"]["records"]["latest_state"]
    assert datetime.fromisoformat(state["as_of"]) == datetime.fromisoformat(command["action"]["params"]["payload"]["as_of"])
    changed = deepcopy(original)
    changed["action"]["params"]["payload"]["blocks"]["current_state"]["text"] = "The activity is scheduled for 2026-11-01."
    changed["approval_digest"] = canon.digest({key: value for key, value in changed.items() if key != "approval_digest"})
    refused = human.post("/v1/task-writeback/verify", json={**body, "expected_command": changed})
    assert refused.status_code == 409
    forged = deepcopy(command)
    forged["action"]["params"]["payload"]["as_of"] = original["action"]["params"]["payload"]["as_of"]
    forged["approval_digest"] = canon.digest({key: value for key, value in forged.items() if key != "approval_digest"})
    refused = human.post("/v1/task-writeback/verify", json={"command": forged, "expected_command": original, "receipt_id": written["receipt"]["receipt_id"]})
    assert refused.status_code == 409


def test_a_custom_snapshot_date_is_not_treated_as_generated_composition_metadata(candidate):
    human = candidate.w.clients["ic"]
    original = human.post("/v1/task-writeback/prepare", json={"task_id": candidate.task,
        "source": candidate.card["command"]["source"], "change": {"kind": "state", "block_id": "current_state",
        "value": {"text": "A deliberately dated historical statement."}}}).json()["command"]
    original["action"]["params"]["payload"]["title"] = "User-selected historical snapshot"
    original["approval_digest"] = canon.digest({key: value for key, value in original.items() if key != "approval_digest"})
    actual = deepcopy(original)
    actual["action"]["params"]["payload"]["as_of"] = datetime.now(timezone.utc).isoformat()
    actual["approval_digest"] = canon.digest({key: value for key, value in actual.items() if key != "approval_digest"})
    written = human.post("/v1/task-writeback/actions", json=actual)
    assert written.status_code == 200 and written.json()["readback"] == "verified"
    exact = human.post("/v1/task-writeback/verify", json={"command": actual})
    assert exact.status_code == 200 and exact.json()["recorded"] is True
    refused = human.post("/v1/task-writeback/verify", json={"command": actual, "expected_command": original})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "RECEIPT_MISMATCH"


LEGACY_STATE_TITLE = "Task state from a meeting conclusion"


def _redigested(command):
    command["approval_digest"] = canon.digest({key: value for key, value in command.items() if key != "approval_digest"})
    return command


def _prepared_state(world, label):
    w, human = world.w, world.w.clients["ic"]
    task = w.create("owner", "Task", "eo", {"title": f"Synthetic state title {label}", "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    quote = "The activity is scheduled for 2026-10-31."
    event = w.act("ic", "world_record_event", params={"category": "other", "subject_refs": [w.ref(task)],
        "occurred_at": datetime.now(timezone.utc).isoformat(), "content": {"text": canon.canonicalize({
            "taskRepair": label, "taskId": task, "source": {"version": "v1", "quote": quote},
            "proposedChange": {"field": "当前进展", "value": quote}, "classification": "fact"}).decode()}})["event_id"]
    incoming = {"task_id": task, "source": {"event_ref": f"event:{event}", "conclusion_id": label,
        "source_version": "v1", "classification": "fact", "quote": quote, "locator": None},
        "change": {"kind": "state", "block_id": "current_state", "value": {"text": quote}}}
    prepare = lambda: human.post("/v1/task-writeback/prepare", json=incoming).json()["command"]
    return task, prepare


def _has_han(text):
    return any("一" <= char <= "鿿" for char in text)


def test_a_new_state_snapshot_has_a_chinese_title_that_members_read_back(world):
    human = world.w.clients["ic"]
    task, prepare = _prepared_state(world, "title-zh")
    command = prepare()
    title = command["action"]["params"]["payload"]["title"]
    assert _has_han(title) and title != LEGACY_STATE_TITLE
    written = human.post("/v1/task-writeback/actions", json=command)
    assert written.status_code == 200 and written.json()["readback"] == "verified"
    state = human.get(f"/v1/task-writeback/tasks/{task}").json()["task"]["records"]["latest_state"]
    assert state["title"] == title


def test_a_state_card_approved_under_the_english_title_still_verifies_after_the_rename(world):
    w, human = world.w, world.w.clients["ic"]
    _, prepare = _prepared_state(world, "title-legacy-reprepared")
    legacy = prepare()
    legacy["action"]["params"]["payload"]["title"] = LEGACY_STATE_TITLE
    _redigested(legacy)
    current = prepare()
    assert current["action"]["params"]["payload"]["as_of"] != legacy["action"]["params"]["payload"]["as_of"]
    assert current["action"]["params"]["payload"]["title"] != LEGACY_STATE_TITLE
    written = human.post("/v1/task-writeback/actions", json=current)
    assert written.status_code == 200 and written.json()["readback"] == "verified"
    observed = w.clients["owner"].post("/v1/task-writeback/verify", json={"command": current, "expected_command": legacy})
    assert observed.status_code == 200
    assert observed.json()["recorded"] is True and observed.json()["readback"] == "verified"


def test_a_state_command_approved_and_executed_under_the_english_title_still_verifies_after_the_rename(world):
    w, human = world.w, world.w.clients["ic"]
    _, prepare = _prepared_state(world, "title-legacy-executed")
    legacy = prepare()
    legacy["action"]["params"]["payload"]["title"] = LEGACY_STATE_TITLE
    _redigested(legacy)
    executed = deepcopy(legacy)
    executed["action"]["params"]["payload"]["as_of"] = datetime.now(timezone.utc).isoformat()
    _redigested(executed)
    assert executed["action"]["params"]["payload"]["as_of"] != legacy["action"]["params"]["payload"]["as_of"]
    written = human.post("/v1/task-writeback/actions", json=executed)
    assert written.status_code == 200 and written.json()["readback"] == "verified"
    observed = w.clients["owner"].post("/v1/task-writeback/verify", json={"command": executed, "expected_command": legacy})
    assert observed.status_code == 200
    assert observed.json()["recorded"] is True and observed.json()["readback"] == "verified"


def test_a_state_command_under_any_other_title_does_not_match_the_english_title_card(world):
    human = world.w.clients["ic"]
    _, prepare = _prepared_state(world, "title-forged")
    legacy = prepare()
    legacy["action"]["params"]["payload"]["title"] = LEGACY_STATE_TITLE
    _redigested(legacy)
    forged = deepcopy(legacy)
    forged["action"]["params"]["payload"]["title"] = "Something the reviewer never approved"
    forged["action"]["params"]["payload"]["as_of"] = datetime.now(timezone.utc).isoformat()
    _redigested(forged)
    written = human.post("/v1/task-writeback/actions", json=forged)
    assert written.status_code == 200 and written.json()["readback"] == "verified"
    refused = human.post("/v1/task-writeback/verify", json={"command": forged, "expected_command": legacy})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "RECEIPT_MISMATCH"
