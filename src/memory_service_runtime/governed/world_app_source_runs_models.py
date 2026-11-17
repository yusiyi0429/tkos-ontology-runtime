"""Bounded operational observations; source facts remain in the governed import path."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictInt, model_serializer, model_validator

from .world_app_sources_models import Identifier, SourceModel


CoverageCode = Literal[
    "no_new_content", "no_business_increment", "increment_ready", "coverage_incomplete",
    "source_authorization_changed", "authorization_unavailable", "device_reselection_required",
    "progress_selection_mismatch", "source_location_changed", "format_not_connected", "format_not_recognized",
    "selected_location_unavailable", "no_matching_files", "symlink_not_selected", "read_failed",
    "parse_failed", "incomplete_tail", "incomplete_turn", "report_time_unknown", "future_report_time",
    "invalid_increment", "extraction_failed", "previous_file_missing", "invalid_adapter_result", "extraction_pending",
]
Count = Annotated[StrictInt, Field(ge=0, le=9007199254740991)]


class CoverageIssue(SourceModel):
    code: CoverageCode
    file_id: Annotated[str, Field(pattern="^[0-9a-f]{64}$")] | None = None
    line: Annotated[StrictInt, Field(ge=1)] | None = None


class LocalPending(SourceModel):
    item_id: Identifier
    reason: Literal["semantic_unknown", "target_unknown", "time_unknown", "field_unknown", "source_incomplete", "extraction_pending"]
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
    trigger: Literal["source_change", "end_of_day", "manual_retry"]
    observed_at: AwareDatetime
    started_at: AwareDatetime
    finished_at: AwareDatetime
    coverage_status: Literal["ready", "partial", "permission_denied", "unsupported", "unavailable", "unknown"]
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
    delivery_status: Literal["accepted", "accepted_with_gaps", "permission_denied", "unknown", "blocked"]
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
