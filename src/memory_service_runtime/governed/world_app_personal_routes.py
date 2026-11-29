"""Finite personal operations in the dialogue application, beside the frozen Agent face."""
from __future__ import annotations

import re
from typing import Annotated, Any, Literal, get_args
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
import psycopg
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError, model_validator

from . import canon, db, readers, service, world_read_policy, world_v03_readers, world_v03_registry
from .errors import GovernedError
from .models import ActionRequest, ActionTarget
from .routes import bearer
from .task_writeback_models import Conclusion
from .world_app_common import Binding, DialogueConfirmation, authorize_binding
from .world_v03_models import ACTION_PARAMS


INTERFACE_VERSION = "tkos.world-app-personal/0.1"
SupportedAction = Literal[
    "world_create_object", "world_assign", "world_assign_strategy_round", "world_mark_core_battle",
    "world_commit_period_goal", "world_confirm_period_goal", "world_reconfirm_period_goal",
    "world_commit_mission", "world_confirm_mission", "world_reconfirm_mission",
    "world_confirm_long_term_goal", "world_reconfirm_long_term_goal", "world_agree_strategy",
    "world_confirm_strategy", "world_reconfirm_strategy", "world_confirm_review",
    "world_confirm_task_plan", "world_confirm_checkpoint_change", "world_confirm_task_change",
    "world_start", "world_deliver", "world_confirm_completion", "world_reopen", "world_cancel",
    "world_grant_delegation", "world_revoke_delegation",
]
SUPPORTED = frozenset(get_args(SupportedAction))
router = APIRouter(prefix="/v1/world-app/personal-actions", tags=["world-app-personal-0.1"])
# 被拒时只交回契约本来公开的约束。pydantic 的 msg 会带出调用者填的值（object_type 的 value_error 就是），input、url 同样不带。
_PUBLIC_CONSTRAINTS = ("expected", "pattern", "min_length", "max_length")


def _rejected(exc: ValidationError, *prefix: str) -> GovernedError:
    fields = [{"path": ".".join(str(part) for part in (*prefix, *error["loc"])), "type": error["type"],
               **{key: value for key, value in error.get("ctx", {}).items() if key in _PUBLIC_CONSTRAINTS}}
              for error in exc.errors(include_url=False, include_input=False)[:5]]
    return GovernedError("INVALID_REQUEST", "The operation does not satisfy its existing world action model.",
                         status=422, details={"fields": fields})


def _validate_personal_command(command):
    if command.contract_version != "tkos.world/0.3" or command.action_type not in SUPPORTED:
        raise ValueError("This application accepts only its finite supported world0.3 personal operations.")
    params = command.params.model_dump(mode="json", exclude_none=True)
    if params.get("on_behalf_of") is not None:
        raise ValueError("The personal application does not approve an operation on behalf of someone else.")
    # Preserve the existing world-gate dialogue checks, not a new general change-reason policy.
    if command.action_type in {"world_reopen", "world_cancel"} or params.get("outcome") == "returned":
        if not (params.get("content") or {}).get("text", "").strip():
            raise ValueError("Returning, reopening or cancelling states its reason in content.text.")


class PreparePersonalAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action_type: SupportedAction
    target: ActionTarget | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(default="Personal operation through world application", min_length=5, max_length=2000)


class TargetBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid")
    projection_digest: str = Field(pattern="^[0-9a-f]{64}$")
    event_count: Annotated[StrictInt, Field(ge=0)]


class PersonalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interface_version: Literal[INTERFACE_VERSION]
    binding: Binding
    command: ActionRequest
    baseline: TargetBaseline | None
    digest: str = Field(pattern="^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def personal_operation(self):
        _validate_personal_command(self.command)
        if (self.command.target is None) != (self.baseline is None):
            raise ValueError("A targeted operation retains the exact reviewed target baseline.")
        if self.digest != canon.digest(self.model_dump(mode="json", exclude={"digest"})):
            raise ValueError("The identity, parameters and baseline must retain their exact reviewed digest.")
        return self


class PersonalSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: PersonalRequest
    confirmation: DialogueConfirmation

    @model_validator(mode="after")
    def same_reviewed_request(self):
        if self.confirmation.approved_digest != self.request.digest:
            raise ValueError("The confirmation must name this one reviewed request.")
        return self


class PersonalVerification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    submission: PersonalSubmission
    receipt_id: UUID | None = None


def _authority(action_type):
    spec = world_v03_registry.action_spec(action_type)
    return {"recorded_by": spec["recorded_by"], "roles": spec["gate_roles"],
            "policy": "Current scope/domain roles, responsibility and guards are checked by the existing world action."}


@router.get("")
def supported_actions(token: Annotated[str, Depends(bearer)]):
    with db.transaction(token) as (conn, ctx):
        db._assignments(conn, ctx)
        actions = []
        for name in sorted(SUPPORTED):
            spec = world_v03_registry.action_spec(name)
            actions.append({"action_type": name, "display_name": spec["display_name"],
                            "target_types": spec["target_types"], "required_authority": _authority(name)})
        return {"interface_version": INTERFACE_VERSION, "identity": "current_human_only", "actions": actions,
                "unsupported": ["credential_or_identity_management"],
                "confirmation": "One current-dialogue decision about the exact request; not a tool permission or independent human signature."}


def _target_state(conn, ctx, command, reading=None):
    """目标对象的读投影、基线与目标。reading 给了（核对时），装了读策略的 scope 上要调用者对目标 full，否则 404（ADR-0029）；
    读投影不整形，基线摘要与准备时算的要对得上。"""
    if command.target is None:
        return None, None, None
    object_id = command.target.object_id
    if reading is not None:
        reading.require_full(str(object_id))
    head, _metadata = world_v03_readers.head_and_binding(conn, ctx, object_id)
    view = world_v03_readers.read_object(conn, ctx, object_id)
    events = world_v03_readers.events(conn, ctx, object_id)["events"]
    baseline = TargetBaseline(projection_digest=canon.digest(view), event_count=len(events))
    target = {"object_id": object_id, "revision_id": head["latest_revision_id"], "expected_version": head["object_version"]}
    return view, baseline, target


def _check_service_source(conn, ctx, command):
    if "[world-service-event:" not in command.reason and "[world-service-source:" not in command.reason:
        return None
    from . import task_writeback_engine as task_writeback
    from .world_app_sources_mapping import source_operation_params
    from .world_app_sources_models import source_item_from_event

    markers = re.findall(r" \[world-service-event:([0-9a-f-]{36})\]", command.reason)
    if len(markers) != 1:
        raise GovernedError("SOURCE_REQUEST_CHANGED", "This personal request must retain one exact managed service event.", status=409)
    try:
        UUID(markers[0])
    except ValueError as exc:
        raise GovernedError("SOURCE_REQUEST_CHANGED", "The managed service event marker is invalid.", status=409) from exc
    rows = world_v03_readers.event_rows(conn, ctx, "e.event_id=%s::uuid", [markers[0]], about=None)
    events = world_v03_readers.event_views(conn, ctx, rows)
    try:
        event = events[0]
        item = source_item_from_event(event)
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise GovernedError("SOURCE_REQUEST_CHANGED", "The personal request has no valid managed source proposal.", status=409) from exc
    if (item.operation is None or item.quote is None or item.operation.action_type != command.action_type or command.target is None
            or event["subject_refs"][0]["object_id"] != command.target.object_id
            or event["subject_refs"][0]["revision_id"] != command.target.revision_id):
        raise GovernedError("SOURCE_REQUEST_CHANGED", "The personal action no longer matches its source proposal and target.", status=409)
    expected = ActionRequest.model_validate({**command.model_dump(mode="json"),
        "params": source_operation_params(item, f"event:{markers[0]}")})
    if command.params.model_dump(mode="json", exclude_none=True) != expected.params.model_dump(mode="json", exclude_none=True):
        raise GovernedError("SOURCE_REQUEST_CHANGED", "The personal action parameters differ from the exact source proposal.", status=409)
    source = Conclusion(event_ref=f"event:{markers[0]}", conclusion_id=item.item_id,
        source_version=item.item_version, classification=item.classification, quote=item.quote, locator=item.locator)
    binding = task_writeback._current_service_source(conn, source, command.reason)
    if binding is None:
        raise GovernedError("SOURCE_REQUEST_CHANGED", "The service event is not managed by the bounded source workflow.", status=409)
    return binding


@router.post("/prepare")
def prepare_personal(body: PreparePersonalAction, token: Annotated[str, Depends(bearer)]):
    # 先单独校验参数：ActionRequest 里参数报错的位置不带 params 这一层，和信封本身的错分不开。
    try:
        ACTION_PARAMS[body.action_type].model_validate(body.params)
    except ValidationError as exc:
        raise _rejected(exc, "params") from exc
    try:
        command = ActionRequest.model_validate({
            "contract_version": "tkos.world/0.3", "action_type": body.action_type,
            "target": body.target and body.target.model_dump(mode="json"), "expected_versions": [],
            "params": body.params, "idempotency_key": f"world-app-personal:{uuid4()}", "reason": body.reason,
        })
        _validate_personal_command(command)
    except ValidationError as exc:
        raise _rejected(exc) from exc
    except ValueError as exc:
        raise GovernedError("INVALID_REQUEST", str(exc), status=422) from exc
    with db.transaction(token) as (conn, ctx):
        binding = Binding(scope_id=ctx.scope_id, principal_id=ctx.principal_id)
        authorize_binding(ctx, binding)
        _check_service_source(conn, ctx, command)
        prepared = service.prepare_action(conn, ctx, command)
        before, baseline, current_target = _target_state(conn, ctx, command)
        if command.target and command.target.model_dump(mode="json") != current_target:
            raise GovernedError("VERSION_CONFLICT", "The reviewed object revision or version is no longer current.", status=409)
        command = ActionRequest.model_validate({**command.model_dump(mode="json"), "expected_versions": prepared["expected_versions"]})
        request = {"interface_version": INTERFACE_VERSION, "binding": binding.model_dump(mode="json"),
                   "command": command.model_dump(mode="json"), "baseline": baseline and baseline.model_dump(mode="json")}
        request["digest"] = canon.digest(request)
        spec = world_v03_registry.action_spec(command.action_type)
        assignee = conn.execute("SELECT principal_id,display_name FROM gov_principals WHERE scope_id=%s AND principal_id=%s",
            (ctx.scope_id, command.params.principal_id)).fetchone() if command.action_type == "world_assign" else None
        return {"status": "requires_confirmation", "request": request, "before": before,
                "proposed": command.params.model_dump(mode="json"), "required_authority": _authority(command.action_type),
                "impact": {"action": spec["display_name"], "event_kind": spec["event_kind"], "class": spec["class"]},
                **({"assignee": db.jsonable(assignee)} if assignee else {}),
                "requires_current_dialogue_confirmation": True}


def _execution_command(submission):
    command = submission.request.command
    # Reported dialogue evidence is not an independent natural-person signature (ADR-0016).
    return command.model_copy(update={"reason": command.reason +
        f" [{INTERFACE_VERSION}:{submission.request.digest}] " + submission.confirmation.model_dump_json()})


def _check_baseline(conn, ctx, request):
    _view, current, _target = _target_state(conn, ctx, request.command)
    if current != request.baseline:
        raise GovernedError("VERSION_CONFLICT", "The reviewed target, state or related events changed; prepare and review the new difference.", status=409)
    _check_service_source(conn, ctx, request.command)


@router.post("/actions")
def submit_personal(body: PersonalSubmission, token: Annotated[str, Depends(bearer)]):
    from .world_app_receipt_mapping import prepare_service_decision_proof, record_service_decision_proof

    command = _execution_command(body)
    with db.transaction(token) as (conn, ctx):
        authorize_binding(ctx, body.request.binding)
        source_proof = None

        def check():
            nonlocal source_proof
            _check_baseline(conn, ctx, body.request)
            source_proof = prepare_service_decision_proof(conn, ctx, body.request.command)

        receipt = service.execute_action(conn, ctx, command, before_write=check)
        if not db.ACTION.get()["replayed"]:
            record_service_decision_proof(conn, ctx, receipt, source_proof)
    try:
        with db.transaction(token) as (conn, ctx), \
                world_read_policy.reading(conn, ctx, "personal_action_readback") as reading:
            authorize_binding(ctx, body.request.binding)
            return _readback(conn, ctx, command, receipt, reading)
    except (GovernedError, psycopg.Error):
        return {"receipt": receipt, "readback": "unavailable", "status": "committed_unverified"}


def _readback(conn, ctx, command, receipt, reading):
    """回读：回执、它记下的事件与涉及的对象的当前读投影。装了读策略的 scope 上（ADR-0029）回执按读策略判，目标要 full
    （否则 404），事件的 cited_by 只留可见的；其余涉及的对象（事件的别的主体）enforce 时只给能 full 读的，另计扣下的条数。"""
    proof = readers.action_receipt(conn, ctx, receipt["receipt_id"], reading=reading)["receipt"]
    if command.target:
        reading.require_full(str(command.target.object_id))
    rows = world_v03_readers.event_rows(conn, ctx, "e.event_id=%s::uuid", [proof["result"]["event_id"]], about=None)
    event = next(iter(reading.event_views(world_v03_readers.event_views(conn, ctx, rows))), None)
    matches = event is not None and event["action_id"] == proof["receipt_id"] and event["action"] == command.action_type
    matches = matches and event["principal"]["principal_id"] == proof["actor_id"] == ctx.principal_id
    objects = []
    changed = False
    versions = {item["object_id"]: item["object_version"] for item in proof["object_versions"]}
    object_ids = set(versions)
    if event:
        object_ids.update(ref["object_id"] for ref in event["subject_refs"])
    if proof["result"].get("object_id"):
        object_ids.add(proof["result"]["object_id"])
    if command.target:
        object_ids.add(command.target.object_id)
    shown = reading.full_only("current_objects", object_ids)
    hidden = len(object_ids) - len(shown)
    object_ids = shown
    for object_id in sorted(object_ids):
        head, _metadata = world_v03_readers.head_and_binding(conn, ctx, object_id)
        objects.append(world_v03_readers.read_object(conn, ctx, object_id))
        changed = changed or object_id in versions and head["object_version"] != versions[object_id]
        if event and not changed:
            # 新状态和晚到事实不推进主体并发版本；按记录时刻看原动作之后新增的知识。
            mention, mention_params = world_v03_readers.mentions(ctx, object_id)
            changed = bool(world_v03_readers.event_rows(conn, ctx,
                mention + " AND e.recorded_at > %s::timestamptz AND e.action_id <> %s::uuid",
                [*mention_params, event["recorded_at"], proof["receipt_id"]], about=object_id, limit=1))
    status = "written_verified" if matches else "committed_unverified"
    if matches and event["withdrawn_by"]:
        status = "written_withdrawn"
    elif matches and (changed or event["corrected_by"]):
        status = "written_with_later_changes"
    found = {"receipt": proof, "readback": "verified" if matches else "mismatch", "status": status,
             "event": event, "current_objects": objects, "current_changed": changed}
    if reading.enforce:
        found["withheld"] = [{"kind": "current_objects", "count": hidden, "reason": "not_visible"}] if hidden else []
    return found


@router.post("/verify")
def verify_personal(body: PersonalVerification, token: Annotated[str, Depends(bearer)]):
    submission = body.submission
    command = _execution_command(submission)
    digest = canon.digest(command.model_dump(mode="json", exclude_none=True))
    with db.transaction(token) as (conn, ctx), world_read_policy.reading(conn, ctx, "personal_action_verify") as reading:
        authorize_binding(ctx, submission.request.binding)
        if body.receipt_id is None:
            row = conn.execute("SELECT * FROM gov_action_receipts WHERE scope_id=%s AND principal_id=%s AND idempotency_key=%s",
                               (ctx.scope_id, ctx.principal_id, command.idempotency_key)).fetchone()
        else:
            row = conn.execute("SELECT * FROM gov_action_receipts WHERE scope_id=%s AND receipt_id=%s",
                               (ctx.scope_id, str(body.receipt_id))).fetchone()
        if row is None:
            if body.receipt_id is not None:
                raise GovernedError("NOT_FOUND", "The requested receipt was not found in this company.", status=404)
            _view, current, _target = _target_state(conn, ctx, submission.request.command, reading)
            try:
                _check_service_source(conn, ctx, submission.request.command)
            except GovernedError as exc:
                if exc.code != "SOURCE_REQUEST_CHANGED":
                    raise
                return {"recorded": False, "status": "source_changed", "stale_baseline": True}
            return {"recorded": False, "status": "not_recorded", "stale_baseline": current != submission.request.baseline}
        if str(row["principal_id"]) != ctx.principal_id or row["request_hash"] != digest:
            raise GovernedError("RECEIPT_MISMATCH", "The receipt does not belong to this person's exact confirmed operation.", status=409)
        return {"recorded": True, **_readback(conn, ctx, command, readers.frozen_receipt(row), reading)}
