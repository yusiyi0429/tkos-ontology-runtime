"""Request and response shapes of the versioned Task writeback adapter; types only, no reads or writes."""
from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from . import world_v03_models
from .models import ActionRequest
from .strict_types import ResponseModel


INTERFACE_VERSION = "world.task-writeback/0.1"


class SnapshotBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject_ref: world_v03_models.ObjectRefText
    object_version: Annotated[StrictInt, Field(ge=1)]
    snapshot_id: UUID | None
    event_count: Annotated[StrictInt, Field(ge=0)]


class StateComponentDelta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1)
    type: str | None = None
    text: str | None = None
    attributes: dict[str, Any] | None = None
    scope: str | None = None
    refs: list[world_v03_models.RefText] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)


class StateBlockDelta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str | None = None
    refs: list[world_v03_models.RefText] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
    components: list[StateComponentDelta] = Field(default_factory=list)


class GuardedStateAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interface_version: Literal[INTERFACE_VERSION]
    action: ActionRequest
    baseline: SnapshotBaseline

    @model_validator(mode="after")
    def snapshot_action(self):
        if self.action.action_type != "world_refresh_state" or self.action.contract_version != "world/0.3":
            raise ValueError("This adapter accepts only an existing world0.3 state-refresh action.")
        if self.action.params.model_dump(mode="json")["payload"].get("subject_ref") != self.baseline.subject_ref:
            raise ValueError("The snapshot subject must match its explicit baseline.")
        payload = self.action.params.payload
        world_v03_models.validate_snapshot({**payload, "blocks": {}})
        if not isinstance(payload.get("blocks", {}), dict):
            raise ValueError("Snapshot delta blocks are an object.")
        for block in payload.get("blocks", {}).values():
            if block is not None:
                StateBlockDelta.model_validate(block)
        return self


class Conclusion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_ref: world_v03_models.EventRefText
    conclusion_id: str = Field(min_length=1, max_length=200)
    source_version: str = Field(min_length=1, max_length=200)
    classification: Literal["fact", "decision", "suggestion", "question"]
    quote: str = Field(min_length=1, max_length=20000)
    locator: str | None = Field(default=None, max_length=500)


