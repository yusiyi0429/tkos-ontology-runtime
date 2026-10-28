"""Ordinary record commands retain their original core hash across client recovery."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from memory_service_runtime.governed.models import ActionRequest
from memory_service_runtime.governed import control
from tests.test_world_app_requests_db import client, personal_plan_request, prepared_task
from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_v03_lifecycle_db import _run


pytestmark = [pytest.mark.db, pytest.mark.owner]


def record_command(world, *, refs=()):
    w, task = world.w, world.made["T_assigned"]
    command = {"action_type": "world_record_event", "contract_version": "tkos.world/0.3", "target": None,
               "expected_versions": [], "idempotency_key": "manual-record-" + uuid4().hex,
               "reason": "Agent write through tkos-world-mcp", "params": {
                   "category": "other", "subject_refs": [w.ref(task)],
                   "occurred_at": datetime.now(timezone.utc).isoformat(),
                   "content": {"text": "Synthetic ordinary progress; not a formal completion.", "refs": list(refs)},
                   "declaration": {"scene": w.ref(task), "trigger": "Explicit request to record this ordinary fact",
                                   "human_acceptance": {"required": False}},
               }}
    prepared = w.clients["ic"].post("/v1/actions/prepare", json=command)
    assert prepared.status_code == 200 and prepared.json()["expected_versions"] == [], prepared.text
    return task, command


def test_a_saved_ordinary_record_is_not_executed_until_another_client_continues_the_same_command(world):
    task, command = record_command(world)
    first = client(world)
    saved = first.post("/v1/world-app/work-items", json={
        "idempotency_key": "save-ordinary-record-0001", "title": "Record ordinary progress", "record_command": command,
    })
    assert saved.status_code == 200, saved.text
    item = saved.json()["item"]
    assert item["status"] == "prepared" and item.get("submission") is None
    assert item["request"]["command"] == ActionRequest.model_validate(command).model_dump(mode="json")
    assert item["request"]["binding"] == {"scope_id": world.ids["scope_id"], "principal_id": world.pid["ic"]}
    path = f"/v1/world-app/work-items/{item['item_id']}"
    proof = first.get(path + "/result")
    assert proof.status_code == 200 and proof.json()["verification"]["recorded"] is False, proof.text
    # The pinned historical subject remains a legal fact reference after a newer revision.
    world.w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"plan": {"text": "A newer plan revision."}}}})
    version = world.w.read(task)["business"]["object_version"]
    written = client(world, agent="agent-b").post(path + "/submit", json={"expected_version": item["version"]})
    assert written.status_code == 200, written.text
    result = written.json()["item"]["result"]
    assert result["status"] == "recorded_unconfirmed" and result["readback"] == "verified"
    assert result["event"]["subject_refs"][0]["ref"] == command["params"]["subject_refs"][0]
    assert result["event"]["content"]["text"] == command["params"]["content"]["text"]
    assert world.w.read(task)["business"]["object_version"] == version


def test_a_legacy_committed_record_is_bound_and_recovered_without_adding_confirmation_or_another_event(world):
    task, command = record_command(world)
    legacy = world.w.clients["ic"].post("/v1/actions", json=command)
    assert legacy.status_code == 200, legacy.text
    receipt = legacy.json()
    api = client(world)
    saved = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "legacy-record-recovery-0001", "title": "Find the original record", "record_command": command,
    })
    assert saved.status_code == 200, saved.text
    item = saved.json()["item"]
    assert item["status"] == "prepared" and item.get("submission") is None
    assert item["request"]["command"]["reason"] == command["reason"]
    assert item["request"]["command"]["idempotency_key"] == command["idempotency_key"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    second = client(world, agent="agent-b")
    read = second.get(path + "/result")
    assert read.status_code == 200 and read.json()["verification"]["receipt"]["receipt_id"] == receipt["receipt_id"], read.text
    recovered = second.post(path + "/recover", json={"expected_version": 1})
    assert recovered.status_code == 200, recovered.text
    restored = recovered.json()["item"]
    assert restored["result"]["receipt"]["receipt_id"] == receipt["receipt_id"]
    assert restored["result"]["formality"] == "unconfirmed_fact"
    assert "confirmation" not in restored["submission"]
    retried = second.post(path + "/retry", json={"expected_version": restored["version"]})
    assert retried.status_code == 200, retried.text
    assert retried.json()["item"]["result"]["receipt"]["receipt_id"] == receipt["receipt_id"]
    events = world.w.clients["ic"].get(f"/v1/world/objects/{task}/events").json()["events"]
    assert len([event for event in events if event["action_id"] == receipt["receipt_id"]]) == 1


def test_a_successful_correction_does_not_mark_its_old_target_as_invalid_evidence(world):
    _task, original = record_command(world)
    old = world.w.clients["ic"].post("/v1/actions", json=original)
    assert old.status_code == 200
    _task, correction = record_command(world)
    correction["params"].update(category="correction", supersedes_event_id=old.json()["result"]["event_id"])
    correction["params"]["content"]["text"] = "Synthetic correction: the original progress report was inaccurate."
    api = client(world)
    saved = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "correction-target-guard-0001", "title": "Correct a prior report", "record_command": correction})
    assert saved.status_code == 200
    item = saved.json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    written = api.post(path + "/submit", json={"expected_version": item["version"]})
    assert written.status_code == 200
    result = written.json()["item"]["result"]
    assert result["readback"] == "verified" and result["record_status"] == "active"
    assert result["source_status"] == "not_cited" and result["status"] == "recorded_unconfirmed"
    proof = api.get(path + "/result")
    assert proof.status_code == 200 and proof.json()["verification"]["source_status"] == "not_cited"
    recovered = api.post(path + "/recover", json={"expected_version": written.json()["item"]["version"]})
    assert recovered.status_code == 200
    assert recovered.json()["item"]["result"]["receipt"]["receipt_id"] == result["receipt"]["receipt_id"]


def test_ordinary_commands_remain_private_and_do_not_accept_an_important_operation_confirmation(world, tmp_path):
    _task, command = record_command(world)
    api = client(world)
    saved = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "private-ordinary-record-0001", "title": "Keep one ordinary intent", "record_command": command,
    }).json()["item"]
    path = f"/v1/world-app/work-items/{saved['item_id']}"
    confirmation = {"mode": "current_dialogue", "decision": "confirm", "approved_digest": saved["request"]["digest"],
                    "text": "This is not a formal change approval.", "confirmed_at": datetime.now(timezone.utc).isoformat()}
    assert api.post(path + "/confirm", json={"expected_version": 1, "confirmation": confirmation}).status_code == 422
    assert api.post(path + "/submit", json={"expected_version": 1, "confirmation": confirmation}).status_code == 422
    other = client(world, who="owner")
    assert other.get(path).status_code == 404
    assert other.post(path + "/submit", json={"expected_version": 1}).status_code == 404
    assert other.post("/v1/world-app/work-items", json={
        "idempotency_key": "borrowed-bound-record-0001", "title": "Must not borrow", "request": saved["request"],
    }).status_code == 403
    token_file = tmp_path / "ordinary-reader.token"
    _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"],
         label="synthetic-ordinary-reader", expires_in_days=1, token_file=str(token_file), read_only=True)
    reader = client(world)
    reader.headers["Authorization"] = "Bearer " + token_file.read_text().strip()
    token_file.unlink()
    assert reader.post("/v1/world-app/work-items", json={
        "idempotency_key": "readonly-bound-record-0001", "title": "Cannot save", "record_command": command,
    }).status_code == 403
    assert reader.post(path + "/submit", json={"expected_version": 1}).status_code == 403
    assert reader.get(path + "/result").status_code == 200
    written = api.post(path + "/submit", json={"expected_version": 1})
    assert written.status_code == 200, written.text
    proof = reader.get(path + "/result")
    assert proof.status_code == 200 and proof.json()["verification"]["recorded"] is True, proof.text
    assert proof.json()["verification"]["receipt"]["receipt_id"] == written.json()["item"]["result"]["receipt"]["receipt_id"]


def test_source_correction_stops_an_uncommitted_record_without_replacing_its_original_binding(world):
    task, source_command = record_command(world)
    source = world.w.clients["ic"].post("/v1/actions", json=source_command).json()["result"]["event_id"]
    _task, command = record_command(world, refs=[f"event:{source}"])
    api = client(world)
    body = {"idempotency_key": "corrected-record-source-0001", "title": "Review changed source", "record_command": command}
    item = api.post("/v1/world-app/work-items", json=body).json()["item"]
    world.w.act("ic", "world_record_event", params={
        "category": "correction", "subject_refs": [world.w.ref(task)], "occurred_at": datetime.now(timezone.utc).isoformat(),
        "supersedes_event_id": source, "content": {"text": "Synthetic corrected source evidence."},
    })
    same = api.post("/v1/world-app/work-items", json=body)
    assert same.status_code == 200 and same.json()["item"]["request"] == item["request"], same.text
    path = f"/v1/world-app/work-items/{item['item_id']}"
    failed = api.post(path + "/submit", json={"expected_version": 1})
    assert failed.status_code == 409, failed.text
    stale = api.get(path).json()["item"]
    assert stale["status"] == "stale" and stale["verification"]["recorded"] is False
    assert api.post(path + "/retry", json={"expected_version": stale["version"]}).status_code == 409


def test_a_recorded_fact_retains_history_when_its_source_and_the_record_itself_are_corrected(world):
    task, source_command = record_command(world)
    source = world.w.clients["ic"].post("/v1/actions", json=source_command).json()["result"]["event_id"]
    _task, command = record_command(world, refs=[f"event:{source}"])
    legacy = world.w.clients["ic"].post("/v1/actions", json=command).json()
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "record-source-history-0001", "title": "Keep the original evidence chain", "record_command": command,
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    world.w.act("ic", "world_record_event", params={
        "category": "correction", "subject_refs": [world.w.ref(task)], "occurred_at": datetime.now(timezone.utc).isoformat(),
        "supersedes_event_id": source, "content": {"text": "A later correction of the original source."},
    })
    recovered = api.post(path + "/recover", json={"expected_version": 1})
    assert recovered.status_code == 200, recovered.text
    actual = recovered.json()["item"]
    assert actual["result"]["receipt"]["receipt_id"] == legacy["receipt_id"]
    assert actual["result"]["status"] == "recorded_source_superseded"
    world.w.act("ic", "world_record_event", params={
        "category": "correction", "subject_refs": [world.w.ref(task)], "occurred_at": datetime.now(timezone.utc).isoformat(),
        "supersedes_event_id": legacy["result"]["event_id"], "content": {"text": "A later correction of this recorded fact."},
    })
    proof = api.get(path + "/result")
    assert proof.status_code == 200, proof.text
    assert proof.json()["verification"]["status"] == "recorded_but_superseded"
    assert proof.json()["verification"]["receipt"]["receipt_id"] == legacy["receipt_id"]


@pytest.mark.parametrize("kind", ["task", "personal"])
def test_optional_record_submission_does_not_remove_confirmation_from_important_requests(world, kind):
    request = prepared_task(world)[2] if kind == "task" else personal_plan_request(world)[1]
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "still-needs-confirmation-" + kind, "title": "Keep the important decision gate", "request": request,
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    refused = api.post(path + "/submit", json={"expected_version": 1})
    assert refused.status_code == 422, refused.text
    assert api.get(path).json()["item"]["status"] == "prepared"


def test_an_ordinary_record_input_cannot_carry_a_gate_action(world):
    command = world.w.body("world_confirm_task_plan", world.made["T_assigned"])
    refused = client(world).post("/v1/world-app/work-items", json={
        "idempotency_key": "record-is-not-a-gate-0001", "title": "Must remain an ordinary fact", "record_command": command,
    })
    assert refused.status_code == 422, refused.text


def test_a_pending_item_can_attach_the_original_record_command_without_running_it(world):
    _task, command = record_command(world)
    api = client(world)
    pending = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "pending-to-record-0001", "title": "Locate the ordinary record target",
        "pending": {"summary": "The ordinary fact needs an exact target.", "reason": "target_unknown"},
    }).json()["item"]
    path = f"/v1/world-app/work-items/{pending['item_id']}"
    attached = api.post(path + "/request", json={"expected_version": 1, "record_command": command})
    assert attached.status_code == 200, attached.text
    item = attached.json()["item"]
    assert item["kind"] == "personal_request" and item["status"] == "prepared"
    assert item.get("submission") is None
    assert api.get(path + "/result").json()["verification"]["recorded"] is False
    written = client(world, agent="agent-b").post(path + "/submit", json={"expected_version": item["version"]})
    assert written.status_code == 200, written.text
    assert written.json()["item"]["result"]["status"] == "recorded_unconfirmed"
