"""Actual App submissions and lease-bound Worker reads share exact execution proof."""
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
import psycopg

from memory_service_runtime.governed.world_app_source_pending import unresolved
from memory_service_runtime.governed import control, db, task_writeback_routes as writeback
from memory_service_runtime.governed.errors import GovernedError
from memory_service_runtime.governed.world_app_routes import TaskSubmission, _execution_command
from memory_service_runtime.governed.world_source_notice_reads import read_context
from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_app_sources_db import _prepared_definition, _confirm
from tests.test_world_source_notifications_db import provider, _bind, _enable, _step_worker, _wake  # noqa: F401
from tests.test_world_source_notice_reads_db import _claim, _review, _prepared
from tests.test_world_app_source_corrections_db import _correct


pytestmark = [pytest.mark.db, pytest.mark.owner]


def _review_request(api, world, target, record):
    corrected, review = _review(api, world, target, record)
    component = record["task_request"]["command"]["action"]["params"]["payload"]["blocks"]["definition"]["components"][0]
    prepared = api.post("/v1/world-app/task-changes/prepare", json={"task_id": target,
        "source": {"event_ref": f"event:{corrected}", "conclusion_id": "direct-purpose-review", "source_version": "review-v2",
                   "classification": "decision", "quote": "Review the exact affected outcome."},
        "change": {"kind": "component", "block_id": "definition", "component_id": component["id"], "create_type": "outcome",
                   "changes": {"text": "The direct, current-source reviewed outcome."}}})
    assert prepared.status_code == 200
    request = prepared.json()["request"]
    attached = api.post(f"/v1/world-app/work-items/{review['item_id']}/request", json={
        "expected_version": review["version"], "request": request})
    assert attached.status_code == 200
    return request


def test_execution_projection_definition_matches_exact_persisted_result_before_migration_commit(world, provider):
    api = world.w.clients["ic"]
    _bind(api)
    _, selected, _, record = _prepared_definition(world, "projection-rollback-" + uuid4().hex)
    submitted = api.post("/v1/world-app/task-changes/actions", json=_confirm(record["task_request"]))
    assert submitted.status_code == 200
    task = _claim(api, _enable(api, selected))
    sql = (Path(__file__).resolve().parents[1]/"src/memory_service_app/migrations/0055_source_notice_execution_proof.sql").read_text()
    with control._connect() as conn:
        conn.execute("DROP FUNCTION IF EXISTS gov_source_notice_execution_proof(text,text,uuid)")
        conn.execute(sql)
        context = conn.execute("SELECT gov_source_notice_read_context(%s::uuid,%s::uuid) AS result",
            (task.task_id, task.lease_token)).fetchone()["result"]
        assert context is not None
        def proof(digest):
            return conn.execute("SELECT gov_source_notice_execution_proof(%s,%s,%s::uuid) AS result", (
                record["task_request"]["command"]["action"]["idempotency_key"], digest,
                submitted.json()["receipt"]["receipt_id"])).fetchone()["result"]
        assert proof(record["task_request"]["digest"])["readback_at"] == submitted.json()["readback_checked_at"]
        assert proof("wrong-request-digest") is None
        conn.rollback()


@pytest.mark.parametrize("review", [False, True])
def test_direct_original_or_review_submission_releases_same_pending_for_human_and_real_worker(world, provider, review):
    api = world.w.clients["ic"]
    _bind(api)
    target, selected, _, record = _prepared_definition(world, "direct-purpose-" + uuid4().hex)
    _enable(api, selected)
    first = _step_worker(world, api, selected["selection_id"])
    assert first["state"]["kind"] == "needs_person" and first["state"]["delivery_state"] == "delivered"
    request = _review_request(api, world, target, record) if review else record["task_request"]
    submission = _confirm(request)
    sentinel = "synthetic-private-confirmation-" + uuid4().hex
    submission["confirmation"]["text"] = sentinel

    submitted = api.post("/v1/world-app/task-changes/actions", json=submission)

    assert submitted.status_code == 200 and submitted.json()["readback"] == "verified"
    assert api.get(f"/v1/world-app/sources/{selected['selection_id']}/runs").json()["business"]["unresolved"] == []
    _wake(api, selected["selection_id"])
    recovered = _step_worker(world, api, selected["selection_id"])
    assert recovered["state"]["phase"] == "recovered"
    assert recovered["state"]["message_id"] == first["state"]["message_id"]
    assert provider.posts == provider.puts == 1
    _wake(api, selected["selection_id"])
    watch = api.get(f"/v1/world-app/source-notifications/selections/{selected['selection_id']}").json()["watch"]
    task = _claim(api, watch)
    with read_context(task) as (conn, ctx, reader):
        known = reader.receipt(action_key=request["command"]["action"]["idempotency_key"])
        proof = reader.execution_proof(request["command"]["action"]["idempotency_key"], request["digest"], known)
        assert proof["receipt_id"] == submitted.json()["receipt"]["receipt_id"]
        assert proof["execution_hash"] == known["request_hash"] and proof["readback"] == "verified"
        assert set(proof) == {"receipt_id", "execution_hash", "readback_at", "readback"}
        assert sentinel not in json.dumps([reader.imports(), proof])
        assert unresolved(conn, ctx, selected["selection_id"], reader=reader)["unresolved"] == []
        assert conn.execute("SELECT count(*) AS n FROM gov_world_app_source_imports").fetchone()["n"] == 0


