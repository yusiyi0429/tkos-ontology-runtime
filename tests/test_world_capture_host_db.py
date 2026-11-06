"""Managed desktop host -> real Source HTTP and isolated app-role PostgreSQL.

Only a synthetic credential and explicit test extractor enter the Node process's
stdin. No installed client credential, OS secret store or real material is used.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_capture_sources_db import capture_runtime, _selected_capture, _session, _imports  # noqa: F401


pytestmark = [pytest.mark.db, pytest.mark.owner]
ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "packages/world-capture-host/tests/runtime-driver.mjs"


def _host(runtime, api, source, item, directory, **changes):
    node = shutil.which("node")
    if node is None:
        pytest.fail("Node 22.13+ is required for the managed host integration.", pytrace=False)
    body = {"origin": runtime.url, "token": api.headers["authorization"].removeprefix("Bearer "),
            "root": source["root"], "selection_id": source["selection_id"], "item": item,
            "directory": str(directory), **changes}
    environment = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG") if key in os.environ}
    result = subprocess.run([node, "--stack-trace-limit=2", str(DRIVER)], input=json.dumps(body),
                            text=True, capture_output=True, timeout=45, cwd=ROOT, env=environment)
    if result.returncode not in {0, 74}:
        pytest.fail("The isolated host failed; source contents and credentials are not printed.", pytrace=False)
    return result.returncode, json.loads(result.stdout) if result.stdout else None


def _window_selection(api):
    """The newest source choice a component confirmed in its own window, as world lists it for this person (earlier
    tests in this module leave theirs from other synthetic devices)."""
    items = api.get("/v1/world-app/sources", params={"limit": 100}).json()["items"]
    return max((item for item in items if item["confirmation"]["mode"] == "component_window"), key=lambda item: item["created_at"])


def test_host_recovers_a_real_committed_import_after_process_exit_without_duplicate_business_effects(world, capture_runtime, tmp_path):
    api, task, source, item, path = _selected_capture(world, tmp_path)
    directory = tmp_path / "component-private"
    code, _ = _host(capture_runtime, api, source, item, directory, fault="exit_after_source_commit", window={"task_ids": [task]})
    assert code == 74
    source = {**source, "selection_id": _window_selection(api)["selection_id"]}
    first = _imports(api, source)
    assert len(first) == 1 and first[0]["status"] == "completed"
    code, recovered = _host(capture_runtime, api, source, item, directory, resume=True)
    assert code == 0 and recovered["status"] == "accepted" and recovered["observed_at"]
    replay = _imports(api, source)
    assert len(replay) == 1 and replay[0]["import_id"] == first[0]["import_id"]
    assert replay[0]["result"]["receipt"]["receipt_id"] == first[0]["result"]["receipt"]["receipt_id"]
    proof = api.get(f"/v1/world-app/sources/imports/{first[0]['import_id']}/result").json()
    assert proof["task_verification"]["readback"] == "verified"
    assert proof["task_verification"]["recorded"] is True
    for file in directory.iterdir():
        text = file.read_text()
        assert api.headers["authorization"].removeprefix("Bearer ") not in text
        assert "RAW_SYNTHETIC_TOOL_OUTPUT_KEEP_LOCAL" not in text
    assert path.exists()


def test_host_without_an_extractor_reports_pending_extraction_and_stops_after_revocation(world, capture_runtime, tmp_path):
    api, task, source, item, _ = _selected_capture(world, tmp_path)
    directory = tmp_path / "component-private"
    code, waiting = _host(capture_runtime, api, source, item, directory, semantic=False, window={"task_ids": [task]})
    assert code == 0 and waiting["status"] == "awaiting_extraction" and waiting["extraction"]["pending"] == 2
    source = {**source, "selection_id": _window_selection(api)["selection_id"]}
    assert _imports(api, source) == []
    runs = api.get(f"/v1/world-app/sources/{source['selection_id']}/runs").json()
    latest = runs["latest_observation"]
    assert latest["coverage_status"] == "partial" and latest["delivery_status"] == "accepted_with_gaps"
    assert {issue["code"] for issue in latest["issues"]} == {"extraction_pending"}
    assert all(issue["handler"]["role"] == "current_person" for issue in latest["issues"])
    assert [entry["reason"] for entry in latest["pending"]] == ["extraction_pending"] * 2
    assert runs["last_complete_check_at"] is None
    for file in directory.iterdir():
        assert "记录合成进展" not in file.read_text() and "本地验证通过" not in file.read_text()
    revoked = api.post(f"/v1/world-app/sources/{source['selection_id']}/revoke", json={"expected_version": 1})
    assert revoked.status_code == 200
    code, stopped = _host(capture_runtime, api, source, item, directory, resume=True, semantic=False, agent="extract")
    assert code == 0 and stopped["status"] == "permission_denied" and stopped["enabled"] is False and stopped["agent"] is None
    assert _imports(api, source) == []


def test_original_agent_extraction_is_sent_by_the_host_read_back_and_never_replayed_as_a_new_version(world, capture_runtime, tmp_path):
    api, task, source, item, path = _selected_capture(world, tmp_path)
    directory = tmp_path / "component-private"
    code, waiting = _host(capture_runtime, api, source, item, directory, semantic=False, window={"task_ids": [task]})
    source = {**source, "selection_id": _window_selection(api)["selection_id"]}
    assert code == 0 and waiting["extraction"]["pending"] == 2 and _imports(api, source) == []
    code, extracted = _host(capture_runtime, api, source, item, directory, resume=True, semantic=False, agent="extract")
    assert code == 0 and extracted["agent"]["channel_has_token"] is False
    assert sorted(entry["role"] for entry in extracted["agent"]["listed"]) == ["assistant", "user"]
    assert len(extracted["agent"]["accepted"]) == 2 and extracted["agent"]["rejected"] == []
    assert extracted["extraction"]["pending"] == 0 and extracted["extraction"]["submitted"] == 0
    first = _imports(api, source)
    assert len(first) == 1 and first[0]["status"] == "completed"
    answer = next(entry for entry in extracted["agent"]["listed"] if entry["role"] == "assistant")
    proof = api.get(f"/v1/world-app/sources/imports/{first[0]['import_id']}/result").json()
    assert proof["import"]["source_item_id"] == answer["item_id"] and proof["import"]["source_version"] == answer["item_version"]
    assert proof["task_verification"]["readback"] == "verified" and proof["task_verification"]["recorded"] is True
    read = api.get(f"/v1/task-writeback/tasks/{task}").json()["task"]
    state = next(b["value"] for b in read["records"]["latest_state"]["blocks"] if b["id"] == "current_state")
    assert state["text"] == item["value"]
    timing = api.get("/v1/world-app/source-observations/imports", params={"import_id": first[0]["import_id"]}).json()["items"][0]
    waited = timing["durations"]["awaiting_local_extraction"]
    assert waited["basis"] == "recorded_endpoints" and waited["seconds"] is not None and waited["seconds"] >= 0
    original_ready = json.loads(path.read_text().splitlines()[-1])["timestamp"]
    assert timing["times"]["source_ready"]["at"] is not None
    from datetime import datetime
    assert datetime.fromisoformat(timing["times"]["source_ready"]["at"]) == datetime.fromisoformat(original_ready), \
        "Waiting for extraction does not reset source readiness."
    runs = api.get(f"/v1/world-app/sources/{source['selection_id']}/runs").json()
    assert runs["last_complete_check_at"] is not None
    code, replay = _host(capture_runtime, api, source, item, directory, resume=True, semantic=False, agent="resubmit",
                         resubmit=[{"item_id": answer["item_id"], "item_version": answer["item_version"]}])
    assert code == 0 and replay["agent"]["accepted"] == [] and replay["agent"]["rejected"] == ["not_pending"]
    again = _imports(api, source)
    assert len(again) == 1 and again[0]["import_id"] == first[0]["import_id"]
    assert again[0]["result"]["receipt"]["receipt_id"] == first[0]["result"]["receipt"]["receipt_id"]
    for file in directory.iterdir():
        text = file.read_text()
        assert api.headers["authorization"].removeprefix("Bearer ") not in text
        assert "记录合成进展" not in text and "RAW_SYNTHETIC_TOOL_OUTPUT_KEEP_LOCAL" not in text


def _run(api, source, key, observed, *, pending=(), import_ids=()):
    waiting = [{"item_id": item_id, "reason": "extraction_pending", "item_version": version} for item_id, version in pending]
    body = {"request_key": f"source-run:{key}", "selection_version": source["selection_version"], "trigger": "source_change",
            "observed_at": observed.isoformat(), "started_at": observed.isoformat(), "finished_at": observed.isoformat(),
            "coverage_status": "partial" if waiting else "ready", "coverage_code": "coverage_incomplete" if waiting else "increment_ready",
            "discovered_files": 1, "read_files": 1, "read_bytes": 1, "issue_count": len(waiting),
            "issues": [{"code": "extraction_pending"} for _ in waiting], "pending_count": len(waiting), "pending": waiting,
            "planned_batches": len(import_ids) and 1, "accepted_batches": len(import_ids) and 1,
            "delivery_status": "accepted_with_gaps" if waiting else "accepted",
            "import_count": len(import_ids), "import_ids": list(import_ids)}
    response = api.post(f"/v1/world-app/sources/{source['selection_id']}/runs", json=body)
    assert response.status_code == 200, response.text


def test_extraction_wait_counts_only_the_delivered_version_up_to_its_delivering_run(world, capture_runtime, tmp_path):
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    api, task, source, item, _ = _selected_capture(world, tmp_path)
    entry, old, new = "entry-" + "c" * 64, "1" * 64, "2" * 64
    start = datetime.now(timezone.utc) - timedelta(minutes=30)
    _run(api, source, uuid4(), start, pending=[(entry, old)])
    _run(api, source, uuid4(), start + timedelta(minutes=10), pending=[(entry, new)])
    imported = api.post(f"/v1/world-app/sources/{source['selection_id']}/imports", json={
        "selection_version": source["selection_version"], "increment": {
            "source_id": source["source_id"], "snapshot_version": "snapshot-1", "batch_id": f"batch-{uuid4()}",
            "source_ready_at": start.isoformat(), "items": [{**item, "item_id": entry, "item_version": new,
                "locator": f"local-capture:{source['source_id']}/{entry}@{new}"}]}})
    assert imported.status_code == 200, imported.text
    import_id = imported.json()["imports"][0]["import_id"]
    _run(api, source, uuid4(), start + timedelta(minutes=25), import_ids=[import_id])
    _run(api, source, uuid4(), start + timedelta(minutes=28), pending=[(entry, new)])
    timing = api.get("/v1/world-app/source-observations/imports", params={"import_id": import_id}).json()["items"][0]
    waited = timing["durations"]["awaiting_local_extraction"]
    assert waited["basis"] == "recorded_endpoints" and waited["seconds"] == 15 * 60, waited


def test_window_setup_confirms_in_the_component_and_lists_only_the_persons_in_progress_work(world, capture_runtime, tmp_path):
    api, task, source, item, _ = _selected_capture(world, tmp_path)
    directory = tmp_path / "window-private"
    code, result = _host(capture_runtime, api, source, item, directory, semantic=False,
                         window={"task_ids": [task], "workdays": [1, 2, 3, 4, 5], "time_zone": "Asia/Shanghai"})
    assert code == 0, result
    listed = {entry["id"]: entry["type"] for entry in result["targets"]}
    assert listed.get(task) == "Task"
    # Only objects the person is responsible for: every listed one reads back with this person as DRI.
    for object_id in listed:
        principals = api.get(f"/v1/world/objects/{object_id}").json()["identity"]["responsible"]["principals"]
        assert world.pid["ic"] in [person["principal_id"] for person in principals]
    assert len(result["suggested"]["working_dates"]) == 7
    selected = api.get(f"/v1/world-app/sources/{result['selection_id']}").json()["selection"]
    assert selected["selection_id"] == _window_selection(api)["selection_id"]
    assert selected["authorization_basis"] == "reported_component_window"
    assert selected["confirmation"]["mode"] == "component_window"
    assert selected["choice"]["target_task_ids"] == [task]
    assert selected["choice"]["read_evidence"]["kind"] == "own_material"
    assert selected["choice"]["history"]["time_zone"] == "Asia/Shanghai"
    assert result["enabled"] is True and result["status"] == "awaiting_extraction"
    runs = api.get(f"/v1/world-app/sources/{result['selection_id']}/runs").json()
    assert runs["latest_observation"]["coverage_status"] == "partial"
    for file in directory.iterdir():
        assert api.headers["authorization"].removeprefix("Bearer ") not in file.read_text()


def test_an_agent_choice_an_earlier_window_applied_to_a_folder_pauses_without_reading_or_revoking(world, capture_runtime, tmp_path):
    api, task, source, item, _ = _selected_capture(world, tmp_path)
    # world returns how each choice was confirmed, in the single read and in the list the component reads.
    agent = api.get(f"/v1/world-app/sources/{source['selection_id']}").json()["selection"]
    assert agent["confirmation"]["mode"] == "current_dialogue"
    listed = api.get("/v1/world-app/sources", params={"limit": 100}).json()["items"]
    assert next(entry for entry in listed if entry["selection_id"] == source["selection_id"])["confirmation"]["mode"] == "current_dialogue"
    directory = tmp_path / "component-private"
    code, paused = _host(capture_runtime, api, source, item, directory, adopted=True)
    assert code == 0, paused
    assert (paused["status"], paused["enabled"], paused["selection_id"]) == ("reconfirm_required", False, None)
    assert _imports(api, source) == []
    runs = api.get(f"/v1/world-app/sources/{source['selection_id']}/runs").json()
    assert runs["latest_observation"] is None
    assert api.get(f"/v1/world-app/sources/{source['selection_id']}").json()["selection"]["status"] == "active"
    settings = json.loads((directory / "settings.json").read_text())
    assert (settings["selection_id"], settings["capture_enabled"], settings["location"]["root"]) == (None, False, source["root"])


def _draft_mission(world):
    w = world.w
    created = w.create("dri", "Mission", "eo", {"title": "合成 Mission 草稿", "goal_ref": w.ref(world.made["P1"]),
                                                "blocks": {"mission_plan": {"text": "Play：合成打法。"}}})
    w.act("dri", "world_assign", created["object_id"], {"principal_id": world.pid["owner"]})
    return created["object_id"]


@pytest.mark.parametrize("who,key,status,label", [
    ("owner", "M_est", "established", "已成立"), ("owner", "M_cand", "committed", "已承诺"), ("owner", None, "draft", "草稿"),
    ("ic", "T_assigned", "assigned", "已指派")])
def test_window_lists_open_work_beyond_in_progress_and_ordinary_progress_lands_on_it(world, capture_runtime, tmp_path, who, key, status, label):
    w, api = world.w, world.w.clients[who]
    target = world.made[key] if key else _draft_mission(world)
    before = w.read(target)
    mission = before["business"]["object_type"] == "Mission"
    assert before["records"]["lifecycle"]["status"] == status
    path, moment = _session(tmp_path)
    item = {"classification": "fact", "target_ref": w.ref(target), "field_key": "record/progress" if mission else "state/current_state",
            "value": f"合成进展：{label}状态下的一条普通进展。", "quote": "本地验证通过，未经正式完成确认。", "occurred_at": moment.isoformat()}
    code, result = _host(capture_runtime, api, {"root": str(tmp_path / "selected-sessions"), "selection_id": None}, item,
                         tmp_path / "window-private", window={"mission_ids" if mission else "task_ids": [target],
                                                              "workdays": [1, 2, 3, 4, 5, 6, 7], "time_zone": "Asia/Shanghai"})
    assert code == 0, result
    listed = {entry["id"]: entry for entry in result["targets"]}
    assert (listed[target]["status"], listed[target]["status_label"]) == (status, label)
    assert result["status"] == "accepted", result
    imported = _imports(api, {"selection_id": result["selection_id"]})
    assert [entry["status"] for entry in imported] == ["completed"], imported
    proof = api.get(f"/v1/world-app/sources/imports/{imported[0]['import_id']}/result").json()
    assert proof["fact_verification" if mission else "task_verification"]["readback"] == "verified", proof
    # Ordinary progress neither moves the lifecycle nor approves anything.
    assert w.read(target)["records"]["lifecycle"]["status"] == status


def test_the_host_lists_a_tasks_criteria_from_the_real_read_and_refuses_a_result_that_names_none(world, capture_runtime, tmp_path):
    api, task, source, item, _ = _selected_capture(world, tmp_path)
    world.w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"definition": {"components": [
        {"id": "outcome", "type": "outcome", "text": "Synthetic outcome."},
        {"id": "ac-1", "type": "acceptance_criterion", "text": "Synthetic criterion one."}]}}}})
    directory = tmp_path / "component-private"
    code, _ = _host(capture_runtime, api, source, item, directory, semantic=False, window={"task_ids": [task]})
    source = {**source, "selection_id": _window_selection(api)["selection_id"]}
    assert code == 0
    code, refused = _host(capture_runtime, api, source, item, directory, resume=True, semantic=False, agent="extract")
    [target] = refused["agent"]["targets"]
    assert (target["type"], target["field_key"]) == ("Task", "state/current_state")
    assert [(entry["id"], entry["kind"]) for entry in target["criteria"]] == [("outcome", "outcome"), ("ac-1", "acceptance_criterion")]
    assert isinstance(target["recorded"], list) and {entry["source"] for entry in target["recorded"]} <= {"capture", "daily", "other", "snapshot"}
    assert code == 0 and refused["agent"]["rejected"] == ["criterion_unlinked"] and len(refused["agent"]["accepted"]) == 1
    assert refused["extraction"]["pending"] == 1
    code, linked = _host(capture_runtime, api, source, {**item, "value": "【ac-1】" + item["value"]}, directory, resume=True, semantic=False, agent="extract")
    assert code == 0 and linked["agent"]["rejected"] == [] and len(linked["agent"]["accepted"]) == 1
    assert linked["extraction"]["pending"] == 0 and linked["extraction"]["submitted"] == 0
