"""Personal operational run receipts, separate from business events and snapshots."""
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request
from psycopg.types.json import Jsonb

from . import canon, db, readers, workbench, world_app_requests as work_items
from .errors import GovernedError
from .routes import bearer
from .world_app_source_runs_models import SourceRun
from .world_app_sources_guards import assert_selection_current, require_source_person
from .world_app_source_reviews import review_verification
from . import world_app_sources_store as sources


router = APIRouter(prefix="/v1/world-app/sources", tags=["world-app-source-runs-0.1"])
_ENDPOINT = "world_app_source_runs"


def _handler(code, principal_id):
    personal = {"source_authorization_changed", "source_location_changed", "device_reselection_required",
                "progress_selection_mismatch", "report_time_unknown", "future_report_time", "no_matching_files",
                "symlink_not_selected", "previous_file_missing"}
    return {"role": "current_person", "principal_id": principal_id} if code in personal else {"role": "component_maintainer"}


def _view(row):
    payload = row["payload"]
    explained = {"coverage_handler": None if payload["coverage_status"] == "ready" else _handler(payload["coverage_code"], row["principal_id"]),
        "issues": [{**issue, "handler": _handler(issue["code"], row["principal_id"])} for issue in payload["issues"]],
        "pending": [{**item, "handler": {"role": "current_person", "principal_id": row["principal_id"]}} for item in payload["pending"]]}
    return db.jsonable({"run_id": row["run_id"], "selection_id": row["selection_id"],
        "binding": {"scope_id": row["scope_id"], "principal_id": row["principal_id"]},
        "recorded_at": row["recorded_at"], "meaning": "reported_operational_observation", **payload, **explained})


def _saved_work(conn, ctx, reference, action_key=None, request_digest=None):
    saved = work_items.get(conn, ctx, reference["item_id"])
    payload = saved["payload"]
    proof = payload.get("result") or payload.get("verification") or {}
    receipt = conn.execute("""SELECT receipt_id FROM gov_action_receipts
        WHERE scope_id=%s AND principal_id=%s AND
          ((%s::text IS NOT NULL AND idempotency_key=%s) OR (%s::text IS NULL AND receipt_id=%s::uuid))""",
        (ctx.scope_id, ctx.principal_id, action_key, action_key, action_key, proof.get("receipt", {}).get("receipt_id"))).fetchone()
    known = readers.action_receipt(conn, ctx, str(receipt["receipt_id"]))["receipt"] if receipt else None
    same_request = request_digest is None or (payload.get("request") or {}).get("digest") == request_digest
    completed = same_request and saved["status"] == "completed" and known is not None and (
        proof.get("readback") in {"verified", "verified_but_superseded"}
        and proof.get("receipt", {}).get("receipt_id") == known["receipt_id"])
    next_step = ("review_work_item_replacement" if not same_request else
                 "verify_original_result" if known or saved["status"] in {"submitting", "committed_unverified", "completed"} else
                 {"rejected": "respect_rejection", "stale": "review_changed_request", "confirmed": "submit_confirmed_request",
                  "prepared": "review_exact_request", "blocked": "resolve_blocked_request"}.get(saved["status"], "resolve_reported_pending"))
    return {"work_item": {"item_id": str(saved["item_id"]), "version": saved["version"], "status": saved["status"]},
        "completed": completed, "pending": payload.get("pending"), "next_step": next_step,
        "last_error_code": (payload.get("last_error") or {}).get("code"),
        "known_task_receipt_id": known["receipt_id"] if known else None,
        "business_status": "completed" if completed else "committed_unverified" if known else "not_recorded"}


def _source_review(conn, ctx, row):
    from .world_app_sources_engine import _event

    group = row["source_change_group"] or {}
    reference = group.get("review_work_item") or (row["source_reconciliation"] or {}).get("review_work_item")
    review = _saved_work(conn, ctx, reference) if reference else None
    changes, active_sources, pending = set(), set(), [str(row["source_event_id"])] if row["source_event_id"] else []
    while pending:
        event = _event(conn, ctx, pending.pop())
        if event["event_id"] in changes and not event["corrected_by"] and not event["withdrawn_by"]:
            active_sources.add(f"event:{event['event_id']}")
        for changed in [*event["corrected_by"], *event["withdrawn_by"]]:
            if changed not in changes:
                changes.add(changed)
                pending.append(changed)
    if review and review["completed"]:
        review["source_verification"] = review_verification(conn, ctx, reference, row, active_sources)
        review["completed"] = review["source_verification"]["status"] == "verified"
    changed_again = {f"event:{event_id}" for event_id in changes} != set(group.get("change_event_refs", []))
    required = bool(changes or reference) and (review is None or not review["completed"] or changed_again)
    return required, review, sorted(f"event:{event_id}" for event_id in changes)


