"""A service sees proof-backed public business results, never another person's private confirmation."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_source_services_db import _configure
from tests.test_world_service_personal_operations_db import _propose, _prepare, _confirm
from tests.test_world_service_candidates_db import _confirm as confirm_task


pytestmark = [pytest.mark.db, pytest.mark.owner]


@pytest.mark.parametrize("kind", ["component", "dependency", "state"])
def test_task_field_and_dependency_decisions_have_a_shared_receipt_and_explicit_governance_state(world, tmp_path, kind):
    w = world.w
    task = w.create("owner", "Task", "eo", {"title": "Synthetic public service decision result",
        "parent_ref": w.ref(world.made["M_est"]), "blocks": {"definition": {"components": [
            {"id": "criterion", "type": "acceptance_criterion", "text": "Synthetic original criterion."}]}}})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    w.act("ic", "world_confirm_task_plan", task)
    dependency = w.create("owner", "Task", "eo", {"title": "Synthetic dependency",
        "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    choice = {"source": {"adapter": "work-increment/0.1", "source_id": "service-decision-results", "locator": "meeting:decision-results"},
        "version_scope": "selected_snapshot", "selected_snapshot": "v1", "target_task_ids": [task], "audience": "current_scope_members",
        "read_evidence": {"kind": "provider_grant", "reference": "test:read"},
        "transfer_evidence": {"kind": "source_owner_approval", "reference": "test:transfer"}}
    grant = _configure(world, tmp_path, choice=choice)
    field, value = {"component": ("definition/criterion/text", "Synthetic revised criterion with independent evidence."),
                    "dependency": ("depends_on", [w.ref(dependency)]), "state": ("state/current_state", "Synthetic explicitly reviewed state.")}[kind]
    moment = datetime.now(timezone.utc).isoformat()
    body = {"selection_version": grant["selection_version"], "increment": {"source_id": "service-decision-results", "snapshot_version": "v1",
        "batch_id": f"batch:{uuid4()}", "source_ready_at": moment, "items": [{"item_id": f"item:{uuid4()}", "item_version": "v1",
            "classification": "decision", "target_ref": w.ref(task), "field_key": field, "value": value,
            "quote": "A concrete important change for the responsible person's review.", "occurred_at": moment, "locator": "meeting:decision-results#one"}]}}
    incoming = w.clients["agent"].post("/v1/world-service/sources/imports", json=body)
    assert incoming.status_code == 200, incoming.text
    record = incoming.json()["imports"][0]
    assert record["status"] == "task_prepared"
    event = record["source_receipt"]["result"]["event_id"]
    prepared = w.clients["ic"].post(f"/v1/world-app/service-candidates/{event}/prepare")
    assert prepared.status_code == 200, prepared.text
    confirmed = confirm_task(w.clients["ic"], prepared.json()["item"])
    submitted = w.clients["ic"].post(f"/v1/world-app/work-items/{confirmed['item_id']}/submit", json={"expected_version": confirmed["version"]})
    assert submitted.status_code == 200, submitted.text
    response = w.clients["agent"].get(f"/v1/world-service/sources/imports/{record['import_id']}/result")
    assert response.status_code == 200, response.text
    result = response.json()["decision_verification"]
    assert result["recorded"] is True and result["readback"] == "verified", result
    assert result["receipt"]["receipt_id"] == submitted.json()["item"]["result"]["receipt"]["receipt_id"]
    assert result["receipt"]["actor_id"] == world.pid["ic"]
    assert confirmed["submission"]["confirmation"]["text"] not in response.text
    assert confirmed["item_id"] not in response.text
    if kind == "component":
        assert result["status"] == "written_awaiting_governance" and result["requires_governance_confirmation"] is True
        assert result["business_state"]["pending_change"] is not None
    elif kind == "state":
        assert result["status"] == "written_unconfirmed_state"


def test_current_matching_state_without_a_source_proof_does_not_claim_this_proposal_was_executed(world, tmp_path):
    target, _person, body, record = _propose(world, tmp_path)
    world.w.act("owner", "world_assign", target, {"principal_id": body["increment"]["items"][0]["operation"]["principal_id"]})
    response = world.w.clients["agent"].get(f"/v1/world-service/sources/imports/{record['import_id']}/result")
    assert response.status_code == 200, response.text
    assert response.json()["decision_verification"] == {"recorded": False, "readback": "not_recorded"}


def test_failure_to_save_the_source_proof_rolls_back_the_business_action(world, tmp_path, monkeypatch):
    from memory_service_runtime.governed import world_app_receipt_mapping as proofs
    from memory_service_runtime.governed.errors import GovernedError

    target, person, _body, record = _propose(world, tmp_path)
    _event, item = _prepare(world, person, record)
    confirmed = _confirm(world, person, item)

    def unavailable(*args):
        raise GovernedError("PROOF_UNAVAILABLE", "Synthetic proof persistence failure.", status=503)

    monkeypatch.setattr(proofs, "record_service_decision_proof", unavailable)
    response = world.w.clients[person].post(f"/v1/world-app/work-items/{item['item_id']}/submit", json={"expected_version": confirmed["version"]})
    assert response.status_code == 503
    assert world.w.read(target)["business"]["attributes"]["responsible"] is None
    read = world.w.clients["agent"].get(f"/v1/world-service/sources/imports/{record['import_id']}/result")
    assert read.status_code == 200 and read.json()["decision_verification"]["recorded"] is False
