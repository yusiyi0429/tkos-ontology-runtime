"""对话应用里 Task 改动（/v1/world-app/task-changes）的响应模型；只有类型，不读不写。

world_app_tasks 在 Task 回写引擎的结果后面补上本应用的字段，所以这里继承 task_writeback_models 的模型，只加补上的键；
字段顺序同 world_app_tasks 拼 dict 的顺序。
"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from .strict_types import ResponseModel
from .task_writeback_models import (ComponentChangeCard, DependencyChangeCard, StateChangeCard, TaskChangeResult,
                                    TaskChangeUnavailable, TaskCommand, UnresolvedChangeCard)
from .world_app_sources_models import BindingView, SourceTaskNotRecorded, SourceTaskVerified


INTERFACE_VERSION = "world-app/0.1"


class AppTaskRequest(ResponseModel):
    """本人在对话里审的那一份请求（即 world_app_tasks.TaskRequest），原样交回 actions、verify。"""
    interface_version: Literal[INTERFACE_VERSION]
    binding: BindingView
    command: TaskCommand
    digest: str


class AppStateChangeCard(StateChangeCard):
    application_version: Literal[INTERFACE_VERSION]
    request: AppTaskRequest | None
    requires_current_dialogue_confirmation: bool


class AppComponentChangeCard(ComponentChangeCard):
    application_version: Literal[INTERFACE_VERSION]
    request: AppTaskRequest | None
    requires_current_dialogue_confirmation: bool


class AppDependencyChangeCard(DependencyChangeCard):
    application_version: Literal[INTERFACE_VERSION]
    request: AppTaskRequest | None
    requires_current_dialogue_confirmation: bool


class AppUnresolvedChangeCard(UnresolvedChangeCard):
    application_version: Literal[INTERFACE_VERSION]
    request: None
    requires_current_dialogue_confirmation: Literal[False]


# 准备改动（POST /v1/world-app/task-changes/prepare）：Task 回写的四种卡片各补上对话应用的请求。
AppPreparedTaskChange = AppStateChangeCard | AppComponentChangeCard | AppDependencyChangeCard | AppUnresolvedChangeCard


class AppTaskChangeResult(TaskChangeResult):
    verification_command: TaskCommand


class AppTaskChangeUnavailable(TaskChangeUnavailable):
    verification_command: TaskCommand


# 执行改动（POST /v1/world-app/task-changes/actions）：引擎的结果加上之后核对用的命令。
AppliedAppTaskChange = Annotated[AppTaskChangeResult | AppTaskChangeUnavailable, Field(discriminator="readback")]

# 核对改动（POST /v1/world-app/task-changes/verify）：与来源结果里的 task_verification 是同一份输出。
AppTaskChangeVerification = SourceTaskNotRecorded | SourceTaskVerified
