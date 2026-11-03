"""A service proposes assignment/completion; the exact authorized human decides once."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import re
import time
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_source_services_db import _configure
from memory_service_runtime.governed import canon


pytestmark = [pytest.mark.db, pytest.mark.owner]


def _propose(world, tmp_path, *, operation="world_assign", kind="Task", valid_until=None):
    w = world.w
    if kind == "Task":
        target = w.create("owner", "Task", "eo", {"title": "Synthetic finite service operation",
            "parent_ref": w.ref(world.made["M_est"])})["object_id"]
        person, assignee = "owner", "ic"
        if operation == "world_confirm_completion":
            w.act("owner", "world_assign", target, {"principal_id": world.pid["ic"]})
            w.act("ic", "world_confirm_task_plan", target)
            w.act("ic", "world_start", target)
            person = "ic"
    elif operation == "world_assign":
        target = w.create("dri", "Mission", "eo", {"title": "Synthetic Mission assignment proposal",
            "goal_ref": w.ref(world.made["P1"])})["object_id"]
        person, assignee = "dri", "owner"
    else:
        target, person, assignee = world.made["M_prog"], "owner", None
    choice = {"source": {"adapter": "work-increment/0.1", "source_id": "synthetic-nexus-operations", "locator": "meeting:synthetic-operations"},
        "version_scope": "authorized_increments", "target_task_ids": [target] if kind == "Task" else [],
        "target_mission_ids": [target] if kind == "Mission" else [], "audience": "current_scope_members",
        "history": {"start_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(), "end_at": None,
            "time_zone": "UTC", "calendar_reference": "test:operation-history"},
        "read_evidence": {"kind": "provider_grant", "reference": "test:operation-read"},
        "transfer_evidence": {"kind": "source_owner_approval", "reference": "test:operation-transfer"}}
    grant = _configure(world, tmp_path, choice=choice, **({"valid_until": valid_until} if valid_until else {}))
    moment = datetime.now(timezone.utc).isoformat()
    proposed = {"action_type": operation}
    if operation == "world_assign":
        proposed["principal_id"] = world.pid[assignee]
    body = {"selection_version": grant["selection_version"], "increment": {"source_id": "synthetic-nexus-operations",
        "snapshot_version": "minutes-v1", "batch_id": f"batch:{uuid4()}", "source_ready_at": moment,
        "items": [{"item_id": f"operation:{uuid4()}", "item_version": "v1", "classification": "decision", "operation": proposed,
            "target_ref": w.ref(target), "field_key": None, "value": "Propose this assignment." if operation == "world_assign" else "Propose confirming the evidenced result complete.",
            "quote": "This exact responsibility or completion proposal awaits the authorized person's decision.",
            "occurred_at": moment, "locator": "meeting:synthetic-operations#decision", "links": []}]}}
    before = w.read(target)
    response = w.clients["agent"].post("/v1/world-service/sources/imports", json=body)
    assert response.status_code == 200, response.text
    record = response.json()["imports"][0]
    assert record["status"] == "task_prepared", record
    assert record.get("task_request") is None and record.get("result") is None
    assert w.read(target)["business"] == before["business"]
    assert w.read(target)["records"]["lifecycle"] == before["records"]["lifecycle"]
    return target, person, body, record


def _prepare(world, person, record):
    event_id = record["source_receipt"]["result"]["event_id"]
    response = world.w.clients[person].post(f"/v1/world-app/service-candidates/{event_id}/prepare")
    assert response.status_code == 200, response.text
    item = response.json()["item"]
    assert item["kind"] == "personal_request" and item["request"]["binding"]["principal_id"] == world.pid[person]
    if item["request"]["command"]["action_type"] == "world_assign":
        assignee = response.json()["card"]["assignee"]
        assert assignee["principal_id"] == item["request"]["command"]["params"]["principal_id"]
        assert assignee["display_name"]
    return event_id, item


def _confirm(world, person, item):
    response = world.w.clients[person].post(f"/v1/world-app/work-items/{item['item_id']}/confirm", json={"expected_version": item["version"],
        "confirmation": {"mode": "current_dialogue", "decision": "confirm", "approved_digest": item["request"]["digest"],
            "text": f"Confirm this precise {item['request']['command']['action_type']} proposal.", "confirmed_at": datetime.now(timezone.utc).isoformat()}})
    assert response.status_code == 200, response.text
    return response.json()["item"]


@pytest.mark.parametrize("operation,kind", [("world_assign", "Task"), ("world_confirm_completion", "Task"),
                                            ("world_assign", "Mission"), ("world_confirm_completion", "Mission")])
def test_only_the_authorized_person_decides_and_the_other_agent_continues_the_same_request(world, tmp_path, operation, kind):
    w = world.w
    target, person, body, record = _propose(world, tmp_path, operation=operation, kind=kind)
    event, item = _prepare(world, person, record)
    command = item["request"]["command"]
    assert command["action_type"] == operation and f"[world-service-event:{event}]" in command["reason"]
    assert item["status"] == "prepared"
    wrong = "owner" if person == "ic" else "ic"
    assert event not in {row["event_id"] for row in w.clients[wrong].get("/v1/world-app/service-candidates").json()["items"]}
    assert w.clients[wrong].post(f"/v1/world-app/service-candidates/{event}/prepare").status_code == 404
    assert w.clients["agent"].post(f"/v1/world-app/service-candidates/{event}/prepare").status_code == 403
    confirmed = _confirm(world, person, item)
    from memory_service_app.main import app

    other = TestClient(app, headers={**w.clients[person].headers, "User-Agent": "Synthetic second personal Agent"})
    continued = other.post(f"/v1/world-app/service-candidates/{event}/prepare")
    assert continued.status_code == 200, continued.text
    assert continued.json()["item"] == confirmed and continued.json()["reused"] is True
    result = other.post(f"/v1/world-app/work-items/{item['item_id']}/submit", json={"expected_version": confirmed["version"]})
    assert result.status_code == 200, result.text
    saved = result.json()["item"]
    assert saved["status"] == "completed" and saved["result"]["readback"] == "verified"
    assert saved["result"]["receipt"]["actor_id"] == world.pid[person]
    after = w.read(target)
    if operation == "world_assign":
        assert after["business"]["attributes"]["responsible"] == body["increment"]["items"][0]["operation"]["principal_id"]
    else:
        assert after["records"]["lifecycle"]["status"] == "closed"
    read = other.get(f"/v1/world-app/work-items/{item['item_id']}/result")
    assert read.status_code == 200 and read.json()["verification"]["readback"] == "verified"


@pytest.mark.parametrize("change", ["source_correction", "expiry", "baseline"])
def test_changed_source_expiry_or_baseline_rejects_the_unexecuted_personal_operation(world, tmp_path, change):
    until = datetime.now(timezone.utc) + timedelta(seconds=3) if change == "expiry" else None
    target, person, body, record = _propose(world, tmp_path, valid_until=until.isoformat() if until else None)
    _event, item = _prepare(world, person, record)
    confirmed = _confirm(world, person, item)
    client = world.w.clients[person]
    if change == "source_correction":
        changed = deepcopy(body)
        changed.update(expected_version=record["version"], correction_reference="meeting:synthetic-operations#corrected")
        changed["increment"].update(snapshot_version="minutes-v2", source_ready_at=datetime.now(timezone.utc).isoformat())
        changed["increment"]["items"][0].update(item_version="v2", value="Corrected assignment proposal awaits a new decision.")
        response = world.w.clients["agent"].post(f"/v1/world-service/sources/imports/{record['import_id']}/correct", json=changed)
        assert response.status_code == 200, response.text
    elif change == "expiry":
        time.sleep(max(0, (until - datetime.now(timezone.utc)).total_seconds()) + 0.05)
    else:
        world.w.act(person, "world_record_event", params={"category": "other", "subject_refs": [world.w.ref(target)],
            "occurred_at": datetime.now(timezone.utc).isoformat(), "content": {"text": "New relevant information changes the reviewed target baseline."}})
    refused = client.post(f"/v1/world-app/work-items/{item['item_id']}/submit", json={"expected_version": confirmed["version"]})
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] in {"SOURCE_REQUEST_CHANGED", "VERSION_CONFLICT"}
    assert world.w.read(target)["business"]["attributes"]["responsible"] is None


def test_unapproved_target_and_another_company_cannot_use_the_personal_source_bridge(world, tmp_path):
    from memory_service_runtime.governed import bootstrap, control
    from memory_service_app.main import app

    target, _person, body, record = _propose(world, tmp_path)
    changed = deepcopy(body)
    changed["increment"]["items"][0].update(item_id=f"outside:{uuid4()}", target_ref=world.w.ref(world.made["T_assigned"]))
    refused = world.w.clients["agent"].post("/v1/world-service/sources/imports", json=changed)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "SOURCE_SERVICE_RESTRICTED"
    with control._connect() as conn:
        other = bootstrap.seed_scope(conn, f"runtime-acceptance-foreign-operations-{uuid4()}", f"runtime-acceptance-company-{uuid4()}")
    client = TestClient(app, headers={"Authorization": f"Bearer {other['actors']['ceo']['token']}"})
    event = record["source_receipt"]["result"]["event_id"]
    assert client.post(f"/v1/world-app/service-candidates/{event}/prepare").status_code == 404
    assert not client.get("/v1/world-app/service-candidates").json()["items"]
    assert world.w.read(target)["business"]["attributes"]["responsible"] is None


def test_the_original_human_source_path_cannot_submit_a_service_operation(world, tmp_path):
    from tests.test_world_app_sources_db import _select

    target, person, body, _record = _propose(world, tmp_path)
    selected = _select(world.w.clients[person], target)
    changed = deepcopy(body)
    changed["selection_version"] = selected["version"]
    changed["increment"]["source_id"] = "work:report-one"
    response = world.w.clients[person].post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=changed)
    assert response.status_code == 403 and response.json()["error"]["code"] == "SOURCE_SERVICE_RESTRICTED"


def test_fake_or_unmanaged_service_event_markers_are_not_personal_authority(world, tmp_path):
    target, person, _body, record = _propose(world, tmp_path)
    client = world.w.clients[person]
    original = world.w.clients["agent"].get(f"/v1/world-service/sources/imports/{record['import_id']}/result").json()["source_record"]["event"]
    copied = world.w.act(person, "world_record_event", params={"category": "meeting", "subject_refs": [world.w.ref(target)],
        "occurred_at": datetime.now(timezone.utc).isoformat(), "content": original["content"]})["event_id"]
    business = world.w.read(target)["business"]
    for marker in (copied, "-" * 36):
        response = client.post("/v1/world-app/personal-actions/prepare", json={"action_type": "world_assign",
            "target": {"object_id": target, "revision_id": business["revision_id"], "expected_version": business["object_version"]},
            "params": {"principal_id": world.pid["ic"]}, "reason": f"Synthetic false source marker [world-service-event:{marker}] [world-service-source:{'0' * 64}]"})
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "SOURCE_REQUEST_CHANGED"
    assert world.w.read(target)["business"]["attributes"]["responsible"] is None


def test_removing_source_markers_cannot_reuse_the_original_confirmation(world, tmp_path):
    target, person, _body, record = _propose(world, tmp_path)
    _event, item = _prepare(world, person, record)
    confirmed = _confirm(world, person, item)
    submission = deepcopy(confirmed["submission"])
    request = submission["request"]
    request["command"]["reason"] = re.sub(r" \[world-service-(?:event|source):[^\]]+\]", "", request["command"]["reason"])
    request["digest"] = canon.digest({key: value for key, value in request.items() if key != "digest"})
    refused = world.w.clients[person].post("/v1/world-app/personal-actions/actions", json=submission)
    assert refused.status_code == 422
    assert world.w.read(target)["business"]["attributes"]["responsible"] is None


def test_source_correction_and_revocation_keep_the_completed_decision_and_original_readback(world, tmp_path):
    from memory_service_runtime.governed import control, db
    from tests.test_world_source_services_db import _token
    from tests.test_world_v03_lifecycle_db import _run

    target, person, body, record = _propose(world, tmp_path)
    _event, item = _prepare(world, person, record)
    confirmed = _confirm(world, person, item)
    client = world.w.clients[person]
    submitted = client.post(f"/v1/world-app/work-items/{item['item_id']}/submit", json={"expected_version": confirmed["version"]})
    assert submitted.status_code == 200, submitted.text
    completed = submitted.json()["item"]
    changed = deepcopy(body)
    changed.update(expected_version=record["version"], correction_reference="meeting:synthetic-operations#corrected-after-decision")
    changed["increment"].update(snapshot_version="minutes-v2", source_ready_at=datetime.now(timezone.utc).isoformat())
    changed["increment"]["items"][0].update(item_version="v2", value="Corrected proposal: assign the work to the other named person.",
        target_ref=world.w.ref(target), operation={"action_type": "world_assign", "principal_id": world.pid["owner"]})
    corrected = world.w.clients["agent"].post(f"/v1/world-service/sources/imports/{record['import_id']}/correct", json=changed)
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()["imports"][0]["status"] == "task_prepared"
    assert world.w.read(target)["business"]["attributes"]["responsible"] == world.pid["ic"]
    with db.transaction(_token(world.w, "agent")) as (_conn, ctx):
        version = ctx.source_service["version"]
    _run(control.disable_source_service, scope_id=world.ids["scope_id"], principal_id=world.pid["agent"], expected_version=version)
    read = client.get(f"/v1/world-app/work-items/{item['item_id']}/result")
    assert read.status_code == 200 and read.json()["verification"]["readback"] == "verified"
    shared = world.w.clients["agent"].get(f"/v1/world-service/sources/imports/{record['import_id']}/result")
    assert shared.status_code == 200, shared.text
    assert shared.json()["decision_verification"]["recorded"] is True and shared.json()["decision_verification"]["readback"] == "verified"
    assert shared.json()["decision_verification"]["source_status"] == "authorization_changed"
    assert confirmed["submission"]["confirmation"]["text"] not in shared.text
    replay = client.post("/v1/world-app/personal-actions/actions", json=completed["submission"])
    assert replay.status_code == 200, replay.text
    assert replay.json()["receipt"]["receipt_id"] == completed["result"]["receipt"]["receipt_id"]
    assert world.w.read(target)["business"]["attributes"]["responsible"] == world.pid["ic"]


def test_committed_operation_with_unsynced_work_item_is_recovered_before_source_revalidation(world, tmp_path):
    from memory_service_runtime.governed import control, db
    from tests.test_world_source_services_db import _token
    from tests.test_world_v03_lifecycle_db import _run

    target, person, _body, record = _propose(world, tmp_path)
    event, item = _prepare(world, person, record)
    confirmed = _confirm(world, person, item)
    client = world.w.clients[person]
    written = client.post("/v1/world-app/personal-actions/actions", json=confirmed["submission"])
    assert written.status_code == 200, written.text
    assert client.get(f"/v1/world-app/work-items/{item['item_id']}").json()["item"]["status"] == "confirmed"
    shared = world.w.clients["agent"].get(f"/v1/world-service/sources/imports/{record['import_id']}/result")
    assert shared.status_code == 200 and shared.json()["decision_verification"]["recorded"] is True
    assert shared.json()["decision_verification"]["receipt"]["receipt_id"] == written.json()["receipt"]["receipt_id"]
    with db.transaction(_token(world.w, "agent")) as (_conn, ctx):
        version = ctx.source_service["version"]
    _run(control.disable_source_service, scope_id=world.ids["scope_id"], principal_id=world.pid["agent"], expected_version=version)
    continued = client.post(f"/v1/world-app/service-candidates/{event}/prepare")
    assert continued.status_code == 200, continued.text
    assert continued.json()["status"] == "recovery_required" and continued.json()["item"]["item_id"] == item["item_id"]
    recovered = client.post(f"/v1/world-app/work-items/{item['item_id']}/recover", json={"expected_version": confirmed["version"]})
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["item"]["status"] == "completed"
    assert recovered.json()["item"]["result"]["receipt"]["receipt_id"] == written.json()["receipt"]["receipt_id"]
    assert world.w.read(target)["business"]["attributes"]["responsible"] == world.pid["ic"]


def test_service_reads_the_real_personal_business_result_without_private_confirmation(world, tmp_path):
    _target, person, _body, record = _propose(world, tmp_path)
    _event, item = _prepare(world, person, record)
    confirmed = _confirm(world, person, item)
    done = world.w.clients[person].post(f"/v1/world-app/work-items/{item['item_id']}/submit", json={"expected_version": confirmed["version"]})
    assert done.status_code == 200, done.text
    read = world.w.clients["agent"].get(f"/v1/world-service/sources/imports/{record['import_id']}/result")
    assert read.status_code == 200, read.text
    assert read.json()["decision_verification"]["recorded"] is True
    assert read.json()["decision_verification"]["readback"] == "verified"
    assert confirmed["submission"]["confirmation"]["text"] not in read.text
