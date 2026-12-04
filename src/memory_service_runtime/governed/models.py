"""Strict public command and business payload schemas for the governed pilot."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal, Union
from uuid import UUID

from pydantic import (
    AfterValidator, BaseModel, ConfigDict, Field, JsonValue,
    StrictInt, StrictStr, ValidationError, model_validator,
)

from .strict_types import ResponseModel


def _uuid(value: str) -> str:
    return str(UUID(value))


def _timestamp(value: str) -> str:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return parsed.astimezone(timezone.utc).isoformat()


def _non_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("text must contain non-whitespace characters")
    return value


UUIDText = Annotated[StrictStr, AfterValidator(_uuid)]
Timestamp = Annotated[StrictStr, AfterValidator(_timestamp)]
Version = Annotated[StrictInt, Field(ge=1)]
Title = Annotated[StrictStr, Field(min_length=1, max_length=500)]
Hash256 = Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")]
Number = Union[StrictInt, Annotated[float, Field(strict=True, allow_inf_nan=False)]]
NonBlankText = Annotated[StrictStr, Field(min_length=1, max_length=20000), AfterValidator(_non_blank)]
CriterionId = Annotated[StrictStr, Field(min_length=1, max_length=200), AfterValidator(_non_blank)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, allow_inf_nan=False)


class RevisionRef(StrictModel):
    object_id: UUIDText
    revision_id: UUIDText


class ActionTarget(RevisionRef):
    expected_version: Version


class ExpectedVersion(StrictModel):
    object_id: UUIDText
    expected_version: Version


class OutcomePayload(StrictModel):
    title: Title
    terms: dict[str, JsonValue] = Field(default_factory=dict)
    outcome_statement: StrictStr | None = None
    upstream_refs: list[RevisionRef] = Field(default_factory=list)


class CommitmentPayload(StrictModel):
    title: Title
    terms: dict[str, JsonValue]
    required_assignment_ids: Annotated[list[UUIDText], Field(min_length=2, max_length=2)]
    upstream_refs: Annotated[list[RevisionRef], Field(min_length=1)]

    @model_validator(mode="after")
    def distinct_parties_and_refs(self) -> "CommitmentPayload":
        if len(set(self.required_assignment_ids)) != 2:
            raise ValueError("two distinct required assignments are required")
        if len({ref.object_id for ref in self.upstream_refs}) != len(self.upstream_refs):
            raise ValueError("duplicate upstream objects")
        return self


class FeedbackPayload(StrictModel):
    title: Title
    description: Annotated[StrictStr, Field(min_length=1, max_length=20000)]


class DecisionPayload(StrictModel):
    title: Title
    statement: Annotated[StrictStr, Field(min_length=1, max_length=20000)]


class RevisionChange(StrictModel):
    object_id: UUIDText
    from_revision_id: UUIDText
    to_revision_id: UUIDText

    @model_validator(mode="after")
    def changed(self) -> "RevisionChange":
        if self.from_revision_id == self.to_revision_id:
            raise ValueError("revision change must select a new revision")
        return self


class AdjustmentPayload(StrictModel):
    title: Title
    feedback_revision_id: UUIDText
    decision_revision_id: UUIDText
    # An empty shell is a proposal only and can never be applied.
    changes: list[RevisionChange]

    @model_validator(mode="after")
    def distinct_objects(self) -> "AdjustmentPayload":
        if len({change.object_id for change in self.changes}) != len(self.changes):
            raise ValueError("duplicate change object")
        return self


class ObservationPayload(StrictModel):
    title: Title
    metric_id: Annotated[StrictStr, Field(min_length=1, max_length=200)]
    value: Number
    unit: Annotated[StrictStr, Field(min_length=1, max_length=100)]
    valid_from: Timestamp
    valid_to: Timestamp | None = None
    upstream_refs: list[RevisionRef] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_window(self) -> "ObservationPayload":
        if self.valid_to and datetime.fromisoformat(self.valid_to) <= datetime.fromisoformat(self.valid_from):
            raise ValueError("valid_to must be later than valid_from")
        return self


class AcceptanceCriterion(StrictModel):
    criterion_id: CriterionId
    description: NonBlankText


class WorkItemPayload(StrictModel):
    title: Title
    execution_commitment_ref: RevisionRef
    dri_assignment_id: UUIDText
    acceptor_assignment_id: UUIDText
    acceptance_criteria: Annotated[list[AcceptanceCriterion], Field(min_length=1)]
    feedback_ref: RevisionRef | None = None
    due_at: Timestamp | None = None

    @model_validator(mode="after")
    def distinct_criteria(self) -> "WorkItemPayload":
        ids = [criterion.criterion_id for criterion in self.acceptance_criteria]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate acceptance criterion ids")
        return self


BusinessPayload = Union[
    CommitmentPayload, FeedbackPayload, DecisionPayload,
    AdjustmentPayload, ObservationPayload, OutcomePayload, WorkItemPayload,
]


ObjectType = Literal[
    "CompanyOutcome", "BusinessCommitment", "ExecutionCommitment",
    "FeedbackThread", "ManagementAdjustment", "Decision", "MetricObservation",
    "WorkItem",
]


PAYLOAD_MODELS: dict[str, type[StrictModel]] = {
    "CompanyOutcome": OutcomePayload,
    "BusinessCommitment": CommitmentPayload,
    "ExecutionCommitment": CommitmentPayload,
    "FeedbackThread": FeedbackPayload,
    "ManagementAdjustment": AdjustmentPayload,
    "Decision": DecisionPayload,
    "MetricObservation": ObservationPayload,
    "WorkItem": WorkItemPayload,
}


class CreateObjectParams(StrictModel):
    object_type: ObjectType
    domain_id: UUIDText
    payload: BusinessPayload
    valid_from: Timestamp | None = None

    @model_validator(mode="before")
    @classmethod
    def select_payload(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("object_type"), str) and data["object_type"] in PAYLOAD_MODELS:
            data = dict(data)
            data["payload"] = PAYLOAD_MODELS[data["object_type"]].model_validate(data.get("payload"))
        return data


class ProposeRevisionParams(StrictModel):
    payload: BusinessPayload
    bundle_id: UUIDText | None = None


class AcceptCommitmentParams(StrictModel):
    party_assignment_id: UUIDText
    understanding: Annotated[StrictStr, Field(min_length=10)]
    accepted_terms_hash: Hash256


class ActivateCommitmentParams(StrictModel):
    handshake_record_ids: Annotated[list[UUIDText], Field(min_length=2)]
    activation_policy_revision_id: UUIDText

    @model_validator(mode="after")
    def distinct(self) -> "ActivateCommitmentParams":
        if len(set(self.handshake_record_ids)) != len(self.handshake_record_ids):
            raise ValueError("duplicate handshake ids")
        return self


class ConfirmAdjustmentParams(StrictModel):
    decision_revision_id: UUIDText
    changes: Annotated[list[RevisionChange], Field(min_length=1)]
    feedback_revision_id: UUIDText

    @model_validator(mode="after")
    def distinct(self) -> "ConfirmAdjustmentParams":
        if len({change.object_id for change in self.changes}) != len(self.changes):
            raise ValueError("duplicate change object")
        return self


class ConfirmClosureParams(StrictModel):
    acceptance_record_id: UUIDText
    resolution_decision_revision_id: UUIDText
    closure_evidence_revision_ids: Annotated[list[UUIDText], Field(min_length=1)]
    disposition: Literal["resolved", "dismissed", "no_change"]
    closure_note: Annotated[StrictStr, Field(min_length=10)]

    @model_validator(mode="after")
    def distinct(self) -> "ConfirmClosureParams":
        if len(set(self.closure_evidence_revision_ids)) != len(self.closure_evidence_revision_ids):
            raise ValueError("duplicate evidence revisions")
        return self


class RouteFeedbackParams(StrictModel):
    responsible_assignment_id: UUIDText


class RecordAcceptanceParams(StrictModel):
    decision_revision_id: UUIDText
    evidence_revision_ids: Annotated[list[UUIDText], Field(min_length=1)]
    verification_result: Literal["accepted", "changes_requested"]

    @model_validator(mode="after")
    def distinct(self) -> "RecordAcceptanceParams":
        if len(set(self.evidence_revision_ids)) != len(self.evidence_revision_ids):
            raise ValueError("duplicate evidence revisions")
        return self


class RequestFeedbackAcceptanceParams(StrictModel):
    decision_revision_id: UUIDText


class RevokeAssignmentParams(StrictModel):
    assignment_id: UUIDText


class SubmitDeliverableParams(StrictModel):
    title: Title
    summary: NonBlankText
    evidence_revision_ids: Annotated[list[UUIDText], Field(min_length=1)]
    responds_to_acceptance_id: UUIDText | None = None

    @model_validator(mode="after")
    def distinct_evidence(self) -> "SubmitDeliverableParams":
        if len(set(self.evidence_revision_ids)) != len(self.evidence_revision_ids):
            raise ValueError("duplicate evidence revisions")
        return self


class CriterionResult(StrictModel):
    criterion_id: CriterionId
    result: Literal["passed", "failed"]
    note: NonBlankText


class ReviewDeliverableParams(StrictModel):
    deliverable_revision_id: UUIDText
    delivery_payload_hash: Hash256
    verification_result: Literal["accepted", "changes_requested"]
    criterion_results: Annotated[list[CriterionResult], Field(min_length=1)]
    review_note: NonBlankText

    @model_validator(mode="after")
    def distinct_criteria(self) -> "ReviewDeliverableParams":
        ids = [result.criterion_id for result in self.criterion_results]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate criterion result ids")
        return self


class RecordOutcomeAssessmentParams(StrictModel):
    assessment_result: Literal["achieved", "not_achieved", "inconclusive"]
    observation_revision_ids: Annotated[list[UUIDText], Field(min_length=1)]
    evidence_revision_ids: Annotated[list[UUIDText], Field(min_length=1)]
    assessment_note: NonBlankText
    delivery_acceptance_ids: list[UUIDText] = Field(default_factory=list)

    @model_validator(mode="after")
    def distinct_references(self) -> "RecordOutcomeAssessmentParams":
        for field in ("observation_revision_ids", "evidence_revision_ids", "delivery_acceptance_ids"):
            values = getattr(self, field)
            if len(set(values)) != len(values):
                raise ValueError(f"duplicate {field}")
        return self


class EmptyParams(StrictModel):
    pass


ACTION_PARAMS: dict[str, type[BaseModel]] = {
    "create_object": CreateObjectParams,
    "propose_revision": ProposeRevisionParams,
    "accept_commitment": AcceptCommitmentParams,
    "activate_commitment": ActivateCommitmentParams,
    "confirm_adjustment": ConfirmAdjustmentParams,
    "confirm_closure": ConfirmClosureParams,
    "route_feedback": RouteFeedbackParams,
    "accept_feedback": EmptyParams,
    "investigate_feedback": EmptyParams,
    "confirm_decision": EmptyParams,
    "confirm_outcome": EmptyParams,
    "record_acceptance": RecordAcceptanceParams,
    "request_feedback_acceptance": RequestFeedbackAcceptanceParams,
    "reopen_feedback": EmptyParams,
    "revoke_assignment": RevokeAssignmentParams,
    "accept_work_item": EmptyParams,
    "submit_deliverable": SubmitDeliverableParams,
    "review_deliverable": ReviewDeliverableParams,
    "record_outcome_assessment": RecordOutcomeAssessmentParams,
}

ActionType = Literal["create_object", "propose_revision", "accept_commitment", "activate_commitment",
                     "confirm_adjustment", "confirm_closure", "route_feedback", "accept_feedback",
                     "investigate_feedback", "confirm_decision", "confirm_outcome", "record_acceptance",
                     "request_feedback_acceptance", "reopen_feedback", "revoke_assignment",
                     "accept_work_item", "submit_deliverable", "review_deliverable",
                     "record_outcome_assessment"]
ActionParams = Union[CreateObjectParams, ProposeRevisionParams, AcceptCommitmentParams,
                     ActivateCommitmentParams, ConfirmAdjustmentParams, ConfirmClosureParams,
                     RouteFeedbackParams, RecordAcceptanceParams, RequestFeedbackAcceptanceParams,
                     RevokeAssignmentParams, SubmitDeliverableParams, ReviewDeliverableParams,
                     RecordOutcomeAssessmentParams, EmptyParams]


from .world_v01_models import (ACTION_PARAMS as WORLD_V01_PARAMS, ACTION_TARGETS as WORLD_V01_TARGETS,
                               CONTRACT_VERSION as WORLD_V01_CONTRACT)
from .world_v02_models import (ACTION_PARAMS as WORLD_V02_PARAMS, ACTION_TARGETS as WORLD_V02_TARGETS,
                               CONTRACT_VERSION as WORLD_V02_CONTRACT)
from .world_v03_models import (ACTION_PARAMS as WORLD_V03_PARAMS, ACTION_TARGETS as WORLD_V03_TARGETS,
                               CONTRACT_VERSION as WORLD_V03_CONTRACT)
# world 各版本的动作目标表：同名动作按请求声明的契约版本解析，互不借用。
WORLD_TARGETS = {WORLD_V01_CONTRACT: WORLD_V01_TARGETS, WORLD_V02_CONTRACT: WORLD_V02_TARGETS,
                 WORLD_V03_CONTRACT: WORLD_V03_TARGETS}
# 0.3 的动作按票追加（world_v03_models），表还空着时不进下面的联合类型。
_WORLD_V03_TYPES = (Literal[tuple(WORLD_V03_PARAMS)],) if WORLD_V03_PARAMS else ()
ActionType = Union[(ActionType, Literal[tuple(WORLD_V01_PARAMS)], Literal[tuple(WORLD_V02_PARAMS)], *_WORLD_V03_TYPES)]
ActionParams = Union[(ActionParams, Union[tuple(WORLD_V01_PARAMS.values())],
                      Union[tuple(WORLD_V02_PARAMS.values())], *WORLD_V03_PARAMS.values())]


class ActionRequest(StrictModel):
    action_type: ActionType
    target: ActionTarget | None
    expected_versions: list[ExpectedVersion]
    idempotency_key: Annotated[StrictStr, Field(min_length=16, max_length=128)]
    reason: Annotated[StrictStr, Field(min_length=5)]
    params: ActionParams
    # Declares which action format the client understands; the server alone
    # decides the object's actual protocol.  Absent/null must never change the
    # legacy request_hash (model_dump(exclude_none=True)).
    contract_version: Annotated[StrictStr, Field(min_length=1, max_length=200)] | None = None
    # Method 0.1 run association is retired (#245), but world-app saves
    # model_dump(mode="json") of its commands and digests it, so saved commands
    # carry these two keys as null. Null-only keeps them readable and their
    # digests unchanged.
    run_ref: None = None
    step_key: None = None

    @model_validator(mode="before")
    @classmethod
    def select_params(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("action_type"), str):
            action_type = data["action_type"]
            if data.get("contract_version") == WORLD_V03_CONTRACT and action_type in WORLD_V03_PARAMS:
                data = dict(data)
                data["params"] = WORLD_V03_PARAMS[action_type].model_validate(data.get("params"))
            elif data.get("contract_version") == WORLD_V02_CONTRACT and action_type in WORLD_V02_PARAMS:
                data = dict(data)
                data["params"] = WORLD_V02_PARAMS[action_type].model_validate(data.get("params"))
            elif data.get("contract_version") == WORLD_V01_CONTRACT and action_type in WORLD_V01_PARAMS:
                data = dict(data)
                data["params"] = WORLD_V01_PARAMS[action_type].model_validate(data.get("params"))
            elif action_type in ACTION_PARAMS:
                data = dict(data)
                data["params"] = ACTION_PARAMS[action_type].model_validate(data.get("params"))
        return data

    @model_validator(mode="after")
    def envelope_rules(self) -> "ActionRequest":
        if (self.contract_version in WORLD_TARGETS or self.action_type in WORLD_V01_TARGETS
                or self.action_type in WORLD_V02_TARGETS or self.action_type in WORLD_V03_TARGETS):
            # world 动作只属于实现了它的 world 契约版本，world 契约下也只有该版本的 world 动作。
            targets = WORLD_TARGETS.get(self.contract_version, {})
            if self.action_type not in targets:
                raise ValueError("world actions require a world contract version that implements them")
            if bool(targets[self.action_type]) != (self.target is not None):
                raise ValueError("world action target does not match its typed contract")
        elif (self.action_type in {"create_object", "revoke_assignment"}) != (self.target is None):
            raise ValueError("target must be null only for create_object/revoke_assignment")
        if self.idempotency_key != self.idempotency_key.strip():
            raise ValueError("idempotency_key cannot have surrounding whitespace")
        ids = [item.object_id for item in self.expected_versions]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate expected-version objects")
        if self.target and self.target.object_id in ids:
            raise ValueError("target must not be duplicated in expected_versions")
        return self


def validated_payload(object_type: str, payload: Any) -> dict[str, Any]:
    """Revalidate proposals against the existing object's actual type."""
    model = PAYLOAD_MODELS.get(object_type)
    if model is None:
        raise ValueError("unsupported object type")
    if isinstance(payload, BaseModel):
        payload = payload.model_dump(mode="json", exclude_none=True)
    return model.model_validate(payload).model_dump(mode="json", exclude_none=True)


