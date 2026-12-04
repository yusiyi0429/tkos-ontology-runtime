"""A human reviews shared service evidence in their own existing personal work item."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from . import canon, db, list_query, service, world_app_requests as work_items, world_v03_readers
from .errors import GovernedError
from .routes import bearer
from .world_app_common import Binding, authorize_binding
from .world_app_tasks import prepare_task
from .world_app_sources_mapping import map_item, source_operation_params
from .world_app_sources_models import source_item_from_event, SourceItem
from . import world_app_personal_routes as personal
from .models import ActionRequest
from .task_writeback_models import GuardedTaskAction, PrepareChange, SnapshotBaseline
from . import task_writeback_engine as task_writeback
from .world_service_candidates_models import PreparedServiceCandidate, ServiceCandidateList


router = APIRouter(prefix="/v1/world-app/service-candidates", tags=["world-service-candidates-0.1"])
_ENDPOINT = "world_service_candidates"


def _personal(ctx):
    authorize_binding(ctx, Binding(scope_id=ctx.scope_id, principal_id=ctx.principal_id))


def _owned(conn, ctx, task):
    if task["business"]["attributes"].get("responsible") == ctx.principal_id:
        return True
    parent = next((row["value"] for row in task["business"]["relations"] if row["field"] == "parent_ref"), None)
    if parent:
        mission = world_v03_readers.read_object(conn, ctx, parent["object_id"])
        return mission["business"]["attributes"].get("responsible") == ctx.principal_id
    return False


def _operation_owner(conn, ctx, target, item):
    responsible = target
    if item.operation.action_type == "world_assign":
        field = "parent_ref" if target["business"]["object_type"] == "Task" else "goal_ref"
        parent = next(row["value"] for row in target["business"]["relations"] if row["field"] == field)
        responsible = world_v03_readers.read_object(conn, ctx, parent["object_id"])
    return any(person["principal_id"] == ctx.principal_id for person in responsible["identity"]["responsible"]["principals"])


def _personal_proposal(target, item, event_ref, source_binding):
    business = target["business"]
    return personal.PreparePersonalAction(action_type=item.operation.action_type,
        target={"object_id": business["object_id"], "revision_id": business["revision_id"], "expected_version": business["object_version"]},
        params=source_operation_params(item, event_ref), reason="Personal operation proposed by recorded meeting evidence"
        f" [world-service-event:{event_ref.removeprefix('event:')}] [world-service-source:{source_binding}]")


def _candidate(conn, ctx, event):
    status = task_writeback._service_source_status(conn, f"event:{event['event_id']}")
    if status is None:
        return None
    try:
        item = source_item_from_event(event)
    except (ValueError, TypeError, KeyError, IndexError):
        return None
    target_id = str(item.target_ref).split("@", 1)[0]
    task = world_v03_readers.read_object(conn, ctx, target_id)
    if task["business"]["object_type"] not in {"Task", "Mission"}:
        return None
    if item.operation is not None:
        if not _operation_owner(conn, ctx, task, item):
            return None
    elif task["business"]["object_type"] != "Task" or not _owned(conn, ctx, task):
        return None
    if item.classification == "fact" and item.field_key in {"state/current_state", "state/progress", "state/blockers", "state/materials"}:
        return None
    mapping = map_item(task, item, incremental=True)
    return {"event_id": event["event_id"], "event_ref": f"event:{event['event_id']}",
        "task_title": task["business"]["title"], "target_ref": item.target_ref,
        "source_version": item.item_version, "classification": item.classification,
        "quote": item.quote, "occurred_at": event["occurred_at"], "field_key": item.field_key, "proposed_value": item.value,
        "source_status": status["status"], "source_binding": status.get("binding_digest"), "handler": status.get("handler") or {
            "role": "current_person", "principal_id": ctx.principal_id},
        "mapping": mapping, "item": item.model_dump(mode="json")}


def _previous(conn, ctx, event_id):
    return conn.execute("""WITH latest AS (
        SELECT DISTINCT ON (item_id) * FROM gov_world_app_work_items
        WHERE scope_id=%s AND principal_id=%s ORDER BY item_id,version DESC
    ) SELECT * FROM latest WHERE payload->'source_candidate'->>'event_id'=%s
      AND status<>'stale' ORDER BY recorded_at DESC LIMIT 1""", (ctx.scope_id, ctx.principal_id, event_id)).fetchone()


@router.get("", response_model=ServiceCandidateList, response_model_exclude_unset=True)
def list_candidates(request: Request, token: Annotated[str, Depends(bearer)],
                    limit: Annotated[int, Query(ge=1, le=100)] = 50, cursor: str | None = None):
    list_query.strict_query(request.query_params, {"limit", "cursor"})
    with db.transaction(token) as (conn, ctx):
        _personal(ctx)
        key = list_query.decode_cursor(cursor, _ENDPOINT, ctx, {})
        where = "e.category IN ('meeting','correction') AND EXISTS (SELECT 1 FROM gov_world_source_services s WHERE s.scope_id=e.scope_id AND s.principal_id=e.principal_id)"
        params = []
        if key is not None:
            if len(key) != 3:
                raise GovernedError("INVALID_REQUEST", "The candidate cursor is invalid.", status=422)
            where += " AND (e.occurred_at,e.recorded_at,e.event_id)>(%s::timestamptz,%s::timestamptz,%s::uuid)"
            params = [list_query.key_timestamp(key[0]), list_query.key_timestamp(key[1]), list_query.key_uuid(key[2])]
        rows = world_v03_readers.event_rows(conn, ctx, where, params, about=None, limit=limit + 1)
        more, rows = len(rows) > limit, rows[:limit]
        items = []
        for event in world_v03_readers.event_views(conn, ctx, rows):
            candidate = _candidate(conn, ctx, event)
            if candidate:
                previous = _previous(conn, ctx, event["event_id"])
                if previous and previous["status"] in {"completed", "rejected"}:
                    continue
                candidate.pop("item")
                candidate["work_item"] = work_items.view(previous) if previous else None
                items.append(candidate)
        last = rows[-1] if rows else None
        return {"items": items, "next_cursor": list_query.encode_cursor(_ENDPOINT, ctx, {},
            [last["occurred_at"], last["recorded_at"], last["event_id"]]) if more and last else None}


@router.post("/{event_id}/prepare", response_model=PreparedServiceCandidate, response_model_exclude_unset=True)
def prepare_candidate(event_id: UUID, token: Annotated[str, Depends(bearer)]):
    with db.transaction(token) as (conn, ctx):
        db.require_write(ctx)
        _personal(ctx)
        rows = world_v03_readers.event_rows(conn, ctx, "e.event_id=%s", [str(event_id)], about=None)
        events = world_v03_readers.event_views(conn, ctx, rows)
        candidate = _candidate(conn, ctx, events[0]) if events else None
        if candidate is None:
            raise GovernedError("NOT_FOUND", "No service decision candidate belongs to this person's current work.", status=404)
        previous = _previous(conn, ctx, str(event_id))
        if previous and previous["payload"].get("submission"):
            command = previous["payload"]["request"]["command"]
            action = command if previous["kind"] == "personal_request" else command["action"]
            known = conn.execute("SELECT receipt_id FROM gov_action_receipts WHERE scope_id=%s AND principal_id=%s AND idempotency_key=%s",
                                 (ctx.scope_id, ctx.principal_id, action["idempotency_key"])).fetchone()
            if known:
                return {"status": previous["status"] if previous["status"] in {"completed", "committed_unverified"} else "recovery_required",
                    "candidate": candidate, "item": work_items.view(previous), "reused": True}
        if candidate["source_status"] != "active":
            raise GovernedError("SOURCE_REQUEST_CHANGED", "The source changed or lost its authorization; inspect the current evidence.", status=409)
        if candidate["classification"] not in {"fact", "decision"} or candidate["mapping"]["status"] != "mapped":
            return {"status": "needs_clarification", "candidate": candidate, "request": None, "item": None}
        item = SourceItem.model_validate(candidate["item"])
        if item.operation is not None:
            target = world_v03_readers.read_object(conn, ctx, str(candidate["target_ref"]).split("@", 1)[0])
            incoming = _personal_proposal(target, item, candidate["event_ref"], candidate["source_binding"])
            proposed_command = ActionRequest.model_validate({**incoming.model_dump(mode="json"), "contract_version": "world/0.3",
                "expected_versions": [], "idempotency_key": "service-candidate-authority-check"})
            _, personal_baseline, _ = personal._target_state(conn, ctx, proposed_command)
            baseline = personal_baseline.model_dump(mode="json")
        else:
            _, _, baseline = task_writeback._task_context(conn, ctx, str(candidate["target_ref"]).split("@", 1)[0])
        same_source = previous is None or previous["status"] in {"completed", "committed_unverified"} or (
            previous["payload"]["source_candidate"].get("source_binding") == candidate["source_binding"])
        if previous and same_source and (previous["status"] in {"completed", "committed_unverified", "submitting", "blocked"}
                or previous["payload"]["source_candidate"]["baseline"] == baseline):
            return {"status": previous["status"], "candidate": candidate, "item": work_items.view(previous), "reused": True}
        if previous:
            work_items.append(conn, ctx, previous, previous["version"], "stale", {
                **previous["payload"], "approval_status": "historical_request_changed"})
        if item.operation is None:
            incoming = PrepareChange.model_validate({"task_id": baseline["subject_ref"].split("@", 1)[0],
                "source": {"event_ref": candidate["event_ref"], "conclusion_id": candidate["item"]["item_id"],
                           "source_version": candidate["source_version"], "classification": candidate["classification"],
                           "quote": candidate["quote"], "locator": candidate["item"]["locator"]}, "change": candidate["mapping"]["change"]})
    card = personal.prepare_personal(incoming, token) if item.operation is not None else prepare_task(incoming, token)
    if card["request"] is None:
        return {"status": card["status"], "candidate": candidate, "item": None, "card": card}
    with db.transaction(token) as (conn, ctx):
        db.require_write(ctx)
        _personal(ctx)
        # Recheck evidence and baseline after preparing in the person's own transaction.
        if item.operation is not None:
            prepared_request = personal.PersonalRequest.model_validate(card["request"])
            if prepared_request.baseline.model_dump(mode="json") != baseline:
                raise GovernedError("VERSION_CONFLICT", "The personal operation baseline changed during preparation.", status=409)
            source_binding = personal._check_service_source(conn, ctx, prepared_request.command)
            personal._check_baseline(conn, ctx, prepared_request)
            service.prepare_action(conn, ctx, prepared_request.command)
        else:
            source_binding = task_writeback._current_service_source(conn, incoming.source, card["request"]["command"]["action"]["reason"])
            task_writeback._baseline_check(conn, ctx, SnapshotBaseline.model_validate(baseline))
            command = GuardedTaskAction.model_validate(card["request"]["command"])
            prepared = service.prepare_action(conn, ctx, command.action)
            exact = command.model_dump(mode="json", exclude={"approval_digest"})
            exact["action"]["expected_versions"] = prepared["expected_versions"]
            exact["approval_digest"] = canon.digest(exact)
            request = {**card["request"], "command": exact}
            request["digest"] = canon.digest({key: value for key, value in request.items() if key != "digest"})
            card.update(command=exact, request=request)
        key = "service-candidate:" + canon.digest({"event_id": str(event_id), "baseline": baseline, "source_binding": source_binding})
        existing = work_items.initial(conn, ctx, key)
        if existing:
            saved = work_items.get(conn, ctx, existing["item_id"])
            return {"status": saved["status"], "candidate": candidate, "item": work_items.view(saved), "reused": True}
        saved = work_items.create(conn, ctx, key, f"会议变更待本人决定：{candidate['task_title']}"[:200], {
            "pending": None, "request": card["request"], "source_candidate": {
                "event_id": str(event_id), "source_version": candidate["source_version"], "baseline": baseline, "source_binding": source_binding},
            "handler": {"role": "current_person", "principal_id": ctx.principal_id}}, "personal_request" if item.operation is not None else "task_request")
        return {"status": saved["status"], "candidate": candidate, "item": work_items.view(saved), "card": card, "reused": False}
