"""Ordinary service facts retain other knowledge through corrections and lost responses."""
from datetime import datetime, timedelta, timezone
import json
from copy import deepcopy
from uuid import uuid4

import pytest

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_source_services_db import _configure, _token
from memory_service_runtime.governed import canon, checkpoints, db, world_app_sources_engine as engine
from memory_service_runtime.governed.world_app_sources_models import SourceItem
from memory_service_runtime.governed.errors import GovernedError


pytestmark = [pytest.mark.db, pytest.mark.owner]


def _setup(world, tmp_path):
    w = world.w
    task = w.create("owner", "Task", "eo", {"title": "Synthetic Nexus correction scope",
        "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    choice = {"source": {"adapter": "work-increment/0.1", "source_id": "synthetic-nexus-meeting", "locator": "meeting:synthetic-nexus"},
        "version_scope": "authorized_increments", "target_task_ids": [task], "audience": "current_scope_members",
        "history": {"start_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(), "end_at": None,
            "time_zone": "UTC", "calendar_reference": "test:authorized-source-period"},
        "read_evidence": {"kind": "provider_grant", "reference": "test:source-read"},
        "transfer_evidence": {"kind": "source_owner_approval", "reference": "test:source-transfer"}}
    grant = _configure(world, tmp_path, choice=choice)
    moment = datetime.now(timezone.utc).isoformat()
    body = {"selection_version": grant["selection_version"], "increment": {"source_id": "synthetic-nexus-meeting",
        "snapshot_version": "minutes-v1", "batch_id": "batch:" + uuid4().hex, "source_ready_at": moment,
        "items": [{"item_id": "conclusion:" + uuid4().hex, "item_version": "v1", "classification": "fact",
            "target_ref": w.ref(task), "field_key": "state/current_state", "value": "Synthetic initial report.",
            "quote": "The initial report is ready.", "occurred_at": moment, "locator": "meeting:synthetic-nexus#statement-one"}]}}
    return task, body


def _import(world, body):
    response = world.w.clients["agent"].post("/v1/world-service/sources/imports", json=body)
    assert response.status_code == 200, response.text
    result = response.json()["imports"][0]
    assert result["status"] == "completed", result
    return result


def _correction(body, original, text="Synthetic corrected report."):
    changed = deepcopy(body)
    changed.update(expected_version=original["version"], correction_reference="meeting:synthetic-nexus#revision-two")
    changed["increment"].update(snapshot_version="minutes-v2", batch_id="batch:correction",
        source_ready_at=datetime.now(timezone.utc).isoformat())
    changed["increment"]["items"][0].update(item_version="v2", value=text, quote="Correction: the report is ready with the revised evidence.")
    return changed


def test_same_source_correction_preserves_independent_content_and_replays_the_original_result(world, tmp_path):
    task, body = _setup(world, tmp_path)
    original = _import(world, body)
    w, client = world.w, world.w.clients["agent"]
    event = w.act("ic", "world_record_event", params={"category": "other", "subject_refs": [w.ref(task)],
        "occurred_at": datetime.now(timezone.utc).isoformat(), "content": {"text": "Synthetic independent retained knowledge."}})["event_id"]
    w.act("ic", "world_refresh_state", params={"payload": {"subject_ref": w.ref(task), "payload_type": "execution_state",
        "title": "Synthetic independent state", "as_of": datetime.now(timezone.utc).isoformat(),
        "source_event_refs": [f"event:{original['source_receipt']['result']['event_id']}", f"event:{event}"],
        "blocks": {"current_state": {"text": "Synthetic initial report.\n\nSynthetic independent retained knowledge.",
            "refs": [f"event:{original['source_receipt']['result']['event_id']}", f"event:{event}"]},
            "materials": {"artifacts": ["https://example.invalid/retained-evidence"]}}}})
    changed = _correction(body, original)
    endpoint = f"/v1/world-service/sources/imports/{original['import_id']}/correct"
    answer = client.post(endpoint, json=changed)
    assert answer.status_code == 200, answer.text
    corrected = answer.json()["imports"][0]
    assert corrected["status"] == "completed", corrected
    assert corrected["result"]["readback"] == "verified"
    read = client.get(f"/v1/world-service/sources/imports/{corrected['import_id']}/result").json()
    assert read["source_record"]["event"]["category"] == "correction"
    assert read["source_record"]["event"]["supersedes_event_id"] == original["source_receipt"]["result"]["event_id"]
    blocks = {block["id"]: block["value"] for block in w.read(task)["records"]["latest_state"]["blocks"]}
    assert blocks["current_state"]["text"] == "Synthetic corrected report.\n\nSynthetic independent retained knowledge."
    assert blocks["materials"]["artifacts"] == ["https://example.invalid/retained-evidence"]
    again = client.post(endpoint, json=changed)
    assert again.status_code == 200, again.text
    assert again.json()["imports"][0]["result"]["receipt"]["receipt_id"] == corrected["result"]["receipt"]["receipt_id"]


def test_correction_rejects_an_unrelated_source_conclusion(world, tmp_path):
    _, body = _setup(world, tmp_path)
    original = _import(world, body)
    changed = _correction(body, original)
    changed["increment"]["items"][0]["item_id"] = "unrelated-conclusion"
    answer = world.w.clients["agent"].post(f"/v1/world-service/sources/imports/{original['import_id']}/correct", json=changed)
    assert answer.status_code == 403, answer.text
    assert answer.json()["error"]["code"] == "SOURCE_CORRECTION_MISMATCH"


@pytest.mark.parametrize("shared", [False, True])
def test_material_correction_removes_only_its_own_unshared_additions(world, tmp_path, shared):
    task, body = _setup(world, tmp_path)
    old, new, retained = (f"https://example.invalid/{name}" for name in ("old", "corrected", "independent"))
    body["increment"]["items"][0].update(field_key="state/materials", value=[old])
    original = _import(world, body)
    w = world.w
    evidence = w.act("ic", "world_record_event", params={"category": "other", "subject_refs": [w.ref(task)],
        "occurred_at": datetime.now(timezone.utc).isoformat(), "content": {"text": "Synthetic independent materials.",
            "artifacts": [retained, *([old] if shared else [])]}})["event_id"]
    w.act("ic", "world_refresh_state", params={"payload": {"subject_ref": w.ref(task), "payload_type": "execution_state",
        "title": "Synthetic independently maintained material", "as_of": datetime.now(timezone.utc).isoformat(),
        "source_event_refs": [f"event:{original['source_receipt']['result']['event_id']}", f"event:{evidence}"],
        "blocks": {"materials": {"artifacts": [old, retained], "refs": [f"event:{evidence}"]},
            "current_state": {"text": "Synthetic unrelated progress stays."}}}})
    changed = _correction(body, original)
    changed["increment"]["items"][0]["value"] = [new]
    answer = w.clients["agent"].post(f"/v1/world-service/sources/imports/{original['import_id']}/correct", json=changed)
    assert answer.status_code == 200, answer.text
    corrected = answer.json()["imports"][0]
    assert corrected["status"] == "completed", corrected
    blocks = {block["id"]: block["value"] for block in w.read(task)["records"]["latest_state"]["blocks"]}
    assert set(blocks["materials"]["artifacts"]) == {retained, new, *([old] if shared else [])}
    assert blocks["current_state"]["text"] == "Synthetic unrelated progress stays."
    read = w.clients["agent"].get(f"/v1/world-service/sources/imports/{corrected['import_id']}/result")
    assert read.status_code == 200 and read.json()["task_verification"]["readback"] == "verified"


def test_a_lost_state_response_recovers_the_original_receipt_without_reexecution(world, tmp_path, monkeypatch):
    task, body = _setup(world, tmp_path)
    original_checkpoint = checkpoints.checkpoint
    failed = False

    def disconnect(name, detail):
        nonlocal failed
        if name == "world_source_state_committed" and not failed:
            failed = True
            raise GovernedError("HTTP_UNAVAILABLE", "Synthetic state response lost.", status=503)
        return original_checkpoint(name, detail)

    monkeypatch.setattr(checkpoints, "checkpoint", disconnect)
    client = world.w.clients["agent"]
    answer = client.post("/v1/world-service/sources/imports", json=body)
    assert answer.status_code == 200, answer.text
    blocked = answer.json()["imports"][0]
    assert blocked["status"] == "blocked" and blocked["retryable"]
    snapshot_id = world.w.read(task)["records"]["latest_state"]["object_id"]
    answer = client.post(f"/v1/world-service/sources/imports/{blocked['import_id']}/retry", json={"expected_version": blocked["version"]})
    assert answer.status_code == 200, answer.text
    recovered = answer.json()["import"]
    assert recovered["status"] == "completed", recovered
    assert recovered["result"]["readback"] == "verified"
    assert world.w.read(task)["records"]["latest_state"]["object_id"] == snapshot_id


def test_source_status_projection_never_exposes_the_service_private_workflow(world, tmp_path):
    _, body = _setup(world, tmp_path)
    imported = _import(world, body)
    event_id = imported["source_receipt"]["result"]["event_id"]
    with db.transaction(_token(world.w, "ic")) as (conn, ctx):
        status = conn.execute("SELECT gov_world_service_source_status(%s::uuid) AS status", (event_id,)).fetchone()["status"]
        assert status == {"status": "active"}
        assert conn.execute("SELECT current_setting('app.world_source_status_internal',true) AS setting").fetchone()["setting"] != "on"
        conn.execute("SELECT set_config('app.world_source_status_internal','on',true)")
        assert conn.execute("SELECT gov_world_service_source_status_internal() AS allowed").fetchone()["allowed"] is False
        for table in ("gov_world_app_source_imports", "gov_world_app_source_selections"):
            found = conn.execute(f"SELECT count(*) AS n FROM {table} WHERE scope_id=%s AND principal_id=%s",
                                 (ctx.scope_id, world.pid["agent"])).fetchone()["n"]
            assert found == 0


def test_ambiguous_later_text_is_preserved_for_the_source_reviewer(world, tmp_path):
    task, body = _setup(world, tmp_path)
    original = _import(world, body)
    evidence = world.w.act("ic", "world_record_event", params={"category": "other", "subject_refs": [world.w.ref(task)],
        "occurred_at": datetime.now(timezone.utc).isoformat(), "content": {"text": "Synthetic later independent rewrite."}})["event_id"]
    world.w.act("ic", "world_refresh_state", params={"payload": {"subject_ref": world.w.ref(task),
        "payload_type": "execution_state", "title": "Synthetic revised independent knowledge",
        "as_of": datetime.now(timezone.utc).isoformat(), "source_event_refs": [f"event:{evidence}"],
        "blocks": {"current_state": {"text": "Synthetic later independently rewritten progress."}}}})
    snapshot = world.w.read(task)["records"]["latest_state"]["object_id"]
    answer = world.w.clients["agent"].post(f"/v1/world-service/sources/imports/{original['import_id']}/correct", json=_correction(body, original))
    assert answer.status_code == 200, answer.text
    result = answer.json()["imports"][0]
    assert result["status"] == "pending" and result["pending"]["code"] == "SOURCE_CORRECTION_CONFLICT"
    assert result["handler"]["role"] == "source_reviewer" and result["handler"]["handoff_status"] == "not_notified"
    assert world.w.read(task)["records"]["latest_state"]["object_id"] == snapshot


def test_an_unknown_original_post_cannot_follow_a_new_source_selection(world, tmp_path):
    _, body = _setup(world, tmp_path)
    client = world.w.clients["agent"]
    pinned = client.headers["If-World-Source-Selection"]
    original = _import(world, body)
    choice = json.loads((tmp_path / "choice.json").read_text())
    choice["transfer_evidence"]["reference"] = "test:source-permission-changed-after-original-intent"
    _configure(world, tmp_path, choice=choice)
    answer = client.post("/v1/world-service/sources/imports", json=body, headers={"If-World-Source-Selection": pinned})
    assert answer.status_code == 409, answer.text
    assert answer.json()["error"]["code"] == "SOURCE_AUTHORIZATION_CHANGED"
    historical = client.get(f"/v1/world-service/sources/imports/{original['import_id']}/result")
    assert historical.status_code == 200, historical.text
    assert historical.json()["source_authorization_current"] is False
    assert historical.json()["task_verification"]["readback"] == "verified"


def test_multiline_original_fact_is_corrected_as_one_complete_segment(world, tmp_path):
    task, body = _setup(world, tmp_path)
    body["increment"]["items"][0]["value"] = "First source paragraph.\n\nSecond source paragraph."
    original = _import(world, body)
    answer = world.w.clients["agent"].post(f"/v1/world-service/sources/imports/{original['import_id']}/correct", json=_correction(body, original))
    assert answer.status_code == 200, answer.text
    corrected = answer.json()["imports"][0]
    assert corrected["status"] == "completed", corrected
    blocks = {block["id"]: block["value"] for block in world.w.read(task)["records"]["latest_state"]["blocks"]}
    assert blocks["current_state"]["text"] == "Synthetic corrected report."


def test_new_permission_reuses_the_original_placement_without_adding_the_fact_twice(world, tmp_path):
    task, body = _setup(world, tmp_path)
    client = world.w.clients["agent"]
    original = _import(world, body)
    snapshot = world.w.read(task)["records"]["latest_state"]["object_id"]
    choice = json.loads((tmp_path / "choice.json").read_text())
    choice["transfer_evidence"]["reference"] = "test:renewed-material-permission"
    _configure(world, tmp_path, choice=choice)
    replay = _import(world, body)
    assert replay["source_receipt"]["receipt_id"] == original["source_receipt"]["receipt_id"]
    assert replay["result"]["receipt"]["receipt_id"] == original["result"]["receipt"]["receipt_id"]
    assert replay["placement_reused"] is True
    assert world.w.read(task)["records"]["latest_state"]["object_id"] == snapshot
    observed = client.get(f"/v1/world-service/sources/imports/{replay['import_id']}/result")
    assert observed.status_code == 200 and observed.json()["task_verification"]["readback"] == "verified"


def test_a_foreign_event_cannot_be_adopted_as_a_service_record_or_later_corrected(world, tmp_path):
    task, body = _setup(world, tmp_path)
    client = world.w.clients["agent"]
    connection = client.get("/v1/world-service/sources/connection").json()
    source = {**connection["selection"]["choice"]["source"], "service": {
        "principal_id": world.pid["agent"], "selection_id": connection["grant"]["selection_id"],
        "selection_version": connection["grant"]["selection_version"]}}
    item = SourceItem.model_validate(body["increment"]["items"][0])
    forged = world.w.act("ic", "world_record_event", params={"category": "meeting", "subject_refs": [world.w.ref(task)],
        "occurred_at": item.occurred_at.isoformat(), "content": {
            "text": canon.canonicalize(engine._source_content(source, item)).decode("utf-8")}})["event_id"]
    body["increment"]["items"][0]["source_event_ref"] = f"event:{forged}"
    answer = client.post("/v1/world-service/sources/imports", json=body)
    assert answer.status_code == 403 and answer.json()["error"]["code"] == "SOURCE_EVIDENCE_MISMATCH"
    event = client.get("/v1/world/events", params={"cites": forged}).json()["items"][0]
    assert event["corrected_by"] == [] and event["principal"]["principal_id"] == world.pid["ic"]
