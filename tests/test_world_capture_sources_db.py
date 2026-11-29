"""Node capture/deliver -> actual FastAPI HTTP -> isolated app-role PostgreSQL.

The test-only ASGI transport drops one successful Source response after the real
route has committed. It never replaces source processing or business writes.
"""
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
import uvicorn

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401


pytestmark = [pytest.mark.db, pytest.mark.owner]
ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "packages/world-capture/tests/runtime-driver.mjs"


class _DropCommittedReply:
    def __init__(self, app):
        self.app = app
        self.drop_next_import = False
        self.dropped = 0
        self.import_calls = 0

    async def __call__(self, scope, receive, send):
        is_import = scope["type"] == "http" and scope["method"] == "POST" and scope["path"].endswith("/imports")
        if is_import:
            self.import_calls += 1
        if not is_import or not self.drop_next_import:
            return await self.app(scope, receive, send)
        self.drop_next_import = False
        messages = []

        async def collect(message):
            messages.append(message)

        await self.app(scope, receive, collect)
        if messages[0]["status"] != 200:
            for message in messages:
                await send(message)
            return
        self.dropped += 1
        # Runtime already committed; returning an unfinished HTTP response makes
        # uvicorn close only this connection before the original JSON arrives.
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"1")]})


@pytest.fixture
def capture_runtime(world):
    from memory_service_app.main import app

    if not os.environ.get("APP_DATABASE_URL"):
        pytest.fail("This integration requires the isolated application role.", pytrace=False)
    transport = _DropCommittedReply(app)
    logger = logging.getLogger("uvicorn.error")
    previous_level = logger.level
    server = uvicorn.Server(uvicorn.Config(transport, lifespan="off", access_log=False, log_config=None,
                                           log_level="critical", loop="asyncio", http="h11"))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    try:
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started, "The isolated Runtime HTTP server did not start."
        yield SimpleNamespace(url=f"http://127.0.0.1:{port}", transport=transport)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        logger.setLevel(previous_level)
        assert not thread.is_alive(), "The test's HTTP server did not stop."


def _node(runtime, client, payload):
    node = shutil.which("node")
    if node is None:
        pytest.fail("Node 22+ is required for the capture integration.", pytrace=False)
    environment = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG") if key in os.environ}
    # This is a newly provisioned synthetic actor, never an installed Agent's secret.
    environment["WORLD_CAPTURE_TEST_TOKEN"] = client.headers["authorization"].removeprefix("Bearer ")
    environment["WORLD_CAPTURE_TEST_URL"] = runtime.url
    try:
        result = subprocess.run([node, "--stack-trace-limit=2", str(DRIVER)], input=json.dumps(payload), env=environment,
                                text=True, capture_output=True, timeout=45, cwd=ROOT)
    except subprocess.TimeoutExpired:
        pytest.fail("The isolated Node driver timed out.", pytrace=False)
    if result.returncode:
        pytest.fail("The isolated Node driver failed; source bodies and credentials are not printed.", pytrace=False)
    return json.loads(result.stdout)


