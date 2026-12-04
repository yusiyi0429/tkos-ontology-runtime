"""Personal work items are application workflow records, separate from business facts."""
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, TypeAdapter, ValidationError, model_validator

from . import db, list_query, world_app_requests as work_items
from .routes import bearer
from .errors import GovernedError
from .world_app_common import Binding, DialogueConfirmation, authorize_binding
from .world_app_tasks import INTERFACE_VERSION as TASK_INTERFACE_VERSION
from .world_app_tasks import TaskRequest, TaskSubmission, TaskVerification, submit_saved_task as submit_task, verify_task
from .world_app_personal_routes import PersonalRequest, PersonalSubmission, PersonalVerification, submit_personal, verify_personal
from .world_app_requests_record import INTERFACE_VERSION as RECORD_INTERFACE_VERSION
from .world_app_requests_record import RecordCommand, RecordRequest, RecordSubmission, bind_record, command_hash, submit_record, verify_record
from .world_app_requests_models import WorkItemEnvelope, WorkItemList, WorkItemResult

router = APIRouter(prefix="/v1/world-app/work-items", tags=["world-app-work-items-0.1"])
SavedRequest = Annotated[TaskRequest | PersonalRequest | RecordRequest, Field(discriminator="interface_version")]
_REQUEST = TypeAdapter(SavedRequest)


class PendingSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=1, max_length=2000)
    reason: Literal["target_unknown", "source_incomplete", "needs_decision", "authority_missing", "semantic_conflict"]
    source_ref: str | None = Field(default=None, max_length=500)
    target_ref: str | None = Field(default=None, max_length=500)


class SaveItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=16, max_length=128)
    title: str = Field(min_length=1, max_length=200)
    pending: PendingSummary | None = None
    request: SavedRequest | None = None
    record_command: RecordCommand | None = None

    @model_validator(mode="after")
    def one_saved_item(self):
        if sum(value is not None for value in (self.pending, self.request, self.record_command)) != 1:
            raise ValueError("Save one pending summary, exact request or original ordinary record command.")
        return self


class RejectItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: Annotated[StrictInt, Field(ge=1)]
    reason: str | None = Field(default=None, min_length=1, max_length=2000)


class ConfirmItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: Annotated[StrictInt, Field(ge=1)]
    confirmation: DialogueConfirmation


class ItemVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: Annotated[StrictInt, Field(ge=1)]


class AttachRequest(ItemVersion):
    request: SavedRequest | None = None
    record_command: RecordCommand | None = None

    @model_validator(mode="after")
    def one_request(self):
        if (self.request is None) == (self.record_command is None):
            raise ValueError("Attach one exact request or one original ordinary record command.")
        return self


class SubmitItem(ItemVersion):
    confirmation: DialogueConfirmation | None = None


def _personal(ctx):
    authorize_binding(ctx, Binding(scope_id=ctx.scope_id, principal_id=ctx.principal_id))


def _load_for_change(item_id, expected_version, token):
    with db.transaction(token) as (conn, ctx):
        db.require_write(ctx)
        _personal(ctx)
        current = work_items.get(conn, ctx, str(item_id))
        if current["version"] != expected_version:
            raise GovernedError("VERSION_CONFLICT", "The saved work item changed; read it again before deciding.")
        return current


def _save_state(item_id, expected_version, status, payload, token):
    with db.transaction(token) as (conn, ctx):
        db.require_write(ctx)
        _personal(ctx)
        current = work_items.get(conn, ctx, str(item_id))
        return work_items.append(conn, ctx, current, expected_version, status, payload)


def _committed_status(result):
    return "completed" if result["readback"] in {"verified", "verified_but_superseded"} else "committed_unverified"


def _kind(request: SavedRequest | None):
    return "pending" if request is None else "personal_request" if isinstance(request, (PersonalRequest, RecordRequest)) else "task_request"


