"""Bind one recorded new-component mapping without exposing personal source metadata."""
from . import canon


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
