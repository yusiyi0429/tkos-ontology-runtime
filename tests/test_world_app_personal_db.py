"""Personal application operations through HTTP and a fresh isolated PostgreSQL."""
from datetime import datetime, timedelta, timezone
from copy import deepcopy
from uuid import uuid4

import pytest

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_v03_lifecycle_db import _run
from memory_service_runtime.governed import canon, control


pytestmark = [pytest.mark.db, pytest.mark.owner]


@pytest.fixture(scope="module", autouse=True)
def personal_router():
    from memory_service_app.main import app
    from memory_service_runtime.governed.world_app_personal_routes import router

    original = list(app.router.routes)
    if not any(getattr(route, "path", None) == "/v1/world-app/personal-actions/prepare" for route in original):
        app.include_router(router)
    yield
    app.router.routes[:] = original
    app.openapi_schema = None


def _target(w, object_id):
    current = w.read(object_id)["business"]
    return {"object_id": object_id, "revision_id": current["revision_id"], "expected_version": current["object_version"]}


def _confirmed(request):
    return {"request": request, "confirmation": {
        "mode": "current_dialogue", "decision": "confirm", "approved_digest": request["digest"],
        "text": "Confirm this exact operation.", "confirmed_at": datetime.now(timezone.utc).isoformat(),
    }}


def _apply(client, action_type, target=None, params=None):
    prepared = client.post("/v1/world-app/personal-actions/prepare", json={
        "action_type": action_type, "target": target, "params": params or {},
    })
    assert prepared.status_code == 200, prepared.text
    submitted = client.post("/v1/world-app/personal-actions/actions", json=_confirmed(prepared.json()["request"]))
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["readback"] == "verified"
    return submitted.json()


@pytest.fixture
def plan_submission(world):
    w = world.w
    task = w.create("owner", "Task", "eo", {"title": "Synthetic isolated personal decision",
                                            "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    prepared = w.clients["ic"].post("/v1/world-app/personal-actions/prepare", json={
        "action_type": "world_confirm_task_plan", "target": _target(w, task), "params": {},
    })
    assert prepared.status_code == 200, prepared.text
    return task, _confirmed(prepared.json()["request"])


def test_person_confirms_one_plan_gate_then_independently_recovers_the_original_receipt(world):
    w, task = world.w, world.made["T_assigned"]
    prepared = w.clients["ic"].post("/v1/world-app/personal-actions/prepare", json={
        "action_type": "world_confirm_task_plan", "target": _target(w, task), "params": {},
    })
    assert prepared.status_code == 200, prepared.text
    card = prepared.json()
    assert card["status"] == "requires_confirmation"
    assert card["required_authority"]["recorded_by"] == "该 Task 的 Task DRI 本人"
    assert card["request"]["binding"] == {"scope_id": world.ids["scope_id"], "principal_id": world.pid["ic"]}
    assert w.read(task)["business"]["plan_confirmation"]["confirmed_event_id"] is None
    submission = _confirmed(card["request"])
    written = w.clients["ic"].post("/v1/world-app/personal-actions/actions", json=submission)
    assert written.status_code == 200, written.text
    assert written.json()["readback"] == "verified"
    receipt = written.json()["receipt"]
    assert receipt["actor_id"] == world.pid["ic"]
    assert w.read(task)["business"]["plan_confirmation"]["confirmed_event_id"] == receipt["result"]["event_id"]
    proof = w.clients["ic"].post("/v1/world-app/personal-actions/verify", json={"submission": submission})
    assert proof.status_code == 200, proof.text
    assert proof.json()["recorded"] is True
    assert proof.json()["receipt"]["receipt_id"] == receipt["receipt_id"]
    assert proof.json()["event"]["action_id"] == receipt["receipt_id"]
    replay = w.clients["ic"].post("/v1/world-app/personal-actions/actions", json=submission)
    assert replay.status_code == 200, replay.text
    assert replay.json()["receipt"]["receipt_id"] == receipt["receipt_id"]