def _selected_capture(world, tmp_path):
    client, task = world.w.clients["ic"], world.made["T_prog"]
    source_id = f"capture:{uuid4()}"
    moment = datetime.now(timezone.utc)
    history = {"start_at": (moment - timedelta(days=7)).isoformat(), "end_at": None,
               "calendar_reference": "dialogue:synthetic-local-history", "time_zone": "UTC"}
    choice = {"source": {"adapter": "work-increment/0.1", "source_id": source_id, "locator": f"local-capture:{source_id}"},
              "version_scope": "authorized_increments", "target_task_ids": [task], "audience": "current_scope_members",
              "history": history,
              "read_evidence": {"kind": "own_material", "reference": "dialogue:synthetic-local-read"},
              "transfer_evidence": {"kind": "own_material", "reference": "dialogue:synthetic-local-transfer"}}
    prepared = client.post("/v1/world-app/sources/prepare", json={"choice": choice})
    assert prepared.status_code == 200, "Source selection preparation failed."
    request = prepared.json()["request"]
    selected = client.post("/v1/world-app/sources", json={"request": request, "confirmation": {
        "mode": "current_dialogue", "decision": "confirm", "approved_digest": request["digest"],
        "text": "Allow this synthetic local source and necessary increments in this company.",
        "confirmed_at": datetime.now(timezone.utc).isoformat()}})
    assert selected.status_code == 200, "Source selection failed."
    selection = selected.json()["selection"]
    path, moment = _session(tmp_path)
    source = {"source_id": source_id, "device_id": "synthetic-device-a", "root": str(tmp_path / "selected-sessions"),
              "canonical_root": str((tmp_path / "selected-sessions").resolve()),
              "format": "codex-rollout-jsonl/1", "selection_id": selection["selection_id"], "selection_version": selection["version"],
              "binding": selection["binding"], "history": {"from": selection["choice"]["history"]["start_at"], "to": None}}
    item = {"classification": "fact", "target_ref": world.w.ref(task), "field_key": "state/current_state",
            "value": "Synthetic capture validation passed; completion remains undecided.",
            "quote": "本地验证通过，未经正式完成确认。", "occurred_at": moment.isoformat()}
    return client, task, source, item, path


def _session(tmp_path):
    """One synthetic Codex session under tmp_path/selected-sessions: a request, a tool output that stays local, an answer."""
    moment = datetime.now(timezone.utc)
    path = tmp_path / "selected-sessions/2025/01/01/rollout.jsonl"
    path.parent.mkdir(parents=True)
    records = [
        {"type": "session_meta", "timestamp": "2025-01-01T00:00:00Z", "payload": {"id": f"synthetic-{uuid4()}"}},
        {"type": "event_msg", "timestamp": moment.isoformat(), "payload": {"type": "user_message", "message": "记录合成进展。"}},
        {"type": "response_item", "timestamp": moment.isoformat(), "payload": {"type": "function_call_output", "output": "RAW_SYNTHETIC_TOOL_OUTPUT_KEEP_LOCAL"}},
        {"type": "event_msg", "timestamp": moment.isoformat(), "payload": {"type": "task_complete", "turn_id": "synthetic-turn-1", "last_agent_message": "合成报告：本地验证通过，未经正式完成确认。"}},
    ]
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records))
    return path, moment


def _imports(client, source):
    response = client.get("/v1/world-app/sources/imports", params={"selection_id": source["selection_id"]})
    assert response.status_code == 200, "Persisted Source receipts could not be read."
    return response.json()["items"]


