"""本人工作项（/v1/world-app/work-items）的响应模型；只有类型，不读不写。

字段顺序同 world_app_requests 与 world_app_requests_routes 拼 dict 的顺序。核对结果按保存的请求种类不同：Task 改动、
普通事实记录、个人操作各用各自适配器的模型。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import ConfigDict

from .strict_types import ResponseModel
from .world_app_personal_models import PersonalActionNotRecorded, PersonalActionVerified
from .world_app_sources_models import (BindingView, FactVerification, SourceResult, SourceTaskNotRecorded,
                                       SourceTaskVerified)


# 迁移 0046、0045 里 gov_world_app_work_items 的 CHECK。
WorkItemKind = Literal["pending", "task_request", "personal_request"]
WorkItemStatus = Literal["pending", "prepared", "confirmed", "submitting", "committed_unverified", "completed",
                         "rejected", "stale", "blocked"]


class WorkItemView(ResponseModel):
    """工作项的一行（world_app_requests.view）：表上的列按列写类型，payload 的键平铺在后面原样透传。payload 是只增的
    历史行里存的 JSON，对话请求、来源导入、来源更正、服务候选各写各的键，按某一种 forbid 会让读别处写的行变成 500，
    所以只这一层放行多出来的键。"""
    model_config = ConfigDict(extra="allow")
    item_id: str
    version: int
    kind: WorkItemKind
    status: WorkItemStatus
    title: str
    binding: BindingView
    created_at: str
    recorded_at: str


class WorkItemEnvelope(ResponseModel):
    synced: Literal[True]
    item: WorkItemView


class WorkItemList(ResponseModel):
    items: list[WorkItemView]
    next_cursor: str | None


class FactNotRecorded(ResponseModel):
    """普通事实记录还没有回执（world_app_requests_record.verify_record）。"""
    recorded: Literal[False]
    stale_baseline: bool
    status: Literal["not_recorded"]
    source_events: list[dict[str, Any]]


class FactVerified(FactVerification):
    recorded: Literal[True]


class WorkItemVerification(ResponseModel):
    """按工作项里保存的那一份提交核对（GET /v1/world-app/work-items/{item_id}/result）。"""
    synced: Literal[True]
    item_id: str
    verification: (SourceTaskNotRecorded | SourceTaskVerified | FactNotRecorded | FactVerified
                   | PersonalActionNotRecorded | PersonalActionVerified)


class WorkItemSourceVerification(ResponseModel):
    """来源导入建的工作项没有保存的请求，按那条来源导入的结果核对。"""
    synced: Literal[True]
    item_id: str
    verification: SourceTaskNotRecorded | SourceTaskVerified | None
    source_result: SourceResult


WorkItemResult = WorkItemVerification | WorkItemSourceVerification
