"""Cross-client work recovery through public HTTP on isolated PostgreSQL."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from memory_service_runtime.governed.routes import install_errors
from memory_service_runtime.governed import bootstrap, control
from memory_service_runtime.governed import world_app_requests_routes as requests_routes
from memory_service_runtime.governed.errors import GovernedError
from memory_service_runtime.governed.world_app_requests_routes import router
from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_v03_lifecycle_db import _run


pytestmark = [pytest.mark.db, pytest.mark.owner]


def client(world, who="ic", agent="agent-a"):
    app = FastAPI()
    app.include_router(router)
    install_errors(app)
    return TestClient(app, headers={**world.w.clients[who].headers, "User-Agent": agent})


def prepared_task(world):
    w = world.w
    task = w.create("owner", "Task", "eo", {"title": "Synthetic work-item recovery",
        "parent_ref": w.ref(world.made["M_est"]), "blocks": {"definition": {"components": [
            {"id": "criterion", "type": "acceptance_criterion", "text": "Synthetic original criterion."},
        ]}}})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    w.act("ic", "world_confirm_task_plan", task)
    event = w.act("ic", "world_record_event", params={
        "category": "other", "subject_refs": [w.ref(task)], "occurred_at": datetime.now(timezone.utc).isoformat(),
        "content": {"text": "Synthetic decision: require a readable acceptance receipt."},
    })["event_id"]
    response = w.clients["ic"].post("/v1/world-app/task-changes/prepare", json={
        "task_id": task,
        "source": {"event_ref": f"event:{event}", "conclusion_id": "recovery-criterion", "source_version": "report@1",
                   "classification": "decision", "quote": "Require a readable acceptance receipt."},
        "change": {"kind": "component", "block_id": "definition", "component_id": "criterion",
                   "changes": {"text": "Synthetic readable receipt required."}},
    })
    assert response.status_code == 200, response.text
    request = response.json()["request"]
    confirmation = {"mode": "current_dialogue", "decision": "confirm", "approved_digest": request["digest"],
                    "text": "Confirm this one exact criterion change.",
                    "confirmed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
    return task, event, request, confirmation


def personal_plan_request(world):
    w = world.w
    task = w.create("owner", "Task", "eo", {"title": "Synthetic saved personal gate",
        "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    business = w.read(task)["business"]
    response = w.clients["ic"].post("/v1/world-app/personal-actions/prepare", json={
        "action_type": "world_confirm_task_plan", "target": {"object_id": task,
            "revision_id": business["revision_id"], "expected_version": business["object_version"]}, "params": {},
    })
    assert response.status_code == 200, response.text
    request = response.json()["request"]
    confirmation = {"mode": "current_dialogue", "decision": "confirm", "approved_digest": request["digest"],
                    "text": "Confirm this one exact plan gate.",
                    "confirmed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
    return task, request, confirmation


def test_a_synced_pending_item_is_visible_to_the_same_person_in_another_client(world):
    first = client(world)
    body = {"idempotency_key": "pending-handoff-0001", "title": "Locate the Task",
            "pending": {"summary": "The handoff does not identify its Task.", "reason": "target_unknown",
                        "source_ref": "https://example.invalid/handoff/1"}}
    saved = first.post("/v1/world-app/work-items", json=body)
    assert saved.status_code == 200, saved.text
    item = saved.json()["item"]
    assert saved.json()["synced"] is True and item["status"] == "pending"
    second = client(world, agent="agent-b")
    read = second.get(f"/v1/world-app/work-items/{item['item_id']}")
    assert read.status_code == 200 and read.json()["item"] == item
    listed = second.get("/v1/world-app/work-items").json()
    assert [row["item_id"] for row in listed["items"]] == [item["item_id"]]
    assert first.post("/v1/world-app/work-items", json=body).json()["item"]["item_id"] == item["item_id"]
    assert world.w.clients["ic"].headers["Authorization"] not in read.text


def test_rejecting_a_recovered_item_keeps_its_saved_version_and_rejects_stale_writers(world):
    first, second = client(world), client(world, agent="agent-b")
    created = first.post("/v1/world-app/work-items", json={
        "idempotency_key": "reject-handoff-0001", "title": "Resolve uncertain source",
        "pending": {"summary": "The source has not been identified.", "reason": "source_incomplete"},
    }).json()["item"]
    path = f"/v1/world-app/work-items/{created['item_id']}"
    body = {"expected_version": created["version"], "reason": "This material is not authorized for transfer."}
    rejected = second.post(path + "/reject", json=body)
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["item"]["status"] == "rejected"
    assert rejected.json()["item"]["version"] == 2
    assert first.get(path, params={"version": 1}).json()["item"] == created
    assert second.post(path + "/reject", json=body).json()["item"] == rejected.json()["item"]
    changed = first.post(path + "/reject", json={**body, "reason": "Another decision"})
    assert changed.status_code == 409


def test_rejecting_a_pending_workflow_does_not_require_an_invented_reason(world):
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "reject-without-reason-0001", "title": "Decline the pending item",
        "pending": {"summary": "A pending suggestion needs a decision.", "reason": "needs_decision"},
    }).json()["item"]
    refused = api.post(f"/v1/world-app/work-items/{item['item_id']}/reject", json={"expected_version": 1})
    assert refused.status_code == 200, refused.text
    assert refused.json()["item"]["status"] == "rejected"
    assert refused.json()["item"].get("rejection_reason") is None


def test_work_items_are_private_to_the_current_person_and_idempotency_rejects_other_content(world):
    owner = client(world)
    body = {"idempotency_key": "private-handoff-0001", "title": "Private pending decision",
            "pending": {"summary": "A necessary work summary.", "reason": "needs_decision"}}
    item = owner.post("/v1/world-app/work-items", json=body).json()["item"]
    other = client(world, who="owner")
    assert other.get(f"/v1/world-app/work-items/{item['item_id']}").status_code == 404
    assert item["item_id"] not in [row["item_id"] for row in other.get("/v1/world-app/work-items").json()["items"]]
    assert owner.post("/v1/world-app/work-items", json={**body, "title": "Different operation"}).status_code == 409
    assert client(world, who="agent").get("/v1/world-app/work-items").status_code == 403
    assert owner.post("/v1/world-app/work-items", json={**body, "token": "never-store-this"}).status_code == 422


def test_the_exact_request_and_explicit_confirmation_survive_a_client_change_without_executing(world):
    task, _event, request, confirmation = prepared_task(world)
    first, second = client(world), client(world, agent="agent-b")
    saved = first.post("/v1/world-app/work-items", json={
        "idempotency_key": "prepared-handoff-0001", "title": "Review the criterion", "request": request,
    })
    assert saved.status_code == 200, saved.text
    item = saved.json()["item"]
    assert item["status"] == "prepared" and item["request"] == request
    path = f"/v1/world-app/work-items/{item['item_id']}"
    approved = first.post(path + "/confirm", json={"expected_version": 1, "confirmation": confirmation})
    assert approved.status_code == 200, approved.text
    assert approved.json()["item"]["status"] == "confirmed"
    restored = second.get(path).json()["item"]
    assert restored["request"] == request
    assert restored["submission"]["request"] == request
    assert restored["submission"]["confirmation"] == confirmation
    read = world.w.clients["ic"].get(f"/v1/task-writeback/tasks/{task}").json()
    criterion = next(c for b in read["task"]["business"]["blocks"] if b["id"] == "definition"
                     for c in b["components"] if c["id"] == "criterion")
    assert criterion["text"] == "Synthetic original criterion."


def test_another_client_recovers_a_committed_result_without_the_lost_response(world):
    task, _event, request, confirmation = prepared_task(world)
    first = client(world)
    item = first.post("/v1/world-app/work-items", json={
        "idempotency_key": "lost-result-handoff-0001", "title": "Recover the criterion result", "request": request,
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    approved = first.post(path + "/confirm", json={"expected_version": 1, "confirmation": confirmation}).json()["item"]
    # The business call is public already; the workflow does not receive its response.
    committed = world.w.clients["ic"].post("/v1/world-app/task-changes/actions", json=approved["submission"])
    assert committed.status_code == 200, committed.text
    version = world.w.read(task)["business"]["object_version"]
    second = client(world, agent="agent-b")
    recovered = second.post(path + "/recover", json={"expected_version": approved["version"]})
    assert recovered.status_code == 200, recovered.text
    restored = recovered.json()["item"]
    assert restored["status"] == "completed"
    assert restored["result"]["receipt"]["receipt_id"] == committed.json()["receipt"]["receipt_id"]
    assert restored["result"]["readback"] == "verified"
    assert restored["result"]["status"] == "written_awaiting_governance"
    assert world.w.read(task)["business"]["object_version"] == version


@pytest.mark.parametrize("kind", ["task", "personal"])
def test_a_saved_exact_confirmation_submits_in_another_client_without_asking_again(world, kind):
    if kind == "task":
        task, _event, request, confirmation = prepared_task(world)
    else:
        task, request, confirmation = personal_plan_request(world)
    first, second = client(world), client(world, agent="agent-b")
    item = first.post("/v1/world-app/work-items", json={
        "idempotency_key": f"confirm-once-{kind}-0001", "title": "Continue the confirmed decision", "request": request,
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    approved = first.post(path + "/confirm", json={"expected_version": 1, "confirmation": confirmation}).json()["item"]
    submitted = second.post(path + "/submit", json={"expected_version": approved["version"]})
    assert submitted.status_code == 200, submitted.text
    completed = submitted.json()["item"]
    assert completed["status"] == "completed"
    assert completed["submission"] == {"request": request, "confirmation": confirmation}
    version = world.w.read(task)["business"]["object_version"]
    recovered = first.post(path + "/recover", json={"expected_version": completed["version"]})
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["item"]["result"]["receipt"] == completed["result"]["receipt"]
    assert world.w.read(task)["business"]["object_version"] == version


@pytest.mark.parametrize("kind", ["task", "personal"])
def test_after_a_busy_submission_the_blocked_item_is_submitted_again_with_its_saved_confirmation(world, kind, monkeypatch):
    if kind == "task":
        task, _event, request, confirmation = prepared_task(world)
    else:
        task, request, confirmation = personal_plan_request(world)
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": f"busy-resubmit-{kind}-0001", "title": "Submit after the service was busy", "request": request,
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    approved = api.post(path + "/confirm", json={"expected_version": 1, "confirmation": confirmation}).json()["item"]
    name = "submit_task" if kind == "task" else "submit_personal"
    original = getattr(requests_routes, name)

    def busy_once(*args, **kwargs):
        monkeypatch.setattr(requests_routes, name, original)
        raise GovernedError("SERVICE_BUSY")

    monkeypatch.setattr(requests_routes, name, busy_once)
    refused = api.post(path + "/submit", json={"expected_version": approved["version"]})
    assert refused.status_code == 503 and refused.json()["error"]["code"] == "SERVICE_BUSY", refused.text
    blocked = api.get(path).json()["item"]
    assert blocked["status"] == "blocked" and blocked["last_error"]["code"] == "SERVICE_BUSY"
    assert api.post(path + "/retry", json={"expected_version": blocked["version"]}).status_code == 409
    submitted = api.post(path + "/submit", json={"expected_version": blocked["version"]})
    assert submitted.status_code == 200, submitted.text
    completed = submitted.json()["item"]
    assert completed["status"] == "completed"
    assert completed["submission"] == {"request": request, "confirmation": confirmation}
    version = world.w.read(task)["business"]["object_version"]
    recovered = api.post(path + "/recover", json={"expected_version": completed["version"]})
    assert recovered.json()["item"]["result"]["receipt"] == completed["result"]["receipt"]
    assert world.w.read(task)["business"]["object_version"] == version


def test_a_pending_item_gets_an_exact_request_and_only_an_explicit_confirmation_can_submit_it(world):
    task, _event, request, confirmation = prepared_task(world)
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "resolve-handoff-0001", "title": "Resolve the target",
        "pending": {"summary": "The target needs locating.", "reason": "target_unknown"},
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    attached = api.post(path + "/request", json={"expected_version": 1, "request": request})
    assert attached.status_code == 200, attached.text
    prepared = attached.json()["item"]
    assert prepared["status"] == "prepared" and prepared["request"] == request
    assert prepared.get("submission") is None
    refused = api.post(path + "/submit", json={"expected_version": prepared["version"]})
    assert refused.status_code == 422
    submitted = api.post(path + "/submit", json={"expected_version": prepared["version"], "confirmation": confirmation})
    assert submitted.status_code == 200, submitted.text
    written = submitted.json()["item"]
    assert written["status"] == "completed"
    assert written["result"]["status"] == "written_awaiting_governance"
    assert api.get(path, params={"version": prepared["version"] + 1}).json()["item"]["status"] == "submitting"
    version = world.w.read(task)["business"]["object_version"]
    recovered = client(world, agent="agent-b").post(path + "/retry", json={"expected_version": written["version"]})
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["item"]["result"]["receipt"]["receipt_id"] == written["result"]["receipt"]["receipt_id"]
    assert world.w.read(task)["business"]["object_version"] == version


@pytest.mark.parametrize("changed", ["target", "source"])
def test_changed_target_or_source_invalidates_the_saved_unexecuted_approval(world, changed):
    task, event, request, confirmation = prepared_task(world)
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": f"stale-handoff-{changed}-0001", "title": "Recheck the original request", "request": request,
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    approved = api.post(path + "/confirm", json={"expected_version": 1, "confirmation": confirmation}).json()["item"]
    if changed == "target":
        world.w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"plan": {"text": "A newer plan."}}}})
    else:
        world.w.act("ic", "world_record_event", params={
            "category": "correction", "subject_refs": [world.w.ref(task)],
            "occurred_at": datetime.now(timezone.utc).isoformat(), "supersedes_event_id": event,
            "content": {"text": "The earlier source was corrected."},
        })
    recovered = client(world, agent="agent-b").post(path + "/recover", json={"expected_version": approved["version"]})
    assert recovered.status_code == 200, recovered.text
    stale = recovered.json()["item"]
    assert stale["status"] == "stale" and stale["verification"]["recorded"] is False
    assert stale["verification"]["stale_baseline"] is True
    assert api.post(path + "/retry", json={"expected_version": stale["version"]}).status_code == 409
    assert api.post(path + "/submit", json={"expected_version": stale["version"], "confirmation": confirmation}).status_code == 409


@pytest.mark.parametrize("change", [{"mode": "automatic"}, {"decision": "reject"},
                                    {"approved_digest": "0" * 64}, {"text": "  "}])
def test_saved_requests_do_not_turn_automatic_refusal_or_other_content_into_confirmation(world, change):
    _task, _event, request, confirmation = prepared_task(world)
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "invalid-decision-" + request["digest"][:20], "title": "Explicit decision only", "request": request,
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    refused = api.post(path + "/confirm", json={"expected_version": 1, "confirmation": {**confirmation, **change}})
    assert refused.status_code == 422, refused.text
    assert api.get(path).json()["item"]["status"] == "prepared"
    assert api.post(path + "/retry", json={"expected_version": 1}).status_code == 409


def test_current_read_only_and_revoked_credentials_cannot_write_or_restore_old_authority(world, tmp_path):
    api = client(world)
    body = {"idempotency_key": "readonly-handoff-0001", "title": "Read-only recovery",
            "pending": {"summary": "Waiting for a decision.", "reason": "needs_decision"}}
    item = api.post("/v1/world-app/work-items", json=body).json()["item"]
    token_file = tmp_path / "readonly.token"
    issued = _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"],
                  label="synthetic-recovery-reader", expires_in_days=1, token_file=str(token_file), read_only=True)
    token = token_file.read_text().strip()
    token_file.unlink()
    reader = client(world, agent="reader")
    reader.headers["Authorization"] = "Bearer " + token
    path = f"/v1/world-app/work-items/{item['item_id']}"
    assert reader.get(path).status_code == 200
    assert reader.post("/v1/world-app/work-items", json={**body, "idempotency_key": "readonly-handoff-0002"}).status_code == 403
    assert reader.post(path + "/reject", json={"expected_version": 1, "reason": "Cannot write"}).status_code == 403
    _run(control.revoke_credential, scope_id=world.ids["scope_id"], credential_id=issued["credential_id"])
    assert reader.get(path).status_code == 401
    assert api.get(path).status_code == 200


def read_in_fresh_process(api, path):
    script = '''import json,os
from fastapi import FastAPI
from fastapi.testclient import TestClient
from memory_service_runtime.governed.routes import install_errors
from memory_service_runtime.governed.world_app_requests_routes import router
app=FastAPI()
app.include_router(router)
install_errors(app)
response=TestClient(app,headers={"Authorization":os.environ["WORLD_APP_TEST_AUTH"]}).get(os.environ["WORLD_APP_TEST_PATH"])
assert response.status_code==200,response.text
print(response.text)
'''
    result = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
                            env={**os.environ, "WORLD_APP_TEST_AUTH": api.headers["Authorization"],
                                 "WORLD_APP_TEST_PATH": path}, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_fresh_process_reads_the_same_saved_item_without_client_files(world):
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "fresh-process-handoff-0001", "title": "Restore in a fresh process",
        "pending": {"summary": "Only the necessary summary was synchronized.", "reason": "needs_decision"},
    }).json()["item"]
    assert read_in_fresh_process(api, f"/v1/world-app/work-items/{item['item_id']}")["item"] == item


def test_another_company_cannot_read_or_attach_the_previous_companys_request(world):
    _task, _event, request, _confirmation = prepared_task(world)
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "company-handoff-0001", "title": "One company only", "request": request,
    }).json()["item"]
    with control._connect() as conn:
        other_scope = bootstrap.seed_scope(conn, "runtime-acceptance-app-items-" + uuid4().hex,
                                           "runtime-acceptance-org-" + uuid4().hex)
    other = client(world, agent="another-company")
    other.headers["Authorization"] = "Bearer " + other_scope["actors"]["ic"]["token"]
    assert other.get(f"/v1/world-app/work-items/{item['item_id']}").status_code == 404
    assert other.get("/v1/world-app/work-items").json()["items"] == []
    assert other.post("/v1/world-app/work-items", json={
        "idempotency_key": "wrong-company-request-0001", "title": "Must not transfer", "request": request,
    }).status_code == 403


def test_work_item_pages_bind_the_cursor_to_the_person_and_reject_unknown_queries(world):
    api = client(world)
    first = api.get("/v1/world-app/work-items", params={"limit": 1}).json()
    assert len(first["items"]) == 1 and first["next_cursor"] is not None
    other = client(world, who="owner")
    assert other.get("/v1/world-app/work-items", params={"cursor": first["next_cursor"]}).status_code == 422
    assert api.get("/v1/world-app/work-items?limit=1&limit=2").status_code == 422
    assert api.get("/v1/world-app/work-items?unrecognized=yes").status_code == 422


def test_a_current_read_only_client_can_verify_the_original_result_without_changing_the_item(world, tmp_path):
    _task, _event, request, confirmation = prepared_task(world)
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "readonly-result-0001", "title": "Read the existing result", "request": request,
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    written = api.post(path + "/submit", json={"expected_version": 1, "confirmation": confirmation}).json()["item"]
    token_file = tmp_path / "result-reader.token"
    _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"],
         label="synthetic-result-reader", expires_in_days=1, token_file=str(token_file), read_only=True)
    reader = client(world, agent="reader")
    reader.headers["Authorization"] = "Bearer " + token_file.read_text().strip()
    token_file.unlink()
    proof = reader.get(path + "/result")
    assert proof.status_code == 200, proof.text
    assert proof.json()["verification"]["receipt"]["receipt_id"] == written["result"]["receipt"]["receipt_id"]
    assert proof.json()["verification"]["receipt"]["actor_id"] == world.pid["ic"]
    assert reader.post(path + "/recover", json={"expected_version": written["version"]}).status_code == 403
    assert api.get(path).json()["item"]["version"] == written["version"]


def test_a_saved_personal_gate_recovers_its_original_result_and_reports_later_business_changes(world):
    task, request, confirmation = personal_plan_request(world)
    first = client(world)
    saved = first.post("/v1/world-app/work-items", json={
        "idempotency_key": "personal-gate-recovery-0001", "title": "Confirm the Task plan", "request": request,
    })
    assert saved.status_code == 200, saved.text
    item = saved.json()["item"]
    assert item["kind"] == "personal_request" and item["status"] == "prepared"
    assert item["request"] == request
    path = f"/v1/world-app/work-items/{item['item_id']}"
    approved = first.post(path + "/confirm", json={"expected_version": 1, "confirmation": confirmation})
    assert approved.status_code == 200, approved.text
    submission = approved.json()["item"]["submission"]
    assert world.w.read(task)["business"]["plan_confirmation"]["confirmed_event_id"] is None
    # The original business result never reaches the work-item caller.
    committed = world.w.clients["ic"].post("/v1/world-app/personal-actions/actions", json=submission)
    assert committed.status_code == 200, committed.text
    second = client(world, agent="agent-b")
    recovered = second.post(path + "/recover", json={"expected_version": approved.json()["item"]["version"]})
    assert recovered.status_code == 200, recovered.text
    restored = recovered.json()["item"]
    assert restored["status"] == "completed"
    assert restored["result"]["receipt"]["receipt_id"] == committed.json()["receipt"]["receipt_id"]
    assert restored["result"]["receipt"]["action_type"] == "world_confirm_task_plan"
    assert restored["result"]["readback"] == "verified"
    world.w.act("ic", "world_start", task)
    later = second.post(path + "/recover", json={"expected_version": restored["version"]})
    assert later.status_code == 200, later.text
    actual = later.json()["item"]["result"]
    assert actual["status"] == "written_with_later_changes"
    assert next(row for row in actual["current_objects"] if row["object_id"] == task)["records"]["lifecycle"]["status"] == "in_progress"
    events = world.w.clients["ic"].get(f"/v1/world/objects/{task}/events").json()["events"]
    assert len([event for event in events if event["action"] == "world_confirm_task_plan"]) == 1


@pytest.mark.parametrize("action", ["world_create_object", "world_assign"])
def test_saved_creation_and_assignment_requests_keep_their_actual_business_effect(world, action):
    w = world.w
    if action == "world_create_object":
        target, task = None, None
        params = {"domain_id": world.ids["domains"]["eo"], "object_type": "Task", "payload": {
            "title": "Synthetic saved creation", "parent_ref": w.ref(world.made["M_est"]), "blocks": {},
        }}
    else:
        task = w.create("owner", "Task", "eo", {"title": "Synthetic saved assignment",
            "parent_ref": w.ref(world.made["M_est"])})["object_id"]
        business = w.read(task)["business"]
        target = {"object_id": task, "revision_id": business["revision_id"], "expected_version": business["object_version"]}
        params = {"principal_id": world.pid["ic"]}
    prepared = w.clients["owner"].post("/v1/world-app/personal-actions/prepare", json={
        "action_type": action, "target": target, "params": params,
    })
    assert prepared.status_code == 200, prepared.text
    request = prepared.json()["request"]
    confirmation = {"mode": "current_dialogue", "decision": "confirm", "approved_digest": request["digest"],
                    "text": "Confirm this exact personal operation.",
                    "confirmed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
    first, second = client(world, who="owner"), client(world, who="owner", agent="agent-b")
    saved = first.post("/v1/world-app/work-items", json={
        "idempotency_key": "personal-saved-" + action, "title": "One personal operation", "request": request,
    })
    assert saved.status_code == 200, saved.text
    item = saved.json()["item"]
    assert second.get(f"/v1/world-app/work-items/{item['item_id']}").json()["item"]["request"] == request
    written = second.post(f"/v1/world-app/work-items/{item['item_id']}/submit", json={
        "expected_version": 1, "confirmation": confirmation,
    })
    assert written.status_code == 200, written.text
    actual = written.json()["item"]
    assert actual["kind"] == "personal_request" and actual["status"] == "completed"
    assert actual["result"]["receipt"]["action_type"] == action
    if task is None:
        task = actual["result"]["receipt"]["result"]["object_id"]
        assert w.read(task)["records"]["lifecycle"]["status"] == "unassigned"
        assert w.read(task)["business"]["attributes"]["responsible"] is None
    else:
        assert w.read(task)["business"]["attributes"]["responsible"] == world.pid["ic"]
    retried = first.post(f"/v1/world-app/work-items/{item['item_id']}/retry", json={"expected_version": actual["version"]})
    assert retried.status_code == 200, retried.text
    assert retried.json()["item"]["result"]["receipt"]["receipt_id"] == actual["result"]["receipt"]["receipt_id"]


def test_a_later_fact_and_snapshot_are_visible_when_recovering_a_personal_gate_without_a_new_target_version(world):
    task, request, confirmation = personal_plan_request(world)
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "personal-later-state-0001", "title": "Track later work evidence", "request": request,
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    written = api.post(path + "/submit", json={"expected_version": 1, "confirmation": confirmation})
    assert written.status_code == 200, written.text
    stored = written.json()["item"]
    version = world.w.read(task)["business"]["object_version"]
    event = world.w.act("ic", "world_record_event", params={
        "category": "other", "subject_refs": [world.w.ref(task)], "occurred_at": datetime.now(timezone.utc).isoformat(),
        "content": {"text": "Synthetic later work evidence after the plan gate."},
    })["event_id"]
    state = world.w.act("agent", "world_refresh_state", params={
        "payload": {"subject_ref": world.w.ref(task), "as_of": datetime.now(timezone.utc).isoformat(),
                    "payload_type": "execution_state", "title": "Synthetic later current state",
                    "source_event_refs": [f"event:{event}"], "blocks": {"progress": {"text": "New work is now recorded."}}},
        "declaration": {"scene": world.w.ref(task), "trigger": "Synthetic later evidence",
                        "human_acceptance": {"required": False}},
    })
    assert world.w.read(task)["business"]["object_version"] == version
    recovered = client(world, agent="agent-b").post(path + "/recover", json={"expected_version": stored["version"]})
    assert recovered.status_code == 200, recovered.text
    result = recovered.json()["item"]["result"]
    assert result["receipt"]["receipt_id"] == stored["result"]["receipt"]["receipt_id"]
    assert result["current_changed"] is True and result["status"] == "written_with_later_changes"
    current = next(row for row in result["current_objects"] if row["object_id"] == task)
    assert current["records"]["latest_state"]["object_id"] == state["object_id"]


def test_uncommitted_personal_requests_stop_after_new_evidence_and_never_turn_recovery_into_a_new_gate(world):
    task, request, confirmation = personal_plan_request(world)
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "personal-stale-gate-0001", "title": "Review changed evidence", "request": request,
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    approved = api.post(path + "/confirm", json={"expected_version": 1, "confirmation": confirmation}).json()["item"]
    world.w.act("ic", "world_record_event", params={
        "category": "other", "subject_refs": [world.w.ref(task)], "occurred_at": datetime.now(timezone.utc).isoformat(),
        "content": {"text": "A necessary newer fact changes the reviewed baseline."},
    })
    recovered = client(world, agent="agent-b").post(path + "/recover", json={"expected_version": approved["version"]})
    assert recovered.status_code == 200, recovered.text
    stale = recovered.json()["item"]
    assert stale["status"] == "stale" and stale["verification"]["recorded"] is False
    assert api.post(path + "/retry", json={"expected_version": stale["version"]}).status_code == 409
    assert api.post(path + "/submit", json={"expected_version": stale["version"], "confirmation": confirmation}).status_code == 409
    assert world.w.read(task)["business"]["plan_confirmation"]["confirmed_event_id"] is None


def test_replacing_a_personal_request_with_a_task_request_discards_the_current_approval_association(world):
    personal_task, personal, old_confirmation = personal_plan_request(world)
    _task, _event, task_request, _confirmation = prepared_task(world)
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "personal-replacement-0001", "title": "Resolve this pending action",
        "pending": {"summary": "One exact operation must be selected.", "reason": "needs_decision"},
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    attached = api.post(path + "/request", json={"expected_version": 1, "request": personal})
    assert attached.status_code == 200, attached.text
    assert attached.json()["item"]["kind"] == "personal_request"
    approved = api.post(path + "/confirm", json={"expected_version": 2, "confirmation": old_confirmation}).json()["item"]
    rejected = api.post(path + "/reject", json={"expected_version": approved["version"], "reason": "Review another operation."}).json()["item"]
    replaced = api.post(path + "/request", json={"expected_version": rejected["version"], "request": task_request})
    assert replaced.status_code == 200, replaced.text
    current = replaced.json()["item"]
    assert current["kind"] == "task_request" and current["status"] == "prepared"
    assert current.get("submission") is None and current.get("result") is None
    assert api.get(path, params={"version": approved["version"]}).json()["item"]["submission"]["request"] == personal
    refused = api.post(path + "/submit", json={"expected_version": current["version"], "confirmation": old_confirmation})
    assert refused.status_code == 422, refused.text
    assert world.w.read(personal_task)["business"]["plan_confirmation"]["confirmed_event_id"] is None


def test_a_read_only_client_verifies_a_personal_gate_and_another_person_cannot_save_its_request(world, tmp_path):
    task, request, confirmation = personal_plan_request(world)
    api = client(world)
    body = {"idempotency_key": "personal-reader-0001", "title": "Read the original plan gate", "request": request}
    assert client(world, who="owner").post("/v1/world-app/work-items", json=body).status_code == 403
    assert api.post("/v1/world-app/work-items", json={**body, "request": {**request, "interface_version": "unknown/1"}}).status_code == 422
    item = api.post("/v1/world-app/work-items", json=body).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    written = api.post(path + "/submit", json={"expected_version": 1, "confirmation": confirmation})
    assert written.status_code == 200, written.text
    current = written.json()["item"]
    token_file = tmp_path / "personal-reader.token"
    _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"],
         label="synthetic-personal-reader", expires_in_days=1, token_file=str(token_file), read_only=True)
    reader = client(world, agent="read-only-agent")
    reader.headers["Authorization"] = "Bearer " + token_file.read_text().strip()
    token_file.unlink()
    proof = reader.get(path + "/result")
    assert proof.status_code == 200, proof.text
    receipt = proof.json()["verification"]["receipt"]
    assert receipt["receipt_id"] == current["result"]["receipt"]["receipt_id"]
    assert receipt["actor_id"] == world.pid["ic"]
    assert reader.post(path + "/recover", json={"expected_version": current["version"]}).status_code == 403
    assert api.get(path).json()["item"]["version"] == current["version"]
    assert world.w.read(task)["business"]["plan_confirmation"]["confirmed_event_id"] == receipt["result"]["event_id"]


def test_a_fresh_process_recovers_the_typed_personal_submission_and_its_original_receipt(world):
    task, request, confirmation = personal_plan_request(world)
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "personal-fresh-process-0001", "title": "Restore a personal result", "request": request,
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    written = api.post(path + "/submit", json={"expected_version": 1, "confirmation": confirmation})
    assert written.status_code == 200, written.text
    actual = written.json()["item"]
    proof = read_in_fresh_process(api, path + "/result")["verification"]
    assert proof["recorded"] is True and proof["readback"] == "verified"
    assert proof["receipt"]["receipt_id"] == actual["result"]["receipt"]["receipt_id"]
    assert proof["receipt"]["action_type"] == "world_confirm_task_plan"
    assert world.w.read(task)["business"]["plan_confirmation"]["confirmed_event_id"] == proof["receipt"]["result"]["event_id"]


def test_another_client_recovers_after_a_process_exits_between_real_business_commit_and_workflow_result(world):
    task, request, confirmation = personal_plan_request(world)
    api = client(world)
    item = api.post("/v1/world-app/work-items", json={
        "idempotency_key": "personal-commit-crash-0001", "title": "Recover the interrupted submission", "request": request,
    }).json()["item"]
    path = f"/v1/world-app/work-items/{item['item_id']}"
    script = '''import json,os
from fastapi import FastAPI
from fastapi.testclient import TestClient
from memory_service_runtime.governed.routes import install_errors
from memory_service_runtime.governed import world_app_requests_routes as work_items
real_submit=work_items.submit_personal
def commit_then_exit(body,token):
    result=real_submit(body,token)
    assert result["receipt"]["status"]=="committed"
    # Fault injection only: the real governed function committed; its caller has not saved the workflow result.
    os._exit(74)
work_items.submit_personal=commit_then_exit
app=FastAPI()
app.include_router(work_items.router)
install_errors(app)
response=TestClient(app,headers={"Authorization":os.environ["WORLD_APP_TEST_AUTH"]}).post(
    os.environ["WORLD_APP_TEST_PATH"]+"/submit",json={"expected_version":1,"confirmation":json.loads(os.environ["WORLD_APP_TEST_CONFIRMATION"])})
raise AssertionError("The post-commit process fault was not reached.")
'''
    interrupted = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
                                 env={**os.environ, "WORLD_APP_TEST_AUTH": api.headers["Authorization"],
                                      "WORLD_APP_TEST_PATH": path, "WORLD_APP_TEST_CONFIRMATION": json.dumps(confirmation)},
                                 capture_output=True, text=True, timeout=30)
    assert interrupted.returncode == 74, interrupted.stderr
    second = client(world, agent="agent-b-after-crash")
    uncertain = second.get(path).json()["item"]
    assert uncertain["status"] == "submitting" and uncertain.get("result") is None
    assert uncertain["submission"]["request"] == request
    assert uncertain["submission"]["confirmation"] == confirmation
    before = world.w.clients["ic"].get(f"/v1/world/objects/{task}/events").json()["events"]
    committed = [event for event in before if event["action"] == "world_confirm_task_plan"]
    assert len(committed) == 1
    recovered = second.post(path + "/recover", json={"expected_version": uncertain["version"]})
    assert recovered.status_code == 200, recovered.text
    restored = recovered.json()["item"]
    assert restored["status"] == "completed" and restored["result"]["readback"] == "verified"
    assert restored["result"]["receipt"]["receipt_id"] == committed[0]["action_id"]
    assert restored["result"]["receipt"]["result"]["event_id"] == committed[0]["event_id"]
    retried = second.post(path + "/retry", json={"expected_version": restored["version"]})
    assert retried.status_code == 200, retried.text
    assert retried.json()["item"]["result"]["receipt"]["receipt_id"] == restored["result"]["receipt"]["receipt_id"]
    after = world.w.clients["ic"].get(f"/v1/world/objects/{task}/events").json()["events"]
    assert len([event for event in after if event["action"] == "world_confirm_task_plan"]) == 1
