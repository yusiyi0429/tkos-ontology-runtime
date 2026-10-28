"""The personal application uses the existing Task actions on isolated PostgreSQL."""
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from memory_service_runtime.governed import canon, control
from tests.test_world_v03_lifecycle_db import _run


pytestmark = [pytest.mark.db, pytest.mark.owner]


@pytest.fixture
def candidate(world):
    w = world.w
    task = w.create("owner", "Task", "eo", {"title": "Synthetic dialogue Task", "parent_ref": w.ref(world.made["M_est"]),
                    "blocks": {"definition": {"components": [
        {"id": "app-criterion", "type": "acceptance_criterion", "text": "Synthetic: test passes.",
         "artifacts": ["https://example.invalid/original-acceptance"]},
    ]}}})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    w.act("ic", "world_confirm_task_plan", task)
    event = w.act("ic", "world_record_event", params={
        "category": "other", "subject_refs": [w.ref(task)], "occurred_at": datetime.now(timezone.utc).isoformat(),
        "content": {"text": "Synthetic decision: require a readable acceptance receipt."},
    })["event_id"]
    prepared = w.clients["ic"].post("/v1/world-app/task-changes/prepare", json={
        "task_id": task,
        "source": {"event_ref": f"event:{event}", "conclusion_id": "app-criterion-1", "source_version": "report@1",
                   "classification": "decision", "quote": "Require a readable acceptance receipt."},
        "change": {"kind": "component", "block_id": "definition", "component_id": "app-criterion",
                   "changes": {"text": "Synthetic: a readable acceptance receipt is required."}},
    })
    assert prepared.status_code == 200, prepared.text
    card = prepared.json()
    assert card["status"] == "requires_confirmation"
    assert card["before"]["text"] == "Synthetic: test passes."
    request = card["request"]
    assert request["binding"] == {"scope_id": world.ids["scope_id"], "principal_id": world.pid["ic"]}
    submission = {"request": request, "confirmation": {
        "mode": "current_dialogue", "decision": "confirm", "approved_digest": request["digest"],
        "text": "Confirm this one criterion change.", "confirmed_at": datetime.now(timezone.utc).isoformat(),
    }}
    return SimpleNamespace(w=w, task=task, event=event, card=card, submission=submission)


def test_a_person_confirms_one_bound_task_change_and_finds_the_same_receipt_after_a_lost_reply(world, candidate):
    w, task, event, submission = candidate.w, candidate.task, candidate.event, candidate.submission
    written = w.clients["ic"].post("/v1/world-app/task-changes/actions", json=submission)
    assert written.status_code == 200, written.text
    assert written.json()["readback"] == "verified"
    assert written.json()["status"] == "written_awaiting_governance"
    receipt = written.json()["receipt"]
    assert receipt["actor_id"] == world.pid["ic"]
    # Reconcile the exact request without requiring the lost response's receipt id.
    verified = w.clients["ic"].post("/v1/world-app/task-changes/verify", json={"submission": submission})
    assert verified.status_code == 200, verified.text
    assert verified.json()["recorded"] is True
    assert verified.json()["receipt"]["receipt_id"] == receipt["receipt_id"]
    replay = w.clients["ic"].post("/v1/world-app/task-changes/actions", json=submission)
    assert replay.status_code == 200, replay.text
    assert replay.json()["receipt"]["receipt_id"] == receipt["receipt_id"]
    read = w.clients["ic"].get(f"/v1/task-writeback/tasks/{task}").json()
    criterion = next(c for b in read["task"]["business"]["blocks"] if b["id"] == "definition"
                     for c in b["components"] if c["id"] == "app-criterion")
    assert criterion["text"] == "Synthetic: a readable acceptance receipt is required."
    assert criterion["artifacts"] == ["https://example.invalid/original-acceptance"]
    assert f"event:{event}" in [ref["ref"] for ref in criterion["refs"]]
    assert read["task"]["business"]["pending_change"] is not None


