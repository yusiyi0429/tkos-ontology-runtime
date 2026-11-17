"""Bind one recorded new-component mapping without exposing personal source metadata."""
import re

from . import canon, readers, world_v03_readers
from .models import ActionRequest
from .task_writeback_models import Conclusion
from .world_v03_models import parse_ref


def _digest(command, field_key: str) -> str:
    return canon.digest({"command": command.model_dump(mode="json"), "field_key": field_key})


def _new_component(conn, ctx, target, block_id: str, component_id: str) -> bool:
    revision = conn.execute("""SELECT payload FROM gov_object_revisions
        WHERE scope_id=%s AND object_id=%s AND revision_id=%s""",
        (ctx.scope_id, target.object_id, target.revision_id)).fetchone()
    return revision is not None and not any(item["id"] == component_id for item in
        (revision["payload"].get("blocks", {}).get(block_id) or {}).get("components", []))


def record_mapping_proof(conn, ctx, command, receipt) -> None:
    if command.action.action_type != "world_revise_object" or str(receipt["actor_id"]) != ctx.principal_id:
        return
    saved = conn.execute("""SELECT payload->'mapping' AS mapping, payload->'task_request'->'command' AS command
        FROM gov_world_app_source_imports WHERE scope_id=%s AND principal_id=%s AND managed_action_key=%s
        ORDER BY recorded_at DESC,version DESC LIMIT 1""",
        (ctx.scope_id, ctx.principal_id, command.action.idempotency_key)).fetchone()
    if saved is None:
        return
    mapping = saved["mapping"]
    change, target = mapping["change"], mapping["field"]["target"]
    if change["kind"] != "component" or target["component_id"] is not None:
        return
    actual = command.model_dump(mode="json", exclude={"approval_digest"})
    planned = {key: value for key, value in saved["command"].items() if key != "approval_digest"}
    actual["action"].pop("reason")
    planned["action"] = {key: value for key, value in planned["action"].items() if key != "reason"}
    if canon.digest(actual) != canon.digest(planned) or not _new_component(conn, ctx, command.action.target, change["block_id"], change["component_id"]):
        return
    conn.execute("""INSERT INTO gov_world_app_receipt_mappings(scope_id,receipt_id,mapping_digest)
        VALUES (%s,%s,%s)""",
        (ctx.scope_id, receipt["receipt_id"], _digest(command, mapping["field"]["key"])))


def matches_mapping_proof(conn, ctx, receipt_id, command, block_id: str, original: dict) -> bool:
    if not _new_component(conn, ctx, command.action.target, block_id, original["id"]):
        return False
    field_key = f"new:{block_id}/{original['type']}"
    return conn.execute("""SELECT 1 FROM gov_world_app_receipt_mappings
        WHERE scope_id=%s AND receipt_id=%s AND mapping_digest=%s""",
        (ctx.scope_id, receipt_id, _digest(command, field_key))).fetchone() is not None


def _service_digest(event):
    return canon.digest({"purpose": "world-service-decision/0.1", "event_id": event["event_id"],
        "subject_refs": [ref["ref"] for ref in event["subject_refs"]], "content": event["content"]})


def prepare_service_decision_proof(conn, ctx, action, event_ref=None, *, conclusion=None):
    """Before a new write, match the exact shared proposal; no personal confirmation is copied."""
    if ctx.principal_type != "human":
        return None
    from . import task_writeback_engine as task_writeback
    from .world_app_sources_models import source_item_from_event
    from .world_app_sources_mapping import map_item, source_operation_params
    from .task_writeback import prepare_change

    if event_ref is None:
        markers = re.findall(r" \[world-service-event:([0-9a-f-]{36})\]", action.reason)
        if len(markers) != 1:
            return None
        event_ref = f"event:{markers[0]}"
    if task_writeback._service_source_status(conn, event_ref) is None:
        return None
    rows = world_v03_readers.event_rows(conn, ctx, "e.event_id=%s::uuid", [event_ref.removeprefix("event:")], about=None)
    event = world_v03_readers.event_views(conn, ctx, rows)[0]
    item = source_item_from_event(event)
    expected_conclusion = Conclusion(event_ref=event_ref, conclusion_id=item.item_id, source_version=item.item_version,
        classification=item.classification, quote=item.quote, locator=item.locator)
    if conclusion is not None and conclusion != expected_conclusion:
        return None
    pinned = parse_ref(item.target_ref)
    view = world_v03_readers.read_object(conn, ctx, pinned["object_id"], version=pinned["object_version"])
    mapping = map_item(view, item, incremental=True)
    if mapping["status"] != "mapped" or mapping["ordinary_fact"]:
        return None
    if item.operation is not None:
        expected_type, expected_params = item.operation.action_type, source_operation_params(item, event_ref)
    elif mapping["change"]["kind"] == "state":
        if action.action_type != "world_refresh_state" or action.params.payload["subject_ref"] != item.target_ref:
            return None
        change = mapping["change"]
        delta = {**change["value"], "refs": list(dict.fromkeys([*change["value"].get("refs", []), event_ref]))}
        for component in delta.get("components", []):
            component["refs"] = list(dict.fromkeys([*component.get("refs", []), event_ref]))
        payload = task_writeback._compose_snapshot(view["records"]["latest_state"], {
            **action.params.payload, "source_event_refs": [event_ref], "blocks": {change["block_id"]: delta}})
        expected_type, expected_params = "world_refresh_state", {"payload": payload, "declaration": {
            "scene": item.target_ref, "trigger": expected_conclusion.model_dump_json(), "human_acceptance": {"required": False}}}
    else:
        prepared = prepare_change(view, {"event_ref": event_ref, "classification": item.classification}, mapping["change"])
        if prepared["action"] is None:
            return None
        expected_type, expected_params = prepared["action"]["action_type"], prepared["action"]["params"]
    if action.action_type != expected_type or (action.target and (
            action.target.object_id != pinned["object_id"] or action.target.revision_id != event["subject_refs"][0]["revision_id"])):
        return None
    expected = ActionRequest.model_validate({**action.model_dump(mode="json"), "params": expected_params})
    if action.params.model_dump(mode="json", exclude_none=True) != expected.params.model_dump(mode="json", exclude_none=True):
        return None
    return _service_digest(event)


