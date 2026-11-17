"""Personal history choices are confirmed and read back through the actual Source API."""
from datetime import datetime, timedelta, timezone
import json

import pytest

from memory_service_runtime.governed import canon
from memory_service_runtime.governed.world_app_sources_models import SourceChoice
from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_app_sources_db import _choice, _confirm, _increment, _select
from tests.test_world_capture_sources_db import capture_runtime, _selected_capture, _node, _imports  # noqa: F401


pytestmark = [pytest.mark.db, pytest.mark.owner]


def _unbounded_choice(task, local):
    choice = _choice(task)
    choice.pop("history")
    if local:
        choice["source"]["locator"] = "local-capture:synthetic-personal-sessions"
    return choice


@pytest.mark.parametrize("local", [True, False])
def test_continuous_onboarding_shows_a_calendar_based_suggestion_and_requires_the_actual_chosen_range(world, local):
    client, task = world.w.clients["ic"], world.made["T_assigned"]
    choice = _unbounded_choice(task, local)
    existing_ids = {item["selection_id"] for item in client.get("/v1/world-app/sources").json()["items"]}
    unknown = client.post("/v1/world-app/sources/prepare", json={"choice": choice})
    assert unknown.status_code == 200
    assert unknown.json()["request"] is None
    assert unknown.json()["history_suggestion"]["status"] == "calendar_required"
    assert {item["selection_id"] for item in client.get("/v1/world-app/sources").json()["items"]} == existing_ids

    response = client.post("/v1/world-app/sources/prepare", json={"choice": choice, "calendar": {
        "kind": "weekly", "reference": "profile:synthetic-personal-weekdays", "time_zone": "Asia/Singapore",
        "working_weekdays": [1, 2, 3, 4, 5]}})
    assert response.status_code == 200
    suggestion = response.json()["history_suggestion"]
    assert suggestion["status"] == "suggested" and suggestion["confirmed"] is False
    assert len(suggestion["working_dates"]) == 7
    assert response.json()["request"] is None

    # The person may select a different interval; the suggestion itself grants nothing.
    history = {**suggestion["history"], "start_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()}
    chosen = {**choice, "history": history}
    prepared = client.post("/v1/world-app/sources/prepare", json={"choice": chosen})
    assert prepared.status_code == 200
    request = prepared.json()["request"]
    assert datetime.fromisoformat(request["choice"]["history"]["start_at"]) == datetime.fromisoformat(history["start_at"])
    assert request["choice"]["history"]["calendar_reference"] == history["calendar_reference"]
    assert {item["selection_id"] for item in client.get("/v1/world-app/sources").json()["items"]} == existing_ids
    saved = client.post("/v1/world-app/sources", json=_confirm(request))
    assert saved.status_code == 200
    selection = saved.json()["selection"]
    observed = client.get(f"/v1/world-app/sources/{selection['selection_id']}")
    assert observed.status_code == 200
    assert observed.json()["selection"]["choice"]["history"] == request["choice"]["history"]
    assert world.w.clients["owner"].get(f"/v1/world-app/sources/{selection['selection_id']}").status_code == 404


@pytest.mark.parametrize("local", [True, False])
def test_continuous_history_cannot_be_omitted_or_changed_under_an_older_confirmation(world, local):
    client, task = world.w.clients["ic"], world.made["T_assigned"]
    existing_ids = {item["selection_id"] for item in client.get("/v1/world-app/sources").json()["items"]}
    choice = _unbounded_choice(task, local)
    # Simulate an older caller constructing a valid Source request without the history step.
    request = {"interface_version": "tkos.world-app-sources/0.1",
        "binding": {"scope_id": world.ids["scope_id"], "principal_id": world.pid["ic"]},
        "choice": SourceChoice.model_validate(choice).model_dump(mode="json"), "request_key": "history:synthetic-missing"}
    request["digest"] = canon.digest(request)
    missing = client.post("/v1/world-app/sources", json=_confirm(request))
    assert missing.status_code == 422
    assert missing.json()["error"]["code"] == "SOURCE_HISTORY_REQUIRED"

    choice["history"] = {"start_at": (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(), "end_at": None,
        "calendar_reference": "dialogue:synthetic-explicit-range", "time_zone": "Asia/Singapore"}
    prepared = client.post("/v1/world-app/sources/prepare", json={"choice": choice})
    assert prepared.status_code == 200
    original = prepared.json()["request"]
    confirmation = _confirm(original)["confirmation"]
    changed_choice = {**choice, "history": {**choice["history"], "start_at": "2020-01-01T00:00:00Z"}}
    changed = client.post("/v1/world-app/sources/prepare", json={"choice": changed_choice})
    assert changed.status_code == 200
    rejected = client.post("/v1/world-app/sources", json={"request": changed.json()["request"], "confirmation": confirmation})
    assert rejected.status_code == 422
    assert {item["selection_id"] for item in client.get("/v1/world-app/sources").json()["items"]} == existing_ids


@pytest.mark.parametrize("local", [True, False])
def test_an_existing_choice_without_confirmed_dates_keeps_history_readable_but_cannot_receive_new_material(world, local):
    from memory_service_runtime.governed import db
    from memory_service_runtime.governed.world_app_sources_guards import require_source_person
    from memory_service_runtime.governed import world_app_sources_store as sources
    client, task = world.w.clients["ic"], world.made["T_prog"]
    choice = SourceChoice.model_validate(_unbounded_choice(task, local)).model_dump(mode="json")
    # Upgrade fixture: persist the old application metadata, never seed business facts by SQL.
    with db.transaction(client.headers["authorization"].removeprefix("Bearer ")) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        selected = sources.create_selection(conn, ctx, f"history:synthetic-before-upgrade:{local}", {"choice": choice})
        selection_id = str(selected["selection_id"])
    assert client.get(f"/v1/world-app/sources/{selection_id}").status_code == 200
    before = client.get(f"/v1/world/objects/{task}/events").json()["events"]
    response = client.post(f"/v1/world-app/sources/{selection_id}/imports",
                           json=_increment(world.w, task, item_id="legacy-local-range-unknown"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "SOURCE_HISTORY_REQUIRED"
    imports = client.get("/v1/world-app/sources/imports", params={"selection_id": selection_id}).json()["items"]
    assert imports == []
    assert client.get(f"/v1/world/objects/{task}/events").json()["events"] == before


@pytest.mark.parametrize("ready_time", ["unknown", "before", "end"])
def test_continuous_cloud_material_without_a_date_inside_the_confirmed_interval_is_not_persisted(world, ready_time):
    client, task = world.w.clients["ic"], world.made["T_prog"]
    moment = datetime.now(timezone.utc)
    start, end = moment - timedelta(days=3), moment - timedelta(days=1)
    selected = _select(client, task, history={"start_at": start.isoformat(), "end_at": end.isoformat(),
        "calendar_reference": "dialogue:synthetic-closed-cloud-history", "time_zone": "UTC"})
    body = _increment(world.w, task, item_id=f"cloud-date-{ready_time}")
    body["increment"]["source_ready_at"] = None if ready_time == "unknown" else (
        start - timedelta(seconds=1) if ready_time == "before" else end).isoformat()
    body["increment"]["items"][0].update(value="PRIVATE OUTSIDE VALUE", quote="PRIVATE OUTSIDE QUOTE")
    before = client.get(f"/v1/world/objects/{task}/events").json()["events"]

    response = client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == (
        "SOURCE_HISTORY_UNVERIFIED" if ready_time == "unknown" else "SOURCE_HISTORY_OUTSIDE")
    assert "PRIVATE OUTSIDE" not in response.text
    assert client.get("/v1/world-app/sources/imports", params={"selection_id": selected["selection_id"]}).json()["items"] == []
    assert client.get(f"/v1/world/objects/{task}/events").json()["events"] == before


def test_an_exact_cloud_snapshot_does_not_require_an_invented_history_or_ready_time(world):
    client, task = world.w.clients["ic"], world.made["T_prog"]
    choice = _unbounded_choice(task, False)
    choice.update(version_scope="selected_snapshot", selected_snapshot="snapshot-1")
    preview = client.post("/v1/world-app/sources/prepare", json={"choice": choice})
    assert preview.status_code == 200 and preview.json()["request"] is not None
    saved = client.post("/v1/world-app/sources", json=_confirm(preview.json()["request"]))
    assert saved.status_code == 200
    body = _increment(world.w, task, item_id="explicit-cloud-snapshot")
    body["increment"].pop("source_ready_at")

    response = client.post(f"/v1/world-app/sources/{saved.json()['selection']['selection_id']}/imports", json=body)

    assert response.status_code == 200
    assert response.json()["imports"][0]["status"] == "completed"


def test_an_in_range_cloud_version_can_report_an_older_fact_and_replay_without_refreshing_its_date(world):
    w, client = world.w, world.w.clients["ic"]
    task = w.create("owner", "Task", "eo", {"title": "Synthetic older fact with a newly ready source", "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    moment = datetime.now(timezone.utc)
    ready = moment - timedelta(days=2)
    history = {"start_at": (moment - timedelta(days=3)).isoformat(), "end_at": (moment - timedelta(days=1)).isoformat(),
               "calendar_reference": "dialogue:synthetic-closed-cloud-history", "time_zone": "UTC"}
    selected = _select(client, task, history=history)
    body = _increment(w, task, item_id="cloud-old-fact-new-version")
    body["increment"]["source_ready_at"] = ready.isoformat()
    fact_time = moment - timedelta(days=20)
    body["increment"]["items"][0]["occurred_at"] = fact_time.isoformat()
    first = client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)
    assert first.status_code == 200
    imported = first.json()["imports"][0]
    assert imported["status"] == "completed"
    assert datetime.fromisoformat(imported["source_ready_at"]) == ready
    original = client.get(f"/v1/world-app/sources/imports/{imported['import_id']}/result").json()
    assert datetime.fromisoformat(original["source_record"]["event"]["occurred_at"]) == fact_time
    w.act("ic", "world_record_event", params={"category": "correction", "subject_refs": [w.ref(task)],
        "occurred_at": moment.isoformat(), "supersedes_event_id": imported["source_receipt"]["result"]["event_id"],
        "content": {"text": "Synthetic later source clarification; retain the original action history."}})
    path = f"/v1/world-app/sources/imports/{imported['import_id']}"
    impact = client.get(path + "/impact").json()
    assert client.post(path + "/reconcile", json=impact["reconcile_request"]).status_code == 200
    before = client.get(path + "/result").json()
    body["increment"]["source_ready_at"] = None
    replay = client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)
    assert replay.status_code == 200
    repeated = replay.json()["imports"][0]
    if repeated != before["import"]:
        pytest.fail("The original import changed during historical replay.", pytrace=False)
    assert datetime.fromisoformat(repeated["source_ready_at"]) == ready
    assert repeated["result"]["receipt"]["receipt_id"] == imported["result"]["receipt"]["receipt_id"]
    assert client.get(path + "/result").json()["source_evidence_status"] == "superseded"


def test_a_committed_legacy_cloud_item_and_its_original_digest_survive_without_new_history(world):
    from memory_service_runtime.governed import db, readers
    from memory_service_runtime.governed import world_app_sources_engine as engine
    from memory_service_runtime.governed import world_app_sources_store as sources
    from memory_service_runtime.governed.world_app_sources_guards import require_source_person
    from memory_service_runtime.governed.world_app_sources_models import SourceChoiceRequest, SourceChoiceSubmission, SourceItem

    w, client, task = world.w, world.w.clients["ic"], world.made["T_prog"]
    choice = SourceChoice.model_validate(_unbounded_choice(task, False)).model_dump(mode="json")
    request = {"interface_version": "tkos.world-app-sources/0.1",
        "binding": {"scope_id": world.ids["scope_id"], "principal_id": world.pid["ic"]},
        "choice": choice, "request_key": "history:synthetic-committed-legacy-cloud"}
    request["digest"] = canon.digest(request)
    assert SourceChoiceRequest.model_validate(request).model_dump(mode="json") == request
    assert "history" not in request["choice"]
    original_submission = SourceChoiceSubmission.model_validate(_confirm(request)).model_dump(mode="json")
    body = _increment(w, task, item_id="synthetic-committed-legacy-cloud")
    body["increment"]["source_ready_at"] = None
    item = SourceItem.model_validate(body["increment"]["items"][0])
    # Only old application metadata is seeded; the historical fact uses the real governance path.
    event_id = w.act("ic", "world_record_event", params={"category": "other", "subject_refs": [item.target_ref],
        "occurred_at": item.occurred_at.isoformat(),
        "content": {"text": canon.canonicalize(engine._source_content(choice["source"], item)).decode("utf-8")}})["event_id"]
    with db.transaction(client.headers["authorization"].removeprefix("Bearer ")) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        selected = sources.create_selection(conn, ctx, request["request_key"], {
            "choice": choice, "confirmation": original_submission["confirmation"], "authorization_basis": "reported_current_dialogue"})
        selection_id = str(selected["selection_id"])
        key = "source-import:" + canon.digest({"selection": selection_id, "version": 1,
                                              "item": item.item_id, "item_version": item.item_version})
        current = sources.create_import(conn, ctx, selected, key, item.item_id, item.item_version, engine._fingerprint(item), {
            "source": choice["source"], "snapshot_version": "snapshot-1", "source_ready_at": None,
            "item": item.model_dump(mode="json")})
        event = engine._event(conn, ctx, event_id)
        receipt = readers.action_receipt(conn, ctx, event["action_id"])["receipt"]
        historical = sources.advance_import(conn, ctx, current, "completed", {**current["payload"], "source_receipt": receipt},
                                             source_event_id=event_id)
        import_id = str(historical["import_id"])
    assert client.get(f"/v1/world-app/sources/{selection_id}").json()["selection"]["choice"] == choice
    recovered_choice = client.post("/v1/world-app/sources", json=original_submission)
    assert recovered_choice.status_code == 200
    assert recovered_choice.json()["selection"]["selection_id"] == selection_id
    assert recovered_choice.json()["selection"]["version"] == 1
    changed_request = {**request, "choice": {**choice, "target_task_ids": []}}
    changed_request["digest"] = canon.digest({key: value for key, value in changed_request.items() if key != "digest"})
    conflict = client.post("/v1/world-app/sources", json=_confirm(changed_request))
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert world.w.clients["owner"].post("/v1/world-app/sources", json=original_submission).status_code == 403
    w.act("ic", "world_record_event", params={"category": "correction", "subject_refs": [w.ref(task)],
        "occurred_at": datetime.now(timezone.utc).isoformat(), "supersedes_event_id": event_id,
        "content": {"text": "Synthetic correction after a legacy cloud record."}})
    path = f"/v1/world-app/sources/imports/{import_id}"
    impact = client.get(path + "/impact").json()
    assert client.post(path + "/reconcile", json=impact["reconcile_request"]).status_code == 200
    before = client.get(path + "/result").json()
    body["increment"]["source_ready_at"] = datetime.now(timezone.utc).isoformat()

    replay = client.post(f"/v1/world-app/sources/{selection_id}/imports", json=body)

    assert replay.status_code == 200
    if replay.json()["imports"][0] != before["import"]:
        pytest.fail("Legacy cloud replay changed the original source history.", pytrace=False)
    after = client.get(path + "/result").json()
    assert after["source_record"]["receipt"]["receipt_id"] == before["source_record"]["receipt"]["receipt_id"]
    assert after["import"]["source_ready_at"] is None
    assert after["source_evidence_status"] == "superseded"
    revoked = client.post(f"/v1/world-app/sources/{selection_id}/revoke", json={"expected_version": 1})
    assert revoked.status_code == 200
    revoked_replay = client.post("/v1/world-app/sources", json=original_submission)
    assert revoked_replay.status_code == 200
    assert revoked_replay.json()["selection"]["status"] == "revoked"
    assert revoked_replay.json()["selection"]["version"] == 2


@pytest.mark.parametrize("stage", ["record", "task"])
def test_preexisting_intents_use_their_persisted_source_date_in_the_actual_write_transaction(world, stage):
    from memory_service_runtime.governed import db, task_writeback_engine as writeback
    from memory_service_runtime.governed.task_writeback_models import GuardedTaskAction
    from memory_service_runtime.governed import world_app_sources_engine as engine
    from memory_service_runtime.governed import world_app_sources_store as sources
    from memory_service_runtime.governed.world_app_sources_guards import require_source_person
    from memory_service_runtime.governed.world_app_sources_mapping import map_item
    from memory_service_runtime.governed.world_app_sources_models import SourceItem

    w, client = world.w, world.w.clients["ic"]
    task = w.create("owner", "Task", "eo", {"title": f"Synthetic old {stage} intent", "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    now = datetime.now(timezone.utc)
    history = {"start_at": (now - timedelta(days=3)).isoformat(), "end_at": (now - timedelta(days=1)).isoformat(),
               "calendar_reference": "dialogue:synthetic-preexisting-intent", "time_zone": "UTC"}
    selected = _select(client, task, history=history)
    body = _increment(w, task, item_id=f"preexisting-{stage}-date", field="new:definition/outcome", classification="decision")
    item = SourceItem.model_validate(body["increment"]["items"][0])
    mapping = map_item(w.read(task), item)
    event_id = None
    if stage == "task":
        event_id = w.act("ic", "world_record_event", params={"category": "other", "subject_refs": [item.target_ref],
            "occurred_at": item.occurred_at.isoformat(),
            "content": {"text": canon.canonicalize(engine._source_content(selected["choice"]["source"], item)).decode("utf-8")}})["event_id"]
        prepared = client.post("/v1/world-app/task-changes/prepare", json={"task_id": task,
            "source": {"event_ref": f"event:{event_id}", "conclusion_id": item.item_id, "source_version": item.item_version,
                       "classification": item.classification, "quote": item.quote}, "change": mapping["change"]})
        assert prepared.status_code == 200
        request = prepared.json()["request"]
        command = GuardedTaskAction.model_validate(request["command"])
        effective = writeback._bound_action(command)
    # Upgrade fixture: only the previously persisted application intent is seeded.
    with db.transaction(client.headers["authorization"].removeprefix("Bearer ")) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        chosen = sources.selection(conn, ctx, selected["selection_id"])
        key = "source-import:" + canon.digest({"selection": selected["selection_id"], "version": 1,
                                              "item": item.item_id, "item_version": item.item_version})
        current = sources.create_import(conn, ctx, chosen, key, item.item_id, item.item_version, engine._fingerprint(item), {
            "source": selected["choice"]["source"], "snapshot_version": "snapshot-1", "source_ready_at": now.isoformat(),
            "item": item.model_dump(mode="json"), "mapping": mapping})
        if stage == "record":
            action = engine._record_command(current, item)
            sources.advance_import(conn, ctx, current, "event_prepared", {**current["payload"],
                "event_command": action.model_dump(mode="json"),
                "event_command_hash": canon.digest(action.model_dump(mode="json", exclude_none=True))},
                event_action_key=action.idempotency_key)
        else:
            sources.advance_import(conn, ctx, current, "task_prepared", {**current["payload"], "task_request": request,
                "managed_action_type": effective.action_type, "managed_target": effective.target.model_dump(mode="json"),
                "managed_expected_versions": [entry.model_dump(mode="json") for entry in effective.expected_versions],
                "managed_params_hash": canon.digest(effective.params.model_dump(mode="json", exclude_none=True))},
                managed_action_key=effective.idempotency_key, source_event_id=event_id)
    before = w.read(task)
    if stage == "record":
        body["increment"]["source_ready_at"] = (now - timedelta(days=2)).isoformat()
        response = client.post(f"/v1/world-app/sources/{selected['selection_id']}/imports", json=body)
        assert response.status_code == 200
        imported = response.json()["imports"][0]
        assert imported["status"] == "pending" and imported["pending"]["code"] == "SOURCE_HISTORY_OUTSIDE"
        assert datetime.fromisoformat(imported["source_ready_at"]) == now
    else:
        response = client.post("/v1/world-app/task-changes/actions", json=_confirm(request))
        assert response.status_code == 403 and response.json()["error"]["code"] == "SOURCE_HISTORY_OUTSIDE"
    if w.read(task) != before:
        pytest.fail("A preexisting out-of-range source intent changed the business object.", pytrace=False)


def test_real_node_backfill_preserves_all_selected_days_and_does_not_replace_a_newer_state(world, capture_runtime, tmp_path):
    client, task, source, template, path = _selected_capture(world, tmp_path)
    moment = datetime.now(timezone.utc)
    newer = world.w.act("ic", "world_record_event", params={"category": "other", "subject_refs": [world.w.ref(task)],
        "occurred_at": (moment - timedelta(hours=1)).isoformat(), "content": {"text": "Synthetic newer progress and retained blocker."}})["event_id"]
    world.w.act("ic", "world_refresh_state", params={"payload": {"subject_ref": world.w.ref(task),
        "as_of": (moment - timedelta(minutes=5)).isoformat(), "title": "Synthetic current state", "payload_type": "execution_state",
        "source_event_refs": [f"event:{newer}"], "blocks": {
            "current_state": {"text": "Current valid progress", "refs": [f"event:{newer}"]},
            "blockers": {"text": "A valid retained blocker", "refs": [f"event:{newer}"]},
            "materials": {"artifacts": ["https://example.invalid/retained-material"], "refs": [f"event:{newer}"]}}}})
    before = client.get(f"/v1/task-writeback/tasks/{task}").json()["task"]["records"]["latest_state"]
    rows = [{"type": "session_meta", "timestamp": "2025-01-01T00:00:00Z", "payload": {"id": "synthetic-multi-day-gap"}}]
    expected = []
    items = {}
    for days_ago in (5, 3, 2):
        occurred = (moment - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")
        expected.append(datetime.fromisoformat(occurred))
        rows.append({"type": "event_msg", "timestamp": occurred, "payload": {
            "type": "task_complete", "turn_id": f"offline-gap-{days_ago}", "last_agent_message": f"Synthetic day {days_ago} progress."}})
        items[occurred] = {**template, "occurred_at": occurred, "value": f"Historical day {days_ago} progress; not a new current decision."}
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    plan = _node(capture_runtime, client, {"mode": "capture", "source": source, "items_by_reported_at": items})
    assert plan["coverage"]["status"] == "ready"
    assert len(plan["batches"][0]["increment"]["items"]) == 3
    delivered = _node(capture_runtime, client, {"mode": "deliver", "plan": plan})
    assert delivered["status"] == "accepted"
    received = _imports(client, source)
    assert len(received) == 3
    assert sorted(datetime.fromisoformat(item["item"]["occurred_at"]) for item in received) == sorted(expected)
    assert all(item["status"] == "pending" and item["pending"]["code"] == "source_precedes_current_field" for item in received)
    assert client.get(f"/v1/task-writeback/tasks/{task}").json()["task"]["records"]["latest_state"] == before
    receipt_ids = {item["source_receipt"]["receipt_id"] for item in received}
    replay = _node(capture_runtime, client, {"mode": "deliver", "plan": json.loads(json.dumps(plan))})
    assert replay["status"] == "accepted"
    assert {item["source_receipt"]["receipt_id"] for item in _imports(client, source)} == receipt_ids
    again = _node(capture_runtime, client, {"mode": "capture", "source": source, "progress": delivered["progress"]})
    assert again["batches"] == []


def test_real_node_can_recover_a_closed_old_interval_using_provider_report_time(world, capture_runtime, tmp_path):
    client, _task, source, template, path = _selected_capture(world, tmp_path)
    w = world.w
    task = w.create("owner", "Task", "eo", {"title": "Synthetic closed historical recovery", "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    template["target_ref"] = w.ref(task)
    moment = datetime.now(timezone.utc)
    history = {"start_at": (moment - timedelta(days=6)).isoformat(), "end_at": (moment - timedelta(days=1)).isoformat(),
               "calendar_reference": "dialogue:synthetic-closed-local-history", "time_zone": "UTC"}
    selected = _select(client, task, source={"adapter": "work-increment/0.1", "source_id": source["source_id"],
                                           "locator": "local-capture:synthetic-closed-history"}, history=history)
    source.update(selection_id=selected["selection_id"], selection_version=selected["version"],
                  history={"from": history["start_at"], "to": history["end_at"]})
    ready = moment - timedelta(days=3)
    path.write_text(json.dumps({"type": "session_meta", "payload": {"id": "synthetic-closed-history"}}) + "\n" +
                    json.dumps({"type": "event_msg", "timestamp": ready.isoformat(), "payload": {
                        "type": "task_complete", "turn_id": "closed-history-turn", "last_agent_message": "Synthetic closed-range report."}}) + "\n")
    template["occurred_at"] = ready.isoformat()

    plan = _node(capture_runtime, client, {"mode": "capture", "source": source, "item": template})

    assert plan["coverage"]["status"] == "ready" and len(plan["batches"]) == 1
    assert datetime.fromisoformat(plan["batches"][0]["increment"]["source_ready_at"].replace("Z", "+00:00")) == ready
    assert datetime.fromisoformat(plan["coverage"]["checked_at"].replace("Z", "+00:00")) > datetime.fromisoformat(history["end_at"])
    delivered = _node(capture_runtime, client, {"mode": "deliver", "plan": plan})
    assert delivered["status"] == "accepted"
    records = _imports(client, source)
    assert len(records) == 1 and records[0]["status"] == "completed"
    assert datetime.fromisoformat(records[0]["source_ready_at"]) == ready