def _verify(submission: TaskSubmission | PersonalSubmission | RecordSubmission, token):
    if isinstance(submission, TaskSubmission):
        return verify_task(TaskVerification(submission=submission), token)
    if isinstance(submission, RecordSubmission):
        return verify_record(submission, token)
    return verify_personal(PersonalVerification(submission=submission), token)


def _stored_submission(value):
    version = value["request"]["interface_version"]
    model = TaskSubmission if version == TASK_INTERFACE_VERSION else RecordSubmission if version == RECORD_INTERFACE_VERSION else PersonalSubmission
    return model.model_validate(value)


def _read_submission(current):
    if current["payload"].get("submission"):
        return _stored_submission(current["payload"]["submission"])
    request = current["payload"]["request"]
    if request and request["interface_version"] == RECORD_INTERFACE_VERSION:
        return RecordSubmission(request=RecordRequest.model_validate(request))
    raise GovernedError("INVALID_STATE", "No exact submission has been saved for this item.")


def _checked_payload(current, submission, proof):
    payload = {**current["payload"], "submission": submission.model_dump(mode="json"),
               "verification": proof, "result_checked_at": datetime.now(timezone.utc).isoformat()}
    if proof["recorded"]:
        payload["result"] = proof
    return payload


def _submission(current, confirmation):
    try:
        request = _REQUEST.validate_python(current["payload"]["request"])
        if isinstance(request, RecordRequest):
            if confirmation is not None:
                raise GovernedError("INVALID_REQUEST", "Ordinary facts use their original recording intent, not governance confirmation.")
            return RecordSubmission(request=request)
        if confirmation is None and current["payload"].get("submission"):
            saved = _stored_submission(current["payload"]["submission"])
            if saved.request != request:
                raise GovernedError("INVALID_REQUEST", "The saved confirmation belongs to another request.")
            return saved
        model = TaskSubmission if isinstance(request, TaskRequest) else PersonalSubmission
        return model(request=request, confirmation=confirmation)
    except ValidationError as exc:
        raise GovernedError("INVALID_REQUEST", "The confirmation must name the exact saved request.") from exc


def _execute_saved(item_id, current, submission, token):
    try:
        if isinstance(submission, TaskSubmission):
            result = submit_task(submission, token)
        elif isinstance(submission, RecordSubmission):
            result = submit_record(submission, token)
        else:
            result = submit_personal(submission, token)
    except GovernedError as exc:
        status = "stale" if exc.code == "VERSION_CONFLICT" else "blocked"
        try:
            _save_state(item_id, current["version"], status, {
                **current["payload"], "last_error": {"code": exc.code, "message": exc.message}}, token)
        except GovernedError:
            # Authority may have disappeared; retain the durable intent without masking the original refusal.
            pass
        raise
    saved = _save_state(item_id, current["version"], _committed_status(result), {
        **current["payload"], "result": result, "result_checked_at": datetime.now(timezone.utc).isoformat()}, token)
    return {"synced": True, "item": work_items.view(saved)}


@router.post("", response_model=WorkItemEnvelope, response_model_exclude_unset=True)
def save_item(body: SaveItem, token: Annotated[str, Depends(bearer)]):
    with db.transaction(token) as (conn, ctx):
        db.require_write(ctx)
        _personal(ctx)
        if body.record_command:
            existing = work_items.initial(conn, ctx, body.idempotency_key)
            if existing:
                old = existing["payload"].get("request")
                if (existing["title"] != body.title or not old or old["interface_version"] != RECORD_INTERFACE_VERSION
                        or command_hash(RecordCommand.model_validate(old["command"])) != command_hash(body.record_command)):
                    raise GovernedError("IDEMPOTENCY_CONFLICT")
                return {"synced": True, "item": work_items.view(work_items.get(conn, ctx, existing["item_id"]))}
            selected = bind_record(conn, ctx, body.record_command)
        else:
            selected = body.request
        if selected:
            authorize_binding(ctx, selected.binding)
        payload = {"pending": body.pending and body.pending.model_dump(mode="json"),
                   "request": selected and selected.model_dump(mode="json")}
        return {"synced": True, "item": work_items.view(work_items.create(
            conn, ctx, body.idempotency_key, body.title, payload, _kind(selected)))}


