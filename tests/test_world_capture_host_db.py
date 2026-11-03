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
from tests.test_world_capture_sources_db import capture_runtime, _selected_capture, _imports  # noqa: F401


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


def test_host_recovers_a_real_committed_import_after_process_exit_without_duplicate_business_effects(world, capture_runtime, tmp_path):
    api, task, source, item, path = _selected_capture(world, tmp_path)
    directory = tmp_path / "component-private"
    code, _ = _host(capture_runtime, api, source, item, directory, fault="exit_after_source_commit")
    assert code == 74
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
    code, waiting = _host(capture_runtime, api, source, item, directory, semantic=False)
    assert code == 0 and waiting["status"] == "awaiting_extraction" and waiting["extraction"]["pending"] == 2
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
    code, waiting = _host(capture_runtime, api, source, item, directory, semantic=False)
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
    assert selected["authorization_basis"] == "reported_component_window"
    assert selected["confirmation"]["mode"] == "component_window"
    assert selected["choice"]["target_task_ids"] == [task]
    assert selected["choice"]["read_evidence"]["kind"] == "own_material"
    assert selected["choice"]["history"]["time_zone"] == "Asia/Shanghai"
    assert result["enabled"] is True and result["final"] == "awaiting_extraction"
    runs = api.get(f"/v1/world-app/sources/{result['selection_id']}/runs").json()
    assert runs["latest_observation"]["coverage_status"] == "partial"
    for file in directory.iterdir():
        assert api.headers["authorization"].removeprefix("Bearer ") not in file.read_text()
