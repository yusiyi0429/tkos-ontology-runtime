"""Current source pending/review proof shared by operational consumers."""
from . import readers, world_app_requests as work_items
from .world_app_source_reviews import review_verification
from .errors import GovernedError
from .world_app_sources_guards import require_source_person
from . import world_app_sources_store as sources
from .world_app_source_timing import execution_proof


def _saved_work(conn, ctx, reference, action_key=None, request_digest=None,reader=None):
    saved = reader.work_item(reference["item_id"]) if reader else work_items.get(conn, ctx, reference["item_id"])
    payload = saved["payload"]
    proof = payload.get("result") or payload.get("verification") or {}
    held = payload.get("request") or {}
    effective_key = action_key or (held.get("command", {}).get("action", {}).get("idempotency_key")
                                  if held.get("interface_version") == "tkos.world-app/0.1" else None)
    effective_digest = request_digest or held.get("digest")
    receipt = None if reader else conn.execute("""SELECT receipt_id,request_hash FROM gov_action_receipts
        WHERE scope_id=%s AND principal_id=%s AND
          ((%s::text IS NOT NULL AND idempotency_key=%s) OR (%s::text IS NULL AND receipt_id=%s::uuid))""",
        (ctx.scope_id, ctx.principal_id, effective_key, effective_key, effective_key, proof.get("receipt", {}).get("receipt_id"))).fetchone()
    known = reader.receipt(action_key=effective_key,receipt_id=proof.get("receipt",{}).get("receipt_id")) if reader else readers.action_receipt(conn, ctx, str(receipt["receipt_id"]))["receipt"] if receipt else None
    same_request = request_digest is None or (payload.get("request") or {}).get("digest") == request_digest
    direct = (reader.execution_proof(effective_key, effective_digest, known) if reader else
              execution_proof(conn, ctx, effective_key, effective_digest, receipt)) if known and same_request else None
    completed = same_request and known is not None and (direct is not None or (saved["status"] == "completed"
        and proof.get("readback") in {"verified", "verified_but_superseded"}
        and proof.get("receipt", {}).get("receipt_id") == known["receipt_id"]))
    next_step = ("review_work_item_replacement" if not same_request else
                 "verify_original_result" if known or saved["status"] in {"submitting", "committed_unverified", "completed"} else
                 {"rejected": "respect_rejection", "stale": "review_changed_request", "confirmed": "submit_confirmed_request",
                  "prepared": "review_exact_request", "blocked": "resolve_blocked_request"}.get(saved["status"], "resolve_reported_pending"))
    return {"work_item": {"item_id": str(saved["item_id"]), "version": saved["version"], "status": saved["status"]},
        "completed": completed, "pending": payload.get("pending"), "next_step": next_step,
        "last_error_code": (payload.get("last_error") or {}).get("code"),
        "known_task_receipt_id": known["receipt_id"] if known else None,
        "_direct_request_digest": effective_digest if direct else None,
        "business_status": "completed" if completed else "committed_unverified" if known else "not_recorded"}


def _source_review(conn, ctx, row,reader=None):
    from .world_app_sources_engine import _event

    group = row["source_change_group"] or {}
    reference = group.get("review_work_item") or (row["source_reconciliation"] or {}).get("review_work_item")
    review = _saved_work(conn, ctx, reference,reader=reader) if reference else None
    changes, active_sources, pending = set(), set(), [str(row["source_event_id"])] if row["source_event_id"] else []
    while pending:
        event = reader.event_links(pending.pop()) if reader else _event(conn, ctx, pending.pop())
        if event["event_id"] in changes and not event["corrected_by"] and not event["withdrawn_by"]:
            active_sources.add(f"event:{event['event_id']}")
        for changed in [*event["corrected_by"], *event["withdrawn_by"]]:
            if changed not in changes:
                changes.add(changed)
                pending.append(changed)
    if review and review["completed"]:
        review["source_verification"] = review_verification(conn, ctx, reference, row, active_sources,reader,
            direct_request_digest=review.get("_direct_request_digest"))
        review["completed"] = review["source_verification"]["status"] == "verified"
    changed_again = {f"event:{event_id}" for event_id in changes} != set(group.get("change_event_refs", []))
    required = bool(changes or reference) and (review is None or not review["completed"] or changed_again)
    return required, review, sorted(f"event:{event_id}" for event_id in changes)


def unresolved(conn, ctx, selection_id,reader=None):
    if ctx is None:
        raise GovernedError("FORBIDDEN")
    if reader:
        reader.validate_scope(ctx,selection_id)
    else:
        require_source_person(conn,ctx)
        sources.selection(conn,ctx,selection_id)
    candidates = reader.imports() if reader else conn.execute("""WITH latest AS (
        SELECT DISTINCT ON (import_id) * FROM gov_world_app_source_imports
        WHERE scope_id=%s AND principal_id=%s AND selection_id=%s ORDER BY import_id,version DESC
    ) SELECT import_id,status,payload->'pending' AS pending,payload->'handler' AS handler,
             payload->'work_item' AS work_item,managed_action_key,source_event_id,
             payload->'task_request'->>'digest' AS request_digest,
             payload->'mapping'->'field'->'target' AS affected_field,
             payload->'mapping'->'change'->>'component_id' AS affected_component_id,
             payload->'item'->>'target_ref' AS target_ref,payload->'item'->>'field_key' AS field_key,
             payload->'source_change_group' AS source_change_group,
             payload->'source_reconciliation'->'result' AS source_reconciliation
        FROM latest WHERE status<>'empty' ORDER BY import_id""",
      (ctx.scope_id, ctx.principal_id, selection_id))
    rows = []
    for row in candidates:
        row["next_step"] = ("review_exact_request" if row["status"] == "task_prepared" else
                            "verify_original_result" if row["status"] == "committed_unverified" else
                            "resolve_reported_pending" if row["pending"] else "resume_original_import")
        if row["handler"] is None:
            row["handler"] = {"role": "component_maintainer"}
        completed = row["status"] == "completed"
        if row["work_item"]:
            work = _saved_work(conn, ctx, row["work_item"], row["managed_action_key"], row["request_digest"],reader)
            completed = work.pop("completed")
            row.update(work)
        review_required, review, changes = _source_review(conn, ctx, row,reader)
        if review_required:
            row.update(next_step="review_source_change", source_review=review and review["work_item"], source_changes=changes,
                source_review_verification=review and review.get("source_verification"),
                handler={"role": "current_person", "principal_id": ctx.principal_id})
        elif review and review["completed"]:
            completed = True
        if completed and not review_required:
            continue
        rows.append({key: value for key, value in row.items() if key not in {
            "managed_action_key", "source_event_id", "request_digest", "source_change_group", "source_reconciliation",
            "affected_field", "affected_component_id", "_direct_request_digest"}})
        if len(rows) == 101:
            break
    return {"meaning": "received_is_not_business_success", "unresolved": rows[:100], "more_unresolved": len(rows) > 100}
