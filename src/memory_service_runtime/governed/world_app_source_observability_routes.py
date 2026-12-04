"""Current coverage and immutable phase evidence on the person's read-only application surface."""
from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from . import db, list_query, world_app_sources_store as sources, world_app_requests as work_items
from .errors import GovernedError
from .routes import bearer
from .world_app_source_observability import import_timing
from .world_app_source_observability_models import SourceObservationPage, SourceTimingPage
from .world_app_source_runs_routes import source_run_status
from .world_app_sources_guards import require_source_person
from .world_v03_models import parse_ref


router = APIRouter(prefix="/v1/world-app/source-observations", tags=["world-app-source-observations-0.1"])


def _cursor(cursor, endpoint, ctx, filters):
    key = list_query.decode_cursor(cursor, endpoint, ctx, filters)
    if key is None:
        return None
    if len(key) != 1:
        raise GovernedError("INVALID_REQUEST", "The source observation cursor is invalid.", status=422)
    return list_query.key_uuid(key[0])


@router.get("", response_model=SourceObservationPage, response_model_exclude_unset=True)
def source_observability(request: Request, token: Annotated[str, Depends(bearer)],
                         selection_id: UUID | None = None, limit: Annotated[int, Query(ge=1, le=50)] = 10,
                         cursor: str | None = None):
    list_query.strict_query(request.query_params, {"selection_id", "limit", "cursor"})
    filters = {"selection_id": str(selection_id) if selection_id else None}
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx)
        if selection_id:
            sources.selection(conn, ctx, str(selection_id))
        key = _cursor(cursor, "source_observability", ctx, filters)
        rows = conn.execute("""WITH latest AS (
            SELECT DISTINCT ON (selection_id) * FROM gov_world_app_source_selections
            WHERE scope_id=%s AND principal_id=%s ORDER BY selection_id,version DESC
        ) SELECT * FROM latest WHERE (%s::uuid IS NULL OR selection_id=%s::uuid)
          AND (%s::uuid IS NULL OR selection_id>%s::uuid) ORDER BY selection_id LIMIT %s""",
            (ctx.scope_id, ctx.principal_id, selection_id, selection_id, key, key, limit + 1)).fetchall()
        more, rows = len(rows) > limit, rows[:limit]
        items = []
        for row in rows:
            status = source_run_status(conn, ctx, row)
            latest = status["latest_observation"]
            unresolved = status["business"]["unresolved"]
            recovery = ("authorization_stopped" if row["status"] != "active" else
                        "requires_attention" if unresolved or (latest and (latest["coverage_status"] != "ready" or latest["delivery_status"] != "accepted"))
                        else "unknown" if latest is None
                        else "last_observation_complete")
            recent = conn.execute("""SELECT DISTINCT ON (import_id) import_id,source_item_id,created_at
                FROM gov_world_app_source_imports WHERE scope_id=%s AND principal_id=%s AND selection_id=%s
                ORDER BY import_id,version DESC LIMIT 20""", (ctx.scope_id, ctx.principal_id, row["selection_id"])).fetchall()
            items.append({"selection_id": str(row["selection_id"]), "source": row["payload"]["choice"]["source"],
                **status, "sync_observed_through": latest["observed_at"] if latest else None,
                "recovery": recovery,
                "pending_confirmation": [item for item in unresolved if item["next_step"] in {
                    "review_exact_request", "submit_confirmed_request", "review_changed_request", "review_source_change"}],
                "timing_imports": [{"import_id": str(item["import_id"]), "source_item_id": item["source_item_id"]} for item in recent]})
        return db.jsonable({"items": items, "next_cursor": list_query.encode_cursor(
            "source_observability", ctx, filters, [str(rows[-1]["selection_id"])]) if more and rows else None,
            "scope_note": "只列本人当前公司的已保存来源；未接通、未观察及电脑离线均不能解释为没有工作。"})


def _current_observation(current, result):
    task = result.get("current_task")
    mapping = current["payload"].get("mapping", {})
    target = mapping.get("field", {}).get("target", {})
    path = None
    if target.get("kind") == "state":
        path = f"state/{target['block_id']}"
    elif target.get("kind") == "component":
        component = mapping.get("change", {}).get("component_id") or target.get("component_id")
        path = f"{target['block_id']}/{component}"
    evidence = next((item for item in task["freshness"] if item["path"] == path), None) if task else None
    snapshot = task["task"]["records"]["latest_state"] if task else None
    proof = result["task_verification"] or {}
    exact = proof.get("readback") == "verified" and result["source_evidence_status"] == "active"
    return {"observed_at": datetime.now(timezone.utc).isoformat(), "observation_status": result.get("observation_status"),
        "source_authorization_current": result["source_authorization_current"],
        "source_evidence_status": result["source_evidence_status"], "readback": proof.get("readback"),
        "business_state": proof.get("business_state"), "verification_error": result.get("verification_error"),
        "field_fact_as_of": {"at": (current["payload"].get("item") or {}).get("occurred_at") if exact else None,
            "basis": "verified_current_field_original_source" if exact else "unknown"},
        "container_sources_as_of": evidence["latest_source_at"] if evidence else None,
        "container_source_granularity": "component" if target.get("kind") == "component" else target.get("kind"),
        "snapshot_as_of": snapshot["as_of"] if snapshot else None,
        "field_sources": evidence["sources"] if evidence else [],
        "meaning": "当前核验与原动作首次阶段分开；组件来源时点不证明其中每个属性都在该时刻改变。"}


