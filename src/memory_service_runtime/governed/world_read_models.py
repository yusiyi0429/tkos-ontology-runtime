"""world 读面（/v1/world/* 的读）成功响应的模型（#20）：取对象、取状态、取事件、取子对象、取上下文、列对象、事件检索、
等我记的门、名册与客户端清单。只有类型，不读不写。

路由按对象绑定的契约版本分派到 0.1、0.2（含带 view=world/0.2 读 0.1 对象，world_v02_legacy）与 0.3 的读侧，所以一个接口
的响应是几个版本投影的联合（文件末尾）。0.2 与 0.3 的读投影大半同形，共用的部件只能放在不带版本号的模块里（各版本的
*_models 不许互相 import，见 pyproject 的 world-v0N-direct），所以这几个版本的读投影都放在这里。

- 字段顺序同各读侧拼 dict 的顺序；装了读策略的 scope 上 world_read_policy 整形后多出的键给默认值（没装、shadow 时不出现）。
- 值已是 JSON 原生（db.jsonable 把 UUID、时刻转成文本），id 与时刻写 str。登记与库里来的取值（事件种类、生命周期状态、
  块类、角色等）写 str，不在这里重抄登记；读侧代码里写死的封闭集合用 Literal。
- 修订载荷与事件里存的 JSON（钉定引用、组件、块值、事件正文、组件台账、外部引用）读回时原样透传、再加上读侧算的键：
  这几层 extra=allow（``_Stored``），读侧按键取的写成必有，没取的写成可缺省。只增的历史行里各版本存进去的键可能多也可能
  少，按某一版 forbid 会让读旧行变成 500。
- 键随登记或载荷变的部分（属性、一轮的候选补丁、事件 detail）记作 dict；取上下文的各层与形成时带入是另一份大投影
  （world_v0N_context），这里只写外壳、检索计划、六问覆盖与用量，层记作 dict。
"""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field

from .strict_types import ResponseModel
from .world_v01_models import CONTRACT_VERSION as V01
from .world_v02_models import CONTRACT_VERSION as V02
from .world_v03_models import CONTRACT_VERSION as V03


class _Stored(ResponseModel):
    """载荷或事件里存的 JSON 读回的那一层：多出来的键原样透传（见模块说明）。"""
    model_config = ConfigDict(extra="allow")


# ------------------------------------------------------------ 引用（契约第 5 节）：钉定结构加业务形式 ref
class WorldPin(_Stored):
    """对象、块或组件形式的钉定引用读回的样子。"""
    object_id: str
    object_version: int
    revision_id: str
    block: str | None
    component: str | None
    ref: str


class WorldEventPin(_Stored):
    """事件形式的钉定引用读回的样子。"""
    event_id: str
    ref: str


WorldRefPin = WorldPin | WorldEventPin


class WorldRelationPin(WorldPin):
    """关系与 referenced_by 的对端。装了 enforce 读策略时，只凭 R4c 看见的对端另带它正式内容指针那一修订的标题。"""
    title: str = None


# ------------------------------------------------------------ 块与组件（契约第 3.2、4 节）
class WorldComponent(_Stored):
    """块里的一个组件：存的组件（外壳七项，属性按登记）加它的组件引用 ref；适用范围与引用两种形式都给。"""
    id: str
    type: str
    scope: WorldPin | None
    text: str = None
    refs: list[WorldRefPin]
    artifacts: list[str] = None
    attributes: dict[str, Any] = None
    ref: str


class WorldProjectedComponent(WorldComponent):
    """投影项里的组件，另给钉到下级对象最新修订的组件引用。"""
    pinned: WorldPin


class WorldBlockValue(_Stored):
    """块值：存的块值，组件与引用换成读回的样子。0.2 视图读 0.1 对象时组件为空列表。"""
    text: str
    artifacts: list[str] = None
    components: list[WorldComponent]
    refs: list[WorldRefPin]


class WorldBlock(ResponseModel):
    """一个块读回的样子；空块的 value 为 null，text 是标准句。"""
    id: str
    display_name: str
    kind: str
    class_: str | None = Field(alias="class")  # 0.2 视图读 0.1 对象时为 null
    value: WorldBlockValue | None
    empty: bool
    text: str
    components: list[WorldComponent]
    ref: str


