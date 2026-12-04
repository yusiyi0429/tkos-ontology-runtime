"""公司取材（POST /v1/world/company-context）的请求与响应模型；只有类型，不读不写。

响应的字段顺序同 world_company_context.build 拼 dict 的顺序。对象读投影里的生命周期、关系、最新状态、问题与事件是别处
产出的大投影（world_v03_readers、world_read_policy），这里不重述，记作 dict。
"""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import list_query
from .strict_types import ResponseModel


INTERFACE_VERSION = "world-company-context/0.1"


class CompanyContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=2000)
    max_chars: int = Field(default=60000, ge=4000, le=200000)
    object_limit: int = Field(default=50, ge=1, le=100)
    recent_days: int = Field(default=30, ge=1, le=365)
    max_events_per_object: int = Field(default=5, ge=1, le=20)
    cursor: str | None = Field(default=None, max_length=list_query.MAX_CURSOR_LENGTH)

    @field_validator("question")
    @classmethod
    def concrete_question(cls, value):
        if not value.strip():
            raise ValueError("Ask a concrete meeting or collaboration question.")
        return value


AccessLevel = Literal["none", "stub", "formal", "full"]  # world_read_policy.Access 的名字


class CompanyContextScope(ResponseModel):
    scope_id: str
    tenant_id: str
    company_id: str


class CompanyMaterialBlock(ResponseModel):
    ref: str
    kind: str
    class_: str = Field(alias="class")
    text: str
    empty: bool
    value: dict[str, Any] | None


class CompanyMaterial(ResponseModel):
    """一个对象的材料；access、withheld 只在装了读策略、取对象按级整形过时才有。"""
    access: AccessLevel = None
    withheld: list[dict[str, Any]] = None
    ref: str
    object_id: str
    version: int
    revision_id: str
    object_type: str
    title: str
    domain_id: str
    responsible: dict[str, Any]
    lifecycle: dict[str, Any] | None
    formal: dict[str, Any]
    relations: list[dict[str, Any]]
    referenced_by: list[dict[str, Any]]
    blocks: list[CompanyMaterialBlock]
    latest_state: dict[str, Any] | None
    open_issues: list[dict[str, Any]]
    events: list[dict[str, Any]]


class CompanyContextPack(ResponseModel):
    markdown: str
    chars: int
    max_chars: int
    materials: list[CompanyMaterial]


class CompanyContextRetrieval(ResponseModel):
    inventory_complete: bool
    page_materials_complete: bool
    scanned_headers: int
    read_objects: int
    included_refs: list[str]
    next_cursor: str | None
    events_occurred_from: str
    events_occurred_to: str
    max_events_per_object: int
    external_materials: Literal["not_read_by_this_endpoint"]
    inventory_range: Literal["visible"] = None  # 读策略 enforce 时才有


class UnsupportedContractGap(ResponseModel):
    ref: str
    reason: Literal["unsupported_contract"]
    contract_version: str


class AccessWithheldGap(ResponseModel):
    ref: str
    reason: Literal["access_withheld"]
    access: AccessLevel
    withheld_count: int


class EventLimitGap(ResponseModel):
    ref: str
    reason: Literal["event_limit"]
    retrieve: Literal["world_get_events"]


class ObjectRecordGap(ResponseModel):
    ref: str
    reason: Literal["no_recorded_state", "responsible_unknown"]


class CompanyPageGap(ResponseModel):
    reason: Literal["company_page_only"]
    message: str


class CharacterBudgetGap(ResponseModel):
    reason: Literal["character_budget"]
    omitted_refs: list[str]
    retrieve: Literal["world_get_context"]


CompanyContextGap = Annotated[UnsupportedContractGap | AccessWithheldGap | EventLimitGap | ObjectRecordGap
                              | CompanyPageGap | CharacterBudgetGap, Field(discriminator="reason")]


class CompanyContext(ResponseModel):
    interface_version: Literal[INTERFACE_VERSION]
    scope: CompanyContextScope
    observed_at: str
    question: str
    context_pack: CompanyContextPack
    retrieval: CompanyContextRetrieval
    gaps: list[CompanyContextGap]
