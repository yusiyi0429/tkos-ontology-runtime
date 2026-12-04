"""本人复核服务来源候选（/v1/world-app/service-candidates）的响应模型；只有类型，不读不写。

字段顺序同 world_service_candidates_routes 拼 dict 的顺序。mapping 是 world_app_sources_mapping.map_item 的输出，item 是
SourceItem 按 JSON 导出的样子，都是别处产出的投影，这里不重述，记作 dict。
"""
from __future__ import annotations

from typing import Any, Literal

from .strict_types import ResponseModel
from .task_writeback_models import CardStatus
from .world_app_personal_models import PreparedPersonalAction
from .world_app_requests_models import WorkItemStatus, WorkItemView
from .world_app_tasks_models import AppPreparedTaskChange


class ServiceCandidateHandler(ResponseModel):
    """谁来处理：来源仍有效时是本人；授权或来源变了是维护人或来源复核人（task_writeback_engine._service_source_status）。"""
    role: Literal["current_person", "maintainer", "source_reviewer"]
    principal_id: str | None
    handoff_status: Literal["not_notified"] = None


class _ServiceCandidate(ResponseModel):
    event_id: str
    event_ref: str
    task_title: str
    target_ref: str
    source_version: str
    classification: Literal["fact", "decision", "suggestion", "question", "unknown"]
    quote: str | None
    occurred_at: str
    field_key: str | None
    proposed_value: str | list[str] | None
    # 迁移 0060 的 gov_world_service_source_status 给出的状态。
    source_status: Literal["active", "authorization_changed", "superseded", "revoked", "version_unresolved"]
    source_binding: str | None
    handler: ServiceCandidateHandler
    mapping: dict[str, Any]


class ServiceCandidateListing(_ServiceCandidate):
    work_item: WorkItemView | None


class ServiceCandidateList(ResponseModel):
    """本人名下待复核的服务来源候选（GET /v1/world-app/service-candidates）。"""
    items: list[ServiceCandidateListing]
    next_cursor: str | None


class ServiceCandidateDetail(_ServiceCandidate):
    item: dict[str, Any]


class ServiceCandidateReused(ResponseModel):
    """本人已有的工作项接着用；已有回执但没走完的是 recovery_required。"""
    status: Literal[WorkItemStatus, "recovery_required"]
    candidate: ServiceCandidateDetail
    item: WorkItemView
    reused: Literal[True]


class ServiceCandidateNeedsClarification(ResponseModel):
    status: Literal["needs_clarification"]
    candidate: ServiceCandidateDetail
    request: None
    item: None


class ServiceCandidateCardOnly(ResponseModel):
    """Task 卡片没给出可确认的请求（已在 Task 上、冲突、缺权限等），不建工作项。"""
    status: Literal[CardStatus, "unresolved"]
    candidate: ServiceCandidateDetail
    item: None
    card: AppPreparedTaskChange


class ServiceCandidatePrepared(ResponseModel):
    status: WorkItemStatus
    candidate: ServiceCandidateDetail
    item: WorkItemView
    card: PreparedPersonalAction | AppPreparedTaskChange
    reused: Literal[False]


# 准备候选（POST /v1/world-app/service-candidates/{event_id}/prepare）。
PreparedServiceCandidate = (ServiceCandidateReused | ServiceCandidateNeedsClarification | ServiceCandidateCardOnly
                            | ServiceCandidatePrepared)