class WorldLedgerEntry(_Stored):
    """组件台账的一行。"""
    id: str
    type: str
    block: str
    added_in_version: int
    removed_in_version: int | None


class WorldExternalRef(_Stored):
    system: str
    id: str
    url: str | None = None


# ------------------------------------------------------------ 读投影的部件（0.2、0.3 共用）
class WorldCategory(ResponseModel):
    id: str
    display_name: str


class WorldPrincipal(ResponseModel):
    principal_id: str
    principal_type: Literal["human", "agent"]
    display_name: str


class WorldRelation(ResponseModel):
    """一个关系字段与它的值：单值关系是一个引用或 null，多值关系是列表。"""
    field: str
    relation: str
    value: WorldRelationPin | list[WorldRelationPin] | None


class WorldReferencedBy(ResponseModel):
    """指向这个对象的一条跨链关系：哪个字段、什么关系、源（对方的最新修订）与那条钉定引用。"""
    field: str
    relation: str
    source: WorldRelationPin
    target: WorldPin


class WorldProjectionItem(ResponseModel):
    object_id: str
    object_type: str
    type_display_name: str
    title: str
    ref: str
    pinned: WorldPin
    components: list[WorldProjectedComponent] = None  # 只有取组件的投影项（Mission 的 Task 预期）给


class WorldProjection(ResponseModel):
    """投影项（契约第 3.2、15.1 节）：读取时从下级对象投影，不存。"""
    id: Literal["task_expectations", "mission_refs"]
    display_name: str
    items: list[WorldProjectionItem]


class WorldFormalPointer(ResponseModel):
    lifecycle_status: str
    effective_revision_id: str | None


class WorldRound(ResponseModel):
    """进行中的一轮（Strategy 以外的有门对象）。"""
    opened_by_event_id: str
    stage: str
    candidate_event_id: str | None
    display_name: str
    candidate: dict[str, Any] | None


class WorldStrategyAgreement(ResponseModel):
    event_id: str
    principal_id: str
    object_version: int
    revision_id: str


class WorldStrategyRound(ResponseModel):
    """Strategy 进行中的一轮：另给被指定的人、这一轮里未撤回的 Agreement 与还差谁。"""
    opened_by_event_id: str
    stage: str
    display_name: str
    candidate_event_id: str | None
    candidate: dict[str, Any] | None
    designated: list[str]
    agreements: list[WorldStrategyAgreement]
    pending: list[str]


class WorldComponentChange(ResponseModel):
    block: str
    component_id: str
    change: Literal["added", "removed", "rewritten"]


class WorldMissionBaseline(ResponseModel):
    confirmed_event_id: str
    confirmed_version: int
    current_version: int
    changes: list[WorldComponentChange]


class WorldTaskPlanDraft(ResponseModel):
    status: Literal["草稿"]
    confirmed_event_id: None
    confirmed_version: None
    current_version: int
    changes: list[WorldComponentChange]


class WorldTaskPlanConfirmed(ResponseModel):
    status: Literal["已确认"]
    confirmed_event_id: str
    confirmed_version: int
    current_version: int
    changes: list[WorldComponentChange]


WorldTaskPlan = Annotated[WorldTaskPlanDraft | WorldTaskPlanConfirmed, Field(discriminator="status")]


class WorldPendingTaskChange(ResponseModel):
    since_version: int
    components: list[str]


class WorldObjectWithheld(ResponseModel):
    """读策略在读投影里扣下的条目（world_read_policy._shape_object）。"""
    kind: Literal["relations", "referenced_by", "projection", "blocks", "attributes"]
    count: int
    reason: Literal["not_visible", "formal_only", "not_formal_yet", "not_formal"]


class WorldV02Business(ResponseModel):
    """0.2 读投影的 business（也是带 view=world/0.2 读 0.1 对象时的样子）。"""
    object_id: str
    object_type: str
    type_display_name: str
    category: WorldCategory
    candidate: bool
    version: int
    revision_id: str
    object_version: int
    title: str
    attributes: dict[str, Any]
    relations: list[WorldRelation]
    referenced_by: list[WorldReferencedBy]
    supersedes: WorldPin | None
    blocks: list[WorldBlock]
    component_ledger: list[WorldLedgerEntry]
    projection: WorldProjection | None
    formal: WorldFormalPointer
    round: WorldRound | WorldStrategyRound | None