def _unresolved(conn, ctx, selection_id):
    candidates = conn.execute("""WITH latest AS (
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
            work = _saved_work(conn, ctx, row["work_item"], row["managed_action_key"], row["request_digest"])
            completed = work.pop("completed")
            row.update(work)
        review_required, review, changes = _source_review(conn, ctx, row)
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
            "affected_field", "affected_component_id"}})
        if len(rows) == 101:
            break
    return {"meaning": "received_is_not_business_success", "unresolved": rows[:100], "more_unresolved": len(rows) > 100}


@router.post("/{selection_id}/runs")
def report_run(selection_id: UUID, body: SourceRun, token: Annotated[str, Depends(bearer)]):
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        payload = body.model_dump(mode="json")
        fingerprint = canon.digest({"selection_id": str(selection_id), "report": payload})
        previous = conn.execute("""SELECT * FROM gov_world_app_source_runs
            WHERE scope_id=%s AND principal_id=%s AND request_key=%s""",
            (ctx.scope_id, ctx.principal_id, body.request_key)).fetchone()
        if previous:
            if previous["report_hash"] != fingerprint:
                raise GovernedError("IDEMPOTENCY_CONFLICT", "Replay the original source run report, not a new observation.")
            return {"run": _view(previous)}
        assert_selection_current(conn, ctx, str(selection_id), body.selection_version)
        for import_id in body.import_ids:
            imported = sources.imported(conn, ctx, str(import_id))
            if str(imported["selection_id"]) != str(selection_id) or imported["selection_version"] != body.selection_version:
                raise GovernedError("SOURCE_RUN_IMPORT_MISMATCH", "A run can refer only to processing receipts of its selected source version.", status=403)
        if body.trigger == "end_of_day":
            payload["business_check"] = db.jsonable(_unresolved(conn, ctx, str(selection_id)))
        row = conn.execute("""INSERT INTO gov_world_app_source_runs
            (scope_id,principal_id,run_id,selection_id,selection_version,request_key,report_hash,payload)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (ctx.scope_id, ctx.principal_id, str(uuid4()), str(selection_id), body.selection_version,
             body.request_key, fingerprint, Jsonb(payload))).fetchone()
        return {"run": _view(row)}


@router.get("/{selection_id}/runs")
def read_runs(selection_id: UUID, request: Request, token: Annotated[str, Depends(bearer)],
              limit: Annotated[int, Query(ge=1, le=100)] = 50, cursor: str | None = None):
    workbench.strict_query(request.query_params, {"limit", "cursor"})
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx)
        selected = sources.selection(conn, ctx, str(selection_id))
        filters = {"selection_id": str(selection_id)}
        key = workbench.decode_cursor(cursor, _ENDPOINT, ctx, filters)
        if key is not None:
            if len(key) != 1:
                raise GovernedError("INVALID_REQUEST", "The source run cursor is invalid.", status=422)
            key = workbench._key_uuid(key[0])
        args = (ctx.scope_id, ctx.principal_id, str(selection_id))
        rows = conn.execute("""SELECT * FROM gov_world_app_source_runs
            WHERE scope_id=%s AND principal_id=%s AND selection_id=%s
              AND (%s::uuid IS NULL OR run_id>%s::uuid) ORDER BY run_id LIMIT %s""",
            (*args, key, key, limit + 1)).fetchall()
        more, rows = len(rows) > limit, rows[:limit]
        latest = conn.execute("""SELECT * FROM gov_world_app_source_runs
            WHERE scope_id=%s AND principal_id=%s AND selection_id=%s ORDER BY recorded_at DESC,run_id DESC LIMIT 1""", args).fetchone()
        checked = conn.execute("""SELECT payload->>'observed_at' AS checked_at FROM gov_world_app_source_runs
            WHERE scope_id=%s AND principal_id=%s AND selection_id=%s
              AND payload->>'coverage_status'='ready' AND payload->>'delivery_status'='accepted'
            ORDER BY (payload->>'observed_at')::timestamptz DESC LIMIT 1""", args).fetchone()
        return db.jsonable({"items": [_view(row) for row in rows], "next_cursor": workbench.encode_cursor(
            _ENDPOINT, ctx, filters, [str(rows[-1]["run_id"])]) if more and rows else None,
            "selection_status": selected["status"], "selection_version": selected["version"],
            "latest_observation": _view(latest) if latest else None,
            "last_complete_check_at": checked["checked_at"] if checked else None,
            "coverage_currently_observed": False,
            "coverage_note": "回执只描述当时已覆盖内容；没有新观察或电脑离线时不能推断当前来源仍就绪。",
            "business": _unresolved(conn, ctx, str(selection_id))})