__all__ = [
    "ActionRequest", "ActionTarget", "ExpectedVersion",
    "validated_payload", "PAYLOAD_MODELS",
]


# ---------------------------------------------------------------- 响应（#20）：治理运行时的读写接口（routes.py 里非 /v1/world 的部分）
# 字段顺序同代码拼 dict 的顺序；表行（SELECT *）按表的列序。随协议增长的登记值（对象类型、生命周期状态、动作类型、角色、
# 协议与契约版本、record_origin）写 str：它们由迁移的 CHECK 与各协议模块共同决定，写成 Literal 会让加一个新类型的迁移
# 先把旧读面变成 500。代码里定死的小集合（解释状态、任务状态、凭证级别等）写 Literal。
# 回执的 result、修订的 payload、交付与评估的旧投影、冻结的上下文快照条目是别处产出或历史存下的 JSON，记作 dict。

InterpretationStatus = Literal["profile_unsupported", "read_unsupported", "world_v0_3", "world_v0_2", "world_v0_1",
                               "legacy_v0_2", "contract_a_metadata_read_only", "unsupported_protocol"]


class MethodProfileRef(ResponseModel):
    profile_id: str
    revision: str
    canonical_hash: str


class RegisteredProtocol(ResponseModel):
    """对象当前的协议登记与按当前支持登记得出的解释状态（protocol._metadata_dict）。"""
    registration_status: Literal["registered"]
    interpretation_status: InterpretationStatus
    protocol_id: str
    contract_version: str
    method_profile_ref: MethodProfileRef
    binding_version: int
    record_origin: str
    note: str


