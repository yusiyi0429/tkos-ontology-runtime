"""Real Source, dialogue submission, core receipts and readback through the public application API."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
import pytest

from memory_service_app.main import app
from memory_service_runtime.governed import bootstrap, control, db
from memory_service_runtime.governed.world_app_routes import TaskSubmission, _execution_command
from memory_service_runtime.governed import task_writeback_routes as writeback
from memory_service_runtime.governed import world_app_sources_engine as engine
from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_app_sources_db import _choice, _confirm, _increment, _select
from tests.test_world_capture_sources_db import capture_runtime  # noqa: F401
from tests.test_world_source_runs_db import _report
from tests.test_world_v03_lifecycle_db import _run


pytestmark = [pytest.mark.db, pytest.mark.owner]
PATH = "/v1/world-app/source-observations"


def _candidate(world, name, *, ordinary=False, snapshot=False, past_clock=None, monkeypatch=None):
    w, client = world.w, world.w.clients["ic"]
    task = w.create("owner", "Task", "eo", {"title": f"Synthetic observed {name}", "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    if snapshot:
        choice = _choice(task)
        choice.update(version_scope="selected_snapshot", selected_snapshot="snapshot-1")
        choice.pop("history")
        prepared = client.post("/v1/world-app/sources/prepare", json={"choice": choice})
        selected = client.post("/v1/world-app/sources", json=_confirm(prepared.json()["request"])).json()["selection"]
    else:
        selected = _select(client, task)
    now = datetime.now(timezone.utc)
    body = _increment(w, task, item_id=f"observed-{name}", field="state/current_state" if ordinary else "new:definition/outcome",
                      value="Synthetic actual field value; completion remains undecided.")
    body["increment"]["source_ready_at"] = None if snapshot else (now - timedelta(minutes=10 if past_clock else 1)).isoformat()
    body["increment"]["items"][0]["occurred_at"] = (now - timedelta(minutes=12)).isoformat()
    if past_clock:
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return past_clock
        with monkeypatch.context() as patch:
            patch.setattr(engine, "datetime", Clock)
            patch.setattr(writeback, "datetime", Clock)
            response = client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)
    else:
        response = client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)
    assert response.status_code == 200, f"HTTP {response.status_code}"
    return client, task, selected, response.json()["imports"][0]


def _timing(client, imported):
    response = client.get(PATH + "/imports", params={"import_id": imported["import_id"]})
    assert response.status_code == 200, f"HTTP {response.status_code}"
    return response.json()["items"][0]


def _counts(client):
    with db.transaction(client.headers["authorization"].removeprefix("Bearer ")) as (conn, ctx):
        return [conn.execute(f"SELECT count(*) AS count FROM {table} WHERE scope_id=%s AND principal_id=%s",
            (ctx.scope_id, ctx.principal_id)).fetchone()["count"] for table in (
                "gov_world_app_source_imports", "gov_world_app_work_items", "gov_action_receipts", "gov_world_events")]


def test_direct_app_submission_records_all_five_phases_without_a_work_item_submission(world):
    client, task, selected, imported = _candidate(world, "direct")
    before = _timing(client, imported)
    assert before["times"]["human_confirmation"]["at"] is None
    assert before["times"]["independent_readback"]["at"] is None
    assert before["pilot"]["placement_or_actionable_pending"]["status"] == "blocked"
    submission = _confirm(imported["task_request"])
    written = client.post("/v1/world-app/task-changes/actions", json=submission)
    assert written.status_code == 200 and written.json()["readback"] == "verified"
    state_before = world.w.read(task)
    counts_before = _counts(client)

    observed = _timing(client, imported)

    assert all(observed["times"][key]["at"] for key in (
        "source_ready", "candidate_ready", "human_confirmation", "submitted", "independent_readback"))
    assert observed["times"]["human_confirmation"]["basis"] == "reported_current_dialogue"
    assert observed["times"]["submitted"]["at"] == datetime.fromisoformat(written.json()["receipt"]["recorded_at"]).isoformat()
    assert observed["pilot"]["confirmation_to_readback_or_blocked"]["status"] == "success"
    assert observed["current"]["readback"] == "verified"
    assert observed["current"]["business_state"]["lifecycle"]["status"] == "assigned"
    status = client.get(PATH, params={"selection_id": selected["selection_id"]}).json()["items"][0]
    assert status["business"]["unresolved"] == [] and status["pending_confirmation"] == []
    assert status["latest_observation"] is None and status["coverage_currently_observed"] is False
    assert _counts(client) == counts_before
    if world.w.read(task) != state_before:
        pytest.fail("Read-only observations changed the business object.", pytrace=False)


def test_work_item_recovery_preserves_first_success_instead_of_latest_result_checked_time(world):
    client, _task, _selection, imported = _candidate(world, "work-recovery")
    work = imported["work_item"]
    written = client.post(f"/v1/world-app/work-items/{work['item_id']}/submit", json={
        "expected_version": work["version"], "confirmation": _confirm(imported["task_request"])["confirmation"]})
    assert written.status_code == 200
    original = _timing(client, imported)
    saved = written.json()["item"]
    recovered = client.post(f"/v1/world-app/work-items/{work['item_id']}/recover", json={"expected_version": saved["version"]})
    assert recovered.status_code == 200
    current = _timing(client, imported)
    assert current["times"] == original["times"]
    assert current["durations"] == original["durations"]
    assert current["receipt"]["receipt_id"] == original["receipt"]["receipt_id"]


class _DropTaskReply:
    def __init__(self, inner):
        self.inner, self.drop = inner, True

    async def __call__(self, scope, receive, send):
        if not (self.drop and scope["type"] == "http" and scope["method"] == "POST" and scope["path"] == "/v1/world-app/task-changes/actions"):
            return await self.inner(scope, receive, send)
        self.drop = False
        messages = []
        async def collect(message):
            messages.append(message)
        await self.inner(scope, receive, collect)
        if messages[0]["status"] != 200:
            for message in messages:
                await send(message)
            return
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"1")]})


def test_lost_real_http_reply_and_a_new_agent_recover_the_original_phase_evidence(world, capture_runtime, tmp_path):
    client, _task, _selection, imported = _candidate(world, "lost-http")
    submission = _confirm(imported["task_request"])
    capture_runtime.transport.app = _DropTaskReply(capture_runtime.transport.app)
    with pytest.raises(httpx.RemoteProtocolError):
        httpx.post(capture_runtime.url + "/v1/world-app/task-changes/actions", json=submission,
                   headers=dict(client.headers), timeout=10)
    original = _timing(client, imported)
    token_file = tmp_path / "observability-agent-b.token"
    _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"],
         label="synthetic-observation-agent-b", expires_in_days=1, token_file=str(token_file))
    second = TestClient(app, headers={"Authorization": "Bearer " + token_file.read_text().strip()})
    token_file.unlink()
    replay = second.post("/v1/world-app/task-changes/actions", json=submission)
    assert replay.status_code == 200
    restored = _timing(second, imported)
    assert restored["times"] == original["times"]
    assert restored["receipt"]["receipt_id"] == original["receipt"]["receipt_id"]


def test_pilot_deadlines_report_late_success_separately_from_an_actionable_blocker(world, monkeypatch):
    early = datetime.now(timezone.utc) - timedelta(minutes=2)
    client, _task, _selection, imported = _candidate(world, "delayed", past_clock=early, monkeypatch=monkeypatch)
    submission = _confirm(imported["task_request"])
    submission["confirmation"]["confirmed_at"] = (early + timedelta(seconds=1)).isoformat()
    written = client.post("/v1/world-app/task-changes/actions", json=submission)
    assert written.status_code == 200 and written.json()["readback"] == "verified"

    observed = _timing(client, imported)

    placement = observed["pilot"]["placement_or_actionable_pending"]
    response = observed["pilot"]["confirmation_to_readback_or_blocked"]
    assert placement["status"] == "overdue" and placement["outcome"] == "blocked"
    assert response["status"] == "overdue" and response["outcome"] == "success"
    assert response["seconds"] > 60 and response["production_sla"] is False


def test_a_core_commit_without_persisted_independent_readback_is_not_a_readback_success(world):
    client, task, _selection, imported = _candidate(world, "receipt-only")
    submission = TaskSubmission.model_validate(_confirm(imported["task_request"]))
    command = _execution_command(submission)
    action = writeback._bound_action(command)
    # The real core endpoint commits; it does not run the application's independent readback.
    response = client.post("/v1/actions", json=action.model_dump(mode="json"))
    assert response.status_code == 200
    assert next(block for block in world.w.read(task)["business"]["blocks"] if block["id"] == "definition")["components"]
    before = _counts(client)

    observed = _timing(client, imported)

    assert observed["receipt"]["receipt_id"] == response.json()["receipt_id"]
    assert observed["times"]["submitted"]["at"] is not None
    assert observed["times"]["human_confirmation"]["at"] is None
    assert observed["times"]["independent_readback"]["at"] is None
    assert observed["pilot"]["confirmation_to_readback_or_blocked"]["status"] == "unmeasured"
    assert _counts(client) == before


def test_an_actual_source_authorization_failure_is_a_timed_blocker_with_a_handler(world):
    client, task, selection, imported = _candidate(world, "blocked")
    assert client.post(f"/v1/world-app/sources/{selection['selection_id']}/revoke", json={"expected_version": 1}).status_code == 200
    before = world.w.read(task)
    refused = client.post("/v1/world-app/task-changes/actions", json=_confirm(imported["task_request"]))
    assert refused.status_code == 403

    observed = _timing(client, imported)

    assert observed["pilot"]["confirmation_to_readback_or_blocked"]["status"] == "blocked"
    assert observed["execution_blocked"]["code"] == "SOURCE_AUTHORIZATION_CHANGED"
    assert observed["execution_blocked"]["handler"]["principal_id"] == world.pid["ic"]
    assert observed["times"]["submitted"]["at"] is None
    if world.w.read(task) != before:
        pytest.fail("A source authorization failure changed the business object.", pytrace=False)


def test_ordinary_facts_have_no_human_gate_and_field_time_is_not_sync_coverage(world):
    client, _task, selected, imported = _candidate(world, "ordinary", ordinary=True)
    assert imported["status"] == "completed" and "work_item" not in imported
    report = _report(planned_batches=1, accepted_batches=1, import_count=1, import_ids=[imported["import_id"]])
    assert client.post(f"/v1/world-app/sources/{selected['selection_id']}/runs", json=report).status_code == 200
    observed = _timing(client, imported)
    assert observed["times"]["human_confirmation"]["at"] is None
    assert observed["pilot"]["confirmation_to_readback_or_blocked"]["status"] == "not_required"
    assert observed["pilot"]["placement_or_actionable_pending"]["status"] == "success"
    status = client.get(PATH, params={"selection_id": selected["selection_id"]}).json()["items"][0]
    assert datetime.fromisoformat(status["sync_observed_through"]) > datetime.fromisoformat(observed["reported_fact_at"])
    assert datetime.fromisoformat(observed["current"]["field_fact_as_of"]["at"]) == datetime.fromisoformat(observed["reported_fact_at"])
    assert status["coverage_currently_observed"] is False


def test_an_unknown_provider_ready_date_stays_unmeasured_even_when_a_snapshot_was_written(world):
    client, _task, _selection, imported = _candidate(world, "unknown-ready", ordinary=True, snapshot=True)
    observed = _timing(client, imported)
    assert observed["times"]["source_ready"] == {"at": None, "basis": "unknown"}
    assert observed["pilot"]["placement_or_actionable_pending"]["status"] == "unmeasured"
    assert observed["current"]["readback"] == "verified"


@pytest.mark.parametrize("phase,message", [("received", "Only received; no processing result yet."), ("pending", " ")])
def test_received_and_reasonless_pending_do_not_satisfy_the_pilot_target(world, phase, message):
    from memory_service_runtime.governed import world_app_sources_store as sources
    from memory_service_runtime.governed.world_app_sources_guards import require_source_person
    from memory_service_runtime.governed.world_app_sources_models import SourceItem

    client, task = world.w.clients["ic"], world.made["T_assigned"]
    selected = _select(client, task)
    saved = client.post("/v1/world-app/work-items", json={"idempotency_key": f"observed-empty-reason:{phase}",
        "title": "Synthetic old pending metadata", "pending": {"summary": " ", "reason": "needs_decision"}})
    assert saved.status_code == 200
    work = saved.json()["item"]
    item = SourceItem(item_id=f"unqualified-{phase}", item_version="v1", classification="unknown")
    # Historical application metadata only: no fake business receipt or verifier result is seeded.
    with db.transaction(client.headers["authorization"].removeprefix("Bearer ")) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        chosen = sources.selection(conn, ctx, selected["selection_id"])
        row = sources.create_import(conn, ctx, chosen, f"observed-unqualified:{phase}", item.item_id, item.item_version,
            engine._fingerprint(item), {"source": selected["choice"]["source"], "item": item.model_dump(mode="json"),
                "source_ready_at": (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(),
                "pending": {"code": "needs_decision", "reason": "", "message": message},
                "handler": {"role": "current_person", "principal_id": ctx.principal_id},
                "work_item": {"item_id": work["item_id"], "version": work["version"]}})
        if phase == "pending":
            row = sources.advance_import(conn, ctx, row, "pending", row["payload"])
        imported = {"import_id": str(row["import_id"])}
    observed = _timing(client, imported)
    assert observed["pilot"]["placement_or_actionable_pending"]["status"] == "overdue"
    assert observed["pilot"]["placement_or_actionable_pending"]["outcome"] is None
    assert observed["times"]["candidate_ready"]["at"] is None


def test_current_source_correction_does_not_erase_successful_history_or_look_like_new_acceptance(world):
    client, task, selected, imported = _candidate(world, "corrected")
    assert client.post("/v1/world-app/task-changes/actions", json=_confirm(imported["task_request"])).status_code == 200
    original = _timing(client, imported)
    world.w.act("ic", "world_record_event", params={"category": "correction", "subject_refs": [world.w.ref(task)],
        "occurred_at": datetime.now(timezone.utc).isoformat(), "supersedes_event_id": imported["source_receipt"]["result"]["event_id"],
        "content": {"text": "Synthetic current source correction; do not roll back the prior action."}})
    observed = _timing(client, imported)
    assert observed["times"] == original["times"]
    assert observed["current"]["source_evidence_status"] == "superseded"
    status = client.get(PATH, params={"selection_id": selected["selection_id"]}).json()["items"][0]
    assert status["business"]["unresolved"][0]["next_step"] == "review_source_change"
    assert status["recovery"] == "requires_attention"


def test_a_linked_review_new_key_has_independent_direct_submission_timing_without_old_source_dates(world):
    client, task, selection, imported = _candidate(world, "review-direct")
    correction = world.w.act("ic", "world_record_event", params={"category": "correction", "subject_refs": [world.w.ref(task)],
        "occurred_at": datetime.now(timezone.utc).isoformat(), "supersedes_event_id": imported["source_receipt"]["result"]["event_id"],
        "content": {"text": "Synthetic corrected outcome requiring a new decision."}})["event_id"]
    impact_path = f"/v1/world-app/sources/imports/{imported['import_id']}"
    impact = client.get(impact_path + "/impact").json()
    reconciled = client.post(impact_path + "/reconcile", json=impact["reconcile_request"])
    assert reconciled.status_code == 200
    review = reconciled.json()["review_work_item"]
    component = imported["task_request"]["command"]["action"]["params"]["payload"]["blocks"]["definition"]["components"][0]
    prepared = client.post("/v1/world-app/task-changes/prepare", json={"task_id": task,
        "source": {"event_ref": f"event:{correction}", "conclusion_id": "observed-new-review", "source_version": "review-v2",
                   "classification": "decision", "quote": "A corrected, newly reviewed outcome."},
        "change": {"kind": "component", "block_id": "definition", "component_id": component["id"], "create_type": "outcome",
                   "changes": {"text": "The corrected observed outcome."}}})
    assert prepared.status_code == 200
    request = prepared.json()["request"]
    attached = client.post(f"/v1/world-app/work-items/{review['item_id']}/request", json={
        "expected_version": review["version"], "request": request})
    assert attached.status_code == 200
    submission = _confirm(request)

    written = client.post("/v1/world-app/task-changes/actions", json=submission)

    assert written.status_code == 200 and written.json()["readback"] == "verified"
    observed = _timing(client, imported)
    linked = next(item for item in observed["related_requests"] if item["request_digest"] == request["digest"])
    assert linked["action_key"] != imported["task_request"]["command"]["action"]["idempotency_key"]
    assert linked["times"]["source_ready"]["at"] is None
    assert linked["pilot"]["placement_or_actionable_pending"]["status"] == "unmeasured"
    assert linked["pilot"]["confirmation_to_readback_or_blocked"]["status"] == "success"
    assert {key: linked["durations"]["awaiting_local_extraction"][key] for key in ("seconds", "basis")} == {
        "seconds": None, "basis": linked["durations"]["reported_run"]["basis"]} == {"seconds": None, "basis": "unknown"}
    assert linked["current"]["readback"] == "verified"
    assert observed["times"]["human_confirmation"]["at"] is None
    before = _counts(client)
    assert _timing(client, imported)["related_requests"][0]["times"] == linked["times"]
    assert _counts(client) == before
    assert client.get(PATH, params={"selection_id": selection["selection_id"]}).json()["items"][0]["business"]["unresolved"] == []
    replay = client.post("/v1/world-app/task-changes/actions", json=submission)
    assert replay.status_code == 200 and replay.json()["receipt"]["receipt_id"] == written.json()["receipt"]["receipt_id"]
    repeated = next(item for item in _timing(client, imported)["related_requests"] if item["request_digest"] == request["digest"])
    assert repeated["times"] == linked["times"]


def test_observations_are_person_scope_bound_and_readonly_credentials_do_not_write(world, tmp_path):
    client, _task, selection, imported = _candidate(world, "read-boundary")
    token_file = tmp_path / "observability-readonly.token"
    issued = _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"],
                  label="synthetic-observation-reader", expires_in_days=1, token_file=str(token_file), read_only=True)
    reader = TestClient(app, headers={"Authorization": "Bearer " + token_file.read_text().strip()})
    token_file.unlink()
    before = _counts(client)
    assert reader.get(PATH + "/imports", params={"import_id": imported["import_id"]}).status_code == 200
    assert reader.get(PATH, params={"selection_id": selection["selection_id"]}).status_code == 200
    assert _counts(client) == before
    for actor in (world.w.clients["owner"], world.w.clients["agent"]):
        assert actor.get(PATH + "/imports", params={"import_id": imported["import_id"]}).status_code == (403 if actor is world.w.clients["agent"] else 404)
    with control._connect() as conn:
        other_scope = bootstrap.seed_scope(conn, "runtime-acceptance-observation-" + uuid4().hex, "runtime-acceptance-org-" + uuid4().hex)
    other = TestClient(app, headers={"Authorization": "Bearer " + other_scope["actors"]["ic"]["token"]})
    assert other.get(PATH + "/imports", params={"import_id": imported["import_id"]}).status_code == 404
    assert other.get(PATH).json()["items"] == []
    _run(control.revoke_credential, scope_id=world.ids["scope_id"], credential_id=issued["credential_id"])
    assert reader.get(PATH).status_code == 401
