"""来源观测两个只读接口的响应模型（#20）：当前覆盖（GET /v1/world-app/source-observations）与各阶段耗时
（GET /v1/world-app/source-observations/imports）。字段顺序同 world_app_source_observability_routes 与
world_app_source_observability.import_timing 拼 dict 的顺序。回执、待办、受阻原因是别处产出或导入行 payload 里存的，记作 dict。"""
from typing import Annotated, Any, Literal

from pydantic import Field

from .strict_types import ResponseModel
from .task_writeback_models import ObjectBusinessState, TaskBaselineView, TaskFreshnessSource
from .world_app_source_runs_models import SourceRunView
from .world_app_sources_models import (SourceDescriptorView, SourceEvidenceStatus, SourceObservationStatus,
                                       SourceUnresolved, VerificationError, WorkItemStatus)


class TimingImportRef(ResponseModel):
    import_id: str
    source_item_id: str


class SourceObservation(ResponseModel):
    """一个已保存来源选择此刻的覆盖与待办（运行状况同 GET /v1/world-app/sources/{selection_id}/runs）。"""
    selection_id: str
    source: SourceDescriptorView
    selection_status: Literal["active", "revoked"]
    selection_version: int
    latest_observation: SourceRunView | None
    last_complete_check_at: str | None
    coverage_currently_observed: Literal[False]
    coverage_note: str
    business: SourceUnresolved
    sync_observed_through: str | None
    recovery: Literal["authorization_stopped", "requires_attention", "unknown", "last_observation_complete"]
    pending_confirmation: list[dict[str, Any]]
    timing_imports: list[TimingImportRef]


class SourceObservationPage(ResponseModel):
    items: list[SourceObservation]
    next_cursor: str | None
    scope_note: str


# ---------------------------------------------------------------- 各阶段耗时

class PhasePoint(ResponseModel):
    """一个阶段的时刻及其依据；没有记录时 at 为 null、依据为 unknown。"""
    at: str | None
    basis: Literal["reported_provider_version_ready", "server_receive", "first_persisted_import",
                   "server_candidate_ready", "first_persisted_candidate", "first_persisted_linked_request",
                   "reported_current_dialogue", "first_authorized_submission_attempt", "core_business_receipt",
                   "actual_independent_readback", "first_persisted_verification", "unknown"]


class SourceTimes(ResponseModel):
    source_ready: PhasePoint
    received: PhasePoint
    candidate_ready: PhasePoint
    human_confirmation: PhasePoint
    submission_started: PhasePoint
    submitted: PhasePoint
    independent_readback: PhasePoint


SpanBasis = Literal["unknown_endpoint", "recorded_endpoints", "inconsistent_clock_order"]


class PhaseSpan(ResponseModel):
    seconds: float | None
    basis: SpanBasis


class ExplainedPhaseSpan(PhaseSpan):
    meaning: str


class ProviderPreparationSpan(ResponseModel):
    seconds: None
    basis: Literal["source_request_start_not_recorded"]


class ReportedRunSpan(ResponseModel):
    seconds: float | None
    basis: Literal["reported_whole_run_interval", "unknown"]
    run_id: str | None


class ExtractionWaitSpan(ResponseModel):
    seconds: float | None
    basis: Literal[SpanBasis, "no_extraction_wait_reported", "unknown"]
    meaning: str


class SourceDurations(ResponseModel):
    provider_preparation: ProviderPreparationSpan
    source_ready_to_receive: ExplainedPhaseSpan
    reported_run: ReportedRunSpan
    awaiting_local_extraction: ExtractionWaitSpan
    machine_prepare: PhaseSpan
    human_decision: PhaseSpan
    confirmation_to_submit: PhaseSpan
    machine_submit: PhaseSpan
    independent_readback: PhaseSpan


class PilotNotRequired(ResponseModel):
    status: Literal["not_required"]
    target_seconds: int
    production_sla: Literal[False]


