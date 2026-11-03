"""Bounded service control-plane configuration and generic-route denials on the isolated app role."""
from datetime import datetime, timedelta, timezone
import json
import pytest

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_v03_lifecycle_db import _run
from memory_service_runtime.governed import control, db, world_source_services as bounded
from memory_service_runtime.governed.errors import GovernedError


pytestmark = [pytest.mark.db, pytest.mark.owner]


def _token(w, who):
    return w.clients[who].headers["Authorization"].removeprefix("Bearer ")


def _configure(world, tmp_path, **changes):
    w, task = world.w, world.made["T_prog"]
    with db.transaction(_token(w, "ceo")) as (conn, ctx):
        current = conn.execute("SELECT version FROM gov_world_source_services WHERE scope_id=%s AND principal_id=%s ORDER BY version DESC LIMIT 1",
                               (ctx.scope_id, world.pid["agent"])).fetchone()
    choice = {"source": {"adapter": "work-increment/0.1", "source_id": "synthetic-nexus-meeting", "locator": "meeting:synthetic-nexus"},
        "version_scope": "selected_snapshot", "selected_snapshot": "minutes-v1", "target_task_ids": [task],
        "audience": "current_scope_members", "read_evidence": {"kind": "provider_grant", "reference": "test:source-read"},
        "transfer_evidence": {"kind": "source_owner_approval", "reference": "test:source-transfer"}}
    path = tmp_path / "choice.json"
    path.write_text(json.dumps(changes.pop("choice", choice)))
    configured = _run(control.configure_source_service, scope_id=world.ids["scope_id"], principal_id=world.pid["agent"],
        expected_version=current["version"] if current else 0, choice_json=str(path),
        valid_until=changes.pop("valid_until", (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()),
        reviewer_id=world.pid["dri"], maintainer_id=world.pid["owner"], **changes)
    w.clients["agent"].headers["If-World-Source-Selection"] = f"{configured['selection_id']}@{configured['selection_version']}"
    return configured


def _fact(w, task, key):
    return {**w.body("world_record_event", params={"category": "meeting", "subject_refs": [w.ref(task)],
        "occurred_at": datetime.now(timezone.utc).isoformat(), "content": {"text": "Synthetic new service fact."},
        "declaration": {"scene": w.ref(task), "trigger": "Synthetic source service", "human_acceptance": {"required": False}}}), "idempotency_key": key}


def test_configuration_is_atomic_audited_agent_owned_and_does_not_grant_generic_writes(world, tmp_path):
    w, task, client = world.w, world.made["T_prog"], world.w.clients["agent"]
    grant = _configure(world, tmp_path)
    with db.transaction(_token(w, "agent")) as (conn, ctx):
        assert ctx.source_service["version"] == grant["version"]
        assert ctx.source_service["currently_valid"] is True
        selection = conn.execute("SELECT principal_id,payload FROM gov_world_app_source_selections WHERE scope_id=%s AND selection_id=%s",
                                 (ctx.scope_id, grant["selection_id"])).fetchone()
        assert str(selection["principal_id"]) == world.pid["agent"]
        assert selection["payload"]["authorization_basis"] == "control_plane_approved_service"
        assert conn.execute("SELECT has_table_privilege(current_user,'gov_world_source_services','INSERT') AS allowed").fetchone()["allowed"] is False
        audit = conn.execute("SELECT event_type FROM gov_protocol_control_events WHERE scope_id=%s AND event_id=%s",
                             (ctx.scope_id, grant["event_id"])).fetchone()
        assert audit["event_type"] == "source_service.configured"
    # Company-wide reads remain available, including a Task not selected for writes.
    assert client.get(f"/v1/world/objects/{world.made['T_assigned']}").status_code == 200
    command = _fact(w, task, "synthetic-service-generic-write")
    for endpoint in ("/v1/actions/prepare", "/v1/actions"):
        result = client.post(endpoint, json=command)
        assert (result.status_code, result.json()["error"]["code"]) == (403, "SOURCE_SERVICE_RESTRICTED")
    with bounded.service_operation(_token(w, "agent")):
        with db.transaction(_token(w, "agent")) as (conn, ctx):
            bounded.require_service(conn, ctx, write=True)


def test_disabled_service_remains_restricted_and_an_inflight_binding_is_not_reused(world, tmp_path):
    w, client = world.w, world.w.clients["agent"]
    grant = _configure(world, tmp_path)
    with bounded.service_operation(_token(w, "agent")):
        disabled = _run(control.disable_source_service, scope_id=world.ids["scope_id"], principal_id=world.pid["agent"],
                        expected_version=grant["version"])
        with db.transaction(_token(w, "agent")) as (_conn, ctx):
            assert ctx.source_service["version"] == disabled["version"]
            assert not ctx.source_service["currently_valid"]
            with pytest.raises(GovernedError) as refused:
                db.require_write(ctx)
            assert refused.value.code == "SOURCE_SERVICE_RESTRICTED"
    assert client.get(f"/v1/world/objects/{world.made['T_assigned']}").status_code == 200
    answer = client.post("/v1/actions", json=_fact(w, world.made["T_prog"], "synthetic-disabled-service-write"))
    assert (answer.status_code, answer.json()["error"]["code"]) == (403, "SOURCE_SERVICE_RESTRICTED")


def test_invalid_expiry_does_not_leave_a_source_selection_or_binding(world, tmp_path):
    with db.transaction(_token(world.w, "ceo")) as (conn, ctx):
        before = conn.execute("SELECT count(*) AS n FROM gov_world_app_source_selections WHERE scope_id=%s AND principal_id=%s",
                              (ctx.scope_id, world.pid["agent"])).fetchone()["n"]
    with pytest.raises(control.ControlError) as refused:
        _configure(world, tmp_path, valid_until=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    assert refused.value.code == "INVALID_REQUEST"
    with db.transaction(_token(world.w, "ceo")) as (conn, ctx):
        after = conn.execute("SELECT count(*) AS n FROM gov_world_app_source_selections WHERE scope_id=%s AND principal_id=%s",
                             (ctx.scope_id, world.pid["agent"])).fetchone()["n"]
    assert before == after


def test_renewal_reuses_the_source_choice_and_a_changed_choice_revokes_the_old_permission(world, tmp_path):
    first = _configure(world, tmp_path)
    renewed = _configure(world, tmp_path)
    assert renewed["version"] == first["version"] + 1
    assert renewed["selection_id"] == first["selection_id"]
    choice = json.loads((tmp_path / "choice.json").read_text())
    choice["target_task_ids"] = [world.made["T_assigned"]]
    changed = _configure(world, tmp_path, choice=choice)
    assert changed["selection_id"] != first["selection_id"]
    with db.transaction(_token(world.w, "agent")) as (conn, ctx):
        old = conn.execute("""SELECT status FROM gov_world_app_source_selections
            WHERE scope_id=%s AND principal_id=%s AND selection_id=%s ORDER BY version DESC LIMIT 1""",
            (ctx.scope_id, ctx.principal_id, first["selection_id"])).fetchone()
    assert old["status"] == "revoked"


def test_bounded_meeting_fact_reaches_task_state_and_reuses_the_original_receipts(world, tmp_path):
    w, task, client = world.w, world.made["T_prog"], world.w.clients["agent"]
    grant = _configure(world, tmp_path)
    before = w.read(task)
    moment = datetime.now(timezone.utc).isoformat()
    body = {"selection_version": grant["selection_version"], "increment": {
        "source_id": "synthetic-nexus-meeting", "snapshot_version": "minutes-v1", "batch_id": "batch:service-field-placement",
        "source_ready_at": moment, "items": [{"item_id": "service-field-placement", "item_version": "v1", "classification": "fact",
            "target_ref": w.ref(task), "field_key": "state/current_state", "value": "Synthetic Nexus interface check passed.",
            "quote": "The interface check passed; business completion has not been confirmed.", "occurred_at": moment,
            "locator": "meeting:synthetic-nexus#conclusion-one", "links": []}]}}
    answer = client.post("/v1/world-service/sources/imports", json=body)
    assert answer.status_code == 200, answer.text
    imported = answer.json()["imports"][0]
    assert imported["status"] == "completed", imported
    assert imported["result"]["readback"] == "verified"
    assert imported["source_receipt"]["actor_id"] == imported["result"]["receipt"]["actor_id"] == world.pid["agent"]
    read = client.get(f"/v1/world-service/sources/imports/{imported['import_id']}/result")
    assert read.status_code == 200, read.text
    observed = read.json()
    assert observed["source_record"]["event"]["category"] == "meeting"
    assert observed["task_verification"]["readback"] == "verified"
    assert observed["source_record"]["event"]["principal"]["principal_type"] == "agent"
    after = w.read(task)
    assert after["records"]["lifecycle"] == before["records"]["lifecycle"]
    blocks = {b["id"]: b["value"] for b in after["records"]["latest_state"]["blocks"]}
    assert "Synthetic Nexus interface check passed." in blocks["current_state"]["text"]
    if before["records"]["latest_state"]:
        old = {b["id"]: b["value"] for b in before["records"]["latest_state"]["blocks"]}
        for key, value in old.items():
            if key != "current_state":
                assert blocks[key] == value
    again = client.post("/v1/world-service/sources/imports", json=body)
    assert again.status_code == 200, again.text
    replayed = again.json()["imports"][0]
    assert replayed["import_id"] == imported["import_id"]
    assert replayed["source_receipt"]["receipt_id"] == imported["source_receipt"]["receipt_id"]
    assert replayed["result"]["receipt"]["receipt_id"] == imported["result"]["receipt"]["receipt_id"]
    # Even the exact valid state command cannot be replayed through a general write route.
    refused = client.post("/v1/task-writeback/actions", json=imported["task_request"]["command"])
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "SOURCE_SERVICE_RESTRICTED")
