"""对话应用里本人有限的个人操作（/v1/world-app/personal-actions）的响应模型，以及路由与响应共用的接口版本和动作清单；
只有类型，不读不写。

字段顺序同 world_app_personal_routes 拼 dict 的顺序。回执、事件、对象读投影和各动作的参数是别处产出的大投影（readers、
world_v03_readers、world_v03_models），这里不重述，记作 dict；登记里的名称、角色、事件种类随登记走，写 str。
"""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field

from .strict_types import ResponseModel
from .task_writeback_models import TaskActionTarget, TaskExpectedVersion
from .world_app_sources_models import BindingView


INTERFACE_VERSION = "world-app-personal/0.1"
SupportedAction = Literal[
    "world_create_object", "world_assign", "world_assign_strategy_round", "world_mark_core_battle",
    "world_commit_period_goal", "world_confirm_period_goal", "world_reconfirm_period_goal",
    "world_commit_mission", "world_confirm_mission", "world_reconfirm_mission",
    "world_confirm_long_term_goal", "world_reconfirm_long_term_goal", "world_agree_strategy",
    "world_confirm_strategy", "world_reconfirm_strategy", "world_confirm_review",
    "world_confirm_task_plan", "world_confirm_checkpoint_change", "world_confirm_task_change",
    "world_start", "world_deliver", "world_confirm_completion", "world_reopen", "world_cancel",
    "world_grant_delegation", "world_revoke_delegation",
]


class PersonalRequiredAuthority(ResponseModel):
    recorded_by: str
    roles: list[str] | None
    policy: str


class PersonalActionSpec(ResponseModel):
    action_type: SupportedAction
    display_name: str
    target_types: list[str]
    required_authority: PersonalRequiredAuthority


class PersonalActionCatalog(ResponseModel):
    """本人能做的操作（GET /v1/world-app/personal-actions）。"""
    interface_version: Literal[INTERFACE_VERSION]
    identity: Literal["current_human_only"]
    actions: list[PersonalActionSpec]
    unsupported: list[Literal["credential_or_identity_management"]]
    confirmation: str


class PersonalBaselineView(ResponseModel):
    projection_digest: str
    event_count: int


class PersonalCommandView(ResponseModel):
    """一个已校验的 world 0.3 ActionRequest 按 JSON 导出的样子；params 由各动作的参数模型定，这里不重述。"""
    action_type: SupportedAction
    target: TaskActionTarget | None
    expected_versions: list[TaskExpectedVersion]
    idempotency_key: str
    reason: str
    params: dict[str, Any]
    contract_version: Literal["world/0.3"]
    run_ref: None
    step_key: None


class PersonalRequestView(ResponseModel):
    """本人在对话里审的那一份请求（即 world_app_personal_routes.PersonalRequest），原样交回 actions、verify。"""
    interface_version: Literal[INTERFACE_VERSION]
    binding: BindingView
    command: PersonalCommandView
    baseline: PersonalBaselineView | None
    digest: str


class PersonalImpact(ResponseModel):
    action: str
    event_kind: str
    class_: str = Field(alias="class")


class PersonalAssignee(ResponseModel):
    principal_id: str
    display_name: str


class PreparedPersonalAction(ResponseModel):
    """准备个人操作（POST /v1/world-app/personal-actions/prepare）。"""
    status: Literal["requires_confirmation"]
    request: PersonalRequestView
    before: dict[str, Any] | None
    proposed: dict[str, Any]
    required_authority: PersonalRequiredAuthority
    impact: PersonalImpact
    assignee: PersonalAssignee = None
    requires_current_dialogue_confirmation: Literal[True]


class PersonalWithheld(ResponseModel):
    kind: Literal["current_objects"]
    count: int
    reason: Literal["not_visible"]


class PersonalActionResult(ResponseModel):
    """提交后按回执读回了记下的事件与涉及的对象；withheld 只在装了读策略的 scope 上给。"""
    receipt: dict[str, Any]
    readback: Literal["verified", "mismatch"]
    status: Literal["written_verified", "committed_unverified", "written_withdrawn", "written_with_later_changes"]
    event: dict[str, Any] | None
    current_objects: list[dict[str, Any]]
    current_changed: bool
    withheld: list[PersonalWithheld] = None


class PersonalActionUnavailable(ResponseModel):
    """已提交，但提交后的读回没能做。"""
    receipt: dict[str, Any]
    readback: Literal["unavailable"]
    status: Literal["committed_unverified"]


# 执行个人操作（POST /v1/world-app/personal-actions/actions）。
AppliedPersonalAction = Annotated[PersonalActionResult | PersonalActionUnavailable, Field(discriminator="readback")]


class PersonalActionNotRecorded(ResponseModel):
    recorded: Literal[False]
    status: Literal["source_changed", "not_recorded"]
    stale_baseline: bool


class PersonalActionVerified(PersonalActionResult):
    recorded: Literal[True]


# 核对个人操作（POST /v1/world-app/personal-actions/verify）。
PersonalActionVerification = PersonalActionNotRecorded | PersonalActionVerified
