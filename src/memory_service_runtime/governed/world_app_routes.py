"""HTTP routes of the personal dialogue adapter for Task changes; the adapter itself is world_app_tasks."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from . import world_app_tasks as tasks
from .routes import bearer
from .task_writeback_models import PrepareChange
from .world_app_tasks import TaskSubmission, TaskVerification
from .world_app_tasks_models import AppliedAppTaskChange, AppPreparedTaskChange, AppTaskChangeVerification


router = APIRouter(prefix="/v1/world-app", tags=["world-app-0.1"])


@router.post("/task-changes/prepare", response_model=AppPreparedTaskChange, response_model_exclude_unset=True)
def prepare_task(body: PrepareChange, token: Annotated[str, Depends(bearer)]):
    return tasks.prepare_task(body, token)


@router.post("/task-changes/actions", response_model=AppliedAppTaskChange, response_model_exclude_unset=True)
def submit_task(body: TaskSubmission, token: Annotated[str, Depends(bearer)]):
    return tasks._submit_task(body, token)


@router.post("/task-changes/verify", response_model=AppTaskChangeVerification, response_model_exclude_unset=True)
def verify_task(body: TaskVerification, token: Annotated[str, Depends(bearer)]):
    return tasks.verify_task(body, token)
