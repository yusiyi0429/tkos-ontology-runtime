"""Shared service evidence becomes one exact decision in the responsible person's own workflow."""
from datetime import datetime, timedelta, timezone
from copy import deepcopy
import json
import time
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_source_services_db import _configure
from tests.test_world_v03_lifecycle_db import _run
from memory_service_runtime.governed import control


pytestmark = [pytest.mark.db, pytest.mark.owner]


@pytest.fixture(scope="module", autouse=True)
def candidates_router():
    from memory_service_app.main import app
    from memory_service_runtime.governed.world_service_candidates_routes import router

    original = list(app.router.routes)
    if not any(getattr(route, "path", None) == "/v1/world-app/service-candidates" for route in original):
        app.include_router(router)
    yield
    app.router.routes[:] = original
    app.openapi_schema = None


def _source(world, tmp_path, *, classification="decision", field="new:definition/outcome", valid_until=None):
    w = world.w
    task = w.create("owner", "Task", "eo", {"title": "Synthetic Nexus personal decision",
        "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    choice = {"source": {"adapter": "work-increment/0.1", "source_id": "synthetic-nexus-meeting", "locator": "meeting:synthetic-nexus"},
        "version_scope": "selected_snapshot", "selected_snapshot": "minutes-v1", "target_task_ids": [task],
        "audience": "current_scope_members", "read_evidence": {"kind": "provider_grant", "reference": "test:source-read"},
        "transfer_evidence": {"kind": "source_owner_approval", "reference": "test:source-transfer"}}
    grant = _configure(world, tmp_path, choice=choice, **({"valid_until": valid_until} if valid_until else {}))
    moment = datetime.now(timezone.utc).isoformat()
    body = {"selection_version": grant["selection_version"], "increment": {
        "source_id": "synthetic-nexus-meeting", "snapshot_version": "minutes-v1", "batch_id": f"batch:{uuid4()}",
        "source_ready_at": moment, "items": [{"item_id": f"decision-{uuid4()}", "item_version": "v1", "classification": classification,
            "target_ref": w.ref(task), "field_key": field, "value": "Synthetic: provide the independently readable result.",
            "quote": "The proposed outcome requires the responsible person's decision.", "occurred_at": moment,
            "locator": "meeting:synthetic-nexus#outcome", "links": []}]}}
    response = w.clients["agent"].post("/v1/world-service/sources/imports", json=body)
    assert response.status_code == 200, response.text
    return task, body, response.json()["imports"][0]


def _prepare(world, record):
    event = record["source_receipt"]["result"]["event_id"]
    response = world.w.clients["ic"].post(f"/v1/world-app/service-candidates/{event}/prepare")
    assert response.status_code == 200, response.text
    return event, response.json()


def _confirm(client, item):
    response = client.post(f"/v1/world-app/work-items/{item['item_id']}/confirm", json={"expected_version": item["version"],
        "confirmation": {"mode": "current_dialogue", "decision": "confirm", "approved_digest": item["request"]["digest"],
            "text": "Confirm this one exact Task outcome.", "confirmed_at": datetime.now(timezone.utc).isoformat()}})
    assert response.status_code == 200, response.text
    return response.json()["item"]


def test_one_personal_decision_is_preserved_across_clients_and_not_shared_with_another_person(world, tmp_path):
    w = world.w
    task, _body, record = _source(world, tmp_path)
    before = w.read(task)
    event, prepared = _prepare(world, record)
    item = prepared["item"]
    assert item["binding"]["principal_id"] == world.pid["ic"]
    assert item["status"] == "prepared" and prepared["reused"] is False
    assert w.read(task)["business"] == before["business"]
    listing = w.clients["ic"].get("/v1/world-app/service-candidates")
    assert listing.status_code == 200, listing.text
    assert event in {row["event_id"] for row in listing.json()["items"]}
    outsider = w.clients["ceo"]
    assert event not in {row["event_id"] for row in outsider.get("/v1/world-app/service-candidates").json()["items"]}
    assert outsider.post(f"/v1/world-app/service-candidates/{event}/prepare").status_code == 404
    assert outsider.get(f"/v1/world-app/work-items/{item['item_id']}").status_code == 404
    refused = w.clients["ic"].post(f"/v1/world-app/work-items/{item['item_id']}/submit", json={"expected_version": item["version"]})
    assert refused.status_code == 422
    confirmed = _confirm(w.clients["ic"], item)
    from memory_service_app.main import app

    other_client = TestClient(app, headers={**w.clients["ic"].headers, "User-Agent": "Synthetic second Agent"})
    continued = other_client.post(f"/v1/world-app/service-candidates/{event}/prepare")
    assert continued.status_code == 200, continued.text
    assert continued.json()["item"] == confirmed and continued.json()["reused"] is True
    submitted = other_client.post(f"/v1/world-app/work-items/{item['item_id']}/submit", json={"expected_version": confirmed["version"]})
    assert submitted.status_code == 200, submitted.text
    result = other_client.get(f"/v1/world-app/work-items/{item['item_id']}/result")
    assert result.status_code == 200, result.text
    assert submitted.json()["item"]["status"] == "completed"
    after = w.read(task)
    assert after["records"]["lifecycle"] == before["records"]["lifecycle"]
    assert any(c["text"] == "Synthetic: provide the independently readable result."
               for b in after["business"]["blocks"] for c in b["components"])


def test_new_unresolved_source_version_stops_the_old_personal_approval(world, tmp_path):
    w = world.w
    task, body, record = _source(world, tmp_path)
    before = w.read(task)
    event, prepared = _prepare(world, record)
    confirmed = _confirm(w.clients["ic"], prepared["item"])
    changed = deepcopy(body)
    changed["increment"]["items"][0].update(item_version="v2", value="A different proposed outcome awaits source reconciliation.")
    incoming = w.clients["agent"].post("/v1/world-service/sources/imports", json=changed)
    assert incoming.status_code == 200, incoming.text
    assert incoming.json()["imports"][0]["status"] == "pending"
    submitted = w.clients["ic"].post(f"/v1/world-app/work-items/{confirmed['item_id']}/submit", json={"expected_version": confirmed["version"]})
    assert submitted.status_code == 409, submitted.text
    assert submitted.json()["error"]["code"] == "SOURCE_REQUEST_CHANGED"
    assert w.read(task)["business"] == before["business"]
    assert w.clients["ic"].post(f"/v1/world-app/service-candidates/{event}/prepare").status_code == 409


def test_changed_baseline_invalidates_the_old_review_without_reusing_its_confirmation(world, tmp_path):
    w = world.w
    task, _body, record = _source(world, tmp_path)
    event, prepared = _prepare(world, record)
    confirmed = _confirm(w.clients["ic"], prepared["item"])
    w.act("ic", "world_record_event", params={"category": "other", "subject_refs": [w.ref(task)],
        "occurred_at": datetime.now(timezone.utc).isoformat(), "content": {"text": "Synthetic new information changes the review baseline."}})
    changed = w.clients["ic"].post(f"/v1/world-app/service-candidates/{event}/prepare")
    assert changed.status_code == 200, changed.text
    replacement = changed.json()["item"]
    assert replacement["item_id"] != confirmed["item_id"] and replacement["status"] == "prepared"
    old = w.clients["ic"].get(f"/v1/world-app/work-items/{confirmed['item_id']}").json()["item"]
    assert old["status"] == "stale"
    assert replacement.get("confirmation") is None


def test_a_service_suggestion_does_not_create_an_executable_personal_request(world, tmp_path):
    task, _body, record = _source(world, tmp_path, classification="suggestion")
    assert record["status"] == "pending" and record.get("source_receipt") is None
    assert not any(c["text"] == "Synthetic: provide the independently readable result."
                   for b in world.w.read(task)["business"]["blocks"] for c in b["components"])


def test_an_ordinary_fact_is_not_presented_as_another_personal_decision(world, tmp_path):
    _task, _body, record = _source(world, tmp_path, classification="fact", field="state/current_state")
    assert record["status"] == "completed", record
    event = record["source_receipt"]["result"]["event_id"]
    listed = world.w.clients["ic"].get("/v1/world-app/service-candidates")
    assert listed.status_code == 200, listed.text
    assert event not in {item["event_id"] for item in listed.json()["items"]}
    assert world.w.clients["ic"].post(f"/v1/world-app/service-candidates/{event}/prepare").status_code == 404


def test_revoking_the_service_selection_stops_unexecuted_personal_approval(world, tmp_path):
    w = world.w
    task, _body, record = _source(world, tmp_path)
    before = w.read(task)
    _event, prepared = _prepare(world, record)
    confirmed = _confirm(w.clients["ic"], prepared["item"])
    from tests.test_world_source_services_db import _token
    from memory_service_runtime.governed import db

    with db.transaction(_token(w, "agent")) as (_conn, ctx):
        version = ctx.source_service["version"]
    _run(control.disable_source_service, scope_id=world.ids["scope_id"], principal_id=world.pid["agent"], expected_version=version)
    answer = w.clients["ic"].post(f"/v1/world-app/work-items/{confirmed['item_id']}/submit", json={"expected_version": confirmed["version"]})
    assert answer.status_code == 409, answer.text
    assert answer.json()["error"]["code"] == "SOURCE_REQUEST_CHANGED"
    assert w.read(task)["business"] == before["business"]


def test_a_new_selection_cannot_reuse_an_old_approval_even_when_the_source_event_is_reused(world, tmp_path):
    w = world.w
    _task, body, record = _source(world, tmp_path)
    event, prepared = _prepare(world, record)
    confirmed = _confirm(w.clients["ic"], prepared["item"])
    choice = json.loads((tmp_path / "choice.json").read_text())
    choice["transfer_evidence"]["reference"] = "test:changed-source-permission"
    _configure(world, tmp_path, choice=choice)
    replay = w.clients["agent"].post("/v1/world-service/sources/imports", json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["imports"][0]["source_receipt"]["result"]["event_id"] == event
    stopped = w.clients["ic"].post(f"/v1/world-app/work-items/{confirmed['item_id']}/submit", json={"expected_version": confirmed["version"]})
    assert stopped.status_code == 409 and stopped.json()["error"]["code"] == "SOURCE_REQUEST_CHANGED"
    new = w.clients["ic"].post(f"/v1/world-app/service-candidates/{event}/prepare")
    assert new.status_code == 200, new.text
    assert new.json()["item"]["item_id"] != confirmed["item_id"]
    assert new.json()["item"]["status"] == "prepared" and new.json()["item"].get("confirmation") is None


def test_expired_service_authorization_stops_the_unexecuted_personal_request(world, tmp_path):
    until = datetime.now(timezone.utc) + timedelta(seconds=3)
    task, _body, record = _source(world, tmp_path, valid_until=until.isoformat())
    event, prepared = _prepare(world, record)
    confirmed = _confirm(world.w.clients["ic"], prepared["item"])
    before = world.w.read(task)["business"]
    time.sleep(max(0, (until - datetime.now(timezone.utc)).total_seconds()) + 0.05)
    listed = world.w.clients["ic"].get("/v1/world-app/service-candidates").json()["items"]
    assert next(row for row in listed if row["event_id"] == event)["source_status"] == "authorization_changed"
    answer = world.w.clients["ic"].post(f"/v1/world-app/work-items/{confirmed['item_id']}/submit", json={"expected_version": confirmed["version"]})
    assert answer.status_code == 409 and answer.json()["error"]["code"] == "SOURCE_REQUEST_CHANGED"
    assert world.w.read(task)["business"] == before


def test_disabled_source_principal_stops_an_unexecuted_personal_request(world, tmp_path):
    task, _body, record = _source(world, tmp_path)
    _event, prepared = _prepare(world, record)
    client = world.w.clients["ic"]
    confirmed = _confirm(client, prepared["item"])
    before = client.get(f"/v1/world/objects/{task}").json()["business"]

    def active(value):
        with control._connect() as conn:
            control._begin(conn, world.ids["scope_id"])
            control._require_scope(conn, world.ids["scope_id"], lock=True)
            conn.execute("UPDATE gov_principals SET active=%s WHERE scope_id=%s AND principal_id=%s",
                         (value, world.ids["scope_id"], world.pid["agent"]))
            conn.execute("UPDATE gov_scopes SET auth_epoch=auth_epoch+1 WHERE scope_id=%s", (world.ids["scope_id"],))

    active(False)
    try:
        answer = client.post(f"/v1/world-app/work-items/{confirmed['item_id']}/submit", json={"expected_version": confirmed["version"]})
        assert answer.status_code == 409 and answer.json()["error"]["code"] == "SOURCE_REQUEST_CHANGED"
        assert client.get(f"/v1/world/objects/{task}").json()["business"] == before
    finally:
        active(True)