class UnregisteredProtocol(ResponseModel):
    """对象没有协议登记：明说没有，不按旧语义解释。"""
    registration_status: Literal["unregistered"]
    interpretation_status: Literal["unsupported_unregistered"]
    protocol_id: None
    contract_version: None
    method_profile_ref: None
    binding_version: None
    record_origin: None
    note: str


ProtocolMetadata = Annotated[RegisteredProtocol | UnregisteredProtocol, Field(discriminator="registration_status")]


class GovernedRevision(ResponseModel):
    """gov_object_revisions 的一行。"""
    revision_id: str
    scope_id: str
    object_id: str
    object_version: int
    payload: dict[str, Any]
    payload_hash: str
    bundle_id: str | None
    recorded_by: str
    action_id: str | None
    valid_from: str
    valid_to: str | None
    recorded_at: str


class GovernedRevisionRead(GovernedRevision):
    """取一个修订（GET /v1/objects/{object_id}/revisions/{revision_id}）：修订行加对象当前的协议登记。"""
    protocol: ProtocolMetadata


OutcomeAchievement = Literal["achieved", "not_achieved", "inconclusive", "not_assessed"]


class GovernedObject(ResponseModel):
    """取对象（GET /v1/objects/{object_id}）：gov_objects 的一行、协议登记、最新与生效修订。登记仍按旧 0.2 解释的，
    WorkItem、FeedbackThread、CompanyOutcome、Deliverable 各另带一份旧投影（readers.object_state），别的没有这些键。"""
    object_id: str
    scope_id: str
    domain_id: str
    object_type: str
    lifecycle_status: str
    object_version: int
    latest_revision_id: str | None
    effective_revision_id: str | None
    processing_cycle_id: str
    created_at: str
    updated_at: str
    protocol: ProtocolMetadata
    latest_revision: GovernedRevision | None
    effective_revision: GovernedRevision | None
    delivery: dict[str, Any] = None
    feedback: dict[str, Any] = None
    outcome_assessment: dict[str, Any] | None = None
    outcome_achievement: OutcomeAchievement = None
    delivery_review: dict[str, Any] | None = None


