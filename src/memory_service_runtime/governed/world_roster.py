"""名册（锁版契约之外的读，ADR-0021；放行条件见 ADR-0012）：``GET /v1/world/roster``。

名册是本 scope 身份投影里的三样东西：域（连同它的激活策略状态）、责任主体（人与 Agent）、角色指派。它是一个值
（``Roster``）：一次读出整个 scope，在一个时刻 ``as_of`` 上判定每条指派的状态，不分页。``Selection`` 说看哪一片，
``view`` 给出这一片读回的样子，``digest`` 给出它的摘要。结构写入要对照改之前、改之后，用的也是这三个函数。

- 指派状态与主体处境每次按 ``as_of`` 从原始事实算，不落库、不存进值里。「生效」与 db._assignments 同一谓词。
- ``load`` 是本模块唯一连库的地方；``view``、``digest`` 是纯函数；``read`` 是读接口的入口。
- 不返回业务记录（责任单元用 world_list_objects 看）、登录邮箱、凭证与代记委托；不回答谁有权改名册。
- 不引任何带版本号的模块，不引 workbench。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
from typing import Any, Literal, Protocol

from . import canon, db, protocol
from .errors import GovernedError
from .world_common import utc_text

INTERFACE_VERSION = "tkos.world-roster/0.1"
QUERY = frozenset({"domain_id", "principal_id", "status"})

Status = Literal["current", "all"]
AssignmentStatus = Literal["in_force", "scheduled", "expired", "revoked", "suspended"]
Standing = Literal["effective", "no_role", "inactive"]


class ScopeRef(Protocol):
    scope_id: str
    tenant_id: str
    company_id: str


@dataclass(frozen=True)
class Activation:
    """域当前的激活策略：policy_seq 最大的那一行，即 db.authorize_domain 不是重放时判权用的那一版。"""
    policy_seq: int
    contract_version: str | None  # 没写明契约版本的旧策略为 None
    installed_at: datetime | None
    content_sha256: str  # canon.digest(content)，与控制事件 install_activation_policy 记的同一算法
    actions: int  # action_roles 的键数


# 时刻为 None 的 created_at、valid_from、installed_at 留给结构写入算出来、还没写库的名册；库里读出的总有值。
@dataclass(frozen=True)
class Domain:
    domain_id: str
    name: str
    created_at: datetime | None
    activation: Activation | None  # None：还没装激活策略，按域判权的动作在这个域里都是 403


@dataclass(frozen=True)
class Principal:
    principal_id: str
    principal_type: Literal["human", "agent"]
    display_name: str
    active: bool
    created_at: datetime | None


@dataclass(frozen=True)
class Assignment:
    assignment_id: str
    principal_id: str
    domain_id: str
    role: str  # 库里是什么就是什么，读面不按 world 角色过滤
    active: bool
    valid_from: datetime | None
    valid_to: datetime | None  # None 不到期


@dataclass(frozen=True)
class Roster:
    """一个 scope 在 as_of 这一刻的整份名册。三个元组不保证顺序，排序在 view 里做。

    不变量：各 id 在各自的元组里唯一；每条指派的 principal_id、domain_id 都在本值里。
    """
    scope_id: str
    tenant_id: str
    company_id: str
    as_of: datetime
    domains: tuple[Domain, ...]
    principals: tuple[Principal, ...]
    assignments: tuple[Assignment, ...]

    @cached_property
    def _domains_by_id(self) -> dict[str, Domain]:
        return {domain.domain_id: domain for domain in self.domains}

    @cached_property
    def _principals_by_id(self) -> dict[str, Principal]:
        return {principal.principal_id: principal for principal in self.principals}

    @cached_property
    def _effective(self) -> frozenset[str]:
        return frozenset(item.principal_id for item in self.assignments if self.status(item) == "in_force")

    def domain(self, domain_id: str) -> Domain | None:
        return self._domains_by_id.get(domain_id)

    def principal(self, principal_id: str) -> Principal | None:
        return self._principals_by_id.get(principal_id)

    def status(self, assignment: Assignment) -> AssignmentStatus:
        """这条指派在 as_of 的状态。in_force 与 db._assignments 的谓词相同：active、valid_from 不晚于此刻、valid_to 为空
        或晚于此刻，外加主体启用。"""
        if not assignment.active:
            return "revoked"
        if assignment.valid_to is not None and assignment.valid_to <= self.as_of:
            return "expired"
        if assignment.valid_from is not None and assignment.valid_from > self.as_of:
            return "scheduled"
        if not self._principals_by_id[assignment.principal_id].active:
            return "suspended"
        return "in_force"

    def standing(self, principal: Principal) -> Standing:
        """按整份名册算，不按某一片：只在别的域有生效指派的人，在按域筛出的那一片里照样是 effective。"""
        if not principal.active:
            return "inactive"
        return "effective" if principal.principal_id in self._effective else "no_role"


@dataclass(frozen=True)
class Selection:
    """看名册的哪一片。view 与 digest 共用下面的规则：

    - assignments：current 只留 in_force，all 全留；再按 domain_ids、principal_ids 取交集。
    - principals：点了名就正好是这些，不论处境；没点名而点了域，是留下的指派涉及的主体；都没点，current 留 effective
      的，all 全留。
    - domains：点了名就正好是这些；没点名而点了主体，是留下的指派所在的域；都没点，全部的域，没有指派、没装策略的也在。

    点了名的 id 不在名册里：read 答 404；view 跳过它。
    """
    domain_ids: frozenset[str] | None = None
    principal_ids: frozenset[str] | None = None
    status: Status = "current"


Slice = tuple[tuple[Domain, ...], tuple[Principal, ...], tuple[Assignment, ...]]


def _slice(roster: Roster, selection: Selection) -> Slice:
    """按 Selection 的规则取片，并排成确定的全序：域按 (name, domain_id)，主体按 (display_name, principal_id)，
    指派按 (域名, role, 主体显示名, assignment_id)。"""
    domain_ids, principal_ids = selection.domain_ids, selection.principal_ids
    assignments = [item for item in roster.assignments
                   if (selection.status == "all" or roster.status(item) == "in_force")
                   and (domain_ids is None or item.domain_id in domain_ids)
                   and (principal_ids is None or item.principal_id in principal_ids)]
    if principal_ids is not None:
        principals = [p for p in roster.principals if p.principal_id in principal_ids]
    elif domain_ids is not None:
        principals = [p for p in roster.principals if p.principal_id in {item.principal_id for item in assignments}]
    else:
        principals = [p for p in roster.principals if selection.status == "all" or roster.standing(p) == "effective"]
    if domain_ids is not None:
        domains = [d for d in roster.domains if d.domain_id in domain_ids]
    elif principal_ids is not None:
        domains = [d for d in roster.domains if d.domain_id in {item.domain_id for item in assignments}]
    else:
        domains = list(roster.domains)

    def assignment_order(item: Assignment) -> tuple[str, str, str, str]:
        return (roster._domains_by_id[item.domain_id].name, item.role,
                roster._principals_by_id[item.principal_id].display_name, item.assignment_id)

    return (tuple(sorted(domains, key=lambda d: (d.name, d.domain_id))),
            tuple(sorted(principals, key=lambda p: (p.display_name, p.principal_id))),
            tuple(sorted(assignments, key=assignment_order)))


def _utc(moment: datetime | None) -> str | None:
    return None if moment is None else utc_text(moment.isoformat())


def _digest(roster: Roster, sliced: Slice) -> str:
    domains, principals, assignments = sliced
    return canon.digest({
        "domains": [{"domain_id": d.domain_id, "name": d.name, "activation": (
            {"status": "missing"} if d.activation is None else
            {"status": "installed", "contract_version": d.activation.contract_version,
             "content_sha256": d.activation.content_sha256})} for d in domains],
        "principals": [{"principal_id": p.principal_id, "principal_type": p.principal_type,
                        "display_name": p.display_name, "active": p.active, "standing": roster.standing(p)}
                       for p in principals],
        "assignments": [{"assignment_id": a.assignment_id, "principal_id": a.principal_id, "domain_id": a.domain_id,
                         "role": a.role, "valid_to": _utc(a.valid_to), "status": roster.status(a)}
                        for a in assignments]})


def digest(roster: Roster, selection: Selection) -> str:
    """这一片的内容摘要（tkos-json-v1）。只覆盖改了就该让审过的人重新看的字段：域的 id、名称与激活策略的状态、契约
    版本、内容摘要；主体的 id、类型、显示名、启用与处境；指派的 id、主体、域、角色、到期时间与状态。不含 as_of、
    created_at、valid_from、installed_at、policy_seq：两次读之间什么都没变，摘要相同；一条指派到期或被撤，摘要不同。"""
    return _digest(roster, _slice(roster, selection))


def view(roster: Roster, selection: Selection) -> dict[str, Any]:
    """名册的一片读回的样子：interface_version、scope、as_of、status、filters、domains、principals、assignments 与这一片
    的 digest。时刻是 UTC 文本，为 None 的给 null；assignments 里的 principal 与契约的主体投影同键。"""
    sliced = _slice(roster, selection)
    domains, principals, assignments = sliced

    def activation(item: Activation | None) -> dict[str, Any]:
        if item is None:
            return {"status": "missing"}
        return {"status": "installed", "policy_seq": item.policy_seq, "contract_version": item.contract_version,
                "installed_at": _utc(item.installed_at), "content_sha256": item.content_sha256,
                "actions": item.actions}

    def assignment(item: Assignment) -> dict[str, Any]:
        holder, domain = roster._principals_by_id[item.principal_id], roster._domains_by_id[item.domain_id]
        return {"assignment_id": item.assignment_id,
                "principal": {"principal_id": holder.principal_id, "principal_type": holder.principal_type,
                              "display_name": holder.display_name},
                "domain": {"domain_id": domain.domain_id, "name": domain.name},
                "role": item.role, "valid_from": _utc(item.valid_from), "valid_to": _utc(item.valid_to),
                "status": roster.status(item)}

    return {
        "interface_version": INTERFACE_VERSION,
        "scope": {"scope_id": roster.scope_id, "tenant_id": roster.tenant_id, "company_id": roster.company_id},
        "as_of": _utc(roster.as_of),
        "status": selection.status,
        "filters": {"domain_ids": None if selection.domain_ids is None else sorted(selection.domain_ids),
                    "principal_ids": None if selection.principal_ids is None else sorted(selection.principal_ids)},
        "domains": [{"domain_id": d.domain_id, "name": d.name, "created_at": _utc(d.created_at),
                     "activation": activation(d.activation)} for d in domains],
        "principals": [{"principal_id": p.principal_id, "principal_type": p.principal_type,
                        "display_name": p.display_name, "active": p.active, "standing": roster.standing(p),
                        "created_at": _utc(p.created_at)} for p in principals],
        "assignments": [assignment(item) for item in assignments],
        "digest": _digest(roster, sliced),
    }


def _activation(row: dict[str, Any]) -> Activation:
    content = row["content"]
    version = content.get("contract_version")
    return Activation(row["policy_seq"], version if isinstance(version, str) else None, row["recorded_at"],
                      canon.digest(content), len(content["action_roles"]))


def load(conn: Any, scope: ScopeRef) -> Roster:
    """读出整个 scope 的名册：按 scope_id 各读一次指派、主体、域与各域最新的激活策略，再取一个时刻 as_of。调用者已在
    这个 scope 的治理事务里，本函数不判权。"""
    def rows(sql: str) -> list[dict[str, Any]]:
        return conn.execute(sql, (scope.scope_id,)).fetchall()

    # 每条查询各看各的快照。gov_principals、gov_domains 直接引用 gov_scopes，认证时取了 scope 行的 FOR UPDATE，它们的
    # 插入要等本事务结束；指派与激活策略只引用主体与域，插入和更新仍可能在两条查询之间提交。先读指派、再读它引用的主体
    # 与域，最后取 as_of，读到的行都不晚于它。
    assignments = tuple(
        Assignment(str(row["assignment_id"]), str(row["principal_id"]), str(row["domain_id"]), row["role"],
                   row["active"], row["valid_from"], row["valid_to"])
        for row in rows("SELECT assignment_id, principal_id, domain_id, role, active, valid_from, valid_to"
                        " FROM gov_role_assignments WHERE scope_id=%s"))
    principals = tuple(
        Principal(str(row["principal_id"]), row["principal_type"], row["display_name"], row["active"], row["created_at"])
        for row in rows("SELECT principal_id, principal_type, display_name, active, created_at"
                        " FROM gov_principals WHERE scope_id=%s"))
    domain_rows = rows("SELECT domain_id, name, created_at FROM gov_domains WHERE scope_id=%s")
    policies = {str(row["domain_id"]): _activation(row) for row in rows(
        """SELECT DISTINCT ON (domain_id) domain_id, policy_seq, recorded_at, content
             FROM gov_activation_policies WHERE scope_id=%s ORDER BY domain_id, policy_seq DESC""")}
    domains = tuple(Domain(str(row["domain_id"]), row["name"], row["created_at"], policies.get(str(row["domain_id"])))
                    for row in domain_rows)
    as_of = conn.execute("SELECT clock_timestamp() AS as_of").fetchone()["as_of"]
    return Roster(scope.scope_id, scope.tenant_id, scope.company_id, as_of, domains, principals, assignments)


def _world_readable(conn: Any, scope_id: str) -> bool:
    """本 scope 有没有哪个受支持（含只读）的 tkos.world 版本许读。各版本看自己最新的一条支持登记，同各道协议门的取法：
    原地升级之后最新的一条是冻结写入的旧版本，不能只看全协议最新的那一条。"""
    for protocol_id, contract_version in protocol.SUPPORTED_PROTOCOL_CONTRACTS | protocol.READ_ONLY_PROTOCOL_CONTRACTS:
        if protocol_id == "tkos.world":
            registry = protocol.current_registry(conn, scope_id, protocol_id, contract_version)
            if registry is not None and registry["content"].get("can_read") is True:
                return True
    return False


def read(conn: Any, ctx: db.AuthContext, selection: Selection) -> dict[str, Any]:
    """GET /v1/world/roster：调用者在 scope 内没有生效指派是 403；本 scope 没有任何受支持的 tkos.world 版本许读是 409
    PROTOCOL_NOT_SUPPORTED，legacy v0.2、Contract-A 的 scope 按域判读权限，名册在那里不开；之后事务只读；点了名的域
    或主体不在本 scope 是 404。不经 db.require_write，只读凭证、Agent 凭证都能读。"""
    db._assignments(conn, ctx)
    if not _world_readable(conn, ctx.scope_id):
        raise GovernedError("PROTOCOL_NOT_SUPPORTED", "The roster is read in a scope that supports tkos.world.",
                            status=409)
    conn.execute("SET TRANSACTION READ ONLY")
    roster = load(conn, ctx)
    if (any(roster.domain(item) is None for item in selection.domain_ids or ())
            or any(roster.principal(item) is None for item in selection.principal_ids or ())):
        raise GovernedError("NOT_FOUND")
    return view(roster, selection)