class WorldBusiness(WorldV02Business):
    """0.3 读投影的 business：另给 Mission 的基线、Task 的计划确认与待 Mission DRI 确认的改动（其余类型为 null）；装了
    enforce 读策略时另给调用者的级别与扣下的条目。"""
    baseline: WorldMissionBaseline | None
    plan_confirmation: WorldTaskPlan | None
    pending_change: WorldPendingTaskChange | None
    access: Literal["full", "formal"] = None
    withheld: list[WorldObjectWithheld] = None


class WorldResponsible(ResponseModel):
    """责任人规则（登记 responsible，键按登记）与按它解析出的人。"""
    role: str | None = None  # 按角色解析的类型给；0.2 视图读 0.1 对象时 0.1 登记总有这一项，按属性解析的为 null
    roles: dict[str, str] = None  # 0.2、0.3 按属性解析的类型给：身份类型 → 须持的角色
    source: Literal["role", "attribute"]
    principals: list[WorldPrincipal]


class WorldDelegation(ResponseModel):
    event_id: str
    ref: str
    grantor: WorldPrincipal
    delegate: WorldPrincipal
    families: list[str]
    domain_ids: list[str]
    valid_until: str
    granted_at: str


class WorldIdentity(ResponseModel):
    responsible: WorldResponsible
    delegations: list[WorldDelegation]


class WorldLifecycleState(ResponseModel):
    """生命周期的状态与推出它的事件。"""
    status: str
    display_name: str
    event_id: str | None


class WorldUpgradedFrom(ResponseModel):
    contract_version: Literal[V02]
    status: str
    display_name: str
    event_id: str | None


class WorldLifecycle(WorldLifecycleState):
    """0.3 的生命周期：升级过、还停在种子段且映射改了状态的对象另给升级前的状态。"""
    upgraded_from: WorldUpgradedFrom | None


class WorldOpenIssue(ResponseModel):
    component_id: str
    issue_ref: WorldPin
    text: str
    core_question: str
    responsible_hint: str | None
    as_of: str
    lifecycle: WorldLifecycleState
    route_target: WorldPrincipal | None
    owner: WorldPrincipal | None


class WorldPayloadType(ResponseModel):
    id: str
    display_name: str


class WorldSnapshot(ResponseModel):
    """一条状态快照读回的样子（契约第 7 节），标明未经确认。0.2 视图读 0.1 快照时生成者可能为 null。"""
    object_id: str
    object_type: Literal["StateSnapshot"]
    category: WorldCategory
    version: int
    revision_id: str
    ref: str
    title: str
    subject_ref: WorldPin
    as_of: str
    period: str | None
    generator: WorldPrincipal | None
    source_event_refs: list[WorldEventPin]
    payload_type: WorldPayloadType
    blocks: list[WorldBlock]
    unconfirmed: Literal[True]


class WorldConfirmedReview(ResponseModel):
    event_id: str
    ref: str
    confirmed_at: str
    principal: WorldPrincipal
    on_behalf_of: WorldPrincipal | None
    snapshot: WorldSnapshot


class WorldV02Records(ResponseModel):
    lifecycle: WorldLifecycleState | None
    latest_state: WorldSnapshot | None
    confirmed_review: WorldConfirmedReview | None
    open_issues: list[WorldOpenIssue]


class WorldRecords(ResponseModel):
    lifecycle: WorldLifecycle | None
    latest_state: WorldSnapshot | None
    confirmed_review: WorldConfirmedReview | None
    open_issues: list[WorldOpenIssue]


class WorldMethodProfileRef(ResponseModel):
    profile_id: str
    revision: str
    canonical_hash: str


class WorldProtocolMetadata(ResponseModel):
    """对象的协议元数据（protocol.read_metadata）：world 读侧只读已登记、按对应版本解释的对象。"""
    registration_status: Literal["registered"]
    interpretation_status: Literal["world_v0_1", "world_v0_2", "world_v0_3"]
    protocol_id: Literal["world"]
    contract_version: Literal[V01, V02, V03]
    method_profile_ref: WorldMethodProfileRef
    binding_version: int
    record_origin: str
    note: str