class ReceiptObjectVersion(ResponseModel):
    object_id: str
    object_version: int


class ActionReceipt(ResponseModel):
    """动作回执（service._receipt、readers.frozen_receipt）：执行动作与取回执给的是同一份。"""
    receipt_id: str
    action_type: str
    actor_id: str
    auth_epoch: int
    status: Literal["committed"]
    result: dict[str, Any]
    object_versions: list[ReceiptObjectVersion]
    effect_task_ids: list[str]
    recorded_at: str


class ReceiptEffect(ResponseModel):
    """回执派生的效果任务（runtime_tasks 的几列）。"""
    task_id: str
    state: Literal["queued", "in_progress", "retryable", "succeeded", "failed"]
    attempt: int
    error_code: str | None
    result: dict[str, Any] | None


class ActionReceiptRead(ResponseModel):
    """取回执（GET /v1/action-receipts/{receipt_id}）。"""
    receipt: ActionReceipt
    effects: list[ReceiptEffect]


class PreparedTarget(ResponseModel):
    object_id: str
    expected_version: int
    revision_id: str


class PreparedVersion(ResponseModel):
    object_id: str
    expected_version: int


class PreparedAction(ResponseModel):
    """准备动作（POST /v1/actions/prepare）：按当前版本补好的目标与依赖，不写任何东西；action_type 回显请求里的。"""
    action_type: str
    auth_epoch: int
    target: PreparedTarget | None
    expected_versions: list[PreparedVersion]


