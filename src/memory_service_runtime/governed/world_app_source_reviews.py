"""Read-only proof that a completed review addressed its actual source position."""
from . import world_app_requests as work_items, world_v03_readers
from .errors import GovernedError
from .world_v03_models import parse_ref
from .world_app_source_fields import review_fields


_MESSAGES = {
    "review_context_mismatch": "复核上下文不属于这一来源及受影响位置。",
    "review_request_unverified": "尚无可核对的准确 Task 请求及本人提交。",
    "review_target_mismatch": "已完成请求针对另一 Task，当前来源缺口仍待复核。",
    "review_field_mismatch": "已完成请求没有覆盖受影响的准确字段。",
    "review_basis_unrelated": "已完成请求未使用当前已登记且有效的更正依据。",
    "review_field_not_changed": "原请求未记录受影响字段的实际差异，当前来源验证尚未完成。",
    "review_current_field_unverified": "当前字段或来源引用与已完成复核不一致。",
    "review_position_unknown": "受影响的准确位置尚未确定，当前来源验证未完成。",
    "review_read_unavailable": "当前字段无法按现权限核验。",
}


def _component(task, block_id, component_id):
    return next((item for block in task["business"]["blocks"] if block["id"] == block_id
                 for item in block["components"] if item["id"] == component_id), None)


def _state(task, block_id):
    snapshot = task["records"]["latest_state"]
    return next((block["value"] for block in snapshot["blocks"] if block["id"] == block_id), None) if snapshot else None


def _review_reason(conn, ctx, reference, row, active_sources,reader=None, *, direct_request_digest=None):
    saved = reader.work_item(reference["item_id"]) if reader else work_items.get(conn, ctx, reference["item_id"])
    initial = reader.work_item(reference["item_id"],version=1) if reader else work_items.get(conn, ctx, reference["item_id"], version=1)
    context = initial["payload"].get("source_change")
    if not context or str(row["import_id"]) not in {context["source_import_id"],
            *(item["import_id"] for item in context["related_requests"])} or context["field_key"] != row["field_key"]:
        return "review_context_mismatch"
    original_digests = {item["request_digest"] for item in context["related_requests"]}
    if context["request"]:
        original_digests.add(context["request"]["digest"])
    if row["request_digest"] and row["request_digest"] not in original_digests:
        return "review_context_mismatch"
    request = saved["payload"].get("request")
    submission = saved["payload"].get("submission")
    if not request or request["interface_version"] != "tkos.world-app/0.1" or not (
            submission and submission["request"]["digest"] == request["digest"] or direct_request_digest == request["digest"]):
        return "review_request_unverified"
    field = row["affected_field"]
    if not field or not row["target_ref"] or not context["target_ref"]:
        return "review_position_unknown"
    command = request["command"]
    task_id = parse_ref(row["target_ref"])["object_id"]
    if parse_ref(command["baseline"]["subject_ref"])["object_id"] != task_id or parse_ref(context["target_ref"])["object_id"] != task_id:
        return "review_target_mismatch"
    source = command["source"]["event_ref"]
    if source not in active_sources:
        return "review_basis_unrelated"
    if not reader:
        world_v03_readers.readable(conn,ctx,task_id)
    read=lambda version=None:reader.task_fields(row,task_id,version) if reader else review_fields(conn,ctx,task_id,field,row["affected_component_id"],version)
    action = command["action"]
    if field["kind"] == "component":
        blocks = action["params"].get("payload", {}).get("blocks", {})
        block_id, component_id = field["block_id"], row["affected_component_id"]
        if action["action_type"] != "world_revise_object" or set(blocks) != {block_id}:
            return "review_field_mismatch"
        proposed = blocks[block_id]["components"][0]
        if proposed["id"] != component_id:
            return "review_field_mismatch"
        current=read()
        baseline = read(parse_ref(command["baseline"]["subject_ref"])["object_version"])
        before, actual = _component(baseline, block_id, component_id), _component(current, block_id, component_id)
        attribute = field.get("attribute")
        value = lambda item: item["attributes"].get(attribute) if attribute else item["text"]
        if value(proposed) == (value(before) if before else None):
            if before is None:
                return "review_field_not_changed"
            content = {key: before[key] for key in ("id", "type", "text", "attributes", "artifacts")}
            content["scope"] = before["scope"]["ref"] if before["scope"] else None
            old_refs, new_refs = {ref["ref"] for ref in before["refs"]}, set(proposed["refs"])
            if ({key: item for key, item in proposed.items() if key != "refs"} != content
                    or source not in new_refs - old_refs or not old_refs.issubset(new_refs)):
                return "review_field_not_changed"
        if not actual or value(actual) != value(proposed) or source not in [ref["ref"] for ref in actual["refs"]]:
            return "review_current_field_unverified"
    elif field["kind"] == "state":
        block_id = field["block_id"]
        blocks = action["params"].get("payload", {}).get("blocks", {})
        key = "artifacts" if block_id == "materials" else "text"
        if action["action_type"] != "world_refresh_state" or block_id not in blocks or key not in blocks[block_id]:
            return "review_field_mismatch"
        current=read()
        actual = _state(current, block_id)
        if not actual or actual[key] != blocks[block_id][key] or source not in [ref["ref"] for ref in actual["refs"]]:
            return "review_current_field_unverified"
    else:
        if action["action_type"] != "world_relate" or action["params"]["field"] != "depends_on":
            return "review_field_mismatch"
        current=read()
        actual = next(item["value"] or [] for item in current["business"]["relations"] if item["field"] == "depends_on")
        if [ref["ref"] for ref in actual] != action["params"]["refs"]:
            return "review_current_field_unverified"
    return None


def review_verification(conn, ctx, reference, row, active_sources,reader=None, *, direct_request_digest=None):
    try:
        reason = _review_reason(conn, ctx, reference, row, active_sources,reader,
            direct_request_digest=direct_request_digest)
    except GovernedError:
        reason = "review_read_unavailable"
    return {"status": "current_source_verification_incomplete" if reason else "verified",
            "reason": reason, "message": _MESSAGES[reason] if reason else "准确目标、字段及当前更正依据已由真实请求和读回核验。"}