def test_creation_assignment_start_completion_and_reopening_keep_their_existing_business_rules(world):
    w = world.w
    assignments = w.clients["ic"].get("/v1/whoami").json()["assignments"]
    created = _apply(w.clients["owner"], "world_create_object", params={
        "domain_id": world.ids["domains"]["eo"], "object_type": "Task", "payload": {
            "title": "Synthetic personal application workflow", "parent_ref": w.ref(world.made["M_est"]), "blocks": {},
        },
    })
    task = created["receipt"]["result"]["object_id"]
    assert w.read(task)["business"]["attributes"]["responsible"] is None
    assigned = _apply(w.clients["owner"], "world_assign", _target(w, task), {"principal_id": world.pid["ic"]})
    assert assigned["receipt"]["result"]["assignee"] == world.pid["ic"]
    assert w.read(task)["business"]["attributes"]["responsible"] == world.pid["ic"]
    assert w.clients["ic"].get("/v1/whoami").json()["assignments"] == assignments
    _apply(w.clients["ic"], "world_confirm_task_plan", _target(w, task))
    _apply(w.clients["ic"], "world_start", _target(w, task))
    assert w.read(task)["records"]["lifecycle"]["status"] == "in_progress"
    completed = _apply(w.clients["ic"], "world_confirm_completion", _target(w, task), {
        "content": {"text": "Synthetic: verified result.", "artifacts": ["https://example.invalid/acceptance"]},
    })
    assert completed["current_objects"][0]["records"]["lifecycle"]["status"] == "closed"
    _apply(w.clients["ic"], "world_reopen", _target(w, task), {
        "content": {"text": "Synthetic: new evidence requires reopening.", "refs": [f"event:{completed['receipt']['result']['event_id']}"]},
    })
    assert w.read(task)["records"]["lifecycle"]["status"] == "in_progress"


@pytest.mark.parametrize("case", ["missing", "reject", "automatic", "blank", "other_request"])
def test_unconfirmed_rejected_automatic_or_other_decisions_do_not_write(world, plan_submission, case):
    task, submission = plan_submission
    if case == "missing":
        submission.pop("confirmation")
    else:
        field, value = {"reject": ("decision", "reject"), "automatic": ("mode", "scheduled"),
                        "blank": ("text", " \n"), "other_request": ("approved_digest", "0" * 64)}[case]
        submission["confirmation"][field] = value
    refused = world.w.clients["ic"].post("/v1/world-app/personal-actions/actions", json=submission)
    assert refused.status_code == 422, refused.text
    assert world.w.read(task)["business"]["plan_confirmation"]["confirmed_event_id"] is None


@pytest.mark.parametrize("other", ["owner", "agent"])
def test_a_different_person_or_agent_cannot_submit_or_recover_a_persons_request(world, plan_submission, other):
    _task, submission = plan_submission
    for path, body in [("actions", submission), ("verify", {"submission": submission})]:
        refused = world.w.clients[other].post(f"/v1/world-app/personal-actions/{path}", json=body)
        assert refused.status_code == 403, refused.text


def test_a_competing_state_blocks_the_old_decision_even_without_a_new_object_revision(world, plan_submission):
    task, submission = plan_submission
    w = world.w
    before = w.read(task)["business"]["object_version"]
    event = w.act("ic", "world_record_event", params={
        "category": "other", "subject_refs": [w.ref(task)], "occurred_at": datetime.now(timezone.utc).isoformat(),
        "content": {"text": "Synthetic newly available work evidence."},
    })["event_id"]
    w.act("agent", "world_refresh_state", params={
        "payload": {"subject_ref": w.ref(task), "as_of": datetime.now(timezone.utc).isoformat(),
                    "payload_type": "execution_state", "title": "Synthetic competing state",
                    "source_event_refs": [f"event:{event}"], "blocks": {"progress": {"text": "A different current result."}}},
        "declaration": {"scene": w.ref(task), "trigger": "Synthetic state update", "human_acceptance": {"required": False}},
    })
    assert w.read(task)["business"]["object_version"] == before
    refused = w.clients["ic"].post("/v1/world-app/personal-actions/actions", json=submission)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "VERSION_CONFLICT"
    verified = w.clients["ic"].post("/v1/world-app/personal-actions/verify", json={"submission": submission})
    assert verified.status_code == 200, verified.text
    assert verified.json() == {"recorded": False, "status": "not_recorded", "stale_baseline": True}
    assert w.read(task)["business"]["plan_confirmation"]["confirmed_event_id"] is None