class WorldObject(ResponseModel):
    """0.3 业务对象的读投影（三组）。"""
    object_id: str
    business: WorldBusiness
    identity: WorldIdentity
    records: WorldRecords
    protocol: WorldProtocolMetadata


class WorldV02Object(ResponseModel):
    """0.2 业务对象的读投影，也是带 view=world/0.2 读 0.1 对象时的样子。"""
    object_id: str
    business: WorldV02Business
    identity: WorldIdentity
    records: WorldV02Records
    protocol: WorldProtocolMetadata


class WorldSnapshotObject(WorldSnapshot):
    """按 id 取到状态快照时的快照视图（0.2、0.3，含 0.2 视图读 0.1 快照）。"""
    protocol: WorldProtocolMetadata


# ------------------------------------------------------------ 事件（契约第 8.1 节）
class WorldEventOnBehalfOf(ResponseModel):
    principal_id: str
    display_name: str


class WorldExternalConfirmation(ResponseModel):
    external_record_id: str
    external_confirmed_at: str


class WorldEventContent(_Stored):
    """事件正文：存的正文（同块值，不带组件），引用换成读回的样子。"""
    text: str = None
    artifacts: list[str] = None
    components: list[dict[str, Any]] = None
    refs: list[WorldRefPin]


class WorldCitingEvent(ResponseModel):
    """正文引用这条事件的事件：记录者、记录时刻与正文首行（截断，空为 null）。"""
    event_id: str
    principal: WorldPrincipal
    recorded_at: str
    text: str | None


class WorldEvent(ResponseModel):
    """0.3 的一条事件（取事件与事件检索共用）。"""
    event_id: str
    scope_id: str
    kind: str
    class_: str = Field(alias="class")
    category: str | None
    outcome: str | None
    disposition: str | None
    subject_refs: list[WorldPin]
    principal: WorldPrincipal
    on_behalf_of: WorldEventOnBehalfOf | None
    external_confirmation: WorldExternalConfirmation | None
    occurred_at: str
    recorded_at: str
    late: bool
    content: WorldEventContent | None
    readable_text: str | None
    detail: dict[str, Any] | None
    action: str
    action_id: str
    supersedes_event_id: str | None
    corrected_by: list[str]
    withdrawn_by: list[str]
    cited_by: list[WorldCitingEvent]


class WorldV02Event(ResponseModel):
    """0.2 的一条事件。"""
    event_id: str
    scope_id: str
    kind: str
    class_: str = Field(alias="class")
    category: str | None
    outcome: str | None
    disposition: str | None
    subject_refs: list[WorldPin]
    principal: WorldPrincipal
    on_behalf_of: WorldEventOnBehalfOf | None
    external_confirmation: WorldExternalConfirmation | None
    occurred_at: str
    recorded_at: str
    late: bool
    content: WorldEventContent | None
    detail: dict[str, Any] | None
    action: str
    action_id: str
    supersedes_event_id: str | None
    corrected_by: list[str]
    withdrawn_by: list[str]


class WorldObjectEvents(ResponseModel):
    object_id: str
    since: str | None
    events: list[WorldEvent]


class WorldV02ObjectEvents(ResponseModel):
    object_id: str
    since: str | None
    events: list[WorldV02Event]


class WorldObjectState(ResponseModel):
    """取状态（0.2、0.3，含 0.2 视图读 0.1 对象）。"""
    object_id: str
    as_of: str | None
    snapshot: WorldSnapshot | None


class WorldChild(ResponseModel):
    object_id: str
    object_type: str
    title: str
    version: int
    revision_id: str
    ref: str
    parent_ref: WorldPin


class WorldChildren(ResponseModel):
    object_id: str
    children: list[WorldChild]


# ------------------------------------------------------------ 0.1 的形状（world_v01_readers）
class WorldV01Pin(_Stored):
    """0.1 的钉定引用：对象或块形式，没有组件。"""
    object_id: str
    object_version: int
    revision_id: str
    block: str | None
    ref: str