class ComponentValues(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str | None = None
    attributes: dict[str, Any] | None = None


class ComponentChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["component"]
    block_id: str
    component_id: str
    create_type: str | None = None
    changes: ComponentValues


class DependencyChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["depends_on"]
    add: list[world_v03_models.ObjectRefText] = Field(min_length=1)


class StateChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["state"]
    block_id: Literal["current_state", "progress", "blockers", "materials"]
    value: StateBlockDelta


class PrepareChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: UUID
    source: Conclusion
    change: Annotated[ComponentChange | DependencyChange | StateChange, Field(discriminator="kind")]


class GuardedTaskAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interface_version: Literal[INTERFACE_VERSION]
    baseline: SnapshotBaseline
    source: Conclusion
    action: ActionRequest
    approval_digest: str = Field(pattern="^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def one_operation(self):
        if self.action.contract_version != "world/0.3" or self.action.action_type not in {
            "world_revise_object", "world_relate", "world_refresh_state",
        }:
            raise ValueError("The application offers Task component, dependency and state changes only.")
        subject_id = world_v03_models.parse_ref(self.baseline.subject_ref)["object_id"]
        if self.action.action_type != "world_refresh_state" and (self.action.target is None or self.action.target.object_id != subject_id):
            raise ValueError("The action must target its baseline Task.")
        if self.action.action_type == "world_revise_object":
            patch = self.action.params.payload
            blocks = patch.get("blocks", {})
            if set(patch) != {"blocks"} or len(blocks) != 1:
                raise ValueError("One component change names exactly one block.")
            block = next(iter(blocks.values()))
            if not isinstance(block, dict) or set(block) != {"components"} or len(block["components"]) != 1:
                raise ValueError("One component change preserves the surrounding block.")
        elif self.action.action_type == "world_refresh_state":
            GuardedStateAction(interface_version=INTERFACE_VERSION, action=self.action, baseline=self.baseline)
        return self


class VerifyTaskChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: GuardedTaskAction
    receipt_id: UUID | None = None
    expected_command: GuardedTaskAction | None = None


# ---------------------------------------------------------------- 响应（#20）：字段顺序同 task_writeback_engine 拼 dict 的顺序
# 读投影、事件、回执是别处产出的大投影（world_v03_readers、readers），这里不重述，记作 dict。

class TaskBaselineView(ResponseModel):
    subject_ref: str
    object_version: int
    snapshot_id: str | None
    event_count: int


class TaskFreshnessSource(ResponseModel):
    event_ref: str
    occurred_at: str
    corrected_by: list[str]
    withdrawn_by: list[str]


class TaskFieldFreshness(ResponseModel):
    path: str
    sources: list[TaskFreshnessSource]
    latest_source_at: str | None
    coverage: Literal["source_linked", "unknown"]


class TaskFindingHandler(ResponseModel):
    role: Literal["Task DRI", "Mission DRI"]
    principal_id: str | None


class TaskQualityFinding(ResponseModel):
    id: str
    code: Literal["missing_responsible", "missing_outcome", "missing_acceptance", "missing_schedule",
                  "pending_governance", "freshness_policy_unset", "state_unknown", "blockers_unknown",
                  "source_unknown", "source_superseded", "stale_source", "unincorporated_sources"]
    kind: Literal["missing", "unknown", "stale", "conflict", "pending"]
    path: str
    message: str
    suggested_action: Literal["assign_task", "revise_component", "confirm_task_change", "set_review_window",
                              "record_progress", "link_source", "reconcile_source", "refresh_evidence",
                              "review_conclusions"]
    evidence_refs: list[str]
    handler: TaskFindingHandler


class RepairComponentTarget(ResponseModel):
    kind: Literal["component"]
    block_id: str
    component_id: str | None
    create_type: str | None
    attribute: str | None


class RepairStateTarget(ResponseModel):
    kind: Literal["state"]
    block_id: str


class RepairDependencyTarget(ResponseModel):
    kind: Literal["depends_on"]


class TaskRepairField(ResponseModel):
    key: str
    label: str
    kind: Literal["text", "date", "links", "dependencies"]
    value: str | list[str] | None
    target: Annotated[RepairComponentTarget | RepairStateTarget | RepairDependencyTarget, Field(discriminator="kind")]


class TaskQualityPolicy(ResponseModel):
    max_age_hours: int | None


class TaskQualityCounts(ResponseModel):
    missing: int
    unknown: int
    stale: int
    conflict: int
    pending: int


class TaskQuality(ResponseModel):
    ruleset: Literal["task-quality/0.1"]
    observed_at: str
    active: bool
    policy: TaskQualityPolicy
    findings: list[TaskQualityFinding]
    fields: list[TaskRepairField]
    counts: TaskQualityCounts
    meaning: str


class TaskRead(ResponseModel):
    """取 Task（GET /v1/task-writeback/tasks/{task_id}）。"""
    interface_version: Literal[INTERFACE_VERSION]
    task: dict[str, Any]
    baseline: TaskBaselineView
    freshness: list[TaskFieldFreshness]
    quality: TaskQuality


Classification = Literal["fact", "decision", "suggestion", "question"]


class TaskConclusionView(ResponseModel):
    event_ref: str
    conclusion_id: str
    source_version: str
    classification: Classification
    quote: str
    locator: str | None


class TaskCardSource(TaskConclusionView):
    occurred_at: str


class TaskActionTarget(ResponseModel):
    object_id: str
    revision_id: str
    expected_version: int


class TaskExpectedVersion(ResponseModel):
    object_id: str
    expected_version: int


class TaskActionView(ResponseModel):
    """一个已校验的 ActionRequest 按 JSON 导出的样子；params 由各动作的 world 0.3 参数模型定，这里不重述。"""
    action_type: Literal["world_revise_object", "world_relate", "world_refresh_state"]
    target: TaskActionTarget | None
    expected_versions: list[TaskExpectedVersion]
    idempotency_key: str
    reason: str
    params: dict[str, Any]
    contract_version: Literal["world/0.3"]
    run_ref: None
    step_key: None


class TaskCommand(ResponseModel):
    """审过、带批准指纹的命令，原样提交给 POST /v1/task-writeback/actions（即 GuardedTaskAction）。"""
    interface_version: Literal[INTERFACE_VERSION]
    baseline: TaskBaselineView
    source: TaskConclusionView
    action: TaskActionView
    approval_digest: str


class TaskHandler(ResponseModel):
    role: Literal["Task DRI or Mission DRI"]
    principal_id: str | None


class StateDraftAcceptance(ResponseModel):
    required: Literal[False]


class StateDraftDeclaration(ResponseModel):
    scene: str
    trigger: str
    human_acceptance: StateDraftAcceptance


class StateDraftPayload(ResponseModel):
    subject_ref: str
    title: str
    as_of: str
    payload_type: Literal["execution_state"]
    source_event_refs: list[str]
    blocks: dict[str, dict[str, Any]]


class StateDraftParams(ResponseModel):
    payload: StateDraftPayload
    declaration: StateDraftDeclaration


class StateDraftAction(ResponseModel):
    action_type: Literal["world_refresh_state"]
    contract_version: Literal["world/0.3"]
    target: None
    params: StateDraftParams


class RelateDraftParams(ResponseModel):
    field: Literal["depends_on"]
    refs: list[str]


class RelateDraftAction(ResponseModel):
    action_type: Literal["world_relate"]
    contract_version: Literal["world/0.3"]
    target: TaskActionTarget
    params: RelateDraftParams


class ReviseDraftBlock(ResponseModel):
    components: list[dict[str, Any]]


class ReviseDraftPayload(ResponseModel):
    blocks: dict[str, ReviseDraftBlock]


class ReviseDraftParams(ResponseModel):
    payload: ReviseDraftPayload


class ReviseDraftAction(ResponseModel):
    action_type: Literal["world_revise_object"]
    contract_version: Literal["world/0.3"]
    target: TaskActionTarget
    params: ReviseDraftParams


class StateBlockView(ResponseModel):
    text: str
    artifacts: list[str]
    refs: list[str]
    components: list[dict[str, Any]]


CardStatus = Literal["pending_decision", "requires_confirmation", "source_superseded", "conflict", "already_present",
                     "requires_authority", "ready_under_current_authority"]
CardReason = Literal["source_corrected_or_withdrawn", "source_precedes_current_field"]


class StateChangeCard(ResponseModel):
    status: CardStatus
    source: TaskCardSource
    before: StateBlockView | None
    after: StateBlockView
    action: StateDraftAction | None
    required_handler: TaskHandler
    baseline: TaskBaselineView
    source_event: dict[str, Any]
    prepared_at: str
    reason: CardReason = None
    authority_error: Literal["READ_ONLY_CREDENTIAL", "FORBIDDEN"] = None
    command: TaskCommand | None


class ComponentChangeCard(ResponseModel):
    unchanged: bool
    status: CardStatus
    source: TaskCardSource
    before: dict[str, Any] | None
    after: dict[str, Any]
    action: ReviseDraftAction | None
    required_handler: TaskHandler
    baseline: TaskBaselineView
    source_event: dict[str, Any]
    prepared_at: str
    reason: CardReason = None
    command: TaskCommand | None


class DependencyChangeCard(ResponseModel):
    status: CardStatus
    source: TaskCardSource
    before: list[str]
    after: list[str]
    action: RelateDraftAction | None
    required_handler: TaskHandler
    baseline: TaskBaselineView
    source_event: dict[str, Any]
    prepared_at: str
    reason: CardReason = None
    command: TaskCommand | None


class UnresolvedChangeCard(ResponseModel):
    """要改的组件不在 Task 上（又没给 create_type）。"""
    status: Literal["unresolved", "source_superseded"]
    reason: Literal["component_not_found", "source_corrected_or_withdrawn"]
    action: None
    source: TaskCardSource
    required_handler: TaskHandler
    baseline: TaskBaselineView
    source_event: dict[str, Any]
    prepared_at: str
    command: None


# 准备改动（POST /v1/task-writeback/prepare）：按改动的种类给不同的卡片。
PreparedTaskChange = StateChangeCard | ComponentChangeCard | DependencyChangeCard | UnresolvedChangeCard


class ObjectBusinessState(ResponseModel):
    lifecycle: dict[str, Any] | None
    pending_change: dict[str, Any] | None
    plan_confirmation: dict[str, Any] | None


TaskChangeStatus = Literal["written_but_superseded", "committed_unverified", "written_source_superseded",
                           "written_unconfirmed_state", "written_awaiting_governance", "written_verified"]


class TaskChangeResult(ResponseModel):
    """写入后按回执读回了 Task。"""
    interface_version: Literal[INTERFACE_VERSION]
    receipt: dict[str, Any]
    readback: Literal["verified", "verified_but_superseded", "mismatch"]
    status: TaskChangeStatus
    business_state: ObjectBusinessState
    source_status: Literal["superseded", "active"]
    readback_checked_at: str


class TaskChangeUnavailable(ResponseModel):
    """已提交，但提交后的读回没能做（读回事务失败）。"""
    interface_version: Literal[INTERFACE_VERSION]
    receipt: dict[str, Any]
    readback: Literal["unavailable"]
    status: Literal["committed_unverified"]
    business_state: None
    source_status: Literal["unknown"]


# 执行改动（POST /v1/task-writeback/actions）。
AppliedTaskChange = Annotated[TaskChangeResult | TaskChangeUnavailable, Field(discriminator="readback")]


class TaskChangeNotRecorded(ResponseModel):
    interface_version: Literal[INTERFACE_VERSION]
    recorded: Literal[False]
    stale_baseline: bool


class TaskChangeVerified(TaskChangeResult):
    recorded: Literal[True]


# 核对改动（POST /v1/task-writeback/verify）。
TaskChangeVerification = TaskChangeNotRecorded | TaskChangeVerified