@pytest.mark.parametrize("change", [None, {"mode": "scheduled"}, {"decision": "reject"},
                                    {"text": " \n "}, {"approved_digest": "0" * 64}])
def test_absent_automatic_rejected_or_unbound_confirmation_does_not_execute(candidate, change):
    body = deepcopy(candidate.submission)
    if change is None:
        body.pop("confirmation")
    else:
        body["confirmation"].update(change)
    response = candidate.w.clients["ic"].post("/v1/world-app/task-changes/actions", json=body)
    assert response.status_code == 422, response.text
    assert candidate.w.read(candidate.task)["business"]["object_version"] == candidate.card["baseline"]["object_version"]


@pytest.mark.parametrize("who", ["owner", "agent"])
@pytest.mark.parametrize("operation", ["actions", "verify"])
def test_a_different_person_or_service_cannot_reuse_the_request(candidate, who, operation):
    body = candidate.submission if operation == "actions" else {"submission": candidate.submission}
    response = candidate.w.clients[who].post(f"/v1/world-app/task-changes/{operation}", json=body)
    assert response.status_code == 403, response.text


def test_a_request_from_another_company_is_refused_even_with_a_matching_digest(candidate):
    body = deepcopy(candidate.submission)
    body["request"]["binding"]["scope_id"] = str(uuid4())
    body["request"]["digest"] = canon.digest({key: value for key, value in body["request"].items() if key != "digest"})
    body["confirmation"]["approved_digest"] = body["request"]["digest"]
    response = candidate.w.clients["ic"].post("/v1/world-app/task-changes/actions", json=body)
    assert response.status_code == 403, response.text


@pytest.mark.parametrize("change", ["revision", "source_correction"])
def test_competing_versions_and_corrected_sources_require_a_new_review(candidate, change):
    w, task = candidate.w, candidate.task
    if change == "revision":
        w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"plan": {"text": "A competing plan."}}}})
    else:
        w.act("ic", "world_record_event", params={
            "category": "correction", "subject_refs": [w.ref(task)], "occurred_at": datetime.now(timezone.utc).isoformat(),
            "supersedes_event_id": candidate.event, "content": {"text": "The original report was incorrect."}})
    response = w.clients["ic"].post("/v1/world-app/task-changes/actions", json=candidate.submission)
    assert response.status_code == 409 and response.json()["error"]["code"] == "VERSION_CONFLICT", response.text
    proof = w.clients["ic"].post("/v1/world-app/task-changes/verify", json={"submission": candidate.submission})
    assert proof.status_code == 200 and proof.json()["recorded"] is False and proof.json()["stale_baseline"] is True


def test_read_only_person_can_verify_but_cannot_commit_or_replay(world, candidate, tmp_path):
    from fastapi.testclient import TestClient
    from memory_service_app.main import app

    path = tmp_path / "read.token"
    _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"], label="application read test",
         expires_in_days=1, read_only=True, token_file=str(path))
    reader = TestClient(app, headers={"Authorization": f"Bearer {path.read_text().strip()}"})
    path.unlink()
    assert candidate.w.clients["ic"].post("/v1/world-app/task-changes/actions", json=candidate.submission).status_code == 200
    refused = reader.post("/v1/world-app/task-changes/actions", json=candidate.submission)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "READ_ONLY_CREDENTIAL"
    proof = reader.post("/v1/world-app/task-changes/verify", json={"submission": candidate.submission})
    assert proof.status_code == 200 and proof.json()["recorded"] is True, proof.text


