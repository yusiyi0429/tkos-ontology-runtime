"""Trace recorded source changes without undoing or approving business actions."""
from . import canon, db, readers, world_v03_readers
from .errors import GovernedError
from . import world_app_requests as work_items
from . import world_app_sources_store as sources
from .world_app_sources_guards import require_source_person


def evidence_status(event):
    return "revoked" if event["withdrawn_by"] else "superseded" if event["corrected_by"] else "active"


def _event(conn, ctx, event_id):
    rows = world_v03_readers.event_rows(conn, ctx, "e.event_id=%s::uuid", [event_id], about=None)
    events = world_v03_readers.event_views(conn, ctx, rows)
    if not events:
        raise GovernedError("NOT_FOUND", "The source event is not readable in this company.", status=404)
    return events[0]


def _changes(conn, ctx, original):
    pending = [*original["corrected_by"], *original["withdrawn_by"]]
    seen, changed = set(), []
    while pending:
        event_id = pending.pop(0)
        if event_id in seen:
            continue
        seen.add(event_id)
        event = _event(conn, ctx, event_id)
        changed.append({"event_ref": f"event:{event_id}", "supersedes_event_ref": f"event:{event['supersedes_event_id']}",
            "category": event["category"], "outcome": event["outcome"], "occurred_at": event["occurred_at"],
            "recorded_at": event["recorded_at"], "corrected_by": event["corrected_by"], "withdrawn_by": event["withdrawn_by"]})
        pending.extend([*event["corrected_by"], *event["withdrawn_by"]])
    return sorted(changed, key=lambda row: (row["recorded_at"], row["event_ref"]))


def _related(conn, ctx, current):
    if not current["source_event_id"]:
        return [current] if current["payload"].get("task_request") else []
    return conn.execute("""WITH latest AS (
        SELECT DISTINCT ON (import_id) * FROM gov_world_app_source_imports
        WHERE scope_id=%s AND principal_id=%s ORDER BY import_id,version DESC
    ) SELECT * FROM latest WHERE source_event_id=%s AND source_version=%s AND source_hash=%s
        AND payload->'source'->>'adapter'=%s AND payload->'source'->>'source_id'=%s
        AND payload->'item'->>'field_key'=%s AND payload->>'task_request' IS NOT NULL
        ORDER BY import_id""", (ctx.scope_id, ctx.principal_id, current["source_event_id"], current["source_version"],
        current["source_hash"], current["payload"]["source"]["adapter"], current["payload"]["source"]["source_id"],
        current["payload"]["item"]["field_key"])).fetchall()