def record_service_decision_proof(conn, ctx, receipt, digest):
    if digest is not None:
        conn.execute("""INSERT INTO gov_world_app_receipt_mappings(scope_id,receipt_id,mapping_digest)
            VALUES (%s,%s,%s)""", (ctx.scope_id, receipt["receipt_id"], digest))


def service_decision_result(conn, ctx, source_event):
    """Read only public business history linked by the same-transaction proposal proof."""
    from .world_app_sources_models import source_item_from_event
    from .world_app_sources_mapping import map_item
    from . import task_writeback_engine as task_writeback

    row = conn.execute("""SELECT r.* FROM gov_world_app_receipt_mappings m
        JOIN gov_action_receipts r ON r.scope_id=m.scope_id AND r.receipt_id=m.receipt_id
        JOIN gov_principals p ON p.scope_id=r.scope_id AND p.principal_id=r.principal_id
        WHERE m.scope_id=%s AND m.mapping_digest=%s AND p.principal_type='human'
        ORDER BY r.recorded_at,r.receipt_id LIMIT 1""", (ctx.scope_id, _service_digest(source_event))).fetchone()
    if row is None:
        return {"recorded": False, "readback": "not_recorded"}
    item = source_item_from_event(source_event)
    pinned = parse_ref(item.target_ref)
    original = world_v03_readers.read_object(conn, ctx, pinned["object_id"], version=pinned["object_version"])
    mapping = map_item(original, item, incremental=True)
    expected_type = item.operation.action_type if item.operation is not None else {
        "component": "world_revise_object", "depends_on": "world_relate", "state": "world_refresh_state"}[mapping["change"]["kind"]]
    receipt = readers.action_receipt(conn, ctx, str(row["receipt_id"]))["receipt"]
    current = world_v03_readers.read_object(conn, ctx, pinned["object_id"])
    events = world_v03_readers.event_rows(conn, ctx, "e.action_id=%s::uuid", [str(row["receipt_id"])], about=None)
    event = next(iter(world_v03_readers.event_views(conn, ctx, events)), None)
    if row["action_type"] == "world_refresh_state":
        snapshot = world_v03_readers.read_object(conn, ctx, str(receipt["result"]["object_id"]))
        target_matches = snapshot["subject_ref"]["object_id"] == pinned["object_id"]
        changed = current["records"]["latest_state"]["object_id"] != str(receipt["result"]["object_id"])
    else:
        target_matches = str(row["target_object_id"]) == pinned["object_id"]
        versions = {entry["object_id"]: entry["object_version"] for entry in receipt["object_versions"]}
        changed = pinned["object_id"] in versions and current["business"]["object_version"] != versions[pinned["object_id"]]
    matches = target_matches and row["action_type"] == expected_type and event is not None and event["principal"]["principal_type"] == "human"
    business = current["business"]
    state = {"lifecycle": current["records"]["lifecycle"], "pending_change": business.get("pending_change"), "plan_confirmation": business.get("plan_confirmation")}
    needs_governance = bool(state["pending_change"] or (row["action_type"] == "world_revise_object" and
        state["plan_confirmation"] and state["plan_confirmation"].get("status") != "confirmed"))
    source_status = task_writeback._service_source_status(conn, f"event:{source_event['event_id']}")
    if not matches:
        status = "committed_unverified"
    elif needs_governance:
        status = "written_awaiting_governance"
    elif changed:
        status = "written_with_later_changes"
    elif row["action_type"] == "world_refresh_state":
        status = "written_unconfirmed_state"
    else:
        status = "written_verified"
    return {"recorded": True, "readback": "verified" if matches else "mismatch", "receipt": receipt, "event": event,
        "current_object": current, "current_changed": bool(changed), "business_state": state, "requires_governance_confirmation": needs_governance,
        "status": status,
        "source_status": source_status["status"] if source_status else "unknown"}