class WorldV01BlockValue(_Stored):
    text: str
    artifacts: list[str] = None
    refs: list[WorldV01Pin]


class WorldV01Block(ResponseModel):
    id: str
    display_name: str
    kind: str
    value: WorldV01BlockValue | None
    empty: bool
    text: str
    ref: str


class WorldV01Relation(ResponseModel):
    field: str
    relation: str
    value: WorldV01Pin | list[WorldV01Pin] | None


class WorldV01ReferencedBy(ResponseModel):
    field: str
    relation: str
    source: WorldV01Pin
    target: WorldV01Pin


class _WorldV01ObjectView(ResponseModel):
    object_id: str
    object_type: str
    type_display_name: str
    version: int
    revision_id: str
    title: str
    attributes: dict[str, Any]
    blocks: list[WorldV01Block]
    relations: list[WorldV01Relation]
    referenced_by: list[WorldV01ReferencedBy]
    supersedes: WorldV01Pin | None
    object_version: int
    formal: WorldFormalPointer
    protocol: WorldProtocolMetadata
    lifecycle: WorldLifecycleState | None


class WorldV01SnapshotObject(_WorldV01ObjectView):
    """0.1 的状态快照：取对象的形状，标明未经确认（快照没有生命周期，为 null）。"""
    unconfirmed: Literal[True]


class WorldV01Object(_WorldV01ObjectView):
    """0.1 业务对象：另给最新状态快照。"""
    state: WorldV01SnapshotObject | None


class WorldV01EventContent(_Stored):
    text: str = None
    artifacts: list[str] = None
    refs: list[WorldV01Pin]


class WorldV01Event(ResponseModel):
    event_id: str
    kind: str
    action: str
    phase: str | None
    category: str | None
    outcome: str | None
    principal_id: str
    assignee: str | None
    action_id: str
    supersedes_event_id: str | None
    occurred_at: str
    recorded_at: str
    subject_refs: list[WorldV01Pin]
    content: WorldV01EventContent | None
    corrected_by: list[str]


class WorldV01ObjectEvents(ResponseModel):
    object_id: str
    since: str | None
    events: list[WorldV01Event]


class WorldV01ObjectState(ResponseModel):
    object_id: str
    as_of: str | None
    snapshot: WorldV01SnapshotObject | None


class WorldV01Child(ResponseModel):
    object_id: str
    object_type: str
    title: str
    version: int
    revision_id: str
    ref: str
    parent_ref: WorldV01Pin


class WorldV01Children(ResponseModel):
    object_id: str
    children: list[WorldV01Child]


# ------------------------------------------------------------ 列对象与事件检索（契约第 15.2 节、#201）
class WorldHeaderLifecycle(WorldLifecycleState):
    upgraded_from: WorldUpgradedFrom | None = None  # 只有绑在 0.3 的对象给


class WorldObjectHeader(ResponseModel):
    """对象头：类型名与生命周期按对象绑定的版本取。"""
    object_id: str
    object_type: str
    type_display_name: str
    category: WorldCategory
    title: str
    version: int
    revision_id: str
    object_version: int
    lifecycle: WorldHeaderLifecycle | None
    domain_id: str
    external_refs: list[WorldExternalRef]
    contract_version: Literal[V01, V02, V03]


class WorldObjectList(ResponseModel):
    items: list[WorldObjectHeader]
    next_cursor: str | None


class WorldEventSearch(ResponseModel):
    items: list[WorldEvent]
    next_cursor: str | None


# ------------------------------------------------------------ 等我记的门（#204，world_v03_gates）
class WorldGate(ResponseModel):
    action: str
    display_name: str
    event_kind: str
    recorded_by: str


class WorldUpstreamGate(ResponseModel):
    action: str
    display_name: str
    recorded_by: str


class WorldUpstreamLifecycle(ResponseModel):
    status: str
    display_name: str


class WorldUpstreamObject(ResponseModel):
    """上游对象的简头；状态快照没有生命周期，为 null。"""
    object_id: str
    object_type: str
    version: int
    title: str
    lifecycle: WorldUpstreamLifecycle | None


