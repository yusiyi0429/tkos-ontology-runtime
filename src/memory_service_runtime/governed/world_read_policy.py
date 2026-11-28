"""world 读隔离的判级与整形（ADR-0029，#163 第一步）。

判级只在这里做，读面不自己判。一次读（一个事务）在 scope 栅栏之后开一个 ``Reading``（``reading(conn, ctx, surface)``），
读面拿它判级、整形：

- ``target``：取一个 world 对象的行与当前绑定（同 ``bound_contract``）并判级；绑在 0.2、0.1 的对象只认 full，冻结的模块不改。
- ``read``：按投影种类（``PROJECTIONS``）要求最低级别，不够的在 enforce 下 404，与对象不存在不可区分；够的产出投影再整形。
  ``require_full``、``require_receipt``、``require_event`` 是只判不整形的读面。
- ``objects_condition``、``events_condition``：列对象、事件检索在 SQL 里加的可见条件；``listed``、``searched`` 在 shadow 下
  记下本应不列的行。``event_views`` 把事件投影里引用它的事件（cited_by）留到可见的，``pending_gates`` 去掉不能 full 读的门。

scope 没有读策略行时 ``Reading`` 什么都不查也不改，读面照旧：scope 内有生效指派就能读全部（0.3 契约第 15.1 节）。shadow 只算
不拦：输出一字不改，本应拒绝、降级、扣下的照算；两种模式下有这些情形的读，都在运行日志记一行 ``governed_read_policy``
（只有 id 与条数，不记正文）。

数据形状：
- ``Access``：四档访问级。``Judgment``：调用者对一个对象的级别与给出它的规则（``Rule``）。
- ``ReadScope``：``load`` 在调用者的事务里装出的事实（策略、成员域、角色、授权）。参与（R3、R4a、R4b）要查事件，由
  ``participation`` 查，``Reading`` 在静态规则给不到 full 时才查，一个事务一次。都不跨事务留：撤指派、撤授权一提交，之后
  开始的读就按新权限判，同撤权栅栏。
- ``PROJECTIONS``：投影种类 → (最低级别, 整形函数)。整形函数给出调用者这一级能看的投影，不改原投影。

规则（几条同时给级时取最高的一级）：
- R1 本域成员：调用者在对象所在的域有任一生效指派，full。
- R2 主干上游：对象在公司域（Company 对象所在的域），开到策略的 ``upstream_level``，最高 formal。快照不在其内：快照与主体
  同域（契约第 7 节），只按 R1、R3 与授权判。
- R3 公司复盘：已确认的公司复盘快照，调用者在任一域持策略列出的角色，这条快照 full。
- R4a 问题承接人：调用者是一个没处置的问题当前路由的承接人或已承接的承接人，主受影响对象 full。
- R4b 本轮被指定的人：调用者在 Strategy 当前一轮的指定名单里，这个 Strategy full。
- R4c 跨链关系：调用者 full 读的对象里，关系与 referenced_by 的对端至少是策略的 ``cross_unit_reference.level``；只作用于
  投影里内联的关系，不能凭 id 直接取 stub。对端仍是 none 的不列，只计条数。
- R5 显式授权：gov_read_grants 里发给调用者、还没到期也没撤销的授权，范围是整个 scope、一个域或一个对象。
R6（代读，X-TKOS-Reader）随下一步。事件跟着主体走：任一主体对象是 full，这条事件才可见。

import 层：「协议、生命周期与读取」层；引 db、errors、strict_types、world_structure_models、0.3 的读取、登记与 Strategy 一轮、
事件主体与运行日志。
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import IntEnum
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, StrictBool

from memory_service_runtime import observability
from . import db
from . import world_v03_readers as readers
from . import world_v03_registry as world_registry
from . import world_v03_strategy as world_strategy
from .errors import GovernedError
from .strict_types import StrictModel
from .world_structure_models import Role

POLICY_SCHEMA = "tkos.read-policy/0.1"
# 只按 R1、R3 与授权判的对象类型：R2 不给它们级别。
OWN_DOMAIN_ONLY = frozenset({"StateSnapshot"})


class Access(IntEnum):
    """访问级，越大看得越多。"""
    NONE = 0  # 404，与对象不存在不可区分
    STUB = 1  # id、类型、所在域、标题、生命周期、责任人
    FORMAL = 2  # 表头，加已成为正式内容的定义类块
    FULL = 3  # 全部


def level(text: str) -> Access:
    """策略与授权里写的级别（none、stub、formal、full）。"""
    return Access[text.upper()]


def _distinct(values: list) -> list:
    if len(set(values)) != len(values):
        raise ValueError("entries must be distinct")
    return values


class CrossUnitReference(StrictModel):
    """R4c：调用者能 full 读的对象经关系指向、或被它指向的对端，给到哪一级；none 时只计条数。"""
    level: Literal["none", "stub"] = "stub"
    show_title: StrictBool = True


class ReadPolicy(StrictModel):
    """gov_read_policies.content。scope 级、只追加、只有控制面能装；policy_seq 最大的一版生效。

    mode 为 shadow 时只算不拦，enforce 时按级裁剪。没写的键取 ADR-0029 定的默认值，装的时候展开存进库。"""
    schema_version: Literal[POLICY_SCHEMA]
    mode: Literal["shadow", "enforce"]
    upstream_level: Literal["none", "stub", "formal"] = "formal"
    confirmed_company_review_roles: Annotated[list[Role], Field(min_length=1), AfterValidator(_distinct)] = [
        "CEO", "DOMAIN_DRI"]
    cross_unit_reference: CrossUnitReference = CrossUnitReference()
    pending_gates: Literal["visible_objects_only"] = "visible_objects_only"


@dataclass(frozen=True)
class ReadScope:
    """一个事务里给一个调用者判级要用的全部事实；由 load 装出，不跨事务留。"""
    policy_seq: int
    policy: ReadPolicy
    company_domain: str | None  # Company 对象所在的域；scope 里还没有 Company 时为 None，R2 不给任何级别
    member_domains: frozenset[str]  # R1
    scope_level: Access  # R5，整个 scope
    domain_levels: Mapping[str, Access]  # R5，按域
    object_levels: Mapping[str, Access]  # R5，按对象
    roles: frozenset[str] = frozenset()  # 调用者在任一域持的角色（R3）
    company_object: str | None = None  # Company 对象的 id（R3 找公司复盘）


Rule = Literal["member", "grant", "upstream", "company_review", "issue_holder", "round_designee", "none"]


@dataclass(frozen=True)
class Judgment:
    """调用者对一个对象的级别，与给出它的那条规则。"""
    level: Access
    rule: Rule


NOT_VISIBLE = Judgment(Access.NONE, "none")


def domain_access(scope: ReadScope, domain_id: str, *, upstream: bool = True) -> Access:
    """一个域里没有单独授权的对象得到的级别（R1、R2、scope 级与域级的 R5）；upstream 为假时不算 R2。"""
    if domain_id in scope.member_domains:
        return Access.FULL
    granted = max(scope.scope_level, scope.domain_levels.get(domain_id, Access.NONE))
    if upstream and domain_id == scope.company_domain:
        return max(granted, level(scope.policy.upstream_level))
    return granted


def judge(scope: ReadScope, head: Mapping[str, Any], participating: Mapping[str, Rule] | None = None) -> Judgment:
    """一行 gov_objects 的级别与规则：R1；R5 给到 full 的授权；参与（participating：对象 id → R3、R4a、R4b）；再 R5 与 R2
    里高的一级，同级算授权。head 只用 object_id、domain_id、object_type。"""
    domain, object_id = str(head["domain_id"]), str(head["object_id"])
    if domain in scope.member_domains:
        return Judgment(Access.FULL, "member")
    granted = max(scope.scope_level, scope.domain_levels.get(domain, Access.NONE),
                  scope.object_levels.get(object_id, Access.NONE))
    if granted is Access.FULL:
        return Judgment(Access.FULL, "grant")
    if participating and object_id in participating:
        return Judgment(Access.FULL, participating[object_id])
    upstream = (level(scope.policy.upstream_level)
                if head["object_type"] not in OWN_DOMAIN_ONLY and domain == scope.company_domain else Access.NONE)
    if upstream > granted:
        return Judgment(upstream, "upstream")
    return Judgment(granted, "grant") if granted > Access.NONE else NOT_VISIBLE


def access(scope: ReadScope, head: Mapping[str, Any]) -> Access:
    """静态规则（R1、R2、R5）给一行 gov_objects 的最高级；read-policy-report 用它，给的是下限。"""
    return judge(scope, head).level


def load(conn: Any, ctx: Any) -> ReadScope | None:
    """在调用者的事务里、拿到 scope 栅栏之后（db.authenticate 之后）装出 ReadScope。

    不跨事务缓存：撤指派、撤授权一提交，之后开始的读就按新权限判，同撤权栅栏。scope 没有读策略行时返回 None，只查这一次。
    调用者没有生效指派是 403，同各读面。ctx 只用 scope_id 与 principal_id。"""
    row = conn.execute("SELECT policy_seq, content FROM gov_read_policies WHERE scope_id=%s"
                       " ORDER BY policy_seq DESC LIMIT 1", (ctx.scope_id,)).fetchone()
    if row is None:
        return None
    assignments = db._assignments(conn, ctx)
    # 0.2、0.3 的写入都保证一个 scope 至多一个 Company。
    company = conn.execute("SELECT object_id, domain_id FROM gov_objects WHERE scope_id=%s AND object_type='Company'",
                           (ctx.scope_id,)).fetchone()
    grants = conn.execute(
        """SELECT g.target_kind, g.domain_id, g.object_id, g.level FROM gov_read_grants g
            WHERE g.scope_id=%s AND g.grantee_id=%s
              AND g.valid_from <= clock_timestamp() AND g.valid_until > clock_timestamp()
              AND NOT EXISTS (SELECT 1 FROM gov_read_grant_revocations r
                               WHERE r.scope_id=g.scope_id AND r.grant_id=g.grant_id)""",
        (ctx.scope_id, ctx.principal_id)).fetchall()
    scope_level, domains, objects = Access.NONE, {}, {}
    for grant in grants:
        granted = level(grant["level"])
        if grant["target_kind"] == "scope":
            scope_level = max(scope_level, granted)
        elif grant["target_kind"] == "domain":
            key = str(grant["domain_id"])
            domains[key] = max(domains.get(key, Access.NONE), granted)
        else:
            key = str(grant["object_id"])
            objects[key] = max(objects.get(key, Access.NONE), granted)
    return ReadScope(policy_seq=row["policy_seq"], policy=ReadPolicy.model_validate(row["content"]),
                     company_domain=None if company is None else str(company["domain_id"]),
                     member_domains=frozenset(str(item["domain_id"]) for item in assignments),
                     scope_level=scope_level, domain_levels=domains, object_levels=objects,
                     roles=frozenset(item["role"] for item in assignments),
                     company_object=None if company is None else str(company["object_id"]))


def participation(conn: Any, ctx: Any, scope: ReadScope) -> dict[str, Rule]:
    """参与给的 full：对象 id → 规则（R3 公司复盘、R4a 问题承接人、R4b 本轮被指定的人）。要查事件，比静态规则贵，
    Reading 只在静态规则给不到 full 时查，一个事务一次。"""
    found: dict[str, Rule] = {}
    if scope.company_object is not None and scope.roles & set(scope.policy.confirmed_company_review_roles):
        for row in conn.execute(
                "SELECT r.object_id FROM gov_object_revisions r JOIN gov_objects o"
                " ON o.scope_id=r.scope_id AND o.object_id=r.object_id AND o.latest_revision_id=r.revision_id"
                " WHERE " + readers.SNAPSHOTS_OF_SUBJECT + " AND r.payload->>'payload_type'='company_review'",
                (ctx.scope_id, scope.company_object)).fetchall():
            if readers.review_confirmed(conn, ctx, str(row["object_id"])):
                found[str(row["object_id"])] = "company_review"
    # 路由给调用者、或由调用者承接过的问题，它们的主受影响对象（subject_refs 第二项）；当前是不是还由他承接，按问题现在的
    # 样子（open_issues）判：此后又路由给了别人、或已处置的不算。
    for row in conn.execute(
            """SELECT DISTINCT s.object_id FROM gov_world_events e
                 JOIN gov_world_event_subjects s ON s.scope_id=e.scope_id AND s.event_id=e.event_id AND s.ordinal=1
                WHERE e.scope_id=%s AND e.contract_version = ANY(%s)
                  AND ((e.kind='issue.routed' AND e.detail->>'to_principal_id'=%s)
                       OR (e.kind='issue.owned' AND COALESCE(e.on_behalf_of, e.principal_id)=%s::uuid))""",
            (ctx.scope_id, readers.ERAS, ctx.principal_id, ctx.principal_id)).fetchall():
        primary = row["object_id"]
        if any(ctx.principal_id in {holder["principal_id"] for holder in (issue["route_target"], issue["owner"]) if holder}
               for issue in readers.open_issues(conn, ctx, primary)):
            found.setdefault(primary, "issue_holder")
    for row in conn.execute("SELECT object_id FROM gov_objects WHERE scope_id=%s AND object_type='Strategy'",
                            (ctx.scope_id,)).fetchall():
        current = world_strategy.current_round(world_strategy.events(conn, ctx, str(row["object_id"])))
        if current is not None and ctx.principal_id in current["designated"]:
            found.setdefault(str(row["object_id"]), "round_designee")
    return found


@dataclass(frozen=True)
class Target:
    """读面要读的一个 world 对象：对象行、它当前绑定的契约版本、调用者对它的判级（scope 没有读策略时为 None）。"""
    head: dict[str, Any]
    contract: str
    judgment: Judgment | None


@dataclass(frozen=True)
class Projection:
    """一种投影：不到 minimum 是 404（列表里不列）；够的由 shape 整形。"""
    minimum: Access
    shape: Callable[[Reading, Target, Any], Any]


class Reading:
    """一次读的判级与记录：一个事务一个，由 ``reading`` 开，收尾时有本应拒绝、降级或扣下的就记一行运行日志。
    scope 为 None（没有读策略）时什么都不查、不拦、不改。"""

    def __init__(self, conn: Any, ctx: Any, scope: ReadScope | None, surface: str) -> None:
        self.conn, self.ctx, self.scope, self.surface = conn, ctx, scope, surface
        self._participating: dict[str, Rule] | None = None
        self.denied: list[str] = []  # 答 404 的对象、回执或事件 id
        self.hidden: dict[str, list[str]] = {}  # 列表里不列的：种类 → id
        self.downgraded: list[str] = []  # 只给到 formal 的对象 id
        self.withheld: dict[str, int] = {}  # 投影里扣下的条目：种类 → 条数

    @property
    def enforce(self) -> bool:
        return self.scope is not None and self.scope.policy.mode == "enforce"

    def output(self, shaped: Any, original: Any) -> Any:
        """enforce 给整形后的，shadow 原样给。"""
        return shaped if self.enforce else original

    # ------------------------------------------------------------ 判级
    def participating(self) -> Mapping[str, Rule]:
        if self._participating is None:
            self._participating = participation(self.conn, self.ctx, self.scope)
        return self._participating

    def judge(self, head: Mapping[str, Any]) -> Judgment:
        found = judge(self.scope, head)
        return found if found.level is Access.FULL else judge(self.scope, head, self.participating())

    def judge_ids(self, object_ids: Iterable[str]) -> dict[str, Judgment]:
        """这些对象各自的判级；不是本 scope 的对象是 none。"""
        ids = sorted(set(object_ids))
        rows = self.conn.execute(
            "SELECT object_id, domain_id, object_type FROM gov_objects WHERE scope_id=%s AND object_id = ANY(%s::uuid[])",
            (self.ctx.scope_id, ids)).fetchall() if ids else []
        found = {str(row["object_id"]): self.judge(row) for row in rows}
        return {object_id: found.get(object_id, NOT_VISIBLE) for object_id in ids}

    def visible_events(self, event_ids: Iterable[str]) -> set[str]:
        """这几条事件里调用者可见的：任一主体对象是 full。"""
        ids = sorted(set(event_ids))
        if not ids:
            return set()
        rows = self.conn.execute(
            """SELECT s.event_id, o.object_id, o.domain_id, o.object_type FROM gov_world_event_subjects s
                 JOIN gov_objects o ON o.scope_id=s.scope_id AND o.object_id=s.object_id::uuid
                WHERE s.scope_id=%s AND s.event_id = ANY(%s::uuid[])""", (self.ctx.scope_id, ids)).fetchall()
        return {str(row["event_id"]) for row in rows if self.judge(row).level is Access.FULL}

    def _reach(self) -> tuple[list[str], list[str], list[str], list[str]]:
        """SQL 条件用的集合：full 的域与对象、formal 的域与对象（scope 级授权由调用方另判）。与 judge 同一套规则。"""
        scope = self.scope
        full_domains = set(scope.member_domains) | {key for key, found in scope.domain_levels.items()
                                                    if found is Access.FULL}
        full_objects = {key for key, found in scope.object_levels.items() if found is Access.FULL} | set(
            self.participating())
        formal_domains = {key for key, found in scope.domain_levels.items() if found >= Access.FORMAL}
        if scope.company_domain is not None and level(scope.policy.upstream_level) >= Access.FORMAL:
            formal_domains.add(scope.company_domain)
        formal_objects = {key for key, found in scope.object_levels.items() if found >= Access.FORMAL}
        return sorted(full_domains), sorted(full_objects), sorted(formal_domains), sorted(formal_objects)

    # ------------------------------------------------------------ 只判不整形
    def _deny(self, key: str, error: GovernedError | None = None) -> None:
        self.denied.append(key)
        if self.enforce:
            raise error or GovernedError("NOT_FOUND")

    def require(self, target: Target, minimum: Access) -> bool:
        """级别不到 minimum：enforce 下 404，shadow 下记下；返回够不够（没有读策略时总是够）。"""
        if self.scope is None or target.judgment.level >= minimum:
            return True
        self._deny(target.head["object_id"])
        return False

    def target(self, object_id: str) -> Target:
        """本 scope 的 world 对象（调用者没有生效指派是 403，找不到或不是 world 对象是 404）与它当前绑定的契约版本，判了级。
        绑在 0.2、0.1 的对象只认 full。"""
        head, binding = readers.head_and_binding(self.conn, self.ctx, object_id)
        if self.scope is None:
            return Target(head, binding["contract_version"], None)
        found = Target(head, binding["contract_version"], self.judge(head))
        if found.contract != readers.CONTRACT_VERSION:
            self.require(found, Access.FULL)
        return found

    def require_full(self, object_id: str) -> Target:
        found = self.target(object_id)
        self.require(found, Access.FULL)
        return found

    def require_event(self, event_id: str) -> None:
        """事件检索的 cites 指向的事件：要可见，否则 404。"""
        if self.scope is not None and event_id not in self.visible_events([event_id]):
            self._deny(event_id)

    def require_receipt(self, row: Mapping[str, Any]) -> None:
        """一张 world 回执：原调用者可读自己的；其余要对回执涉及的每个对象都 full，否则 404，与回执不存在相同。"""
        if self.scope is None or str(row["principal_id"]) == self.ctx.principal_id:
            return
        ids = {str(item["object_id"]) for item in row["object_versions"]}
        ids.update(str(item["object_id"]) for item in row["result"].get("subject_refs", []))
        if row["target_object_id"]:
            ids.add(str(row["target_object_id"]))
        if any(found.level is not Access.FULL for found in self.judge_ids(ids).values()):
            self._deny(str(row["receipt_id"]), GovernedError("NOT_FOUND", "Receipt was not found", status=404))

    # ------------------------------------------------------------ 判级加整形
    def read(self, kind: str, target: Target, produce: Callable[[], Any]) -> Any:
        """按投影种类读一个对象：先判级（不够在 enforce 下 404，不产出投影），再产出、整形。状态快照按 id 读回的是快照视图。"""
        if self.scope is None:
            return produce()
        if kind == "object" and target.head["object_type"] in OWN_DOMAIN_ONLY:
            kind = "snapshot"
        projection = PROJECTIONS[kind]
        if not self.require(target, projection.minimum):
            return produce()
        view = produce()
        return self.output(projection.shape(self, target, view), view)

    def object_view(self, target: Target, view: dict[str, Any]) -> dict[str, Any]:
        """一个已判过、至少 formal 的 0.3 读投影按级整形（取对象以外的读面用，例如 Task 回写的取 Task）。"""
        if self.scope is None:
            return view
        return self.output(_shape_object(self, target, view), view)

    def event_views(self, views: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """事件投影（取事件、事件检索）：引用它的事件（cited_by，带正文首行）只留可见的。"""
        if self.scope is None:
            return views
        return self.output(_event_views(self, views), views)

    def objects_condition(self, alias: str = "o") -> tuple[str, list[Any]] | None:
        """列对象在 enforce 下加的可见条件（SQL 片段与参数）：只列 full 与 formal 的行，状态快照只列 full 的；None 是不加。"""
        if not self.enforce or self.scope.scope_level is Access.FULL:
            return None
        full_domains, full_objects, formal_domains, formal_objects = self._reach()
        params: list[Any] = [full_domains, full_objects]
        if self.scope.scope_level >= Access.FORMAL:
            formal = "TRUE"
        else:
            formal = f"({alias}.domain_id = ANY(%s::uuid[]) OR {alias}.object_id = ANY(%s::uuid[]))"
            params += [formal_domains, formal_objects]
        return (f"(({alias}.domain_id = ANY(%s::uuid[]) OR {alias}.object_id = ANY(%s::uuid[]))"
                f" OR ({alias}.object_type <> 'StateSnapshot' AND {formal}))"), params

    def events_condition(self, alias: str = "e") -> tuple[str, list[Any]] | None:
        """事件检索在 enforce 下加的可见条件：任一主体对象是 full；None 是不加。"""
        if not self.enforce or self.scope.scope_level is Access.FULL:
            return None
        full_domains, full_objects, _, _ = self._reach()
        return (f"""EXISTS (SELECT 1 FROM gov_world_event_subjects vs
                              JOIN gov_objects vo ON vo.scope_id=vs.scope_id AND vo.object_id=vs.object_id::uuid
                             WHERE vs.scope_id={alias}.scope_id AND vs.event_id={alias}.event_id
                               AND (vo.domain_id = ANY(%s::uuid[]) OR vo.object_id = ANY(%s::uuid[])))""",
                [full_domains, full_objects])

    def listed(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """列对象的一页行（带 object_id、domain_id、object_type）：shadow 下记下本应不列的；enforce 下 SQL 已经筛过。"""
        if self.scope is not None and not self.enforce:
            self._hide("objects", [row["object_id"] for row in rows if not _listable(row, self.judge(row))])
        return rows

    def searched(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """事件检索的一页行：shadow 下记下本应不列的；enforce 下 SQL 已经筛过。"""
        if self.scope is not None and not self.enforce:
            ids = [str(row["event_id"]) for row in rows]
            visible = self.visible_events(ids)
            self._hide("events", [event_id for event_id in ids if event_id not in visible])
        return rows

    def pending_gates(self, result: dict[str, Any]) -> dict[str, Any]:
        """等我记的门：去掉调用者不能 full 读的对象上的门，只给去掉的条数。"""
        if self.scope is None:
            return result
        items = [*result["gates"], *result["optional"]]
        levels = self.judge_ids(item["object"]["object_id"] for item in items)

        def kept(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [item for item in entries if levels[item["object"]["object_id"]].level is Access.FULL]
        dropped = [item["object"]["object_id"] for item in items
                   if levels[item["object"]["object_id"]].level is not Access.FULL]
        gates, optional = kept(result["gates"]), kept(result["optional"])
        self._hide("gates", dropped)
        shaped = {**result, "gates": gates, "optional": optional,
                  "withheld": [{"kind": "gates", "count": len(dropped), "reason": "not_visible"}] if dropped else []}
        return self.output(shaped, result)

    def _hide(self, kind: str, ids: list[str]) -> None:
        if ids:
            self.hidden.setdefault(kind, []).extend(ids)

    def _withhold(self, kind: str, count: int) -> None:
        if count:
            self.withheld[kind] = self.withheld.get(kind, 0) + count

    def finish(self) -> None:
        """有本应拒绝、降级或扣下的，记一行运行日志：只有 id 与条数。"""
        if self.scope is None or not (self.denied or self.hidden or self.downgraded or self.withheld):
            return
        observability.log("governed_read_policy", surface=self.surface, mode=self.scope.policy.mode,
                          scope_id=self.ctx.scope_id, principal_id=self.ctx.principal_id,
                          policy_seq=self.scope.policy_seq, denied=self.denied, hidden=self.hidden,
                          downgraded=self.downgraded, withheld=self.withheld)


@contextmanager
def reading(conn: Any, ctx: Any, surface: str) -> Iterator[Reading]:
    """一次读：在调用者的事务里、栅栏之后装出 ReadScope（没有读策略时只查这一次），读完记运行日志。surface 是读面的名字。"""
    current = Reading(conn, ctx, load(conn, ctx), surface)
    try:
        yield current
    finally:
        current.finish()


# ------------------------------------------------------------ 整形
def _listable(head: Mapping[str, Any], judged: Judgment) -> bool:
    """列表（列对象、取子对象）里列不列：full 与 formal 列，状态快照只列 full。"""
    return judged.level >= (Access.FULL if head["object_type"] in OWN_DOMAIN_ONLY else Access.FORMAL)


def _pins(value: Any) -> list[dict[str, Any]]:
    """关系字段的值（单个钉定引用、列表或空）里的钉定引用。"""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _keep_pins(value: Any, keep: Callable[[str], bool]) -> tuple[Any, int]:
    """关系字段的值只留对端可见的钉定引用；返回留下的值与去掉的条数。"""
    if value is None:
        return None, 0
    if isinstance(value, list):
        kept = [pin for pin in value if keep(pin["object_id"])]
        return kept, len(value) - len(kept)
    return (value, 0) if keep(value["object_id"]) else (None, 1)


def _shape_object(reading: Reading, target: Target, view: dict[str, Any]) -> dict[str, Any]:
    """0.3 读投影按级整形，business 另给 ``access`` 与 ``withheld``（扣下的条目，{kind, count, reason}）：

    - 关系、referenced_by 的对端：full 时至少是 R4c 的级别；对端仍是 none 的不列，计条数。投影项（下级对象的内容）只留
      full 的。
    - formal：表头，加已成为正式内容的定义类块（有门类型要读的正是正式内容指针那一修订，无门类型给定义类块）；不带快照、
      复盘、问题、进行中的一轮、委托与投影项。尚未正式的只给表头，withheld 写明 not_formal_yet。"""
    judged = target.judgment.level
    business = view["business"]
    floor = level(reading.scope.policy.cross_unit_reference.level) if judged is Access.FULL else Access.NONE
    projection = business["projection"] if judged is Access.FULL else None  # formal 不带投影项，见 _formal
    items = projection["items"] if projection else []
    linked = [pin["object_id"] for relation in business["relations"] for pin in _pins(relation["value"])]
    levels = reading.judge_ids([*linked, *(entry["source"]["object_id"] for entry in business["referenced_by"]),
                                *(item["object_id"] for item in items)])

    def seen(object_id: str) -> bool:
        return max(levels[object_id].level, floor) >= Access.STUB
    withheld: dict[str, int] = {}
    relations = []
    for relation in business["relations"]:
        value, cut = _keep_pins(relation["value"], seen)
        relations.append({**relation, "value": value})
        withheld["relations"] = withheld.get("relations", 0) + cut
    referenced_by = [entry for entry in business["referenced_by"] if seen(entry["source"]["object_id"])]
    withheld["referenced_by"] = len(business["referenced_by"]) - len(referenced_by)
    shaped = {**business, "relations": relations, "referenced_by": referenced_by}
    if projection is not None:
        kept = [item for item in items if levels[item["object_id"]].level is Access.FULL]
        shaped["projection"] = {**projection, "items": kept}
        withheld["projection"] = len(items) - len(kept)
    entries = [{"kind": kind, "count": count, "reason": "not_visible"} for kind, count in withheld.items() if count]
    identity, records = view["identity"], view["records"]
    if judged is Access.FORMAL:
        reading.downgraded.append(target.head["object_id"])
        shaped, cut_blocks = _formal(target.head, shaped)
        entries.extend(cut_blocks)
        identity = {**identity, "delegations": []}
        records = {**records, "latest_state": None, "confirmed_review": None, "open_issues": []}
    for entry in entries:
        reading._withhold(entry["kind"], entry["count"])
    return {**view, "business": {**shaped, "access": judged.name.lower(), "withheld": entries},
            "identity": identity, "records": records}


def _formal(head: Mapping[str, Any], business: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """formal 级的 business：块只留已成为正式内容的定义类块——读的修订是正式内容指针那一修订时，有门类型给 class 为 formal
    的定义类块，无门类型给全部定义类块；其余的块与修订内的过程内容不给。返回整形后的 business 与扣下的块。"""
    spec = world_registry.object_spec(business["object_type"])
    shown = {block["id"] for block in spec["blocks"]
             if block["kind"] == "definition" and (block["class"] == "formal" or not spec["gated"])}
    effective = head["effective_revision_id"]
    formal_now = effective is not None and str(business["revision_id"]) == str(effective)
    blocks = [block for block in business["blocks"] if formal_now and block["id"] in shown]
    cut = len(business["blocks"]) - len(blocks)
    reason = "formal_only" if formal_now else "not_formal_yet" if effective is None else "not_formal"
    return ({**business, "blocks": blocks, "component_ledger": [], "projection": None, "round": None,
             "baseline": None, "plan_confirmation": None, "pending_change": None},
            [{"kind": "blocks", "count": cut, "reason": reason}] if cut else [])


def _shape_children(reading: Reading, target: Target, view: dict[str, Any]) -> dict[str, Any]:
    """取子对象：只列 full 与 formal 的子对象，不计条数（同列对象）。"""
    levels = reading.judge_ids(child["object_id"] for child in view["children"])
    kept = [child for child in view["children"] if _listable(child, levels[child["object_id"]])]
    reading._hide("children", [child["object_id"] for child in view["children"] if child not in kept])
    return {**view, "children": kept}


def _event_views(reading: Reading, views: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """cited_by 只留可见的引用事件，不计条数（同事件检索不给总数）。"""
    visible = reading.visible_events(item["event_id"] for view in views for item in view["cited_by"])
    shaped = []
    for view in views:
        kept = [item for item in view["cited_by"] if item["event_id"] in visible]
        reading._withhold("cited_by", len(view["cited_by"]) - len(kept))
        shaped.append({**view, "cited_by": kept})
    return shaped


def _shape_events(reading: Reading, target: Target, view: dict[str, Any]) -> dict[str, Any]:
    return {**view, "events": _event_views(reading, view["events"])}


def _as_is(reading: Reading, target: Target, view: Any) -> Any:
    return view


# 投影种类 → 最低级别与整形。取对象读到状态快照时按 snapshot 判；绑在 0.2、0.1 的对象在 target 里已只认 full。
PROJECTIONS: dict[str, Projection] = {
    "object": Projection(Access.FORMAL, _shape_object),
    "snapshot": Projection(Access.FULL, _as_is),
    "state": Projection(Access.FULL, _as_is),
    "events": Projection(Access.FULL, _shape_events),
    "children": Projection(Access.FULL, _shape_children),
}