def test_node_capture_replays_a_lost_real_source_response_then_acks_persisted_receipts(world, capture_runtime, tmp_path):
    client, task, source, item, path = _selected_capture(world, tmp_path)
    original = path.read_bytes()
    before = client.get(f"/v1/world/objects/{task}/events").json()["events"]
    plan = _node(capture_runtime, client, {"mode": "capture", "source": source, "item": item})
    assert plan["coverage"]["status"] == "ready" and len(plan["batches"]) == 1
    assert len(plan["batches"][0]["increment"]["items"]) == 1
    assert "RAW_SYNTHETIC_TOOL_OUTPUT_KEEP_LOCAL" not in json.dumps(plan)
    assert _imports(client, source) == []
    assert len(client.get(f"/v1/world/objects/{task}/events").json()["events"]) == len(before)
    draft = tmp_path / "original-plan.json"
    draft.write_text(json.dumps(plan))
    capture_runtime.transport.drop_next_import = True
    lost = _node(capture_runtime, client, {"mode": "deliver", "plan": plan})
    assert lost["status"] == "unknown" and lost["progress"] is None
    assert capture_runtime.transport.dropped == 1
    first = _imports(client, source)
    assert len(first) == 1 and first[0]["status"] == "completed"
    assert first[0]["result"]["status"] == "written_unconfirmed_state"
    restored = _node(capture_runtime, client, {"mode": "deliver", "plan": json.loads(draft.read_text())})
    assert restored["status"] == "accepted" and restored["progress"] is not None
    replay = _imports(client, source)
    assert len(replay) == 1 and replay[0]["import_id"] == first[0]["import_id"]
    assert replay[0]["source_receipt"]["receipt_id"] == first[0]["source_receipt"]["receipt_id"]
    assert replay[0]["result"]["receipt"]["receipt_id"] == first[0]["result"]["receipt"]["receipt_id"]
    assert capture_runtime.transport.import_calls == 2
    proof = client.get(f"/v1/world-app/sources/imports/{first[0]['import_id']}/result")
    assert proof.status_code == 200 and proof.json()["task_verification"]["recorded"] is True
    assert proof.json()["task_verification"]["readback"] == "verified"
    source_event = proof.json()["source_record"]["event"]
    assert source_event["action"] == "world_record_event"
    assert json.loads(source_event["content"]["text"])["formal_business_approval"] is False
    read = client.get(f"/v1/task-writeback/tasks/{task}").json()["task"]
    state = next(b["value"] for b in read["records"]["latest_state"]["blocks"] if b["id"] == "current_state")
    assert state["text"] == item["value"]
    assert read["records"]["lifecycle"]["status"] == "in_progress"
    source_ref = f"event:{first[0]['source_receipt']['result']['event_id']}"
    assert source_ref in [r["ref"] for r in state["refs"]]
    events = client.get(f"/v1/world/objects/{task}/events").json()["events"]
    assert sum(e["event_id"] == first[0]["source_receipt"]["result"]["event_id"] for e in events) == 1
    no_new = _node(capture_runtime, client, {"mode": "capture", "source": source, "item": item, "progress": restored["progress"]})
    assert no_new["coverage"]["code"] == "no_new_content" and no_new["batches"] == []
    assert path.read_bytes() == original


def test_real_source_acceptance_can_ack_persistent_pending_without_claiming_business_completion(world, capture_runtime, tmp_path):
    client, task, source, _, _ = _selected_capture(world, tmp_path)
    before = client.get(f"/v1/world/objects/{task}/events").json()["events"]
    plan = _node(capture_runtime, client, {"mode": "capture", "source": source, "item": {"classification": "unknown"}})
    result = _node(capture_runtime, client, {"mode": "deliver", "plan": plan})
    assert result["status"] == "accepted" and result["progress"] is not None
    records = _imports(client, source)
    assert len(records) == 1 and records[0]["status"] == "pending"
    assert records[0]["pending"]["reason"] == "needs_decision"
    assert records[0]["handler"]["principal_id"] == world.pid["ic"]
    work = client.get(f"/v1/world-app/work-items/{records[0]['work_item']['item_id']}").json()["item"]
    assert work["status"] == "pending" and work["request"] is None
    after = client.get(f"/v1/world/objects/{task}/events").json()["events"]
    assert len(after) == len(before)


def test_real_source_revocation_stops_a_prepared_local_plan_before_any_upload(world, capture_runtime, tmp_path):
    client, task, source, item, path = _selected_capture(world, tmp_path)
    original = path.read_bytes()
    before = client.get(f"/v1/world/objects/{task}/events").json()["events"]
    plan = _node(capture_runtime, client, {"mode": "capture", "source": source, "item": item})
    revoked = client.post(f"/v1/world-app/sources/{source['selection_id']}/revoke", json={"expected_version": source["selection_version"]})
    assert revoked.status_code == 200
    result = _node(capture_runtime, client, {"mode": "deliver", "plan": plan})
    assert result["status"] == "permission_denied" and result["progress"] is None
    assert capture_runtime.transport.import_calls == 0
    assert _imports(client, source) == []
    assert len(client.get(f"/v1/world/objects/{task}/events").json()["events"]) == len(before)
    assert path.read_bytes() == original