def test_later_changes_do_not_turn_recovery_into_another_business_action(world, plan_submission):
    task, submission = plan_submission
    client = world.w.clients["ic"]
    written = client.post("/v1/world-app/personal-actions/actions", json=submission)
    assert written.status_code == 200, written.text
    receipt = written.json()["receipt"]
    world.w.act("ic", "world_start", task)
    proof = client.post("/v1/world-app/personal-actions/verify", json={"submission": submission})
    assert proof.status_code == 200, proof.text
    assert proof.json()["receipt"]["receipt_id"] == receipt["receipt_id"]
    assert proof.json()["current_changed"] is True and proof.json()["status"] == "written_with_later_changes"
    replay = client.post("/v1/world-app/personal-actions/actions", json=submission)
    assert replay.status_code == 200 and replay.json()["receipt"]["receipt_id"] == receipt["receipt_id"]
    events = client.get(f"/v1/world/objects/{task}/events").json()["events"]
    assert len([event for event in events if event["action"] == "world_confirm_task_plan"]) == 1
    assert world.w.read(task)["records"]["lifecycle"]["status"] == "in_progress"


@pytest.mark.parametrize("later", ["fact", "snapshot"])
def test_later_knowledge_is_visible_when_the_target_concurrent_version_is_unchanged(world, plan_submission, later):
    w = world.w
    task, submission = plan_submission
    client = w.clients["ic"]
    fact = {"category": "other", "subject_refs": [w.ref(task)],
            "occurred_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
            "content": {"text": "Synthetic late report: the interface remains blocked."}}
    if later == "snapshot":
        event = w.act("ic", "world_record_event", params=fact)["event_id"]
        prepared = client.post("/v1/world-app/personal-actions/prepare", json={
            "action_type": "world_confirm_task_plan", "target": _target(w, task), "params": {}})
        assert prepared.status_code == 200, prepared.text
        submission = _confirmed(prepared.json()["request"])
    written = client.post("/v1/world-app/personal-actions/actions", json=submission)
    assert written.status_code == 200, written.text
    version = w.read(task)["business"]["object_version"]
    if later == "fact":
        w.act("ic", "world_record_event", params=fact)
    else:
        w.act("ic", "world_refresh_state", params={"payload": {
            "subject_ref": w.ref(task), "as_of": datetime.now(timezone.utc).isoformat(), "title": "Later known state",
            "payload_type": "execution_state", "source_event_refs": [f"event:{event}"],
            "blocks": {"blockers": {"text": "The interface remains blocked."}}}})
    assert w.read(task)["business"]["object_version"] == version
    proof = client.post("/v1/world-app/personal-actions/verify", json={"submission": submission})
    assert proof.status_code == 200, proof.text
    assert proof.json()["receipt"]["receipt_id"] == written.json()["receipt"]["receipt_id"]
    assert proof.json()["current_changed"] is True
    assert proof.json()["status"] == "written_with_later_changes"


def test_wrong_receipt_and_changed_confirmation_are_not_reported_as_a_new_success(world, plan_submission):
    _task, submission = plan_submission
    client = world.w.clients["ic"]
    written = client.post("/v1/world-app/personal-actions/actions", json=submission)
    assert written.status_code == 200, written.text
    wrong_id = client.post("/v1/world-app/personal-actions/verify", json={"submission": submission, "receipt_id": str(uuid4())})
    assert wrong_id.status_code == 404, wrong_id.text
    different = deepcopy(submission)
    different["confirmation"]["text"] = "A different decision is not an identical replay."
    mismatched = client.post("/v1/world-app/personal-actions/verify", json={"submission": different})
    assert mismatched.status_code == 409 and mismatched.json()["error"]["code"] == "RECEIPT_MISMATCH"


def test_read_only_credentials_can_verify_but_cannot_prepare_or_replay_a_write(world, plan_submission, tmp_path):
    from fastapi.testclient import TestClient
    from memory_service_app.main import app

    _task, submission = plan_submission
    full = world.w.clients["ic"]
    written = full.post("/v1/world-app/personal-actions/actions", json=submission)
    assert written.status_code == 200, written.text
    path = tmp_path / "personal-reader.token"
    _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"],
         label="personal-read-only-test", expires_in_days=1, token_file=str(path), read_only=True)
    reader = TestClient(app, headers={"Authorization": f"Bearer {path.read_text().strip()}"})
    path.unlink()
    proof = reader.post("/v1/world-app/personal-actions/verify", json={"submission": submission})
    assert proof.status_code == 200 and proof.json()["receipt"]["receipt_id"] == written.json()["receipt"]["receipt_id"]
    prepare = reader.post("/v1/world-app/personal-actions/prepare", json={
        "action_type": "world_confirm_task_plan", "target": submission["request"]["command"]["target"], "params": {},
    })
    replay = reader.post("/v1/world-app/personal-actions/actions", json=submission)
    assert prepare.status_code == replay.status_code == 403
    assert prepare.json()["error"]["code"] == replay.json()["error"]["code"] == "READ_ONLY_CREDENTIAL"