@pytest.mark.parametrize("core_only", [False, True])
def test_prepared_or_core_only_commit_stays_pending_without_successful_independent_readback(world, provider, core_only):
    api, _, selected, record, _, task = _prepared(world, provider, "no-proof-" + uuid4().hex)
    request = record["task_request"]
    if core_only:
        command = _execution_command(TaskSubmission.model_validate(_confirm(request)))
        submitted = api.post("/v1/actions", json=writeback._bound_action(command).model_dump(mode="json"))
        assert submitted.status_code == 200
    human = api.get(f"/v1/world-app/sources/{selected['selection_id']}/runs").json()["business"]["unresolved"]
    with read_context(task) as (conn, ctx, reader):
        key = request["command"]["action"]["idempotency_key"]
        known = reader.receipt(action_key=key)
        assert bool(known) == core_only
        assert reader.execution_proof(key, request["digest"], known) is None
        pending = unresolved(conn, ctx, selected["selection_id"], reader=reader)["unresolved"]
        assert len(pending) == len(human) == 1
        assert pending[0]["business_status"] == human[0]["business_status"] == (
            "committed_unverified" if core_only else "not_recorded")


def test_a_review_reference_cannot_adopt_another_sources_successful_direct_request(world, provider):
    api, target, selected, record, _, task = _prepared(world, provider, "proof-own-review-" + uuid4().hex)
    _, review = _review(api, world, target, record)
    _, _, _, other = _prepared_definition(world, "proof-foreign-" + uuid4().hex)
    request = other["task_request"]
    attached = api.post(f"/v1/world-app/work-items/{review['item_id']}/request", json={
        "expected_version": review["version"], "request": request})
    assert attached.status_code == 200
    submitted = api.post("/v1/world-app/task-changes/actions", json=_confirm(request))
    assert submitted.status_code == 200 and submitted.json()["readback"] == "verified"
    human = api.get(f"/v1/world-app/sources/{selected['selection_id']}/runs").json()["business"]["unresolved"]
    assert human[0]["next_step"] == "review_source_change"
    with read_context(task) as (conn, ctx, reader):
        key = request["command"]["action"]["idempotency_key"]
        known = reader.receipt(action_key=key)
        assert known["receipt_id"] == submitted.json()["receipt"]["receipt_id"]
        assert reader.execution_proof(key, request["digest"], known) is None
        pending = unresolved(conn, ctx, selected["selection_id"], reader=reader)["unresolved"]
        assert pending[0]["next_step"] == human[0]["next_step"]
        assert pending[0]["business_status"] == human[0]["business_status"] == "not_recorded"


def test_execution_proof_is_metadata_only_exact_and_requires_current_watch_authority(world, provider):
    api, _, selected, record, _, task = _prepared(world, provider, "proof-authority-" + uuid4().hex)
    request = record["task_request"]
    submitted = api.post("/v1/world-app/task-changes/actions", json=_confirm(request))
    assert submitted.status_code == 200
    key, digest, receipt_id = request["command"]["action"]["idempotency_key"], request["digest"], submitted.json()["receipt"]["receipt_id"]
    with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
        db.set_write_capability(conn)
        assert conn.execute("SELECT gov_source_notice_execution_proof(%s,%s,%s::uuid)", (key, digest, receipt_id)).fetchone()[0] is None
    with read_context(task) as (conn, ctx, reader):
        known = reader.receipt(action_key=key)
        assert reader.execution_proof(key, digest, known)["receipt_id"] == receipt_id
        assert reader.execution_proof(key, "wrong-digest", known) is None
        assert reader.execution_proof("unrelated-key", digest, known) is None
        assert reader.execution_proof(key, digest, {**known, "receipt_id": str(uuid4())}) is None
        assert conn.execute("SELECT count(*) AS n FROM gov_action_receipts").fetchone()["n"] == 0
        assert api.post(f"/v1/world-app/sources/{selected['selection_id']}/revoke", json={"expected_version": 1}).status_code == 200
        with pytest.raises(GovernedError):
            reader.execution_proof(key, digest, known)


def test_successful_direct_review_keeps_historical_proof_but_a_new_correction_reopens_current_pending(world, provider):
    api, target, selected, record, _, task = _prepared(world, provider, "proof-correction-" + uuid4().hex)
    request = _review_request(api, world, target, record)
    submitted = api.post("/v1/world-app/task-changes/actions", json=_confirm(request))
    assert submitted.status_code == 200 and submitted.json()["readback"] == "verified"
    with read_context(task) as (conn, ctx, reader):
        key = request["command"]["action"]["idempotency_key"]
        known = reader.receipt(action_key=key)
        original = reader.execution_proof(key, request["digest"], known)
        assert unresolved(conn, ctx, selected["selection_id"], reader=reader)["unresolved"] == []
        _correct(world, target, request["command"]["source"]["event_ref"].removeprefix("event:"))
        assert reader.execution_proof(key, request["digest"], known) == original
        human = api.get(f"/v1/world-app/sources/{selected['selection_id']}/runs").json()["business"]["unresolved"]
        pending = unresolved(conn, ctx, selected["selection_id"], reader=reader)["unresolved"]
        assert pending[0]["next_step"] == human[0]["next_step"] == "review_source_change"
        assert pending[0]["source_review_verification"] == human[0]["source_review_verification"]
        assert pending[0]["source_review_verification"]["reason"] == "review_basis_unrelated"