def _linked_decisions(conn, ctx, current, now):
    history = conn.execute("""SELECT payload FROM gov_world_app_source_imports
        WHERE scope_id=%s AND principal_id=%s AND import_id=%s ORDER BY version""",
        (ctx.scope_id, ctx.principal_id, current["import_id"])).fetchall()
    references = set()
    for row in history:
        payload = row["payload"]
        for reference in (payload.get("work_item"), (payload.get("source_change_group") or {}).get("review_work_item"),
                          ((payload.get("source_reconciliation") or {}).get("result") or {}).get("review_work_item")):
            if reference:
                references.add(reference["item_id"])
    original_digest = (current["payload"].get("task_request") or {}).get("digest")
    linked = []
    for item_id in sorted(references):
        initial = work_items.get(conn, ctx, item_id, version=1)
        context = initial["payload"].get("source_change")
        if context and str(current["import_id"]) not in {context["source_import_id"], *(item["import_id"] for item in context["related_requests"])}:
            continue
        rows = conn.execute("""SELECT * FROM gov_world_app_work_items
            WHERE scope_id=%s AND principal_id=%s AND item_id=%s ORDER BY version""",
            (ctx.scope_id, ctx.principal_id, item_id)).fetchall()
        seen = {original_digest}
        for row in rows:
            request = row["payload"].get("request")
            if not request or request["interface_version"] != "world-app/0.1" or request["digest"] in seen:
                continue
            seen.add(request["digest"])
            timing = import_timing(conn, ctx, current, now, work_item=row)
            from .world_app_sources_engine import _event
            try:
                event = _event(conn, ctx, request["command"]["source"]["event_ref"].removeprefix("event:"))
                timing["reported_fact_at"] = event["occurred_at"]
            except GovernedError as exc:
                if exc.code != "NOT_FOUND":
                    raise
            latest = rows[-1]
            timing["work_item_status"] = latest["status"]
            timing["request_is_current"] = (latest["payload"].get("request") or {}).get("digest") == request["digest"]
            linked.append(timing)
    return linked


def _linked_current(timing, token):
    from . import task_writeback_engine as writeback
    from .world_app_tasks import TaskSubmission, TaskVerification, verify_task

    request = timing.pop("_request")
    submission = timing.pop("_verification_submission")
    try:
        proof = verify_task(TaskVerification(submission=TaskSubmission.model_validate(submission)), token) if submission else {}
        task = writeback.task_read(UUID(parse_ref(request["command"]["baseline"]["subject_ref"])["object_id"]), token)
        return {"observed_at": datetime.now(timezone.utc).isoformat(), "readback": proof.get("readback"),
            "business_state": proof.get("business_state"), "source_status": proof.get("source_status", "unknown"),
            "field_fact_as_of": timing["reported_fact_at"] if proof.get("readback") == "verified" and proof.get("source_status") == "active" else None,
            "current_baseline": task["baseline"],
            "meaning": "关联的新请求沿自己的来源、权限和版本核验；旧Source选择不为它授予业务决定权。"}
    except GovernedError as exc:
        return {"readback": None, "verification_error": {"code": exc.code, "message": "当前请求字段或依据无法核验。"}}


@router.get("/imports", response_model=SourceTimingPage, response_model_exclude_unset=True)
def source_timings(request: Request, token: Annotated[str, Depends(bearer)],
                    selection_id: UUID | None = None, import_id: UUID | None = None,
                    limit: Annotated[int, Query(ge=1, le=50)] = 10, cursor: str | None = None):
    from .world_app_sources_engine import source_result

    list_query.strict_query(request.query_params, {"selection_id", "import_id", "limit", "cursor"})
    filters = {"selection_id": str(selection_id) if selection_id else None, "import_id": str(import_id) if import_id else None}
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx)
        if selection_id:
            sources.selection(conn, ctx, str(selection_id))
        if import_id:
            sources.imported(conn, ctx, str(import_id))
        key = _cursor(cursor, "source_timings", ctx, filters)
        rows = conn.execute("""WITH latest AS (
            SELECT DISTINCT ON (import_id) * FROM gov_world_app_source_imports
            WHERE scope_id=%s AND principal_id=%s ORDER BY import_id,version DESC
        ) SELECT * FROM latest WHERE (%s::uuid IS NULL OR selection_id=%s::uuid)
          AND (%s::uuid IS NULL OR import_id=%s::uuid) AND (%s::uuid IS NULL OR import_id>%s::uuid)
          ORDER BY import_id LIMIT %s""", (ctx.scope_id, ctx.principal_id, selection_id, selection_id,
            import_id, import_id, key, key, limit + 1)).fetchall()
        more, rows = len(rows) > limit, rows[:limit]
        now = datetime.now(timezone.utc)
        items = [import_timing(conn, ctx, row, now) for row in rows]
        for row, item in zip(rows, items):
            item["related_requests"] = _linked_decisions(conn, ctx, row, now)
        next_cursor = list_query.encode_cursor("source_timings", ctx, filters, [str(rows[-1]["import_id"])]) if more and rows else None
    for row, item in zip(rows, items):
        item.pop("_request")
        item.pop("_verification_submission")
        item["current"] = _current_observation(row, source_result(str(row["import_id"]), token))
        for linked in item["related_requests"]:
            linked["current"] = _linked_current(linked, token)
    counts = {}
    for name in ("placement_or_actionable_pending", "confirmation_to_readback_or_blocked"):
        counts[name] = {status: sum(item["pilot"][name]["status"] == status for item in items)
                        for status in ("success", "blocked", "overdue", "unmeasured", "pending", "not_required")}
    return db.jsonable({"items": items, "next_cursor": next_cursor, "evaluated_at": now,
        "counts": counts, "counts_basis": "returned_page_original_imports_only_linked_requests_listed_separately", "production_sla": False,
        "measurement_note": "受阻和成功分开计数；未测不是失败率的零值，只有已收到或空原因待办不算达标。"})
