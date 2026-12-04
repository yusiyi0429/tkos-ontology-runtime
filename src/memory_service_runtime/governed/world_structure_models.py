"""结构接口 world-structure/0.1 的数据形状（ADR-0022）。只有类型，不连库、不判权；规则在 world_structure。

三层形状，各有各的读者：
- 意图 ``Intent``：调用方写的，说要办什么，不带任何新建东西的 id。四种：加人（可同时开通登录）、改角色、建域、
  给已有的人开通登录。
- 步骤 ``Step``：服务端由意图展开的原子改动，新建的主体、指派、域、策略修订的 id 都已分配好。步骤进请求摘要，
  确认的是它；提交照步骤写库，重试写的还是同一批 id。
- 结构策略 ``PolicyContent``：谁凭哪个位置可以做哪几种步骤。数据，只有控制面能装。

步骤的种类就是权限的单位：``Operation`` 既是 Step 的判别值，也是策略里 grants[].operations 的取值，只此一张表。
登录的邮箱与配对码（ADR-0022 决定六）也在这里规范化：「第一次使用」页面生成配对码、结构核心展开步骤用同一份。

world 角色表以这里为准（``Role``、``WORLD_ROLES``），deploy/world-02/provision.py 引用它；world_v03_upgrade.WORLD_ROLES
是内容相同的另一份，tests/test_world_v03_upgrade.py 的相等断言钉住两者。

import 层：不进 governed-layers 的清单（同各 *_models）；只引 strict_types、canon、pydantic。
"""
from __future__ import annotations

import hashlib
from typing import Annotated, Any, Literal, Union, get_args

from pydantic import AfterValidator, AwareDatetime, BeforeValidator, Field, StringConstraints, model_validator

from . import canon
from .strict_types import CanonicalUUID, StrictModel

INTERFACE_VERSION = "world-structure/0.1"
POLICY_SCHEMA = "world-structure-policy/0.1"
WORLD_CONTRACT = "world/0.3"

Role = Literal["AGENT", "CEO", "DOMAIN_DRI", "IC", "MISSION_DRI", "OWNER", "VERIFIER"]
WORLD_ROLES: list[str] = list(get_args(Role))
PrincipalType = Literal["human", "agent"]
Operation = Literal["add_principal", "grant_role", "revoke_role", "set_role_expiry", "create_domain", "open_login"]

Hex64 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


def role_fits(principal_type: str, role: str) -> bool:
    """Agent 只持 AGENT，人不持 AGENT（ADR-0022 决定三）。"""
    return (role == "AGENT") == (principal_type == "agent")


def _trimmed(value: str) -> str:
    if value != value.strip():
        raise ValueError("no surrounding whitespace")
    return value


def _substantive(value: str) -> str:
    if len(value.strip()) < 5:
        raise ValueError("at least 5 characters besides surrounding whitespace")
    return value


def _not_a_number(value: Any) -> Any:
    if isinstance(value, (int, float)):
        raise ValueError("a time is ISO 8601 text with a time zone, not a number")
    if isinstance(value, str):
        try:
            float(value)
        except ValueError:
            return value
        raise ValueError("a time is ISO 8601 text with a time zone, not a number")
    return value


# 到期时间：带时区的 ISO 8601 文本。数字不收：pydantic 会把它当 Unix 时间，同 provision.py 对 spec 的要求。
Moment = Annotated[AwareDatetime, BeforeValidator(_not_a_number)]
# 库里 gov_principals.display_name、gov_domains.name 的 CHECK：首尾不留空白、1–200 字。
Name = Annotated[str, StringConstraints(min_length=1, max_length=200), AfterValidator(_trimmed)]
# gov_structure_changes.reason 的 CHECK：去首尾空白后 5–2000 字。
Reason = Annotated[str, StringConstraints(max_length=2000), AfterValidator(_substantive)]


def _folded_email(value: Any) -> Any:
    return value.strip().lower() if isinstance(value, str) else value