@router.get("", response_model=WorkItemList, response_model_exclude_unset=True)
def list_items(request: Request, token: Annotated[str, Depends(bearer)],
               limit: Annotated[int, Query(ge=1, le=100)] = 50, cursor: str | None = None):
    list_query.strict_query(request.query_params, {"limit", "cursor"})
    with db.transaction(token) as (conn, ctx):
        _personal(ctx)
        return work_items.listing(conn, ctx, limit, cursor)


@router.get("/{item_id}", response_model=WorkItemEnvelope, response_model_exclude_unset=True)
def read_item(item_id: UUID, request: Request, token: Annotated[str, Depends(bearer)],
              version: Annotated[int | None, Query(ge=1)] = None):
    list_query.strict_query(request.query_params, {"version"})
    with db.transaction(token) as (conn, ctx):
        _personal(ctx)
        return {"synced": True, "item": work_items.view(work_items.get(conn, ctx, str(item_id), version))}


@router.post("/{item_id}/reject", response_model=WorkItemEnvelope, response_model_exclude_unset=True)
def reject_item(item_id: UUID, body: RejectItem, token: Annotated[str, Depends(bearer)]):
    with db.transaction(token) as (conn, ctx):
        db.require_write(ctx)
        _personal(ctx)
        current = work_items.get(conn, ctx, str(item_id))
        if current["status"] == "rejected" and current["payload"].get("rejection_reason") == body.reason:
            return {"synced": True, "item": work_items.view(current)}
        if current["status"] in {"submitting", "committed_unverified", "completed"}:
            raise GovernedError("INVALID_STATE", "Reconcile a submitted request; rejecting it cannot undo its business action.")
        saved = work_items.append(conn, ctx, current, body.expected_version, "rejected",
                                  {**current["payload"], "rejection_reason": body.reason})
        return {"synced": True, "item": work_items.view(saved)}


@router.post("/{item_id}/confirm", response_model=WorkItemEnvelope, response_model_exclude_unset=True)
def confirm_item(item_id: UUID, body: ConfirmItem, token: Annotated[str, Depends(bearer)]):
    current = _load_for_change(item_id, body.expected_version, token)
    if current["status"] not in {"prepared", "confirmed"}:
        raise GovernedError("INVALID_STATE", "Prepare and review one exact request before confirming it.")
    submission = _submission(current, body.confirmation)
    proof = _verify(submission, token)
    payload = _checked_payload(current, submission, proof)
    if proof["recorded"]:
        status = _committed_status(proof)
    else:
        status = "stale" if proof["stale_baseline"] else "confirmed"
    saved = _save_state(item_id, body.expected_version, status, payload, token)
    if status == "stale":
        raise GovernedError("VERSION_CONFLICT", "The target or source changed; prepare and review it again.")
    return {"synced": True, "item": work_items.view(saved)}


@router.post("/{item_id}/request", response_model=WorkItemEnvelope, response_model_exclude_unset=True)
def attach_request(item_id: UUID, body: AttachRequest, token: Annotated[str, Depends(bearer)]):
    with db.transaction(token) as (conn, ctx):
        db.require_write(ctx)
        _personal(ctx)
        selected = bind_record(conn, ctx, body.record_command) if body.record_command else body.request
        authorize_binding(ctx, selected.binding)
        current = work_items.get(conn, ctx, str(item_id))
        if current["status"] not in {"pending", "prepared", "rejected", "stale", "blocked"}:
            raise GovernedError("INVALID_STATE", "Reconcile or reject the previous request before replacing it.")
        # A replacement never carries the previous request's approval or result forward.
        saved = work_items.append(conn, ctx, current, body.expected_version, "prepared", {
            "pending": None, "request": selected.model_dump(mode="json")}, kind=_kind(selected))
        return {"synced": True, "item": work_items.view(saved)}


