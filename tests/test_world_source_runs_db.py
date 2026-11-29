"""Operational observations through real HTTP/app-role SQL, never business no-op events."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from memory_service_runtime.governed import control
from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_app_sources_db import _select, _increment, _prepared_definition, _confirm
from tests.test_world_capture_sources_db import capture_runtime, _selected_capture  # noqa: F401
from tests.test_world_v03_lifecycle_db import _run


pytestmark = [pytest.mark.db, pytest.mark.owner]


def _report(**changes):
    at = datetime.now(timezone.utc).isoformat()
    return {"request_key": f"source-run:{uuid4()}", "selection_version": 1, "trigger": "end_of_day",
        "observed_at": at, "started_at": at, "finished_at": at, "coverage_status": "ready", "coverage_code": "no_new_content",
        "discovered_files": 1, "read_files": 1, "read_bytes": 100, "issue_count": 0, "issues": [],
        "pending_count": 0, "pending": [], "planned_batches": 0, "accepted_batches": 0,
        "delivery_status": "accepted", "import_count": 0, "import_ids": [], **changes}


def test_empty_run_has_only_a_personal_operational_receipt_and_exact_retry(world):
    api, task = world.w.clients["ic"], world.made["T_prog"]
    selected = _select(api, task)
    path = f"/v1/world-app/sources/{selected['selection_id']}/runs"
    events = api.get(f"/v1/world/objects/{task}/events").json()
    state = api.get(f"/v1/world/objects/{task}/state").json()
    original = _report()
    first = api.post(path, json=original)
    assert first.status_code == 200, f"HTTP {first.status_code}"
    repeated = api.post(path, json=original)
    assert repeated.status_code == 200 and repeated.json() == first.json()
    assert api.post(path, json={**original, "read_bytes": 101}).status_code == 409
    proof = api.get(path).json()
    assert proof["latest_observation"]["run_id"] == first.json()["run"]["run_id"]
    assert datetime.fromisoformat(proof["last_complete_check_at"]) == datetime.fromisoformat(original["observed_at"])
    assert proof["coverage_currently_observed"] is False
    assert proof["business"]["unresolved"] == []
    assert api.get(f"/v1/world/objects/{task}/events").json() == events
    assert api.get(f"/v1/world/objects/{task}/state").json() == state
    assert api.get("/v1/world-app/sources/imports", params={"selection_id": selected["selection_id"]}).json()["items"] == []
    assert world.w.clients["owner"].get(path).status_code == 404
    assert world.w.clients["owner"].post(path, json=_report()).status_code == 404


def test_failed_coverage_retains_prior_success_and_pending_is_not_business_success(world):
    api, task = world.w.clients["ic"], world.made["T_prog"]
    selected = _select(api, task)
    path = f"/v1/world-app/sources/{selected['selection_id']}/runs"
    empty = _report()
    assert api.post(path, json=empty).status_code == 200
    body = _increment(world.w, task, item_id=f"unknown-{uuid4()}", classification="unknown")
    got = api.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)
    assert got.status_code == 200, f"HTTP {got.status_code}"
    imported = got.json()["imports"][0]
    assert imported["status"] == "pending"
    current_pending = api.get(f"/v1/world-app/work-items/{imported['work_item']['item_id']}").json()["item"]["pending"]
    failed = _report(coverage_status="partial", coverage_code="coverage_incomplete", issue_count=1,
        issues=[{"code": "parse_failed", "file_id": "a" * 64, "line": 2}], delivery_status="accepted_with_gaps",
        import_count=1, import_ids=[imported["import_id"]])
    saved = api.post(path, json=failed)
    assert saved.status_code == 200, f"HTTP {saved.status_code}"
    inspected = saved.json()["run"]["business_check"]
    assert inspected["meaning"] == "received_is_not_business_success"
    assert inspected["unresolved"][0]["pending"] == current_pending
    proof = api.get(path).json()
    assert proof["latest_observation"]["coverage_status"] == "partial"
    assert proof["latest_observation"]["issues"][0]["handler"]["role"] == "component_maintainer"
    assert datetime.fromisoformat(proof["last_complete_check_at"]) == datetime.fromisoformat(empty["observed_at"])
    unresolved = proof["business"]["unresolved"][0]
    assert unresolved["import_id"] == imported["import_id"] and unresolved["pending"] == current_pending
    assert unresolved["handler"]["principal_id"] == world.pid["ic"]
    assert unresolved["next_step"] == "resolve_reported_pending"
    other = _select(api, task)
    wrong_source = api.post(f"/v1/world-app/sources/{other['selection_id']}/runs", json={**failed, "request_key": f"source-run:{uuid4()}"})
    assert wrong_source.status_code == 403
    falsely_empty = deepcopy(failed)
    falsely_empty.update(request_key=f"source-run:{uuid4()}", coverage_status="ready", coverage_code="no_new_content")
    assert api.post(path, json=falsely_empty).status_code == 422


def test_runs_respect_read_only_revocation_and_source_version_and_cursor_binding(world, tmp_path):
    from memory_service_app.main import app

    api, task = world.w.clients["ic"], world.made["T_prog"]
    selected = _select(api, task)
    path = f"/v1/world-app/sources/{selected['selection_id']}/runs"
    original = _report()
    assert api.post(path, json=original).status_code == 200
    assert api.post(path, json=_report()).status_code == 200
    page = api.get(path, params={"limit": 1}).json()
    assert page["next_cursor"] and len(page["items"]) == 1
    assert len(api.get(path, params={"cursor": page["next_cursor"]}).json()["items"]) == 1
    other = _select(api, task)
    other_path = f"/v1/world-app/sources/{other['selection_id']}/runs"
    assert api.get(other_path, params={"cursor": page["next_cursor"]}).status_code == 422
    assert api.get(path + "?limit=1&limit=2").status_code == 422
    token_file = tmp_path / "synthetic-run-reader.token"
    _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"],
         label="synthetic-run-reader", expires_in_days=1, token_file=str(token_file), read_only=True)
    reader = TestClient(app, headers={"Authorization": "Bearer " + token_file.read_text().strip()})
    token_file.unlink()
    assert reader.get(path).status_code == 200
    assert reader.post(path, json=_report()).status_code == 403
    assert api.post(f"/v1/world-app/sources/{selected['selection_id']}/revoke", json={"expected_version": 1}).status_code == 200
    assert api.post(path, json=_report()).status_code == 403
    assert api.post(path, json=original).status_code == 200
    assert api.get(path).json()["selection_status"] == "revoked"


def test_a_run_cannot_hide_missing_gap_reasons_or_disagree_about_coverage(world):
    api, task = world.w.clients["ic"], world.made["T_prog"]
    selected = _select(api, task)
    path = f"/v1/world-app/sources/{selected['selection_id']}/runs"
    cases = [
        {"coverage_status": "partial", "coverage_code": "coverage_incomplete", "delivery_status": "accepted_with_gaps"},
        {"pending_count": 1, "pending": []},
        {"delivery_status": "accepted_with_gaps"},
        {"observed_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()},
    ]
    for values in cases:
        response = api.post(path, json=_report(**values))
        assert response.status_code == 422, f"HTTP {response.status_code}"
    assert api.get(path).json()["items"] == []


def test_completed_important_work_is_not_reported_as_awaiting_another_decision(world):
    api = world.w.clients["ic"]
    task, selected, _body, imported = _prepared_definition(world, f"completed-run-{uuid4()}")
    work_path = f"/v1/world-app/work-items/{imported['work_item']['item_id']}"
    submitted = api.post(work_path + "/submit", json={"expected_version": imported["work_item"]["version"],
        "confirmation": _confirm(imported["task_request"])["confirmation"]})
    assert submitted.status_code == 200, f"HTTP {submitted.status_code}"
    completed = submitted.json()["item"]
    assert completed["status"] == "completed" and completed["result"]["readback"] == "verified"
    events = api.get(f"/v1/world/objects/{task}/events").json()
    business = world.w.read(task)["business"]
    path = f"/v1/world-app/sources/{selected['selection_id']}/runs"
    assert api.get(path).json()["business"]["unresolved"] == []
    checked = api.post(path, json=_report())
    assert checked.status_code == 200, f"HTTP {checked.status_code}"
    assert checked.json()["run"]["business_check"]["unresolved"] == []
    assert api.get(work_path).json()["item"]["version"] == completed["version"]
    assert api.get(f"/v1/world/objects/{task}/events").json() == events
    assert world.w.read(task)["business"] == business
    assert world.w.clients["owner"].get(path).status_code == 404


@pytest.mark.parametrize("state,next_step", [
    ("rejected", "respect_rejection"), ("stale", "review_changed_request"),
    ("replaced", "review_work_item_replacement"), ("committed_unverified", "verify_original_result"),
])
def test_runs_project_current_saved_work_and_actual_commit_without_reasking_for_a_decision(world, state, next_step):
    api, w = world.w.clients["ic"], world.w
    task, selected, _body, imported = _prepared_definition(world, f"run-{state}-{uuid4()}")
    work_path = f"/v1/world-app/work-items/{imported['work_item']['item_id']}"
    confirmation = _confirm(imported["task_request"])["confirmation"]
    if state == "rejected":
        changed = api.post(work_path + "/reject", json={"expected_version": 1, "reason": "Synthetic decision: keep the original field."})
        assert changed.status_code == 200, f"HTTP {changed.status_code}"
    elif state == "stale":
        w.act("ic", "world_revise_object", task, {"payload": {"title": "A later independent Task revision"}})
        changed = api.post(work_path + "/submit", json={"expected_version": 1, "confirmation": confirmation})
        assert changed.status_code == 409, f"HTTP {changed.status_code}"
    elif state == "replaced":
        _other_task, _other_selection, _other_body, replacement = _prepared_definition(world, f"run-replacement-{uuid4()}")
        changed = api.post(work_path + "/request", json={"expected_version": 1, "request": replacement["task_request"]})
        assert changed.status_code == 200, f"HTTP {changed.status_code}"
    else:
        from memory_service_runtime.governed.world_app_tasks import TaskSubmission, _execution_command
        from memory_service_runtime.governed.task_writeback_engine import _bound_action

        confirmed = api.post(work_path + "/confirm", json={"expected_version": 1, "confirmation": confirmation})
        assert confirmed.status_code == 200, f"HTTP {confirmed.status_code}"
        # A core commit has no independent app readback; direct App now preserves its real verification evidence.
        command = _execution_command(TaskSubmission.model_validate(confirmed.json()["item"]["submission"]))
        changed = api.post("/v1/actions", json=_bound_action(command).model_dump(mode="json"))
        assert changed.status_code == 200, f"HTTP {changed.status_code}"
    current = api.get(work_path).json()["item"]
    events, business = api.get(f"/v1/world/objects/{task}/events").json(), w.read(task)["business"]
    path = f"/v1/world-app/sources/{selected['selection_id']}/runs"
    actual = api.get(path).json()["business"]["unresolved"]
    assert len(actual) == 1 and actual[0]["next_step"] == next_step
    assert actual[0]["work_item"]["version"] == current["version"]
    assert actual[0]["work_item"]["status"] == current["status"]
    day = api.post(path, json=_report())
    assert day.status_code == 200, f"HTTP {day.status_code}"
    assert day.json()["run"]["business_check"]["unresolved"] == actual
    assert api.get(f"/v1/world/objects/{task}/events").json() == events and w.read(task)["business"] == business
    assert api.get(work_path).json()["item"]["version"] == current["version"]
    if state == "committed_unverified":
        assert actual[0]["business_status"] == "committed_unverified"
        assert actual[0]["known_task_receipt_id"] == changed.json()["receipt_id"]
        recovered = api.post(work_path + "/recover", json={"expected_version": current["version"]})
        assert recovered.status_code == 200 and recovered.json()["item"]["status"] == "completed"
        assert api.get(path).json()["business"]["unresolved"] == []


@pytest.mark.parametrize("important", [True, False])
def test_source_correction_remains_visible_after_original_work_completed(world, important):
    api, w = world.w.clients["ic"], world.w
    if important:
        task, selected, _body, imported = _prepared_definition(world, f"corrected-completed-run-{uuid4()}")
        work_path = f"/v1/world-app/work-items/{imported['work_item']['item_id']}"
        submitted = api.post(work_path + "/submit", json={"expected_version": 1,
            "confirmation": _confirm(imported["task_request"])["confirmation"]})
        assert submitted.status_code == 200, f"HTTP {submitted.status_code}"
        completed = submitted.json()["item"]
    else:
        task = world.made["T_prog"]
        selected = _select(api, task)
        body = _increment(w, task, item_id=f"corrected-ordinary-run-{uuid4()}")
        response = api.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)
        assert response.status_code == 200, f"HTTP {response.status_code}"
        imported = response.json()["imports"][0]
        assert imported["status"] == "completed"
    source_id = imported["source_receipt"]["result"]["event_id"]
    corrections = []
    for _ in range(2):
        source_id = w.act("ic", "world_record_event", params={"category": "correction", "subject_refs": [w.ref(task)],
            "occurred_at": datetime.now(timezone.utc).isoformat(), "supersedes_event_id": source_id,
            "content": {"text": "Synthetic source correction; review current field without undoing its original receipt."}})["event_id"]
        corrections.append(f"event:{source_id}")
    events, business = api.get(f"/v1/world/objects/{task}/events").json(), w.read(task)["business"]
    path = f"/v1/world-app/sources/{selected['selection_id']}/runs"
    actual = api.get(path).json()["business"]["unresolved"]
    assert len(actual) == 1 and actual[0]["next_step"] == "review_source_change"
    assert actual[0]["source_changes"] == sorted(corrections)
    if important:
        assert actual[0]["work_item"]["status"] == "completed"
        assert actual[0]["known_task_receipt_id"] == completed["result"]["receipt"]["receipt_id"]
    else:
        assert actual[0]["status"] == "completed"
    day = api.post(path, json=_report())
    assert day.status_code == 200, f"HTTP {day.status_code}"
    assert day.json()["run"]["business_check"]["unresolved"] == actual
    if important:
        assert api.get(work_path).json()["item"]["version"] == completed["version"]
    assert api.get(f"/v1/world/objects/{task}/events").json() == events and w.read(task)["business"] == business


def _node(runtime, api, data, *, expected_exit=0):
    environment = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG") if key in os.environ}
    environment["WORLD_CAPTURE_TEST_TOKEN"] = api.headers["authorization"].removeprefix("Bearer ")
    environment["WORLD_CAPTURE_TEST_URL"] = runtime.url
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(["node", "--stack-trace-limit=2", str(root / "packages/world-capture/tests/run-driver.mjs")],
        input=json.dumps(data), env=environment, text=True, capture_output=True, timeout=45, cwd=root)
    if result.returncode != expected_exit:
        pytest.fail("The isolated run driver failed; source bodies and credentials are not printed.", pytrace=False)
    if expected_exit:
        return None
    return json.loads(result.stdout)


def test_actual_node_change_and_end_of_day_preserve_fact_time_and_store_only_run_receipts_when_empty(world, capture_runtime, tmp_path):
    api, task, source, item, path = _selected_capture(world, tmp_path)
    moment = datetime.fromisoformat(item["occurred_at"])
    changed = _node(capture_runtime, api, {"source": source, "item": item, "trigger": "source_change"})
    assert changed["status"] == "accepted" and changed["report"]["accepted_batches"] == 1
    assert moment < datetime.fromisoformat(changed["report"]["observed_at"])
    events = api.get(f"/v1/world/objects/{task}/events").json()
    state = api.get(f"/v1/world/objects/{task}/state").json()
    imports = api.get("/v1/world-app/sources/imports", params={"selection_id": source["selection_id"]}).json()["items"]
    assert len(imports) == 1 and datetime.fromisoformat(imports[0]["item"]["occurred_at"]) == moment
    assert imports[0]["status"] == "completed" and imports[0]["result"]["readback"] == "verified"
    source_event = next(event for event in events["events"] if event["event_id"] == imports[0]["source_receipt"]["result"]["event_id"])
    assert datetime.fromisoformat(source_event["occurred_at"]) == moment
    checked = _node(capture_runtime, api, {"source": source, "item": item, "trigger": "end_of_day", "progress": changed["progress"]})
    assert checked["status"] == "accepted" and checked["report"]["planned_batches"] == 0
    assert checked["report"]["coverage_code"] == "no_new_content"
    assert api.get(f"/v1/world/objects/{task}/events").json() == events
    assert api.get(f"/v1/world/objects/{task}/state").json() == state
    path.write_text(path.read_text() + '{broken source row}\n')
    gap = _node(capture_runtime, api, {"source": source, "item": item, "trigger": "end_of_day", "progress": checked["progress"]})
    assert gap["report"]["coverage_status"] == "partial" and gap["report"]["issue_count"] > 0
    proof = api.get(f"/v1/world-app/sources/{source['selection_id']}/runs").json()
    assert len(proof["items"]) == 3
    assert proof["latest_observation"]["coverage_status"] == "partial"
    assert datetime.fromisoformat(proof["last_complete_check_at"]) == datetime.fromisoformat(checked["report"]["observed_at"])
    assert api.get(f"/v1/world/objects/{task}/events").json() == events


def test_fresh_process_recovers_original_checkpoint_after_actual_source_commit_then_process_exit(world, capture_runtime, tmp_path):
    api, task, source, item, _path = _selected_capture(world, tmp_path)
    checkpoint = tmp_path / "component/state.json"
    options = {"source": source, "item": item, "trigger": "source_change", "state_path": str(checkpoint)}
    _node(capture_runtime, api, {**options, "fault": "exit_after_source_commit"}, expected_exit=74)
    stored = json.loads(checkpoint.read_text())
    assert stored["pending"]["phase"] == "prepared"
    original_plan = stored["pending"]["plan"]
    events = api.get(f"/v1/world/objects/{task}/events").json()
    imports = api.get("/v1/world-app/sources/imports", params={"selection_id": source["selection_id"]}).json()["items"]
    assert len(imports) == 1
    original_import = imports[0]
    recovered = _node(capture_runtime, api, {**options, "trigger": "end_of_day"})
    assert recovered["status"] == "accepted"
    assert datetime.fromisoformat(recovered["recovered_run"]["observed_at"]) == datetime.fromisoformat(original_plan["coverage"]["checked_at"])
    assert capture_runtime.transport.import_calls == 2
    replay = api.get("/v1/world-app/sources/imports", params={"selection_id": source["selection_id"]}).json()["items"]
    assert len(replay) == 1 and replay[0]["import_id"] == original_import["import_id"]
    assert replay[0]["source_receipt"]["receipt_id"] == original_import["source_receipt"]["receipt_id"]
    assert replay[0]["result"]["receipt"]["receipt_id"] == original_import["result"]["receipt"]["receipt_id"]
    assert api.get(f"/v1/world/objects/{task}/events").json() == events
    assert json.loads(checkpoint.read_text())["pending"] is None


class _DropRunReply:
    def __init__(self, app):
        self.app = app
        self.drop = True

    async def __call__(self, scope, receive, send):
        if not (self.drop and scope["type"] == "http" and scope["method"] == "POST" and scope["path"].endswith("/runs")):
            return await self.app(scope, receive, send)
        self.drop = False
        messages = []

        async def capture(message):
            messages.append(message)

        await self.app(scope, receive, capture)
        if messages[0]["status"] != 200:
            for message in messages:
                await send(message)
            return
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"1")]})


def test_lost_real_run_reply_replays_exact_report_and_keeps_original_coverage_cutoff(world, capture_runtime, tmp_path):
    api, task, source, item, _path = _selected_capture(world, tmp_path)
    capture_runtime.transport.app = _DropRunReply(capture_runtime.transport.app)
    checkpoint = tmp_path / "component/state.json"
    options = {"source": source, "item": item, "trigger": "source_change", "state_path": str(checkpoint)}
    lost = _node(capture_runtime, api, options)
    assert lost["status"] == "run_receipt_unknown" and lost["progress"] is None
    saved = json.loads(checkpoint.read_text())
    assert saved["pending"]["phase"] == "report" and saved["pending"]["report"] == lost["report"]
    path = f"/v1/world-app/sources/{source['selection_id']}/runs"
    first = api.get(path).json()["items"]
    assert len(first) == 1
    events = api.get(f"/v1/world/objects/{task}/events").json()
    recovered = _node(capture_runtime, api, {**options, "trigger": "end_of_day"})
    assert recovered["status"] == "accepted" and recovered["recovered_run"]["run_id"] == first[0]["run_id"]
    assert datetime.fromisoformat(recovered["recovered_run"]["observed_at"]) == datetime.fromisoformat(lost["report"]["observed_at"])
    assert datetime.fromisoformat(recovered["recovered_run"]["started_at"]) == datetime.fromisoformat(lost["report"]["started_at"])
    assert capture_runtime.transport.import_calls == 1
    assert len(api.get(path).json()["items"]) == 2
    assert api.get(f"/v1/world/objects/{task}/events").json() == events