def _describe(conn, ctx, current):
    payload = current["payload"]
    item = payload.get("item") or {}
    original = _event(conn, ctx, str(current["source_event_id"])) if current["source_event_id"] else None
    changes = _changes(conn, ctx, original) if original else []
    status = evidence_status(original) if original else "unrecorded"
    unresolved = sources.other_material_version(conn, ctx, current, include_unresolved=True)
    if not changes and unresolved:
        status = "lineage_unverified"
    request = payload.get("task_request")
    command = request["command"] if request else None
    action_key = command["action"]["idempotency_key"] if command else None
    receipt = conn.execute("""SELECT receipt_id FROM gov_action_receipts
        WHERE scope_id=%s AND principal_id=%s AND idempotency_key=%s""",
        (ctx.scope_id, ctx.principal_id, action_key)).fetchone() if action_key else None
    selected = sources.selection(conn, ctx, current["selection_id"])
    mapping = payload.get("mapping", {})
    position = dict(mapping.get("field", {}).get("target", {}))
    if mapping.get("change", {}).get("component_id"):
        position["component_id"] = mapping["change"]["component_id"]
    identity = {"binding": {"scope_id": ctx.scope_id, "principal_id": ctx.principal_id},
        "import_id": str(current["import_id"]), "source_event_ref": f"event:{current['source_event_id']}" if original else None,
        "source_item_id": current["source_item_id"], "source_version": current["source_version"],
        "source": payload["source"], "source_hash": current["source_hash"],
        "selection_id": str(current["selection_id"]), "selection_version": current["selection_version"],
        "field_key": item.get("field_key"), "target_ref": item.get("target_ref"),
        "request": {"digest": request["digest"], "action_key": action_key,
                    "approval_digest": command["approval_digest"], "baseline": command["baseline"]} if request else None,
        "changes": changes,
        "related_requests": [{"import_id": str(row["import_id"]), "field_key": row["payload"]["item"]["field_key"],
            "source_version": row["source_version"], "request_digest": row["payload"]["task_request"]["digest"],
            "action_key": row["payload"]["task_request"]["command"]["action"]["idempotency_key"],
            "work_item_id": row["payload"].get("work_item", {}).get("item_id")} for row in _related(conn, ctx, current)],
        "unresolved_import": {"import_id": str(unresolved["import_id"]), "source_version": unresolved["source_version"],
                              "source_hash": unresolved["source_hash"]} if unresolved else None}
    digest = canon.digest(identity)
    reconciled = payload.get("source_reconciliation")
    group = payload.get("source_change_group")
    review_ref = group["review_work_item"] if group else reconciled["result"]["review_work_item"] if reconciled else None
    review = work_items.get(conn, ctx, review_ref["item_id"]) if review_ref else None
    grouped = group and group["change_event_refs"] == [row["event_ref"] for row in changes] and (
        group["request_digests"] == [row["request_digest"] for row in identity["related_requests"]]
        and group["unresolved_import"] == identity["unresolved_import"])
    return {**identity, "import_version": current["version"], "source_status": status, "change_digest": digest,
        "lineage_status": "unverified" if unresolved else "recorded_change" if changes else "unchanged",
        "source_authorization_current": selected["status"] == "active" and selected["version"] == current["selection_version"],
        "position": position,
        "known_task_receipt": readers.action_receipt(conn, ctx, str(receipt["receipt_id"]))["receipt"] if receipt else None,
        "handler": {"role": "current_person", "principal_id": ctx.principal_id},
        "required_authority": payload.get("required_authority"),
        "pending": payload.get("pending"),
        "review_work_item": {"item_id": str(review["item_id"]), "version": review["version"], "status": review["status"]} if review else None,
        "reconciliation": reconciled and reconciled["result"],
        "reconcile_request": {"expected_version": current["version"], "change_digest": digest} if (
            status in {"superseded", "revoked", "lineage_unverified"}
            and not grouped and (not reconciled or reconciled["request"]["change_digest"] != digest)) else None}


def source_impact(import_id, token):
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx)
        impact = db.jsonable(_describe(conn, ctx, sources.imported(conn, ctx, import_id)))
    # Reuse the exact original submission's read-only verification after closing this transaction.
    from .world_app_sources_engine import source_result

    result = source_result(import_id, token)
    impact["historical_result"] = result["task_verification"]
    impact["observation_status"] = result.get("observation_status")
    current = result.get("current_task")
    if current:
        impact["current_baseline"] = current["baseline"]
        impact["current_quality"] = current["quality"]
        impact["current_sources"] = current["freshness"]
    return impact