def test_lost_current_authority_stops_the_prepared_operation(world, plan_submission):
    task, submission = plan_submission
    scope, person = world.ids["scope_id"], world.pid["ic"]
    # Owner-only fault injection represents an external role expiry; business assertions use HTTP.
    with control._connect() as conn:
        control._begin(conn, scope)
        control._require_scope(conn, scope, lock=True)
        assignments = conn.execute("SELECT assignment_id,valid_to FROM gov_role_assignments WHERE scope_id=%s AND principal_id=%s AND active",
                                   (scope, person)).fetchall()
        conn.execute("UPDATE gov_role_assignments SET valid_to=clock_timestamp()-interval '1 second' WHERE scope_id=%s AND principal_id=%s AND active",
                     (scope, person))
        control._advance_epoch(conn, scope)
    try:
        refused = world.w.clients["ic"].post("/v1/world-app/personal-actions/actions", json=submission)
        assert refused.status_code == 403, refused.text
        assert world.w.clients["ceo"].get(f"/v1/world/objects/{task}").json()["business"]["plan_confirmation"]["confirmed_event_id"] is None
    finally:
        with control._connect() as conn:
            control._begin(conn, scope)
            control._require_scope(conn, scope, lock=True)
            for assignment in assignments:
                conn.execute("UPDATE gov_role_assignments SET valid_to=%s WHERE scope_id=%s AND assignment_id=%s",
                             (assignment["valid_to"], scope, assignment["assignment_id"]))
            control._advance_epoch(conn, scope)


def test_catalog_names_supported_roles_and_refuses_arbitrary_actions_and_identity_management(world):
    client = world.w.clients["ic"]
    catalog = client.get("/v1/world-app/personal-actions")
    assert catalog.status_code == 200, catalog.text
    actions = {item["action_type"]: item for item in catalog.json()["actions"]}
    assert len(actions) == 26
    assert actions["world_confirm_task_plan"]["required_authority"]["roles"] == ["IC"]
    assert actions["world_assign"]["required_authority"]["recorded_by"] == "上一级责任人"
    assert {"world_create_object", "world_start", "world_deliver", "world_confirm_completion", "world_reopen", "world_cancel"} <= set(actions)
    for action in ["world_grant_delegation", "world_revoke_delegation"]:
        assert actions[action]["target_types"] == [] and actions[action]["required_authority"]["recorded_by"] == "委托人本人（人）"
    assert catalog.json()["unsupported"] == ["credential_or_identity_management"]
    for action in ["world_revise_object", "register_principal"]:
        response = client.post("/v1/world-app/personal-actions/prepare", json={"action_type": action, "params": {}})
        assert response.status_code == 422, response.text


def test_a_recomputed_fingerprint_does_not_grant_another_company(world, plan_submission):
    _task, submission = plan_submission
    request = submission["request"]
    request["binding"]["scope_id"] = str(uuid4())
    request["digest"] = canon.digest({key: value for key, value in request.items() if key != "digest"})
    submission["confirmation"]["approved_digest"] = request["digest"]
    refused = world.w.clients["ic"].post("/v1/world-app/personal-actions/actions", json=submission)
    assert refused.status_code == 403, refused.text


def test_return_reopen_and_cancel_keep_the_existing_personal_reason_requirement(world, plan_submission):
    task, _submission = plan_submission
    for who, action, target, params in [
            ("ic", "world_cancel", task, {}),
            ("ic", "world_reopen", task, {"content": {"artifacts": ["https://example.invalid/evidence"]}}),
            ("dri", "world_confirm_mission", world.made["M_cand"], {"outcome": "returned"})]:
        refused = world.w.clients[who].post("/v1/world-app/personal-actions/prepare", json={
            "action_type": action, "target": _target(world.w, target), "params": params,
        })
        assert refused.status_code == 422 and refused.json()["error"]["code"] == "INVALID_REQUEST", refused.text
        assert "content.text" in refused.json()["error"]["message"]


def test_target_revision_conflicts_stop_preparation_and_submission(world, plan_submission):
    task, submission = plan_submission
    old_target = submission["request"]["command"]["target"]
    world.w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"definition": {"text": "A changed current definition."}}}})
    client = world.w.clients["ic"]
    prepared = client.post("/v1/world-app/personal-actions/prepare", json={
        "action_type": "world_confirm_task_plan", "target": old_target, "params": {},
    })
    submitted = client.post("/v1/world-app/personal-actions/actions", json=submission)
    assert prepared.status_code == submitted.status_code == 409
    assert prepared.json()["error"]["code"] == submitted.json()["error"]["code"] == "VERSION_CONFLICT"
    assert world.w.read(task)["business"]["plan_confirmation"]["confirmed_event_id"] is None


