"""Only personal notification consent and finite operational controls."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, StrictInt, StrictStr, model_validator

from . import canon
from .strict_types import ResponseModel
from .world_app_common import Binding, DialogueConfirmation
from .world_app_sources_models import BindingView, SourceModel, Fingerprint


class Empty(SourceModel):
    pass


class BindingRequest(SourceModel):
    interface_version: Literal["world-source-notifications/0.1"]
    challenge_id: UUID
    binding: Binding
    app_id: Annotated[StrictStr, Field(pattern=r"^cli_[A-Za-z0-9_]{1,100}$")]
    open_id: Annotated[StrictStr, Field(pattern=r"^ou_[A-Za-z0-9_]{1,128}$")]
    tenant_key: Annotated[StrictStr, Field(min_length=1, max_length=200)]
    purpose: Literal["personal_source_issue_notifications"]
    digest: Fingerprint

    @model_validator(mode="after")
    def exact_request(self):
        if self.digest != canon.digest(self.model_dump(mode="json", exclude={"digest"})):
            raise ValueError("Keep the exact provider-verified personal destination.")
        return self


class ConfirmBinding(SourceModel):
    request: BindingRequest
    confirmation: DialogueConfirmation

    @model_validator(mode="after")
    def same_binding(self):
        if self.confirmation.approved_digest != self.request.digest:
            raise ValueError("Confirm this exact recipient and personal notification purpose.")
        return self


class Version(SourceModel):
    expected_version: Annotated[StrictInt, Field(ge=1)]


class Enable(SourceModel):
    selection_version: Annotated[StrictInt, Field(ge=1)]


# 提醒状态的取值集合，WatchState 与响应里的 SourceNoticeWatchState 共用，免得两边不一致。
IssueKind = Literal["coverage_gap", "coverage_unknown", "needs_person"]
PendingBasis = Literal["source", "run"]
WatchPhase = Literal["idle", "open", "recovered", "suppressed"]
DeliveryState = Literal["idle", "queued", "sending", "delivered", "retryable", "delivery_unknown", "blocked"]
NoticePhase = Literal["open", "recovered"]


class WatchState(SourceModel):
    enabled: StrictBool = True
    issue_id: UUID | None = None
    kind: IssueKind | None = None
    pending_basis: PendingBasis | None = None
    problem_since: AwareDatetime | None = None
    last_observation_at: AwareDatetime | None = None
    last_run_id: UUID | None = None
    phase: WatchPhase = "idle"
    delivery_state: DeliveryState = "idle"
    message_id: Annotated[StrictStr, Field(pattern=r"^om_[A-Za-z0-9_]{1,128}$")] | None = None
    send_key: UUID | None = None
    intended_phase: NoticePhase | None = None
    intended_text: Annotated[StrictStr, Field(max_length=2000)] | None = None
    sent_phase: NoticePhase | None = None
    error_code: Annotated[StrictStr, Field(pattern=r"^[a-z_]{1,100}$")] | None = None
    checked_at: AwareDatetime | None = None


# ---------------------------------------------------------------- 响应（#20）：字段顺序同 world_app_source_notifications 拼 dict 的顺序

class SourceNoticeProvider(ResponseModel):
    """飞书核验出的本人收件身份（feishu_source_notifications.verify_identity），绑定里原样存着。"""
    app_id: str
    open_id: str
    tenant_key: str


class SourceNoticeBinding(ResponseModel):
    """本人提醒绑定的最新一版（binding_view）。状态只由迁移 0049 的确认函数写 active、撤销接口写 revoked。"""
    binding_id: str
    version: int
    status: Literal["active", "revoked"]
    provider: SourceNoticeProvider
    verified_by: Literal["official_feishu_login_and_current_world_person"]
    recorded_at: str


class SourceNoticeConnection(ResponseModel):
    provider: Literal["feishu"]
    adapter: Literal["official_oauth_and_im"]
    status: Literal["not_configured", "identity_verified", "unverified"]
    binding: SourceNoticeBinding | None
    delivery: Literal["requires_provider_receipt"]
    business_completion: Literal["not_granted"]
    maintenance_delay_seconds: int


class SourceNoticeChallenge(ResponseModel):
    """发起飞书核验：只给登录地址，绑定没有生效。"""
    challenge_id: str
    authorization_url: str
    status: Literal["provider_login_required"]
    binding_activated: Literal[False]


class SourceNoticeBindingProposal(ResponseModel):
    """核验通过且未过期时待本人确认的绑定请求，即 BindingRequest 的 JSON 形。"""
    interface_version: Literal["world-source-notifications/0.1"]
    challenge_id: str
    binding: BindingView
    app_id: str
    open_id: str
    tenant_key: str
    purpose: Literal["personal_source_issue_notifications"]
    digest: str


class SourceNoticeChallengeRead(ResponseModel):
    challenge_id: str
    # 迁移 0049：发起写 pending，回跳认领写 verifying，核验结果写 verified 或 failed，确认绑定写 consumed。
    status: Literal["pending", "verifying", "verified", "failed", "consumed"]
    request: SourceNoticeBindingProposal | None
    error_code: str | None
    binding_activated: Literal[False]


class SourceNoticeBindingResult(ResponseModel):
    binding: SourceNoticeBinding


class SourceNoticeWatchState(ResponseModel):
    """提醒的运行状态：payload 去掉 intended_text。payload 每次都是 WatchState 整份写进去的，读的地方也按 WatchState
    严格解析，所以这里逐键写类型、不放行多余的键。"""
    enabled: bool
    issue_id: str | None
    kind: IssueKind | None
    pending_basis: PendingBasis | None
    problem_since: str | None
    last_observation_at: str | None
    last_run_id: str | None
    phase: WatchPhase
    delivery_state: DeliveryState
    message_id: str | None
    send_key: str | None
    intended_phase: NoticePhase | None
    sent_phase: NoticePhase | None
    error_code: str | None
    checked_at: str | None


class SourceNoticeWatch(ResponseModel):
    """一个来源提醒的最新一版（watch_view）。"""
    watch_id: str
    selection_id: str
    selection_version: int
    version: int
    binding_version: int
    created_at: str
    recorded_at: str
    state: SourceNoticeWatchState
    business_completion: Literal["not_granted"]
    coverage_currently_observed: Literal[False]


class SourceNoticeQueue(ResponseModel):
    """这个提醒排在 Runtime 队列里的那条检查任务（runtime_tasks 的两列）。"""
    state: Literal["queued", "in_progress", "retryable", "succeeded", "failed"]  # 迁移 0015 的 ck_runtime_task_state
    error_code: str | None


class SourceNoticeWatchResult(ResponseModel):
    watch: SourceNoticeWatch


class SourceNoticeWatchRead(ResponseModel):
    watch: SourceNoticeWatch | None
    queue: SourceNoticeQueue | None
    status: Literal["enabled", "not_enabled"]


class SourceNoticeWatchList(ResponseModel):
    items: list[SourceNoticeWatch]
    more: bool


class SourceNoticeWatchControl(ResponseModel):
    """停用、立即检查、重试。上一轮检查还在跑时不再排队，多给 check。"""
    watch: SourceNoticeWatch
    check: Literal["queued_or_in_progress"] = None
    business_completion: Literal["not_granted"]