class PilotUnmeasured(ResponseModel):
    target_seconds: int
    scope: Literal["three_person_pilot_target"]
    production_sla: Literal[False]
    outcome: Literal["success", "blocked"] | None
    within_target: None
    seconds: float | None
    basis: SpanBasis
    status: Literal["unmeasured"]


class PilotMeasured(ResponseModel):
    target_seconds: int
    scope: Literal["three_person_pilot_target"]
    production_sla: Literal[False]
    outcome: Literal["success", "blocked"] | None
    within_target: bool | None
    seconds: float | None
    basis: SpanBasis
    elapsed_seconds: float
    status: Literal["overdue", "success", "blocked", "pending"]


PilotTarget = Annotated[PilotNotRequired | PilotUnmeasured | PilotMeasured, Field(discriminator="status")]


class SourcePilot(ResponseModel):
    placement_or_actionable_pending: PilotTarget
    confirmation_to_readback_or_blocked: PilotTarget


class _TimingFields(ResponseModel):
    """原导入与关联请求共用的阶段证据（import_timing）；关联请求带 work_item_id，原导入为 null。"""
    import_id: str
    selection_id: str
    work_item_id: str | None
    request_digest: str | None
    action_key: str | None
    source_item_id: str
    source_version: str
    field_key: str | None
    reported_fact_at: str | None
    receipt: dict[str, Any] | None
    sync_observed_through: str | None
    times: SourceTimes
    durations: SourceDurations
    pilot: SourcePilot
    first_actionable_pending: dict[str, Any] | None
    execution_blocked: dict[str, Any] | None
    measurement_note: str


class LinkedRequestCurrent(ResponseModel):
    """关联请求此刻按它自己的提交核验的结果。"""
    observed_at: str
    readback: Literal["verified", "verified_but_superseded", "mismatch"] | None
    business_state: ObjectBusinessState | None
    source_status: Literal["superseded", "active", "unknown"]
    field_fact_as_of: str | None
    current_baseline: TaskBaselineView
    meaning: str


class LinkedRequestUnverified(ResponseModel):
    readback: None
    verification_error: VerificationError


class LinkedRequestTiming(_TimingFields):
    work_item_status: WorkItemStatus
    request_is_current: bool
    current: LinkedRequestCurrent | LinkedRequestUnverified


class FieldFactAsOf(ResponseModel):
    at: str | None
    basis: Literal["verified_current_field_original_source", "unknown"]


class CurrentSourceObservation(ResponseModel):
    """原导入此刻的核验，与首次阶段证据分开。"""
    observed_at: str
    observation_status: SourceObservationStatus | None
    source_authorization_current: bool
    source_evidence_status: SourceEvidenceStatus
    readback: Literal["verified", "verified_but_superseded", "mismatch"] | None
    business_state: ObjectBusinessState | None
    verification_error: VerificationError | None
    field_fact_as_of: FieldFactAsOf
    container_sources_as_of: str | None
    container_source_granularity: Literal["component", "state", "depends_on"] | None
    snapshot_as_of: str | None
    field_sources: list[TaskFreshnessSource]
    meaning: str


class SourceTiming(_TimingFields):
    related_requests: list[LinkedRequestTiming]
    current: CurrentSourceObservation


class PilotCounts(ResponseModel):
    success: int
    blocked: int
    overdue: int
    unmeasured: int
    pending: int
    not_required: int


class TimingCounts(ResponseModel):
    placement_or_actionable_pending: PilotCounts
    confirmation_to_readback_or_blocked: PilotCounts


class SourceTimingPage(ResponseModel):
    items: list[SourceTiming]
    next_cursor: str | None
    evaluated_at: str
    counts: TimingCounts
    counts_basis: Literal["returned_page_original_imports_only_linked_requests_listed_separately"]
    production_sla: Literal[False]
    measurement_note: str