# 登录邮箱：去首尾空白、转小写，同控制面 issue-invite 与库里 gov_login_accounts.email 的 CHECK（3–254 字、一个 @ 两边
# 都不空、没有空白）。邮箱只当登录名，world 不发信。
Email = Annotated[str, BeforeValidator(_folded_email),
                  StringConstraints(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$")]

# 配对码：12 位 Crockford base32。输入宽松（大小写、连字符、空白都收，O 当 0、I 与 L 当 1），规范形式是 12 位大写。
PAIRING_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_PAIRING_ALIASES = str.maketrans("OIL", "011")


def _pairing_code(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    code = "".join(value.split()).replace("-", "").upper().translate(_PAIRING_ALIASES)
    if len(code) != 12 or any(ch not in PAIRING_ALPHABET for ch in code):
        raise ValueError("a pairing code is 12 Crockford base32 characters, as the first-use page showed it")
    return code


PairingCode = Annotated[str, BeforeValidator(_pairing_code)]


def pairing_digest(code: str) -> str:
    """配对码规范形式的 SHA-256（十六进制）：库里与步骤里都只有它。"""
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def _distinct(values: list) -> list:
    if len(set(values)) != len(values):
        raise ValueError("entries must be distinct")
    return values


# --------------------------------------------------------------------------- 结构策略（数据）
class Holder(StrictModel):
    """持有结构权限的位置：在这个域持这个角色、指派生效的人。只限人，这一条在代码里，不在数据里开关。"""
    domain_id: CanonicalUUID
    role: Role


class Grant(StrictModel):
    """一条授权：持有人可以做哪些步骤，可选两处收窄。"""
    holder: Holder
    operations: Annotated[list[Operation], Field(min_length=1), AfterValidator(_distinct)]
    # 步骤落在哪个域才算：any 任何域；holder_domain 只限持有人那个域。建域与在新域授角色只有 any 盖得住。
    target_domains: Literal["any", "holder_domain"] = "any"
    # 可授、可撤、可改到期的角色；None 是全部 world 角色。
    roles: Annotated[list[Role], AfterValidator(_distinct)] | None = None


class PolicyContent(StrictModel):
    """gov_structure_policies.content。scope 级、只追加、只有控制面能写；policy_seq 最大的一条生效。"""
    schema_version: Literal[POLICY_SCHEMA]
    grants: list[Grant] = Field(min_length=1)
    notes: str = Field(default="", max_length=2000)


# --------------------------------------------------------------------------- 意图（调用方写）
class RoleTerm(StrictModel):
    role: Role
    valid_to: Moment | None = None  # 须晚于提交时刻；None 不到期


class RoleInDomain(RoleTerm):
    domain_id: CanonicalUUID


class RoleForPrincipal(RoleTerm):
    principal_id: CanonicalUUID


class RoleGrant(RoleTerm):
    principal_id: CanonicalUUID
    domain_id: CanonicalUUID


class Expiry(StrictModel):
    assignment_id: CanonicalUUID
    valid_to: Moment | None  # None 改成不到期


class LoginOpening(StrictModel):
    """开通登录（ADR-0022 决定六）：新同事在「第一次使用」页填的邮箱，和页面给他的配对码。密码只有他自己知道。"""
    email: Email
    pairing_code: PairingCode
    read_only: bool = False


class AddPrincipal(StrictModel):
    """加人（或加 Agent）：建主体，同时给至少一条角色指派；人可以同时开通登录。凭证不在这里签。"""
    intent: Literal["add_principal"]
    principal_type: PrincipalType
    display_name: Name
    roles: list[RoleInDomain] = Field(min_length=1, max_length=20)
    login: LoginOpening | None = None

    @model_validator(mode="after")
    def login_for_a_person(self):
        if self.login is not None and self.principal_type != "human":
            raise ValueError("Only a person gets a login; an Agent's credentials go through the control plane.")
        return self


class ChangeRoles(StrictModel):
    """给已有主体加角色、撤角色、改到期，一次原子完成（例如把一个域的 DRI 从甲换成乙）。撤与改到期点的是名册里看到的
    那一条指派，不按「主体、域、角色」去猜。"""
    intent: Literal["change_roles"]
    grant: list[RoleGrant] = Field(default_factory=list, max_length=20)
    revoke: list[CanonicalUUID] = Field(default_factory=list, max_length=20)
    set_expiry: list[Expiry] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def something_to_change(self):
        if not (self.grant or self.revoke or self.set_expiry):
            raise ValueError("Give at least one of grant, revoke, set_expiry.")
        touched = [*self.revoke, *(item.assignment_id for item in self.set_expiry)]
        if len(set(touched)) != len(touched):
            raise ValueError("One assignment is revoked or re-dated once per request.")
        return self


class CreateDomain(StrictModel):
    """建域：建域、装服务端生成的标准激活策略（调用方给不了内容）、给已有主体在新域的角色。只是治理层；新域里的
    责任单元仍走 world 动作。"""
    intent: Literal["create_domain"]
    name: Name
    roles: list[RoleForPrincipal] = Field(min_length=1, max_length=40)


class OpenLogin(LoginOpening):
    """给已经加进来、还没登录过的人开通登录。"""
    intent: Literal["open_login"]
    principal_id: CanonicalUUID


Intent = Annotated[Union[AddPrincipal, ChangeRoles, CreateDomain, OpenLogin], Field(discriminator="intent")]


# --------------------------------------------------------------------------- 步骤（服务端展开，进摘要）
class StepAddPrincipal(StrictModel):
    step: Literal["add_principal"]
    principal_id: CanonicalUUID
    principal_type: PrincipalType
    display_name: Name


class StepGrantRole(StrictModel):
    step: Literal["grant_role"]
    assignment_id: CanonicalUUID
    principal_id: CanonicalUUID
    domain_id: CanonicalUUID
    role: Role
    valid_to: Moment | None


class StepRevokeRole(StrictModel):
    step: Literal["revoke_role"]
    assignment_id: CanonicalUUID


class StepSetRoleExpiry(StrictModel):
    step: Literal["set_role_expiry"]
    assignment_id: CanonicalUUID
    valid_to: Moment | None


class StepCreateDomain(StrictModel):
    step: Literal["create_domain"]
    domain_id: CanonicalUUID
    name: Name
    policy_id: CanonicalUUID
    policy_revision_id: CanonicalUUID
    # 准备时标准激活策略的 canon.digest；确认的是「装这一版标准策略」，策略全文不过对话。提交时不等就 VERSION_CONFLICT。
    activation_sha256: Hex64
    contract_version: Literal[WORLD_CONTRACT]


class StepOpenLogin(StrictModel):
    step: Literal["open_login"]
    principal_id: CanonicalUUID
    email: Email
    access_level: Literal["full", "read"]
    # 步骤进变更记录、全 scope 可读，所以只放配对码的摘要，原文不进请求。
    pairing_code_sha256: Hex64


Step = Annotated[Union[StepAddPrincipal, StepGrantRole, StepRevokeRole, StepSetRoleExpiry, StepCreateDomain,
                       StepOpenLogin], Field(discriminator="step")]


# --------------------------------------------------------------------------- 请求
def _sorted_ids(values: list[str]) -> list[str]:
    if values != sorted(set(values)):
        raise ValueError("ids are sorted and distinct")
    return values


class SelectionRef(StrictModel):
    """这次改动涉及名册的哪一片（world_roster.Selection 的可序列化形式，status 恒为 current）。"""
    domain_ids: Annotated[list[CanonicalUUID], AfterValidator(_sorted_ids)]
    principal_ids: Annotated[list[CanonicalUUID], AfterValidator(_sorted_ids)]


class Baseline(StrictModel):
    selection: SelectionRef
    before_digest: Hex64  # 准备时这一片的 world_roster.digest；提交时不等就 VERSION_CONFLICT，重新准备
    after_digest: Hex64  # 步骤作用在改之前算出的那一片的摘要；写完读回必须等于它，否则整个回滚


class StructureRequest(StrictModel):
    """准备得到、调用方原样持有、提交时原样交回的请求。服务端不保存它，只在提交时记下它的摘要与步骤。"""
    interface_version: Literal[INTERFACE_VERSION]
    scope_id: CanonicalUUID
    actor_principal_id: CanonicalUUID | None  # 结构接口：准备它的人；控制面：None
    change_id: CanonicalUUID  # 变更的主键，也是幂等键
    steps: list[Step] = Field(min_length=1, max_length=64)
    reason: Reason
    baseline: Baseline
    digest: Hex64  # canon.digest(其余字段的 JSON 形式)

    @model_validator(mode="after")
    def exact_request(self):
        if self.digest != canon.digest(self.model_dump(mode="json", exclude={"digest"})):
            raise ValueError("digest does not match the request; prepare it again.")
        return self