class WorldGateUpstream(ResponseModel):
    object: WorldUpstreamObject
    gate: WorldUpstreamGate | None


class WorldGateBlocker(ResponseModel):
    guard: str
    description: str
    waiting_on: list[WorldGateUpstream]


class WorldGateOutcome(ResponseModel):
    outcome: str | None
    recordable: bool
    blocked_by: list[WorldGateBlocker]


class WorldGateCandidateSource(ResponseModel):
    pins: str
    event_id: str | None
    snapshot: str | None


class WorldGateWaitingSince(ResponseModel):
    event_id: str
    recorded_at: str


class WorldPendingGate(ResponseModel):
    object: WorldObjectHeader
    gate: WorldGate
    recordable: bool
    outcomes: list[WorldGateOutcome]
    candidate_source: WorldGateCandidateSource
    waiting_since: WorldGateWaitingSince


class WorldGatesWithheld(ResponseModel):
    kind: Literal["gates", "waiting_on"]
    count: int
    reason: Literal["not_visible"]


class WorldPendingGates(ResponseModel):
    contract_version: Literal[V03]
    principal: WorldPrincipal
    gates: list[WorldPendingGate]
    optional: list[WorldPendingGate]
    withheld: list[WorldGatesWithheld] = None  # 装了 enforce 读策略时给


# ------------------------------------------------------------ 名册（ADR-0021，world_roster.view）
class WorldRosterScope(ResponseModel):
    scope_id: str
    tenant_id: str
    company_id: str


class WorldRosterFilters(ResponseModel):
    domain_ids: list[str] | None
    principal_ids: list[str] | None


class WorldRosterActivationMissing(ResponseModel):
    status: Literal["missing"]


class WorldRosterActivation(ResponseModel):
    status: Literal["installed"]
    policy_seq: int
    contract_version: str | None
    installed_at: str
    content_sha256: str
    actions: int


class WorldRosterDomain(ResponseModel):
    domain_id: str
    name: str
    created_at: str
    activation: Annotated[WorldRosterActivationMissing | WorldRosterActivation, Field(discriminator="status")]


class WorldRosterPrincipal(ResponseModel):
    principal_id: str
    principal_type: Literal["human", "agent"]
    display_name: str
    active: bool
    standing: Literal["effective", "no_role", "inactive"]
    created_at: str


class WorldRosterDomainRef(ResponseModel):
    domain_id: str
    name: str


class WorldRosterAssignment(ResponseModel):
    assignment_id: str
    principal: WorldPrincipal
    domain: WorldRosterDomainRef
    role: str
    valid_from: str
    valid_to: str | None
    status: Literal["in_force", "scheduled", "expired", "revoked", "suspended"]


class WorldRoster(ResponseModel):
    interface_version: Literal["world-roster/0.1"]
    scope: WorldRosterScope
    as_of: str
    status: Literal["current", "all"]
    filters: WorldRosterFilters
    domains: list[WorldRosterDomain]
    principals: list[WorldRosterPrincipal]
    assignments: list[WorldRosterAssignment]
    digest: str


# ------------------------------------------------------------ 客户端（world_client）
class WorldClientManifest(ResponseModel):
    version: str
    wheel: str
    sha256: str
    size: int


# ------------------------------------------------------------ 取上下文（契约第 15.3 节）：外壳、检索计划、六问覆盖与用量
class WorldContextStep(ResponseModel):
    """沿主干或多取一跳走的一步：从哪一层、经哪个字段、钉定的引用与实际读的那一版。"""
    from_: str = Field(alias="from")
    field: str
    pinned: str
    read: str


class WorldContextLink(ResponseModel):
    """列出、没有跟进去读的跨链关系。"""
    from_: str = Field(alias="from")
    field: str
    to: str


class WorldContextTaken(ResponseModel):
    kind: Literal["relations", "block", "hop", "snapshot", "event", "carried"]
    level: int
    key: str


class WorldContextTrimmed(ResponseModel):
    kind: Literal["block", "event", "relations", "hop", "snapshot"]
    level: int
    key: str
    reason: Literal["over_level_cap", "over_budget"]