def test_a_legally_readable_other_persons_receipt_does_not_prove_this_submission(world, plan_submission):
    _task, submission = plan_submission
    other = _apply(world.w.clients["owner"], "world_create_object", params={
        "domain_id": world.ids["domains"]["eo"], "object_type": "Task", "payload": {
            "title": "Synthetic different person's creation", "parent_ref": world.w.ref(world.made["M_est"]), "blocks": {},
        },
    })
    receipt_id = other["receipt"]["receipt_id"]
    assert world.w.clients["ic"].get(f"/v1/action-receipts/{receipt_id}").status_code == 200
    refused = world.w.clients["ic"].post("/v1/world-app/personal-actions/verify", json={
        "submission": submission, "receipt_id": receipt_id,
    })
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "RECEIPT_MISMATCH"


def test_preparation_cannot_turn_external_proxy_approval_into_the_persons_own_decision(world, plan_submission):
    task, _submission = plan_submission
    refused = world.w.clients["ic"].post("/v1/world-app/personal-actions/prepare", json={
        "action_type": "world_confirm_task_plan", "target": _target(world.w, task), "params": {
            "on_behalf_of": {"principal_id": world.pid["ic"], "external_record_id": "synthetic-external-accept",
                             "external_confirmed_at": datetime.now(timezone.utc).isoformat()},
        },
    })
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "INVALID_REQUEST", refused.text


def test_the_finite_operation_check_also_applies_to_a_direct_submission(world, plan_submission):
    task, submission = plan_submission
    request = submission["request"]
    request["command"]["action_type"] = "world_revise_object"
    request["command"]["params"] = {"payload": {"blocks": {"definition": {"text": "Not a personal action shortcut."}}}}
    request["digest"] = canon.digest({key: value for key, value in request.items() if key != "digest"})
    submission["confirmation"]["approved_digest"] = request["digest"]
    refused = world.w.clients["ic"].post("/v1/world-app/personal-actions/actions", json=submission)
    assert refused.status_code == 422, refused.text
    assert world.w.read(task)["business"]["plan_confirmation"]["confirmed_event_id"] is None


def test_review_confirmation_returns_the_business_subject_as_well_as_the_unconfirmed_snapshot(world):
    w, company = world.w, world.extra["company"]
    snapshot = w.act("ceo", "world_refresh_state", params={"payload": {
        "title": "Synthetic company review", "subject_ref": w.ref(company), "period": "2040-04",
        "as_of": datetime.now(timezone.utc).isoformat(), "payload_type": "company_review",
        "source_event_refs": [f"event:{world.extra['meeting']}"], "blocks": {"results": {"text": "Synthetic review result."}},
    }})
    headers = w.clients["ceo"].get("/v1/world/objects", params={"type": "StateSnapshot", "limit": 100}).json()["items"]
    header = next(item for item in headers if item["object_id"] == snapshot["object_id"])
    written = _apply(w.clients["ceo"], "world_confirm_review", {
        "object_id": snapshot["object_id"], "revision_id": snapshot["revision_id"], "expected_version": header["object_version"],
    })
    views = {view["object_id"]: view for view in written["current_objects"]}
    assert views[snapshot["object_id"]]["unconfirmed"] is True
    assert views[company]["records"]["confirmed_review"]["event_id"] == written["receipt"]["result"]["event_id"]


def _delegation(world, **override):
    return {"delegate_principal_id": world.pid["agent"], "families": ["gate"], "domain_ids": [world.ids["domains"]["eo"]],
            "valid_until": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(timespec="seconds"), **override}


