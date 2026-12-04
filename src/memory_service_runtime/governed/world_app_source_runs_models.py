"""Bounded operational observations; source facts remain in the governed import path."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictInt, model_serializer, model_validator

from .strict_types import ResponseModel
from .world_app_sources_models import (BindingView, Identifier, SourceHandler, SourceModel, SourcePersonHandler,
                                       SourceUnresolved)


CoverageCode = Literal[
    "no_new_content", "no_business_increment", "increment_ready", "coverage_incomplete",
    "source_authorization_changed", "authorization_unavailable", "device_reselection_required",
    "progress_selection_mismatch", "source_location_changed", "format_not_connected", "format_not_recognized",
    "selected_location_unavailable", "no_matching_files", "symlink_not_selected", "read_failed",
    "parse_failed", "incomplete_tail", "incomplete_turn", "report_time_unknown", "future_report_time",
    "invalid_increment", "extraction_failed", "previous_file_missing", "invalid_adapter_result", "extraction_pending",
]
Count = Annotated[StrictInt, Field(ge=0, le=9007199254740991)]
# 回执请求与回执读回共用的取值集合。
PendingReason = Literal["semantic_unknown", "target_unknown", "time_unknown", "field_unknown", "source_incomplete",
                        "extraction_pending"]
RunTrigger = Literal["source_change", "end_of_day", "manual_retry"]
CoverageStatus = Literal["ready", "partial", "permission_denied", "unsupported", "unavailable", "unknown"]
DeliveryStatus = Literal["accepted", "accepted_with_gaps", "permission_denied", "unknown", "blocked"]


class CoverageIssue(SourceModel):
    code: CoverageCode
    file_id: Annotated[str, Field(pattern="^[0-9a-f]{64}$")] | None = None
    line: Annotated[StrictInt, Field(ge=1)] | None = None


class LocalPending(SourceModel):
    item_id: Identifier
    reason: PendingReason
    item_version: Identifier | None = None

    @model_validator(mode="after")
    def versioned_extraction_wait(self):
        if (self.reason == "extraction_pending") != (self.item_version is not None):
            raise ValueError("Only a pending extraction names the exact item version it waits for.")
        return self

    @model_serializer(mode="wrap")
    def original_shape(self, handler):
        # Reports without a version keep their original canonical form for exact replay.
        data = handler(self)
        if data.get("item_version") is None:
            data.pop("item_version", None)
        return data


class SourceRun(SourceModel):
    request_key: Annotated[Identifier, Field(min_length=16, max_length=128)]
    selection_version: Annotated[StrictInt, Field(ge=1)]
    trigger: RunTrigger
    observed_at: AwareDatetime
    started_at: AwareDatetime
    finished_at: AwareDatetime
    coverage_status: CoverageStatus
    coverage_code: CoverageCode
    discovered_files: Count
    read_files: Count
    read_bytes: Count
    issue_count: Count
    issues: list[CoverageIssue] = Field(default_factory=list, max_length=200)
    pending_count: Count
    pending: list[LocalPending] = Field(default_factory=list, max_length=200)
    planned_batches: Count
    accepted_batches: Count
    delivery_status: DeliveryStatus
    import_count: Count
    import_ids: list[UUID] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def consistent_observation(self):
        ready = {"no_new_content", "no_business_increment", "increment_ready"}
        codes = {
            "ready": ready, "partial": {"coverage_incomplete"},
            "permission_denied": {"source_authorization_changed", "device_reselection_required", "progress_selection_mismatch", "source_location_changed"},
            "unsupported": {"format_not_connected"}, "unavailable": {"selected_location_unavailable"},
            "unknown": {"no_matching_files", "authorization_unavailable"},
        }
        if self.coverage_code not in codes[self.coverage_status]:
            raise ValueError("The coverage outcome must retain its actual state, not report a failure as empty work.")
        if self.finished_at < self.started_at or self.finished_at < self.observed_at or self.read_files > self.discovered_files:
            raise ValueError("The source observation has inconsistent times or file counts.")
        # 缺口清单列全（最多 200 条）；待处理清单可以只列最早的几条（本机采集的积压上千条，逐条照抄太贵），
        # 但有待处理就至少点名一条，条数照实报。
        if len(self.issues) != min(self.issue_count, 200) or not (
                min(self.pending_count, 1) <= len(self.pending) <= min(self.pending_count, 200)):
            raise ValueError("Truncated issue and pending lists retain their complete counts; pending names at least one item.")
        if self.coverage_status == "ready" and (self.issue_count or self.issues):
            raise ValueError("An incomplete source is not a complete check.")
        if self.coverage_status == "partial" and self.issue_count == 0:
            raise ValueError("Incomplete coverage names its actual gaps and processing responsibility.")
        if (self.delivery_status == "accepted" and self.coverage_status != "ready"
                or self.delivery_status == "accepted_with_gaps" and self.coverage_status != "partial"):
            raise ValueError("Receipt and coverage states must agree without concealing source gaps.")
        if (self.accepted_batches > self.planned_batches or len(set(self.import_ids)) != len(self.import_ids)
                or len(self.import_ids) != min(self.import_count, 1000)):
            raise ValueError("The source run has inconsistent delivery counts.")
        if self.delivery_status in {"accepted", "accepted_with_gaps"} and self.accepted_batches != self.planned_batches:
            raise ValueError("An unacknowledged batch cannot be reported as received.")
        return self


# ---------------------------------------------------------------- 响应（#20）：字段顺序同 world_app_source_runs_routes._view 与 SourceRun。
# 回执行的 payload 是 SourceRun 的 JSON 导出（日终回执另带 business_check）。自建表（#302）起键没变过、取值只增不减，所以逐键
# 写类型，取值集合与 SourceRun 共用；以后要从 SourceRun 删键或删取值，库里的旧回执还会读出来，这里得留着。问题与待处理两张清单
# 各补上由谁处理。

class CoverageIssueView(ResponseModel):
    code: CoverageCode
    file_id: str | None
    line: int | None
    handler: SourceHandler


class LocalPendingView(ResponseModel):
    item_id: str
    reason: PendingReason
    item_version: str = None
    handler: SourcePersonHandler


class SourceRunView(ResponseModel):
    """一条运行回执的读回。"""
    run_id: str
    selection_id: str
    binding: BindingView
    recorded_at: str
    meaning: Literal["reported_operational_observation"]
    request_key: str
    selection_version: int
    trigger: RunTrigger
    observed_at: str
    started_at: str
    finished_at: str
    coverage_status: CoverageStatus
    coverage_code: CoverageCode
    discovered_files: int
    read_files: int
    read_bytes: int
    issue_count: int
    issues: list[CoverageIssueView]
    pending_count: int
    pending: list[LocalPendingView]
    planned_batches: int
    accepted_batches: int
    delivery_status: DeliveryStatus
    import_count: int
    import_ids: list[str]
    business_check: SourceUnresolved = None
    coverage_handler: SourceHandler | None


class SourceRunEnvelope(ResponseModel):
    run: SourceRunView


class SourceRunPage(ResponseModel):
    """一个来源选择的运行回执（GET /v1/world-app/sources/{selection_id}/runs），连同这个选择此刻的运行状况。"""
    items: list[SourceRunView]
    next_cursor: str | None
    selection_status: Literal["active", "revoked"]
    selection_version: int
    latest_observation: SourceRunView | None
    last_complete_check_at: str | None
    coverage_currently_observed: Literal[False]
    coverage_note: str
    business: SourceUnresolved