def reconcile_source(import_id, body, token):
    from .world_app_sources_engine import source_result

    historical = source_result(import_id, token)["task_verification"]
    proposed = body.model_dump(mode="json")
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        current = sources.imported(conn, ctx, import_id)
        saved = conn.execute("""SELECT payload->'source_reconciliation' AS reconciliation
            FROM gov_world_app_source_imports WHERE scope_id=%s AND principal_id=%s AND import_id=%s
              AND payload->'source_reconciliation'->'request'->>'expected_version'=%s
            ORDER BY version LIMIT 1""", (ctx.scope_id, ctx.principal_id, import_id, str(body.expected_version))).fetchone()
        if saved:
            previous = saved["reconciliation"]
            if previous["request"] != proposed:
                raise GovernedError("IDEMPOTENCY_CONFLICT", "The original source reconciliation key identifies another exact request.", status=409)
            return db.jsonable(previous["result"])
        if current["version"] != body.expected_version:
            raise GovernedError("VERSION_CONFLICT", "Read the current source impact before reconciling it.", status=409)
        impact = _describe(conn, ctx, current)
        if impact["change_digest"] != body.change_digest:
            raise GovernedError("SOURCE_CHANGE_CONFLICT", "The recorded source lineage changed after impact review.", status=409)
        if impact["source_status"] not in {"superseded", "revoked", "lineage_unverified"}:
            raise GovernedError("INVALID_STATE", "No recorded source change or unresolved version needs reconciliation.", status=409)
        context = {key: impact[key] for key in ("source_event_ref", "source_item_id", "source_version", "field_key", "target_ref",
                                              "request", "related_requests", "changes", "unresolved_import", "handler", "required_authority")}
        context["source_import_id"] = import_id
        reason = ("已登记来源更正，核对准确字段及当前依据；保留原业务回执，不自动回滚。" if impact["changes"] else
                  "来源版本关系尚无已登记更正链，先核对来源先后关系，不据此撤回正式决定。")
        review = work_items.create(conn, ctx, f"source-change:{import_id}:{body.change_digest}", "来源变化待复核", {
            "pending": {"summary": f"{reason} 字段：{impact['field_key']}；处理人：{ctx.principal_id}",
                        "reason": "semantic_conflict", "source_ref": f"source-import:{import_id}", "target_ref": impact["target_ref"]},
            "request": None, "source_change": context}, "pending")
        verified = (historical or {}).get("recorded") and (historical or {}).get("receipt", {}).get("receipt_id") == (
            impact["known_task_receipt"] or {}).get("receipt_id")
        if impact["known_task_receipt"]:
            effect = "review_recorded_action" if verified else "review_unverified_receipt"
        else:
            effect = "stopped_unexecuted_request" if impact["request"] else "source_review_pending"
        result = {"effect": effect, "source_status": impact["source_status"], "change_digest": body.change_digest,
            "review_work_item": {"item_id": str(review["item_id"]), "version": review["version"], "status": review["status"]},
            "historical_task_receipt": impact["known_task_receipt"]}
        related = _related(conn, ctx, current)
        if not any(row["import_id"] == current["import_id"] for row in related):
            related.append(current)
        group = {"change_event_refs": [row["event_ref"] for row in impact["changes"]],
            "request_digests": [row["request_digest"] for row in impact["related_requests"]],
            "unresolved_import": impact["unresolved_import"], "review_work_item": result["review_work_item"]}
        for row in related:
            request = row["payload"].get("task_request")
            known = conn.execute("""SELECT receipt_id FROM gov_action_receipts
                WHERE scope_id=%s AND principal_id=%s AND idempotency_key=%s""", (ctx.scope_id, ctx.principal_id,
                request["command"]["action"]["idempotency_key"])).fetchone() if request else None
            old_work = row["payload"].get("work_item")
            if old_work and not known:
                saved = work_items.get(conn, ctx, old_work["item_id"])
                held = saved["payload"].get("request")
                if held and held["digest"] == request["digest"] and saved["status"] in {"prepared", "confirmed", "submitting", "blocked"}:
                    work_items.append(conn, ctx, saved, saved["version"], "stale", {
                        **saved["payload"], "source_change": context, "approval_status": "historical_source_changed"})
            payload = {**row["payload"], "source_change_group": group,
                "source_status": "version_unresolved" if impact["source_status"] == "lineage_unverified" else impact["source_status"]}
            if row["import_id"] == current["import_id"]:
                payload["source_reconciliation"] = {"request": proposed, "result": result}
            sources.advance_import(conn, ctx, row, row["status"], payload)
        return db.jsonable(result)