def _instant(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _delegations_in_eo(world):
    return {item["event_id"]: item for item in world.w.read(world.made["T_assigned"])["identity"]["delegations"]}


def test_a_person_registers_then_revokes_a_delegation_and_each_is_read_back_independently(world):
    ic, params = world.w.clients["ic"], _delegation(world)
    prepared = ic.post("/v1/world-app/personal-actions/prepare", json={"action_type": "world_grant_delegation", "params": params})
    assert prepared.status_code == 200, prepared.text
    card = prepared.json()
    assert card["status"] == "requires_confirmation" and card["before"] is None
    assert card["request"]["command"]["target"] is None and card["request"]["baseline"] is None
    assert card["required_authority"]["recorded_by"] == "委托人本人（人）"
    assert card["impact"]["event_kind"] == "delegation.granted"
    assert {**card["proposed"], "valid_until": _instant(card["proposed"]["valid_until"])} == {
        **params, "valid_until": _instant(params["valid_until"])}
    before = set(_delegations_in_eo(world))
    submission = _confirmed(card["request"])
    written = ic.post("/v1/world-app/personal-actions/actions", json=submission)
    assert written.status_code == 200, written.text
    assert written.json()["readback"] == "verified" and written.json()["status"] == "written_verified"
    receipt, granted = written.json()["receipt"], written.json()["receipt"]["result"]["event_id"]
    assert receipt["actor_id"] == world.pid["ic"] and written.json()["event"]["action"] == "world_grant_delegation"
    registered = _delegations_in_eo(world)
    assert set(registered) - before == {granted}
    assert (registered[granted]["grantor"]["principal_id"], registered[granted]["delegate"]["principal_id"],
            registered[granted]["families"], registered[granted]["domain_ids"], _instant(registered[granted]["valid_until"])) == (
        world.pid["ic"], world.pid["agent"], params["families"], params["domain_ids"], _instant(params["valid_until"]))
    replay = ic.post("/v1/world-app/personal-actions/actions", json=submission)
    assert replay.status_code == 200 and replay.json()["receipt"]["receipt_id"] == receipt["receipt_id"]
    assert set(_delegations_in_eo(world)) == set(registered)

    revoked = _apply(ic, "world_revoke_delegation", params={"delegation_event_id": granted})
    assert revoked["event"]["action"] == "world_revoke_delegation" and revoked["receipt"]["actor_id"] == world.pid["ic"]
    assert granted not in _delegations_in_eo(world)
    proof = ic.post("/v1/world-app/personal-actions/verify", json={"submission": submission})
    assert proof.status_code == 200, proof.text
    assert proof.json()["receipt"]["receipt_id"] == receipt["receipt_id"] and proof.json()["status"] == "written_with_later_changes"
    again = ic.post("/v1/world-app/personal-actions/prepare", json={
        "action_type": "world_revoke_delegation", "params": {"delegation_event_id": granted}})
    assert again.status_code >= 400 and again.json()["error"]["code"] == "INVALID_STATE", again.text


def test_delegation_keeps_its_existing_authority_and_does_not_open_proxy_or_unconfirmed_writes(world):
    w, ic, before = world.w, world.w.clients["ic"], set(_delegations_in_eo(world))
    refused = w.clients["agent"].post("/v1/world-app/personal-actions/prepare", json={
        "action_type": "world_grant_delegation", "params": _delegation(world)})
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "FORBIDDEN", refused.text
    human = ic.post("/v1/world-app/personal-actions/prepare", json={
        "action_type": "world_grant_delegation", "params": _delegation(world, delegate_principal_id=world.pid["owner"])})
    assert human.status_code == 422 and human.json()["error"]["code"] == "INVALID_REQUEST", human.text
    proxy = ic.post("/v1/world-app/personal-actions/prepare", json={"action_type": "world_grant_delegation", "params": _delegation(
        world, on_behalf_of={"principal_id": world.pid["ic"], "external_record_id": "synthetic-external-accept",
                             "external_confirmed_at": datetime.now(timezone.utc).isoformat()})})
    assert proxy.status_code == 422 and proxy.json()["error"]["code"] == "INVALID_REQUEST", proxy.text
    prepared = ic.post("/v1/world-app/personal-actions/prepare", json={
        "action_type": "world_grant_delegation", "params": _delegation(world)})
    assert prepared.status_code == 200, prepared.text
    rejected = _confirmed(prepared.json()["request"])
    rejected["confirmation"]["decision"] = "reject"
    assert ic.post("/v1/world-app/personal-actions/actions", json=rejected).status_code == 422
    assert set(_delegations_in_eo(world)) == before

    live = w.act("ic", "world_grant_delegation", params=_delegation(world))["event_id"]
    other = w.clients["owner"].post("/v1/world-app/personal-actions/prepare", json={
        "action_type": "world_revoke_delegation", "params": {"delegation_event_id": live}})
    assert other.status_code == 403 and other.json()["error"]["code"] == "FORBIDDEN", other.text
    assert live in _delegations_in_eo(world)
    _apply(ic, "world_revoke_delegation", params={"delegation_event_id": live})
    assert live not in _delegations_in_eo(world)
