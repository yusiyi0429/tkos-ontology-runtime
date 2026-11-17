"""Exact application execution observations; business hashes and receipts remain unchanged."""
from datetime import datetime, timezone

import psycopg
from . import canon, db, world_app_sources_store as sources, world_app_requests as work_items
from .errors import GovernedError
from .world_app_common import authorize_binding
from .world_app_sources_guards import require_source_person


def _previous(conn, ctx, import_id, execution_hash):
    row = conn.execute("""SELECT payload->'execution_timing' AS timing FROM gov_world_app_source_imports
        WHERE scope_id=%s AND principal_id=%s AND import_id=%s
          AND payload->'execution_timing'->>'execution_hash'=%s ORDER BY version DESC LIMIT 1""",
        (ctx.scope_id, ctx.principal_id, import_id, execution_hash)).fetchone()
    return row["timing"] if row else None


def execution_proof(conn, ctx, action_key, request_digest, receipt):
    if not action_key or not request_digest or receipt is None:
        return None
    return conn.execute("""SELECT payload->'execution_timing'->>'receipt_id' AS receipt_id,
            payload->'execution_timing'->>'readback_at' AS readback_at
        FROM gov_world_app_source_imports WHERE scope_id=%s AND principal_id=%s
          AND payload->'execution_timing'->>'action_key'=%s
          AND payload->'execution_timing'->>'request_digest'=%s
          AND payload->'execution_timing'->>'execution_hash'=%s
          AND payload->'execution_timing'->>'receipt_id'=%s
          AND payload->'execution_timing'->>'readback_at' IS NOT NULL
          AND payload->'execution_timing'->>'readback' IN ('verified','verified_but_superseded')
        ORDER BY recorded_at,version LIMIT 1""",
        (ctx.scope_id, ctx.principal_id, action_key, request_digest, receipt["request_hash"], str(receipt["receipt_id"]))).fetchone()


def _linked_roots(conn, ctx, request):
    saved = conn.execute("""WITH latest AS (
        SELECT DISTINCT ON (item_id) * FROM gov_world_app_work_items
        WHERE scope_id=%s AND principal_id=%s ORDER BY item_id,version DESC
    ) SELECT * FROM latest WHERE payload->'request'->>'digest'=%s ORDER BY item_id""",
        (ctx.scope_id, ctx.principal_id, request.digest)).fetchall()
    for work in saved:
        if work["payload"].get("request") != request.model_dump(mode="json"):
            continue
        initial = work_items.get(conn, ctx, work["item_id"], version=1)
        context = initial["payload"].get("source_change")
        roots = conn.execute("""SELECT DISTINCT import_id FROM gov_world_app_source_imports
            WHERE scope_id=%s AND principal_id=%s AND (
              payload->'work_item'->>'item_id'=%s OR payload->'source_change_group'->'review_work_item'->>'item_id'=%s
              OR payload->'source_reconciliation'->'result'->'review_work_item'->>'item_id'=%s)
            ORDER BY import_id""", (ctx.scope_id, ctx.principal_id, str(work["item_id"]), str(work["item_id"]), str(work["item_id"]))).fetchall()
        allowed = {context["source_import_id"], *(entry["import_id"] for entry in context["related_requests"])} if context else None
        rows = [sources.imported(conn, ctx, row["import_id"]) for row in roots if allowed is None or str(row["import_id"]) in allowed]
        if rows:
            return rows, str(work["item_id"])
    return [], None


def note_submission(request, confirmation, command, token, *, saved_work_item=False):
    from . import task_writeback_engine as writeback

    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        authorize_binding(ctx, request.binding)
        row = conn.execute("""SELECT import_id FROM gov_world_app_source_imports
            WHERE scope_id=%s AND principal_id=%s AND managed_action_key=%s
            ORDER BY recorded_at DESC,version DESC LIMIT 1""",
            (ctx.scope_id, ctx.principal_id, request.command.action.idempotency_key)).fetchone()
        roots = [sources.imported(conn, ctx, row["import_id"])] if row else []
        work_item_id = None
        if not roots and not saved_work_item:
            roots, work_item_id = _linked_roots(conn, ctx, request)
        if not roots:
            return None
        if row and roots[0]["payload"]["task_request"] != request.model_dump(mode="json"):
            # Evidence cannot associate another envelope with the original request or become a new business gate.
            return None
        action = writeback._bound_action(command)
        if action.action_type == "world_refresh_state":
            action = writeback._state_action(conn, ctx, command.baseline, action)
        execution_hash = canon.digest(action.model_dump(mode="json", exclude_none=True))
        previous = _previous(conn, ctx, roots[0]["import_id"], execution_hash)
        if previous:
            return {"import_ids": [str(root["import_id"]) for root in roots], "timing": previous}
        timing = {"request_digest": request.digest, "action_key": action.idempotency_key, "execution_hash": execution_hash,
            "confirmation": confirmation.model_dump(mode="json"), "confirmation_basis": "reported_current_dialogue",
            "submission_started_at": datetime.now(timezone.utc).isoformat()}
        if work_item_id:
            timing["work_item_id"] = work_item_id
        for current in roots:
            sources.advance_import(conn, ctx, current, current["status"], {**current["payload"], "execution_timing": timing})
        return {"import_ids": [str(root["import_id"]) for root in roots], "timing": timing}


def note_outcome(observation, token, *, result=None, error=None):
    if observation is None:
        return
    try:
        with db.transaction(token) as (conn, ctx):
            require_source_person(conn, ctx, write=True)
            current = sources.imported(conn, ctx, observation["import_ids"][0])
            timing = dict(_previous(conn, ctx, current["import_id"], observation["timing"]["execution_hash"]))
            if result:
                receipt = result["receipt"]
                timing.setdefault("receipt_id", receipt["receipt_id"])
                timing.setdefault("submitted_at", receipt["recorded_at"])
                checked_at = result.get("readback_checked_at")
                if result["readback"] in {"verified", "verified_but_superseded"} and checked_at:
                    if not timing.get("readback_at") or datetime.fromisoformat(checked_at) < datetime.fromisoformat(timing["readback_at"]):
                        timing.update(readback_at=checked_at, readback=result["readback"])
                elif not timing.get("readback_at"):
                    error = GovernedError("READBACK_UNAVAILABLE" if result["readback"] == "unavailable" else "READBACK_MISMATCH",
                        "原动作已提交，独立字段读回尚未核验；需维护方恢复读取并核对原回执，不重造业务动作。")
            if error and not timing.get("blocked_at"):
                timing["blocked_at"] = datetime.now(timezone.utc).isoformat()
                timing["blocked"] = {"code": error.code, "message": error.message,
                    "handler": {"role": "component_maintainer"} if error.code.startswith("READBACK_") else
                               {"role": "current_person", "principal_id": ctx.principal_id}}
            for import_id in observation["import_ids"]:
                current = sources.imported(conn, ctx, import_id)
                if current["payload"].get("execution_timing") != timing:
                    sources.advance_import(conn, ctx, current, current["status"], {**current["payload"], "execution_timing": timing})
    except (GovernedError, psycopg.Error):
        # Losing operational evidence cannot turn a committed business action into a failed submission.
        return