class WorldContextWithheld(ResponseModel):
    """读策略扣下的条目（world_v03_context._shaped）：块与多取一跳另带引用，形成时带入另带是哪一项，其余带层号。"""
    kind: Literal["layers", "blocks", "snapshot", "events", "relations", "projection", "hop", "carried"]
    level: int = None
    ref: str = None
    item: Literal["company_review", "long_term_goals", "issues"] = None
    count: int
    reason: Literal["not_visible", "not_formal_yet", "stub_only", "formal_only", "role_required"]


class WorldContextPlan(ResponseModel):
    walked: list[WorldContextStep]
    hops: list[WorldContextStep]
    shown_not_followed: list[WorldContextLink]
    taken: list[WorldContextTaken]
    trimmed: list[WorldContextTrimmed]
    state_and_events_from_levels: list[int]
    over_budget: bool
    withheld: list[WorldContextWithheld] = None  # 0.3，装了 enforce 读策略时给
    read_as: str = None  # 0.3，代读时给被代的人


class WorldContextEvidence(ResponseModel):
    ref: str


class WorldContextAnswer(ResponseModel):
    question: str
    answered: bool
    evidence: list[WorldContextEvidence]
    gap: str | None


class WorldContextCoverage(ResponseModel):
    why: WorldContextAnswer
    what: WorldContextAnswer
    who: WorldContextAnswer
    now: WorldContextAnswer
    happened: WorldContextAnswer
    basis: WorldContextAnswer


class WorldContextUsage(ResponseModel):
    max_chars: int
    max_events_per_object: int
    recent_days: int
    window_start: str
    used_chars: int
    estimated_tokens: int
    over_budget: bool


class WorldContextPack(ResponseModel):
    contract_version: Literal[V02, V03]
    question: str
    start: str
    layers: list[dict[str, Any]]
    carried: dict[str, Any] | None
    markdown: str


class WorldContext(ResponseModel):
    """0.2、0.3 的取上下文。"""
    contract_version: Literal[V02, V03]
    context_pack_id: str
    created_at: str
    object_id: str
    question: str
    context_pack: WorldContextPack
    plan: WorldContextPlan
    coverage: WorldContextCoverage
    budget: WorldContextUsage


class WorldV01EventEvidence(ResponseModel):
    event_id: str


class WorldV01HappenedAnswer(ResponseModel):
    """0.1 的「发生了什么」按事件 id 给依据。"""
    question: str
    answered: bool
    evidence: list[WorldV01EventEvidence]
    gap: str | None


class WorldV01ContextCoverage(ResponseModel):
    why: WorldContextAnswer
    what: WorldContextAnswer
    who: WorldContextAnswer
    now: WorldContextAnswer
    happened: WorldV01HappenedAnswer
    basis: WorldContextAnswer


class WorldV01ContextPack(ResponseModel):
    question: str
    start: str
    layers: list[dict[str, Any]]
    markdown: str


class WorldV01Context(ResponseModel):
    """0.1 的取上下文：外壳与包里不写契约版本。"""
    context_pack_id: str
    created_at: str
    object_id: str
    question: str
    context_pack: WorldV01ContextPack
    plan: WorldContextPlan
    coverage: WorldV01ContextCoverage
    budget: WorldContextUsage


# ------------------------------------------------------------ 各接口的响应：按对象绑定的版本分派，是几个版本形状的联合
# 取对象（GET /v1/world/objects/{object_id}）：0.3 对象、按 id 取到的快照、0.2 对象（含 view=world/0.2 读 0.1 对象）、0.1 对象。
WorldObjectRead = WorldObject | WorldSnapshotObject | WorldV02Object | WorldV01Object | WorldV01SnapshotObject
# 取状态（GET /v1/world/objects/{object_id}/state）。
WorldStateRead = WorldObjectState | WorldV01ObjectState
# 取事件（GET /v1/world/objects/{object_id}/events）。
WorldEventsRead = WorldObjectEvents | WorldV02ObjectEvents | WorldV01ObjectEvents
# 取子对象（GET /v1/world/objects/{object_id}/children）。
WorldChildrenRead = WorldChildren | WorldV01Children
# 取上下文（POST /v1/world/objects/{object_id}/context）。
WorldContextRead = WorldContext | WorldV01Context
