"""HTTP routes of the Task writeback adapter; the adapter itself is task_writeback_engine."""
from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from . import task_writeback_engine as engine
from .routes import bearer
from .task_writeback_models import GuardedTaskAction, PrepareChange, VerifyTaskChange


router = APIRouter(prefix="/v1/task-writeback", tags=["task-writeback-0.1"])


@router.get("/tasks/{task_id}")
def task_read(task_id: UUID, token: Annotated[str, Depends(bearer)],
              max_age_hours: Annotated[int | None, Query(gt=0)] = None):
    return engine.task_read(task_id, token, max_age_hours)


@router.post("/prepare")
def prepare_task_change(body: PrepareChange, token: Annotated[str, Depends(bearer)]):
    return engine._prepare_task_change(body, token)


@router.post("/actions")
def apply_task_change(body: GuardedTaskAction, token: Annotated[str, Depends(bearer)]):
    return engine.execute_task_change(body, token)


@router.post("/verify")
def verify_task_change(body: VerifyTaskChange, token: Annotated[str, Depends(bearer)]):
    return engine.verify_change(body, token)
