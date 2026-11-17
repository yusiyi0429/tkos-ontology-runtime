"""HTTP routes of the personal dialogue adapter for Task changes; the adapter itself is world_app_tasks."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from . import world_app_tasks as tasks
from .routes import bearer
from .task_writeback_models import PrepareChange
from .world_app_tasks import TaskSubmission, TaskVerification


router = APIRouter(prefix="/v1/world-app", tags=["world-app-0.1"])


@router.post("/task-changes/prepare")
def prepare_task(body: PrepareChange, token: Annotated[str, Depends(bearer)]):
    return tasks.prepare_task(body, token)


@router.post("/task-changes/actions")
def submit_task(body: TaskSubmission, token: Annotated[str, Depends(bearer)]):
    return tasks._submit_task(body, token)


@router.post("/task-changes/verify")
def verify_task(body: TaskVerification, token: Annotated[str, Depends(bearer)]):
    return tasks.verify_task(body, token)