def test_a_revoked_second_client_cannot_verify_or_replay_the_persons_original_request(world, candidate, tmp_path):
    from fastapi.testclient import TestClient
    from memory_service_app.main import app

    path = tmp_path / "other-client.token"
    issued = _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"], label="application other client",
                  expires_in_days=1, token_file=str(path))
    other = TestClient(app, headers={"Authorization": f"Bearer {path.read_text().strip()}"})
    path.unlink()
    first = other.post("/v1/world-app/task-changes/actions", json=candidate.submission)
    assert first.status_code == 200, first.text
    _run(control.revoke_credential, scope_id=world.ids["scope_id"], credential_id=issued["credential_id"])
    assert other.post("/v1/world-app/task-changes/actions", json=candidate.submission).status_code == 401
    assert other.post("/v1/world-app/task-changes/verify", json={"submission": candidate.submission}).status_code == 401
    original = candidate.w.clients["ic"].post("/v1/world-app/task-changes/verify", json={"submission": candidate.submission})
    assert original.status_code == 200 and original.json()["receipt"]["receipt_id"] == first.json()["receipt"]["receipt_id"]


def test_an_identical_key_with_changed_confirmation_is_not_a_retry(candidate):
    w = candidate.w
    original = w.clients["ic"].post("/v1/world-app/task-changes/actions", json=candidate.submission)
    assert original.status_code == 200, original.text
    changed = deepcopy(candidate.submission)
    changed["confirmation"]["text"] = "A different reported decision is not an identical submission."
    refused = w.clients["ic"].post("/v1/world-app/task-changes/actions", json=changed)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT", refused.text


@pytest.mark.parametrize("kind", ["state", "depends_on"])
def test_state_and_dependency_changes_use_the_same_personal_confirmation_and_readback(world, candidate, kind):
    w, task = candidate.w, candidate.task
    source = w.act("ic", "world_record_event", params={
        "category": "other", "subject_refs": [w.ref(task)], "occurred_at": datetime.now(timezone.utc).isoformat(),
        "content": {"text": "Synthetic decision: one controlled Task update."}})["event_id"]
    if kind == "state":
        w.act("ic", "world_refresh_state", params={"payload": {
            "subject_ref": w.ref(task), "as_of": datetime.now(timezone.utc).isoformat(), "title": "Earlier synthetic state",
            "payload_type": "execution_state", "source_event_refs": [f"event:{source}"],
            "blocks": {"blockers": {"text": "Still waiting for B", "refs": [f"event:{source}"]}}}})
        change = {"kind": "state", "block_id": "progress", "value": {"text": "The interface test passed."}}
    else:
        change = {"kind": "depends_on", "add": [w.ref(world.made["T_unassigned"])]}
    prepared = w.clients["ic"].post("/v1/world-app/task-changes/prepare", json={
        "task_id": task, "source": {"event_ref": f"event:{source}", "conclusion_id": f"{kind}-1", "source_version": "report@1",
                                   "classification": "decision", "quote": "One controlled Task update."}, "change": change})
    assert prepared.status_code == 200, prepared.text
    request = prepared.json()["request"]
    submission = {"request": request, "confirmation": {**candidate.submission["confirmation"],
                  "approved_digest": request["digest"], "text": f"Confirm the one {kind} update."}}
    result = w.clients["ic"].post("/v1/world-app/task-changes/actions", json=submission)
    assert result.status_code == 200 and result.json()["readback"] == "verified", result.text
    proof = w.clients["ic"].post("/v1/world-app/task-changes/verify", json={"submission": submission})
    assert proof.status_code == 200 and proof.json()["receipt"]["receipt_id"] == result.json()["receipt"]["receipt_id"], proof.text
    if kind == "state":
        assert result.json()["status"] == "written_unconfirmed_state"
        current = w.clients["ic"].get(f"/v1/task-writeback/tasks/{task}").json()["task"]["records"]["latest_state"]
        assert next(block for block in current["blocks"] if block["id"] == "blockers")["value"]["text"] == "Still waiting for B"
    else:
        current = w.read(task)["business"]["relations"]
        assert next(item for item in current if item["field"] == "depends_on")["value"][0]["ref"] == change["add"][0]