@router.post("/{item_id}/submit", response_model=WorkItemEnvelope, response_model_exclude_unset=True)
def submit_item(item_id: UUID, body: SubmitItem, token: Annotated[str, Depends(bearer)]):
    current = _load_for_change(item_id, body.expected_version, token)
    if current["status"] not in {"prepared", "confirmed", "blocked"}:
        raise GovernedError("INVALID_STATE", "A new submission needs an exact reviewed request and explicit confirmation.")
    submission = _submission(current, body.confirmation)
    proof = _verify(submission, token)
    payload = _checked_payload(current, submission, proof)
    if proof["recorded"] or proof["stale_baseline"]:
        status = _committed_status(proof) if proof["recorded"] else "stale"
        saved = _save_state(item_id, body.expected_version, status, payload, token)
        if status == "stale":
            raise GovernedError("VERSION_CONFLICT", "The target or source changed; prepare and review it again.")
        return {"synced": True, "item": work_items.view(saved)}
    payload.setdefault("submission_started_at", datetime.now(timezone.utc).isoformat())
    intent = _save_state(item_id, body.expected_version, "submitting", payload, token)
    return _execute_saved(item_id, intent, submission, token)


@router.get("/{item_id}/result", response_model=WorkItemResult, response_model_exclude_unset=True)
def read_result(item_id: UUID, request: Request, token: Annotated[str, Depends(bearer)]):
    list_query.strict_query(request.query_params, set())
    with db.transaction(token) as (conn, ctx):
        _personal(ctx)
        current = work_items.get(conn, ctx, str(item_id))
    if not current["payload"].get("request") and current["payload"].get("source_import_id"):
        from .world_app_sources_engine import source_result

        result = source_result(current["payload"]["source_import_id"], token)
        return {"synced": True, "item_id": str(item_id), "verification": result["task_verification"], "source_result": result}
    submission = _read_submission(current)
    return {"synced": True, "item_id": str(item_id), "verification": _verify(submission, token)}


@router.post("/{item_id}/recover", response_model=WorkItemEnvelope, response_model_exclude_unset=True)
def recover_item(item_id: UUID, body: ItemVersion, token: Annotated[str, Depends(bearer)]):
    current = _load_for_change(item_id, body.expected_version, token)
    if current["status"] not in {"prepared", "confirmed", "submitting", "committed_unverified", "completed", "blocked"}:
        raise GovernedError("INVALID_STATE", "Only an exact saved submission can be reconciled.")
    submission = _read_submission(current)
    proof = _verify(submission, token)
    if proof["recorded"]:
        status = _committed_status(proof)
    else:
        status = "stale" if proof["stale_baseline"] else current["status"]
    saved = _save_state(item_id, body.expected_version, status, _checked_payload(current, submission, proof), token)
    return {"synced": True, "item": work_items.view(saved)}


@router.post("/{item_id}/retry", response_model=WorkItemEnvelope, response_model_exclude_unset=True)
def retry_item(item_id: UUID, body: ItemVersion, token: Annotated[str, Depends(bearer)]):
    current = _load_for_change(item_id, body.expected_version, token)
    if current["status"] not in {"submitting", "committed_unverified", "completed"}:
        raise GovernedError("INVALID_STATE", "Only an uncertain original submission can be retried without a new decision.")
    submission = _stored_submission(current["payload"]["submission"])
    proof = _verify(submission, token)
    if proof["recorded"] or proof["stale_baseline"]:
        status = _committed_status(proof) if proof["recorded"] else "stale"
        saved = _save_state(item_id, body.expected_version, status, _checked_payload(current, submission, proof), token)
        if status == "stale":
            raise GovernedError("VERSION_CONFLICT", "The original uncommitted request is stale; obtain a new decision.")
        return {"synced": True, "item": work_items.view(saved)}
    if current["status"] != "submitting":
        raise GovernedError("INVALID_STATE", "A previously committed result must be reconciled, not recreated.")
    return _execute_saved(item_id, current, submission, token)