class ContextSourceEvidence(ResponseModel):
    bucket: str
    key: str
    version_id: str
    sha256: str
    length: int


class ContextSourceRef(ResponseModel):
    """选中版本引用的来源修订；来源是 EvidenceAsset 的另带存储位置。"""
    object_id: str
    revision_id: str
    payload_hash: str
    recorded_at: str
    evidence: ContextSourceEvidence = None


class ContextSelection(ResponseModel):
    """选进上下文包的对象版本（readers.context_pack）；CompanyOutcome 另带成果评估，Deliverable 另带交付评审。"""
    object_id: str
    object_type: str
    revision_id: str
    payload: dict[str, Any]
    payload_hash: str
    recorded_at: str
    valid_from: str
    valid_to: str | None
    source_refs: list[ContextSourceRef]
    protocol: ProtocolMetadata
    outcome_assessment: dict[str, Any] | None = None
    outcome_achievement: OutcomeAchievement = None
    delivery_review: dict[str, Any] | None = None
    delivery_status: Literal["accepted", "changes_requested", "submitted"] = None


class ContextExclusion(ResponseModel):
    object_id: str
    reason: Literal["protocol_interpretation_not_supported", "no_effective_revision_at_requested_times",
                    "source_not_known_at_requested_time"]
    protocol: ProtocolMetadata


