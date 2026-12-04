"""Source-impact reconciliation carries metadata, never source bodies or business approval."""
from typing import Annotated, Any, Literal

from pydantic import Field, StrictInt

from .strict_types import ResponseModel
from .task_writeback_models import TaskBaselineView, TaskFieldFreshness, TaskQuality
from .world_app_sources_models import (BindingView, Fingerprint, SourceDescriptorView, SourceModel,
                                       SourceObservationStatus, SourcePersonHandler, SourceTaskNotRecorded,
                                       SourceTaskVerified, SourceWorkItemRef)


class ReconcileSource(SourceModel):
    expected_version: Annotated[StrictInt, Field(ge=1)]
    change_digest: Fingerprint


# ---------------------------------------------------------------- 响应（#20）：字段顺序同 world_app_source_corrections 拼 dict 的顺序。
# 回执与导入行 payload 里存的待办、所需权限、字段位置是别处产出的，记作 dict。

class ServiceSourceRef(ResponseModel):
    """来源服务交来的导入在来源描述里多记一笔是哪个服务、凭哪一版选择交的。"""
    principal_id: str
    selection_id: str
    selection_version: int


class ImportedSourceView(SourceDescriptorView):
    service: ServiceSourceRef = None


class ImpactRequest(ResponseModel):
    digest: str
    action_key: str
    approval_digest: str
    baseline: TaskBaselineView


class SourceChangeView(ResponseModel):
    """登记在原来源事件上的一次更正或撤回（事件行的列，按记录先后）。"""
    event_ref: str
    supersedes_event_ref: str
    category: str | None
    outcome: str | None
    occurred_at: str
    recorded_at: str
    corrected_by: list[str]
    withdrawn_by: list[str]


class RelatedSourceRequest(ResponseModel):
    import_id: str
    field_key: str
    source_version: str
    request_digest: str
    action_key: str
    work_item_id: str | None


class UnresolvedImportRef(ResponseModel):
    import_id: str
    source_version: str
    source_hash: str


class SourceReconciliation(ResponseModel):
    """核对来源变化的结果（POST /v1/world-app/sources/imports/{import_id}/reconcile）；重放时原样读回存下的那一份。"""
    effect: Literal["review_recorded_action", "review_unverified_receipt", "stopped_unexecuted_request",
                    "source_review_pending"]
    source_status: Literal["superseded", "revoked", "lineage_unverified"]
    change_digest: str
    review_work_item: SourceWorkItemRef
    historical_task_receipt: dict[str, Any] | None


class ReconcileRequestView(ResponseModel):
    expected_version: int
    change_digest: str


class SourceImpact(ResponseModel):
    """一条来源导入受来源变化的影响（GET /v1/world-app/sources/imports/{import_id}/impact）；有 Task 请求时带当前 Task 的
    基线、质量与来源新鲜度。"""
    binding: BindingView
    import_id: str
    source_event_ref: str | None
    source_item_id: str
    source_version: str
    source: ImportedSourceView
    source_hash: str
    selection_id: str
    selection_version: int
    field_key: str | None
    target_ref: str | None
    request: ImpactRequest | None
    changes: list[SourceChangeView]
    related_requests: list[RelatedSourceRequest]
    unresolved_import: UnresolvedImportRef | None
    import_version: int
    source_status: Literal["revoked", "superseded", "active", "unrecorded", "lineage_unverified"]
    change_digest: str
    lineage_status: Literal["unverified", "recorded_change", "unchanged"]
    source_authorization_current: bool
    position: dict[str, Any]
    known_task_receipt: dict[str, Any] | None
    handler: SourcePersonHandler
    required_authority: dict[str, Any] | None
    pending: dict[str, Any] | None
    review_work_item: SourceWorkItemRef | None
    reconciliation: SourceReconciliation | None
    reconcile_request: ReconcileRequestView | None
    historical_result: SourceTaskNotRecorded | SourceTaskVerified | None
    observation_status: SourceObservationStatus | None
    current_baseline: TaskBaselineView = None
    current_quality: TaskQuality = None
    current_sources: list[TaskFieldFreshness] = None
