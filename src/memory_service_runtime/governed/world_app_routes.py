"""Personal dialogue adapter; neither an extension of the frozen Agent face nor a human signature."""
from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import canon, task_writeback_routes as task_writeback
from .routes import bearer
from .world_app_common import Binding, DialogueConfirmation, authorize_binding, current_binding
from .world_app_source_timing import note_submission, note_outcome
from .errors import GovernedError


INTERFACE_VERSION = "tkos.world-app/0.1"
router = APIRouter(prefix="/v1/world-app", tags=["world-app-0.1"])


class TaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interface_version: Literal[INTERFACE_VERSION]
    binding: Binding
    command: task_writeback.GuardedTaskAction
    digest: str = Field(pattern="^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def exact_request(self):
        if self.digest != canon.digest(self.model_dump(mode="json", exclude={"digest"})):
            raise ValueError("The request must retain its exact identity, source, baseline and command.")
        return self


class TaskSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: TaskRequest
    confirmation: DialogueConfirmation

    @model_validator(mode="after")
    def same_reviewed_request(self):
        if self.confirmation.approved_digest != self.request.digest:
            raise ValueError("The confirmation must refer to this exact reviewed request.")
        return self


class TaskVerification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    submission: TaskSubmission
    receipt_id: UUID | None = None


@router.post("/task-changes/prepare")
def prepare_task(body: task_writeback.PrepareChange, token: Annotated[str, Depends(bearer)]):
    binding = current_binding(token)
    card = task_writeback.prepare_task_change(body, token)
    request = {"interface_version": INTERFACE_VERSION, "binding": binding.model_dump(mode="json"),
               "command": card["command"]} if card["command"] else None
    if request:
        request["digest"] = canon.digest(request)
    return {**card, "application_version": INTERFACE_VERSION, "request": request,
            "requires_current_dialogue_confirmation": request is not None}


def _execution_command(submission: TaskSubmission) -> task_writeback.GuardedTaskAction:
    command = submission.request.command.model_dump(mode="json", exclude={"approval_digest"})
    # This is reported dialogue evidence, not independent proof of a natural person's decision (ADR-0016).
    command["action"]["reason"] += (
        f" [{INTERFACE_VERSION}:{submission.request.digest}] " + submission.confirmation.model_dump_json())
    command["approval_digest"] = canon.digest(command)
    return task_writeback.GuardedTaskAction.model_validate(command)


@router.post("/task-changes/actions")
def submit_task(body: TaskSubmission, token: Annotated[str, Depends(bearer)]):
    return _submit_task(body, token)


def submit_saved_task(body: TaskSubmission, token):
    return _submit_task(body, token, saved_work_item=True)


def _submit_task(body, token, *, saved_work_item=False):
    command = _execution_command(body)
    observation = note_submission(body.request, body.confirmation, command, token, saved_work_item=saved_work_item)
    try:
        result = task_writeback.execute_task_change(
            command, token, authorize=lambda ctx: authorize_binding(ctx, body.request.binding))
    except GovernedError as exc:
        note_outcome(observation, token, error=exc)
        raise
    note_outcome(observation, token, result=result)
    return {**result, "verification_command": command.model_dump(mode="json")}


@router.post("/task-changes/verify")
def verify_task(body: TaskVerification, token: Annotated[str, Depends(bearer)]):
    submission = body.submission
    command = _execution_command(submission)
    result = task_writeback.verify_change(
        task_writeback.VerifyTaskChange(command=command, receipt_id=body.receipt_id), token,
        authorize=lambda ctx: authorize_binding(ctx, submission.request.binding),
        expected_actor_id=str(submission.request.binding.principal_id))
    return {**result, "verification_command": command.model_dump(mode="json")}