class ContextPack(ResponseModel):
    """建上下文包（POST /v1/context-packs）。"""
    context_snapshot_id: str
    valid_at: str
    known_at: str
    selected: list[ContextSelection]
    excluded: list[ContextExclusion]
    recorded_at: str


class ContextSnapshot(ResponseModel):
    """取上下文快照（GET /v1/context-packs/{snapshot_id}）：selected、excluded 是建包当时冻结在 gov_context_snapshots
    里的 JSON，各版本存进去的键不同（早先的条目没有 protocol），原样返回，所以记作 dict。"""
    context_snapshot_id: str
    valid_at: str
    known_at: str
    selected: list[dict[str, Any]]
    excluded: list[dict[str, Any]]
    recorded_at: str


class EvidenceUploaded(ResponseModel):
    """上传证据（POST /v1/evidence-assets）；同键重放返回原结果，键相同。"""
    object_id: str
    revision_id: str
    payload_hash: str
    sha256: str
    length: int
    version_id: str
    referenced_object_ids: list[str]
    receipt_id: str
    recorded_at: str


class ClaimedCredential(ResponseModel):
    """领凭证（POST /v1/credentials/claim）：gov_claim_credential 的 jsonb 结果（按 jsonb 的键序）加新凭证 token。
    路由直接返回 JSONResponse，FastAPI 不拿这个模型校验，只用它写契约。"""
    scope_id: str
    invite_id: str
    expires_at: str | None
    access_level: Literal["full", "read"]
    principal_id: str
    credential_id: str
    token: str


class CallerPrincipal(ResponseModel):
    principal_id: str
    display_name: str
    principal_type: Literal["human", "agent"]


class CallerCredential(ResponseModel):
    access_level: Literal["full", "read"]
    expires_at: str | None
    last_used_at: str | None
    last_used_client: str | None


class CallerScope(ResponseModel):
    scope_id: str
    tenant_id: str
    company_id: str
    company_name: str | None


class CallerAssignment(ResponseModel):
    domain_id: str
    domain_name: str
    role: str
    valid_to: str | None


class ServiceInfo(ResponseModel):
    """本服务的版本与内部构建号（service_info）：取不到的是 null。"""
    version: str | None
    build: str | None


class WhoAmI(ResponseModel):
    """调用者是谁（GET /v1/whoami，readers.whoami）。"""
    principal: CallerPrincipal
    credential: CallerCredential
    scope: CallerScope
    assignments: list[CallerAssignment]
    service: ServiceInfo


# ---- 工作台读（workbench-read/0.1，workbench.py）

class ObjectTypeEntry(ResponseModel):
    object_type: str
    label: str
    creation_mode: Literal["generic_action", "dedicated_action", "control_plane_only"]
    description: str
    reference_fields: list[str]
    payload_schema: dict[str, Any] | None
    versioning: str


class ObjectTypeCatalog(ResponseModel):
    schema_version: Literal["workbench-read/0.1"]
    items: list[ObjectTypeEntry]


class DomainItem(ResponseModel):
    domain_id: str
    name: str


class DomainList(ResponseModel):
    items: list[DomainItem]
    next_cursor: str | None


class ObjectListItem(ResponseModel):
    object_id: str
    domain_id: str
    object_type: str
    lifecycle_status: str
    object_version: int
    latest_revision_id: str | None
    effective_revision_id: str | None
    created_at: str
    title: str | None
    protocol: ProtocolMetadata


class ObjectList(ResponseModel):
    items: list[ObjectListItem]
    next_cursor: str | None


class RevisionListItem(ResponseModel):
    revision_id: str
    object_id: str
    object_version: int
    payload_hash: str
    recorded_at: str
    valid_from: str
    valid_to: str | None
    is_latest: bool
    is_effective: bool


class RevisionList(ResponseModel):
    items: list[RevisionListItem]
    next_cursor: str | None
    protocol: ProtocolMetadata


class ExactRevision(ResponseModel):
    object_id: str
    revision_id: str


class RelationItem(ResponseModel):
    relation_type: Literal["source_reference"]
    source_ref: ExactRevision
    target_ref: ExactRevision
    target_type: str


class RelationList(ResponseModel):
    source_ref: ExactRevision
    items: list[RelationItem]
    next_cursor: str | None
    protocol: ProtocolMetadata


class ObjectReceiptItem(ResponseModel):
    receipt_id: str
    action_type: str
    actor_id: str
    status: Literal["committed"]
    recorded_at: str


class ObjectReceiptList(ResponseModel):
    items: list[ObjectReceiptItem]
    next_cursor: str | None
    protocol: ProtocolMetadata


class ResponsibilityAssignment(ResponseModel):
    assignment_id: str
    principal_id: str
    display_name: str
    role: str
    domain_id: str
    current_assignment_active: bool


class ObjectResponsibility(ResponseModel):
    """WorkItem 冻结的 DRI 与验收人指派解析成的最小身份投影（workbench.responsibility）。"""
    object_id: str
    baseline_revision_id: str
    dri: ResponsibilityAssignment
    acceptor: ResponsibilityAssignment
    protocol: ProtocolMetadata
