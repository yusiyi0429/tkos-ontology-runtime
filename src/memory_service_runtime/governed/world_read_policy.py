"""world 读隔离的判级与整形（ADR-0029，#163 第一步）。

判级只在这里做，读面不自己判。一次读（一个事务）在 scope 栅栏之后开一个 ``Reading``（``reading(conn, ctx, surface)``），
读面拿它判级、整形：

- ``target``：取一个 world 对象的行与当前绑定（同 ``bound_contract``）并判级；绑在 0.2、0.1 的对象只认 full，冻结的模块不改。
- ``read``：按投影种类（``PROJECTIONS``）要求最低级别，不够的在 enforce 下 404，与对象不存在不可区分；够的产出投影再整形。
  ``require_full``、``require_receipt``、``require_event`` 是只判不整形的读面。取对象在 formal 级只读正式内容指针那一修订
  （``formal_version``）。
- ``objects_condition``、``events_condition``：列对象、事件检索在 SQL 里加的可见条件；``listed``、``searched`` 在 shadow 下
  记下本应不列的行。``event_views`` 把事件投影里引用它的事件（cited_by）留到可见的，``pending_gates`` 去掉不能 full 读的门
  与门在等的看不见的上游。取上下文、公司取材按 ``access`` 与 ``formal_block_ids``、``counterparts`` 逐层整形
  （world_v03_context、world_company_context）。

经它的读面登记在 ``WIRED``（方法与路由模板），还没接的在 ``UNWIRED``：``UNWIRED`` 不为空时控制面不装 enforce 的读策略
（control.install_read_policy），路由归类测试（tests/test_read_isolation_routes.py）核对两者与 OpenAPI 的读操作对得上。

scope 没有读策略行时 ``Reading`` 什么都不查也不改，读面照旧：scope 内有生效指派就能读全部（0.3 契约第 15.1 节）。shadow 只算
不拦：输出一字不改，本应拒绝、降级、扣下的照算；两种模式下有这些情形的读，都在运行日志记一行 ``governed_read_policy``
（只有 id 与条数，不记正文）。凭授权或代读的读另记一行 ``governed_read``：授权 id、两个主体、判过级且可见的对象与事件条数。

数据形状：
- ``Access``：四档访问级。``Judgment``：调用者对一个对象的级别与给出它的规则（``Rule``）。
- ``ReadScope``：``load`` 在调用者的事务里装出的事实（策略、成员域、角色、授权）。参与（R3、R4a、R4b）要查事件，由
  ``participation`` 查，``Reading`` 在静态规则给不到 full 时才查，一个事务一次。都不跨事务留：撤指派、撤授权一提交，之后
  开始的读就按新权限判，同撤权栅栏（verification/authority_fence 的 NoReadAfterRevoke）。
- ``ReadAs``：代读（R6）时被代的那个人的身份与 ReadScope，和让代读成立的 read_as 授权。
- ``PROJECTIONS``：投影种类 → (最低级别, 整形函数)。整形函数给出调用者这一级能看的投影，不改原投影。

规则（几条同时给级时取最高的一级）：
- R1 本域成员：调用者在对象所在的域有任一生效指派，full。
- R2 主干上游：对象在公司域（Company 对象所在的域），开到策略的 ``upstream_level``，最高 formal。快照不在其内：快照与主体
  同域（契约第 7 节），只按 R1、R3 与授权判。
- R3 公司复盘：已确认的公司复盘快照，调用者在任一域持策略列出的角色，这条快照 full。
- R4a 问题承接人：调用者是一个没处置的问题当前路由的承接人或已承接的承接人，主受影响对象 full。
- R4b 本轮被指定的人：调用者在 Strategy 当前一轮的指定名单里，这个 Strategy full。
- R4c 跨链关系：调用者 full 读的对象里，关系与 referenced_by 的对端至少是策略的 ``cross_unit_reference.level``；只作用于
  投影里内联的关系，不能凭 id 直接取 stub。对端仍是 none 的不列，只计条数；只凭这一条看见的对端，``show_title`` 为真时
  另带它正式内容指针那一修订的标题（还没有正式内容的不带）。
低于 full 的读者看到的表头（列对象、门的上游、公司取材、取上下文的 formal 层）都取正式内容指针那一修订（``_formal_heads``），
不按最新的草稿或活动修订。写路径引用看不见的对象与事件按不存在答（``unseen``、``refusals_as_not_found``，WorldExecution.pin）。
- R5 显式授权：gov_read_grants 里发给调用者、还没到期也没撤销的授权，范围是整个 scope、一个域或一个对象。
- R6 代读：持生效的 scope 级 read_as 授权的调用者带请求头 X-World-Reader（routes.ReadAsHeader 交到 ``READER``），按那个人
  与调用者两者中低的一级判。
事件跟着主体走：任一主体对象是 full，这条事件才可见。

import 层：「协议、生命周期与读取」层；引 db、errors、strict_types、world_structure_models、0.3 的读取、登记与 Strategy 一轮、
事件主体与运行日志。
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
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

POLICY_SCHEMA = "world.read-policy/0.1"
# 只按 R1、R3 与授权判的对象类型：R2 不给它们级别。
OWN_DOMAIN_ONLY = frozenset({"StateSnapshot"})
# 代读：routes.ReadAsHeader 在 WIRED 的路由上把 X-World-Reader 的值（被代的人的 principal id）放在这里，reading() 取用。
READER: ContextVar[str | None] = ContextVar("world_reader", default=None)

# 经读策略判级与整形的读面（方法, 路由模板）。代读头只在这些路由上收，别的路由带了它答 422；泄漏矩阵
# （tests/test_read_isolation_db.py 的 COVERED）逐条覆盖，路由归类测试核对两者相同。
WIRED = frozenset({
    ("GET", "/v1/world/objects"), ("GET", "/v1/world/objects/{object_id}"),
    ("GET", "/v1/world/objects/{object_id}/state"), ("GET", "/v1/world/objects/{object_id}/events"),
    ("GET", "/v1/world/objects/{object_id}/children"), ("GET", "/v1/world/events"),
    ("GET", "/v1/world/gates/pending"), ("GET", "/v1/action-receipts/{receipt_id}"),
    ("GET", "/v1/task-writeback/tasks/{task_id}"), ("POST", "/v1/world/objects/{object_id}/context"),
    ("POST", "/v1/world/company-context"), ("POST", "/v1/task-writeback/prepare"), ("POST", "/v1/task-writeback/verify"),
    ("POST", "/v1/world-app/task-changes/prepare"), ("POST", "/v1/world-app/task-changes/verify"),
    ("POST", "/v1/world-app/personal-actions/verify"),
})
# 还没接读策略的读面（方法, 路由模板）→ 为什么还没接。不为空时 install-read-policy 不装 enforce（只能 shadow），这样新加的
# 读面没接上就切不到 enforce；路由归类测试把它当作「后接」的清单。
UNWIRED: dict[tuple[str, str], str] = {}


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
    """R4c：调用者能 full 读的对象经关系指向、或被它指向的对端，给到哪一级；none 时只计条数。show_title：只凭 R4c 看见的
    对端另带标题。"""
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
    grant_ids: tuple[str, ...] = ()  # 调用者生效的读授权（运行日志 governed_read）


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


_IN_FORCE = """g.scope_id=%s AND g.grantee_id=%s AND g.valid_from <= clock_timestamp() AND g.valid_until > clock_timestamp()
              AND NOT EXISTS (SELECT 1 FROM gov_read_grant_revocations r
                               WHERE r.scope_id=g.scope_id AND r.grant_id=g.grant_id)"""


def load(conn: Any, ctx: Any) -> ReadScope | None:
    """在调用者的事务里、拿到 scope 栅栏之后（db.authenticate 之后）装出 ReadScope。

    不跨事务缓存：撤指派、撤授权一提交，之后开始的读就按新权限判，同撤权栅栏。scope 没有读策略行时返回 None，只查这一次；
    有的话策略、Company 与调用者生效的读授权在同一条查询里取。指派用 db.authenticate 在同一事务、栅栏之后读到的
    （ctx.assignments），没有时（代读时被代的人）另查；调用者没有生效指派是 403，同各读面。"""
    row = conn.execute(
        """SELECT p.policy_seq, p.content,
                  (SELECT jsonb_build_object('object_id', o.object_id, 'domain_id', o.domain_id) FROM gov_objects o
                    WHERE o.scope_id=p.scope_id AND o.object_type='Company') AS company,
                  (SELECT coalesce(jsonb_agg(jsonb_build_object('grant_id', g.grant_id, 'target_kind', g.target_kind,
                                                                'domain_id', g.domain_id, 'object_id', g.object_id,
                                                                'level', g.level)), '[]'::jsonb)
                     FROM gov_read_grants g WHERE """ + _IN_FORCE + """) AS grants
             FROM gov_read_policies p WHERE p.scope_id=%s ORDER BY p.policy_seq DESC LIMIT 1""",
        (ctx.scope_id, ctx.principal_id, ctx.scope_id)).fetchone()
    if row is None:
        return None
    assignments = getattr(ctx, "assignments", None) or db._assignments(conn, ctx)
    # 0.2、0.3 的写入都保证一个 scope 至多一个 Company。
    company, grants = row["company"], row["grants"]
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
                     company_object=None if company is None else str(company["object_id"]),
                     grant_ids=tuple(sorted(str(grant["grant_id"]) for grant in grants)))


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
class ReadAs:
    """代读（R6）：被代的人的身份上下文与 ReadScope（没装读策略时为 None），让它成立的 read_as 授权。"""
    ctx: Any
    scope: ReadScope | None
    grant_ids: tuple[str, ...]


def read_as(conn: Any, ctx: Any, reader: str | None, surface: str) -> ReadAs | None:
    """X-World-Reader（R6）：调用者要持生效的 scope 级 read_as 授权，被代的要是本 scope 有生效指派的人，否则 403。没装读
    策略的 scope 也这样核（对接方开启前后行为一致），那里判级照旧全读，只记 governed_read。被拒的代读也记一行
    governed_read（refused 写原因，只有 id）：审计要看得到谁试过代谁读。"""
    if reader is None:
        return None

    def refuse(reason: str, message: str) -> GovernedError:
        observability.log("governed_read", surface=surface, scope_id=ctx.scope_id, principal_id=ctx.principal_id,
                          reader=reader, refused=reason)
        return GovernedError("FORBIDDEN", message)
    grants = [str(row["grant_id"]) for row in conn.execute(
        "SELECT g.grant_id FROM gov_read_grants g WHERE " + _IN_FORCE + " AND g.read_as AND g.target_kind='scope'"
        " ORDER BY g.grant_id", (ctx.scope_id, ctx.principal_id)).fetchall()]
    if not grants:
        raise refuse("no_read_as_grant", "X-World-Reader needs a scope-wide read_as grant in force.")
    person = conn.execute("SELECT principal_type FROM gov_principals WHERE scope_id=%s AND principal_id=%s",
                          (ctx.scope_id, reader)).fetchone()
    if person is None or person["principal_type"] != "human":
        raise refuse("not_a_person", "X-World-Reader names a person of this scope.")
    judged = readers.judged_context(ctx, reader)
    try:
        db._assignments(conn, judged)  # 没有生效指派、已停用的人：403
    except GovernedError:
        raise refuse("no_assignment", "X-World-Reader names a person of this scope.") from None
    return ReadAs(ctx=judged, scope=load(conn, judged), grant_ids=tuple(grants))


def enforcing(conn: Any, ctx: Any) -> Reading | None:
    """写路径要按读策略判引用时用（WorldExecution.pin）：scope 装的是 enforce 读策略时给一次 Reading，否则 None。"""
    scope = load(conn, ctx)
    return Reading(conn, ctx, scope, "write_refs") if scope is not None and scope.policy.mode == "enforce" else None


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


@dataclass
class _Viewer:
    """判级按谁算：调用者；代读时另有被代的人。参与一个事务查一次。"""
    ctx: Any
    scope: ReadScope
    participating: dict[str, Rule] | None = None


class Reading:
    """一次读的判级与记录：一个事务一个，由 ``reading`` 开，收尾时有本应拒绝、降级或扣下的就记一行运行日志。
    scope 为 None（没有读策略）时什么都不查、不拦、不改。代读（as_reader）时级别取调用者与被代的人两者中低的。"""

    def __init__(self, conn: Any, ctx: Any, scope: ReadScope | None, surface: str,
                 as_reader: ReadAs | None = None) -> None:
        self.conn, self.ctx, self.scope, self.surface, self.as_reader = conn, ctx, scope, surface, as_reader
        self._viewers = [] if scope is None else [_Viewer(ctx, scope)] + (
            [_Viewer(as_reader.ctx, as_reader.scope)] if as_reader is not None else [])
        self.denied: list[str] = []  # 答 404 的对象、回执或事件 id
        self.hidden: dict[str, list[str]] = {}  # 列表里不列的：种类 → id
        self.downgraded: list[str] = []  # 只给到 formal 的对象 id
        self.withheld: dict[str, int] = {}  # 投影里扣下的条目：种类 → 条数
        self.seen_objects: set[str] = set()  # 判过级、看得见的对象（governed_read 的条数）
        self.seen_events: set[str] = set()

    @property
    def enforce(self) -> bool:
        return self.scope is not None and self.scope.policy.mode == "enforce"

    def output(self, shaped: Any, original: Any) -> Any:
        """enforce 给整形后的，shadow 原样给。"""
        return shaped if self.enforce else original

    # ------------------------------------------------------------ 判级
    def _judge(self, viewer: _Viewer, head: Mapping[str, Any]) -> Judgment:
        found = judge(viewer.scope, head)
        if found.level is Access.FULL:
            return found
        if viewer.participating is None:
            viewer.participating = participation(self.conn, viewer.ctx, viewer.scope)
        return judge(viewer.scope, head, viewer.participating)

    def judge(self, head: Mapping[str, Any]) -> Judgment:
        found = min((self._judge(viewer, head) for viewer in self._viewers), key=lambda item: item.level)
        if found.level > Access.NONE:
            self.seen_objects.add(str(head["object_id"]))
        return found

    def access(self, head: Mapping[str, Any]) -> Access:
        """调用者对一行 gov_objects 的级别；没有读策略时是 full。"""
        return Access.FULL if self.scope is None else self.judge(head).level

    def _heads(self, object_ids: Iterable[str]) -> list[dict[str, Any]]:
        ids = sorted(set(object_ids))
        return self.conn.execute(
            "SELECT object_id, domain_id, object_type FROM gov_objects WHERE scope_id=%s AND object_id = ANY(%s::uuid[])",
            (self.ctx.scope_id, ids)).fetchall() if ids else []

    def judge_ids(self, object_ids: Iterable[str]) -> dict[str, Judgment]:
        """这些对象各自的判级；不是本 scope 的对象是 none。"""
        ids = sorted(set(object_ids))
        found = {str(row["object_id"]): self.judge(row) for row in self._heads(ids)}
        return {object_id: found.get(object_id, NOT_VISIBLE) for object_id in ids}

    def visible_events(self, event_ids: Iterable[str]) -> set[str]:
        """这几条事件里调用者可见的：任一主体对象是 full。"""
        ids = sorted(set(event_ids))
        if not ids:
            return set()
        rows = self.conn.execute(
            """SELECT s.event_id, o.object_id, o.domain_id, o.object_type FROM gov_world_event_subjects s
                 JOIN gov_objects o ON o.scope_id=s.scope_id AND o.object_id=s.object_id::uuid
                WHERE s.scope_id=%s AND s.event_id = ANY(%s::uuid[])""",
            (self.ctx.scope_id, ids)).fetchall()
        visible = {str(row["event_id"]) for row in rows if self.judge(row).level is Access.FULL}
        self.seen_events |= visible
        return visible

    def _reach(self, viewer: _Viewer) -> tuple[list[str], list[str], list[str], list[str]]:
        """SQL 条件用的集合：full 的域与对象、formal 的域与对象（scope 级授权由调用方另判）。与 judge 同一套规则。"""
        scope = viewer.scope
        if viewer.participating is None:
            viewer.participating = participation(self.conn, viewer.ctx, scope)
        full_domains = set(scope.member_domains) | {key for key, found in scope.domain_levels.items()
                                                    if found is Access.FULL}
        full_objects = {key for key, found in scope.object_levels.items() if found is Access.FULL} | set(
            viewer.participating)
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

    def listable(self, target: Target) -> bool:
        """这个对象列对象时列不列（full 与 formal 列，快照只列 full）；没有读策略时都列。"""
        return target.judgment is None or _listable(target.head, target.judgment)

    def require_full(self, object_id: str) -> Target:
        found = self.target(object_id)
        self.require(found, Access.FULL)
        return found

    def require_event(self, event_id: str) -> None:
        """事件检索的 cites 指向的事件：要可见，否则 404。"""
        if self.scope is not None and event_id not in self.visible_events([event_id]):
            self._deny(event_id)

    def require_receipt(self, row: Mapping[str, Any]) -> None:
        """一张 world 回执：原调用者可读自己的；其余要对回执涉及的每个对象都 full，否则 404，与回执不存在相同。代读时
        调用者与被代的人各自要过这一条。"""
        if self.scope is None:
            return
        ids = {str(item["object_id"]) for item in row["object_versions"]}
        ids.update(str(item["object_id"]) for item in row["result"].get("subject_refs", []))
        if row["target_object_id"]:
            ids.add(str(row["target_object_id"]))
        heads = self._heads(ids)
        if len(heads) < len(ids) or not all(
                str(row["principal_id"]) == viewer.ctx.principal_id
                or all(self._judge(viewer, head).level is Access.FULL for head in heads) for viewer in self._viewers):
            self._deny(str(row["receipt_id"]), GovernedError("NOT_FOUND", "Receipt was not found", status=404))

    def formal_version(self, target: Target, version: int | None) -> int | None:
        """取对象读哪一修订：formal 级只读已成为正式内容的那一修订（正式内容指针），还没有正式内容的只读最新修订（只给
        表头）；指定的版本不是它，在 enforce 下 404。其余级别与没有读策略时照请求。"""
        if self.scope is None or target.judgment.level is not Access.FORMAL:
            return version
        head = target.head
        allowed = self.conn.execute(
            "SELECT object_version FROM gov_object_revisions WHERE scope_id=%s AND revision_id=%s",
            (self.ctx.scope_id, head["effective_revision_id"] or head["latest_revision_id"])).fetchone()["object_version"]
        if version is not None and version != allowed:
            self._deny(str(head["object_id"]))
            return version
        return self.output(allowed, version)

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
        """一个已判过、至少 formal 的 0.3 读投影按级整形（取对象以外的读面用，例如 Task 回写的取 Task、公司取材）。"""
        if self.scope is None:
            return view
        return self.output(_shape_object(self, target, view), view)

    def event_views(self, views: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """事件投影（取事件、事件检索）：引用它的事件（cited_by，带正文首行）只留可见的。"""
        if self.scope is None:
            return views
        return self.output(_event_views(self, views), views)

    def unseen(self, head: Mapping[str, Any]) -> bool:
        """写路径点名或引用的对象调用者看不见（none），按不存在答（refusals_as_not_found、check_versions、referenced_head）。
        看得见的范围同 referable 对整条对象的判断。"""
        return not self.referable(head)

    def referable(self, head: Mapping[str, Any], block: str | None = None, component: str | None = None) -> bool:
        """写路径能不能引用这个对象（block、component 是引用里的块与组件，整条对象时为 None），不能的按引用不存在答
        （WorldExecution.pin）。看得见（不是 none）的都能引。状态快照有一个例外：主体调用者能 full 读，而这条快照是主体的
        最新状态快照时，整条与它的块、组件都能引；只是带着一个还没处置的问题组件（按组件 id 认，不只认 open_issues 给的最新
        一条）时，只能引整条，或 ``#issues/<它带着的、还没处置的那个问题组件>``，别的块与组件一概按不存在答，组件 id 是调用方
        自取的易猜字符串，不然能拿这条快照试出别的组件在不在。问题的承接人凭 R4a 读主受影响对象，承接、处置时引用的是路由当时
        钉的那条快照，问题组件之后可能已被更新的快照带下去。不带还没处置的问题的历史快照整条都按看不见答。"""
        if self.judge(head).level is not Access.NONE:
            return True
        if head["object_type"] not in OWN_DOMAIN_ONLY:
            return False
        row = self.conn.execute(
            """SELECT r.payload->'subject_ref'->>'object_id' AS subject, r.payload->'blocks'->'issues' AS issues
                 FROM gov_objects o JOIN gov_object_revisions r
                   ON r.scope_id=o.scope_id AND r.revision_id=o.latest_revision_id
                WHERE o.scope_id=%s AND o.object_id=%s""", (self.ctx.scope_id, head["object_id"])).fetchone()
        if row is None or row["subject"] is None or self.judge_ids([row["subject"]])[
                row["subject"]].level is not Access.FULL:
            return False
        latest = readers.latest_snapshot(self.conn, self.ctx, row["subject"])
        if latest is not None and latest["object_id"] == str(head["object_id"]):
            return True
        carried = {item["id"] for item in ((row["issues"] or {}).get("components") or [])}
        held = carried & {issue["component_id"] for issue in readers.open_issues(self.conn, self.ctx, row["subject"])}
        return bool(held) and (block is None and component is None or block == "issues" and component in held)

    def unseen_event(self, event_id: str) -> bool:
        """写路径引用的事件调用者看不见（没有一个主体对象能 full 读）。"""
        return event_id not in self.visible_events([event_id])

    def full_only(self, kind: str, object_ids: Iterable[str]) -> set[str]:
        """这些对象里调用者能 full 读的（enforce）；shadow 与没有读策略时原样给，扣下的照记条数（kind）。"""
        ids = set(object_ids)
        if self.scope is None:
            return ids
        kept = {key for key, found in self.judge_ids(ids).items() if found.level is Access.FULL}
        self._withhold(kind, len(ids) - len(kept))
        return self.output(kept, ids)

    def counterparts(self, levels: Mapping[str, Judgment], full: bool) -> tuple[Callable[[str], bool], dict[str, str]]:
        """关系与 referenced_by 的对端（levels：judge_ids 给的判级）怎么给：看不看得见，与只凭 R4c 看见的对端的标题。
        full 是关系所在的对象调用者能 full 读（这时对端至少是 R4c 的级别）。"""
        floor = level(self.scope.policy.cross_unit_reference.level) if full else Access.NONE
        stubbed = [key for key, found in levels.items() if found.level is Access.NONE and floor >= Access.STUB]
        return (lambda object_id: max(levels[object_id].level, floor) >= Access.STUB), self._titles(stubbed)

    def _titles(self, object_ids: list[str]) -> dict[str, str]:
        """只凭 R4c 看见的对端的标题（策略 cross_unit_reference.show_title）：正式内容指针那一修订的标题，还没有正式内容的
        不给（它最新的修订是草稿）。"""
        if not object_ids or not self.scope.policy.cross_unit_reference.show_title:
            return {}
        return {key: head["title"] for key, head in self._formal_heads(object_ids, effective_only=True).items()}

    def _formal_heads(self, object_ids: Iterable[str], *, effective_only: bool = False) -> dict[str, dict[str, Any]]:
        """低于 full 的读者看到的表头取哪一修订：正式内容指针那一修订（没有时最新修订，effective_only 时不给）的修订序号、
        修订 id、标题与 parent_ref。"""
        ids = sorted(set(object_ids))
        pointer = "o.effective_revision_id" if effective_only else "COALESCE(o.effective_revision_id, o.latest_revision_id)"
        return {str(row["object_id"]): {"version": row["version"], "revision_id": str(row["revision_id"]),
                                        "title": row["title"], "parent_ref": row["parent_ref"]} for row in self.conn.execute(
            f"""SELECT o.object_id, r.object_version AS version, r.revision_id, r.payload->>'title' AS title,
                       r.payload->'parent_ref' AS parent_ref
                  FROM gov_objects o JOIN gov_object_revisions r ON r.scope_id=o.scope_id AND r.revision_id={pointer}
                 WHERE o.scope_id=%s AND o.object_id = ANY(%s::uuid[])""", (self.ctx.scope_id, ids)).fetchall()} \
            if ids else {}

    def objects_condition(self, alias: str = "o", *, full_only: bool = False) -> tuple[str, list[Any]] | None:
        """列对象在 enforce 下加的可见条件（SQL 片段与参数）：只列 full 与 formal 的行，状态快照只列 full 的；full_only 时
        只列 full 的（按活动属性筛，formal 级看不到那些属性）。None 是不加。代读时调用者与被代的人的条件都要满足。"""
        if not self.enforce:
            return None
        parts, params = [], []
        for viewer in self._viewers:
            if viewer.scope.scope_level is Access.FULL:
                continue
            full_domains, full_objects, formal_domains, formal_objects = self._reach(viewer)
            params += [full_domains, full_objects]
            if full_only:
                parts.append(f"({alias}.domain_id = ANY(%s::uuid[]) OR {alias}.object_id = ANY(%s::uuid[]))")
                continue
            if viewer.scope.scope_level >= Access.FORMAL:
                formal = "TRUE"
            else:
                formal = f"({alias}.domain_id = ANY(%s::uuid[]) OR {alias}.object_id = ANY(%s::uuid[]))"
                params += [formal_domains, formal_objects]
            parts.append(f"(({alias}.domain_id = ANY(%s::uuid[]) OR {alias}.object_id = ANY(%s::uuid[]))"
                         f" OR ({alias}.object_type <> 'StateSnapshot' AND {formal}))")
        return (" AND ".join(parts), params) if parts else None

    def events_condition(self, alias: str = "e") -> tuple[str, list[Any]] | None:
        """事件检索在 enforce 下加的可见条件：任一主体对象是 full；None 是不加。代读时两者都要满足。"""
        if not self.enforce:
            return None
        parts, params = [], []
        for viewer in self._viewers:
            if viewer.scope.scope_level is Access.FULL:
                continue
            full_domains, full_objects, _, _ = self._reach(viewer)
            parts.append(f"""EXISTS (SELECT 1 FROM gov_world_event_subjects vs
                              JOIN gov_objects vo ON vo.scope_id=vs.scope_id AND vo.object_id=vs.object_id::uuid
                             WHERE vs.scope_id={alias}.scope_id AND vs.event_id={alias}.event_id
                               AND (vo.domain_id = ANY(%s::uuid[]) OR vo.object_id = ANY(%s::uuid[])))""")
            params += [full_domains, full_objects]
        return (" AND ".join(parts), params) if parts else None

    def listed(self, rows: list[dict[str, Any]], *, full_only: bool = False) -> list[dict[str, Any]]:
        """列对象的一页行（带 object_id、domain_id、object_type 与表头的 version、revision_id、title、external_refs）：
        shadow 下记下本应不列的（full_only 时 formal 的也算）；enforce 下 SQL 已经筛过，formal 的行表头换成正式内容指针那
        一修订的，活动属性 external_refs 不给（同取对象的 formal 视图）。"""
        if self.scope is None:
            return rows
        judged = {str(row["object_id"]): self.judge(row) for row in rows}

        def listable(row: dict[str, Any]) -> bool:
            found = judged[str(row["object_id"])]
            return found.level is Access.FULL if full_only else _listable(row, found)
        if not self.enforce:
            self._hide("objects", [row["object_id"] for row in rows if not listable(row)])
            return rows
        formal = [key for key, found in judged.items() if found.level is not Access.FULL]
        heads = self._formal_heads(formal)
        return [{**row, **heads.get(str(row["object_id"]), {}), "external_refs": None}
                if str(row["object_id"]) in heads else row for row in rows]

    def searched(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """事件检索的一页行：shadow 下记下本应不列的；enforce 下 SQL 已经筛过。"""
        if self.scope is None:
            return rows
        ids = [str(row["event_id"]) for row in rows]
        if self.enforce:
            self.seen_events.update(ids)
        else:
            visible = self.visible_events(ids)
            self._hide("events", [event_id for event_id in ids if event_id not in visible])
        return rows

    def pending_gates(self, result: dict[str, Any]) -> dict[str, Any]:
        """等我记的门：去掉调用者不能 full 读的对象上的门，只给去掉的条数；留下的门在等的上游（waiting_on）里，调用者列
        不出来的（同列对象：full 与 formal，快照只认 full）也去掉，只计条数。"""
        if self.scope is None:
            return result
        items = [*result["gates"], *result["optional"]]

        def upstream(item: dict[str, Any]) -> list[dict[str, Any]]:
            return [entry for outcome in item["outcomes"] for blocked in outcome["blocked_by"]
                    for entry in blocked["waiting_on"]]
        levels = self.judge_ids([*(item["object"]["object_id"] for item in items),
                                 *(entry["object"]["object_id"] for item in items for entry in upstream(item))])

        def shown(entry: dict[str, Any]) -> bool:
            return _listable(entry["object"], levels[entry["object"]["object_id"]])
        # 只给到 formal 的上游，简头的标题与修订序号取正式内容指针那一修订（同列对象）。
        formal = self._formal_heads(entry["object"]["object_id"] for item in items for entry in upstream(item)
                                    if shown(entry) and levels[entry["object"]["object_id"]].level is not Access.FULL)

        def brief(entry: dict[str, Any]) -> dict[str, Any]:
            head = formal.get(entry["object"]["object_id"])
            return {**entry, "object": {**entry["object"], "version": head["version"], "title": head["title"]}} \
                if head else entry

        def kept(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [{**item, "outcomes": [
                {**outcome, "blocked_by": [{**blocked, "waiting_on": [brief(entry) for entry in blocked["waiting_on"]
                                                                       if shown(entry)]}
                                           for blocked in outcome["blocked_by"]]} for outcome in item["outcomes"]]}
                    for item in entries if levels[item["object"]["object_id"]].level is Access.FULL]
        dropped = [item["object"]["object_id"] for item in items
                   if levels[item["object"]["object_id"]].level is not Access.FULL]
        waited = sum(1 for item in items if levels[item["object"]["object_id"]].level is Access.FULL
                     for entry in upstream(item) if not shown(entry))
        gates, optional = kept(result["gates"]), kept(result["optional"])
        self._hide("gates", dropped)
        self._withhold("waiting_on", waited)
        withheld = [{"kind": kind, "count": count, "reason": "not_visible"}
                    for kind, count in (("gates", len(dropped)), ("waiting_on", waited)) if count]
        shaped = {**result, "gates": gates, "optional": optional, "withheld": withheld}
        return self.output(shaped, result)

    def _hide(self, kind: str, ids: list[str]) -> None:
        if ids:
            self.hidden.setdefault(kind, []).extend(ids)

    def _withhold(self, kind: str, count: int) -> None:
        if count:
            self.withheld[kind] = self.withheld.get(kind, 0) + count

    def finish(self) -> None:
        """有本应拒绝、降级或扣下的，记一行运行日志：只有 id 与条数。凭授权（调用者持生效的读授权）或代读的读，另记一行
        governed_read：授权 id、两个主体、判过级且看得见的对象与事件条数（没装读策略时不判级，条数为 None）。"""
        reader = {} if self.as_reader is None else {"reader": self.as_reader.ctx.principal_id}
        if self.scope is not None and (self.denied or self.hidden or self.downgraded or self.withheld):
            observability.log("governed_read_policy", surface=self.surface, mode=self.scope.policy.mode,
                              scope_id=self.ctx.scope_id, principal_id=self.ctx.principal_id,
                              policy_seq=self.scope.policy_seq, denied=self.denied, hidden=self.hidden,
                              downgraded=self.downgraded, withheld=self.withheld, **reader)
        if self.as_reader is None and (self.scope is None or not self.scope.grant_ids):
            return
        grant_ids = sorted({*(self.scope.grant_ids if self.scope else ()),
                            *(self.as_reader.grant_ids if self.as_reader else ())})
        reader_grants = list(self.as_reader.scope.grant_ids) if self.as_reader and self.as_reader.scope else []
        observability.log("governed_read", surface=self.surface, scope_id=self.ctx.scope_id,
                          principal_id=self.ctx.principal_id, reader=reader.get("reader"), grant_ids=grant_ids,
                          reader_grant_ids=reader_grants, mode=self.scope and self.scope.policy.mode,
                          policy_seq=self.scope and self.scope.policy_seq,
                          objects=len(self.seen_objects) if self.scope else None,
                          events=len(self.seen_events) if self.scope else None)


@contextmanager
def reading(conn: Any, ctx: Any, surface: str) -> Iterator[Reading]:
    """一次读：在调用者的事务里、栅栏之后装出 ReadScope（没有读策略时只查这一次），带了代读头的另核 read_as 授权、装被代的
    人的 ReadScope；读完记运行日志。surface 是读面的名字。"""
    current = Reading(conn, ctx, load(conn, ctx), surface, read_as(conn, ctx, READER.get(), surface))
    try:
        yield current
    finally:
        current.finish()


# ------------------------------------------------------------ 写入口的拒绝
@contextmanager
def refusals_as_not_found(conn: Any, ctx: Any, request: Any,
                          resolved: Callable[[], Iterable[str]] = tuple) -> Iterator[None]:
    """写入口的判权与依赖核对（0.3 的动作）：装了 enforce 读策略的 scope 上，拒绝（403、409、422）的请求以调用者看不见的
    对象（Reading.unseen）为目标、期望版本，或执行类按 id 找到的引用对象（resolved() 给出：快照的主体、问题所在的快照，
    执行类在判权时记下）时，一律答成对象不存在（404），与它们不存在时找不到的答复相同。只改答复，不放宽写权：被拒的照样被拒。
    钉定引用不在这里判：执行类钉引用时（WorldExecution.pin）把看不见的对象、事件按不存在拒，答复与引用不存在的相同；参数里
    别处（例如正文）出现的 id 不是引用，不算点名，否则可见目标上的冲突会因正文提到某个 id 而变成 404，反倒透露那个 id 在。"""
    try:
        yield
    except GovernedError as exc:
        if exc.status in {403, 409, 422} and request.contract_version == readers.CONTRACT_VERSION \
                and _names_invisible(conn, ctx, request, resolved()):
            raise GovernedError("NOT_FOUND") from None
        raise


def _names_invisible(conn: Any, ctx: Any, request: Any, resolved: Iterable[str]) -> bool:
    try:
        check = enforcing(conn, ctx)
    except GovernedError:  # 调用者没有生效指派：原来的拒绝照答
        return False
    if check is None:
        return False
    named = {str(item.object_id) for item in request.expected_versions} | {str(key) for key in resolved}
    if request.target:
        named.add(str(request.target.object_id))
    return any(check.unseen(row) for row in check._heads(named))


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


def titled(value: Any, titles: Mapping[str, str]) -> Any:
    """钉定引用（单个、列表或空）给只凭 R4c 看见的对端另带标题（titles：对端 id → 标题）。"""
    if isinstance(value, list):
        return [titled(pin, titles) for pin in value]
    if value is None or value["object_id"] not in titles:
        return value
    return {**value, "title": titles[value["object_id"]]}


def formal_block_ids(object_type: str) -> frozenset[str]:
    """formal 级给的块（只在读正式内容指针那一修订时给）：有门类型是 class 为 formal 的定义类块，无门类型是全部定义类块。"""
    spec = world_registry.object_spec(object_type)
    return frozenset(block["id"] for block in spec["blocks"]
                     if block["kind"] == "definition" and (block["class"] == "formal" or not spec["gated"]))


def _shape_object(reading: Reading, target: Target, view: dict[str, Any]) -> dict[str, Any]:
    """0.3 读投影按级整形，business 另给 ``access`` 与 ``withheld``（扣下的条目，{kind, count, reason}）：

    - 关系、referenced_by 的对端：full 时至少是 R4c 的级别（只凭它看见的另带标题）；对端仍是 none 的不列，计条数。投影项
      （下级对象的内容）只留 full 的。
    - formal：表头，加已成为正式内容的定义类块（读的是正式内容指针那一修订，见 Reading.formal_version）；不带快照、
      复盘、问题、进行中的一轮、委托与投影项。尚未正式的只给表头，withheld 写明 not_formal_yet。"""
    judged = target.judgment.level
    business = view["business"]
    projection = business["projection"] if judged is Access.FULL else None  # formal 不带投影项，见 _formal
    items = projection["items"] if projection else []
    ends = [*(pin["object_id"] for relation in business["relations"] for pin in _pins(relation["value"])),
            *(entry["source"]["object_id"] for entry in business["referenced_by"])]
    levels = reading.judge_ids([*ends, *(item["object_id"] for item in items)])
    seen, titles = reading.counterparts({key: levels[key] for key in ends}, judged is Access.FULL)
    withheld: dict[str, int] = {}
    relations = []
    for relation in business["relations"]:
        value, cut = _keep_pins(relation["value"], seen)
        relations.append({**relation, "value": titled(value, titles)})
        withheld["relations"] = withheld.get("relations", 0) + cut
    referenced_by = [{**entry, "source": titled(entry["source"], titles)} for entry in business["referenced_by"]
                     if seen(entry["source"]["object_id"])]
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
    的定义类块，无门类型给全部定义类块；属性只留那一修订的正式属性与服务端写的（责任人）。还没正式的只给表头：标题与服务端
    写的属性。其余的块、属性与修订内的过程内容不给。返回整形后的 business 与扣下的条目。"""
    spec = world_registry.object_spec(business["object_type"])
    effective = head["effective_revision_id"]
    formal_now = effective is not None and str(business["revision_id"]) == str(effective)
    shown = formal_block_ids(business["object_type"])
    blocks = [block for block in business["blocks"] if formal_now and block["id"] in shown]
    reason = "formal_only" if formal_now else "not_formal_yet" if effective is None else "not_formal"
    cut = [{"kind": "blocks", "count": len(business["blocks"]) - len(blocks), "reason": reason}]
    shaped = {**business, "blocks": blocks, "component_ledger": [], "projection": None, "round": None,
              "baseline": None, "plan_confirmation": None, "pending_change": None}
    if "attributes" in business:
        classes = {attribute["id"]: attribute["class"] for attribute in spec["attributes"]}
        keep = {"formal", "server"} if formal_now else {"server"}
        shaped["attributes"] = {key: value if classes.get(key) in keep else None
                                for key, value in business["attributes"].items()}
        held = sum(1 for key, value in business["attributes"].items() if value not in (None, [], "")
                   and shaped["attributes"][key] is None)
        cut.append({"kind": "attributes", "count": held, "reason": reason})
    return shaped, [entry for entry in cut if entry["count"]]


def _shape_children(reading: Reading, target: Target, view: dict[str, Any]) -> dict[str, Any]:
    """取子对象：只列 full 与 formal 的子对象，不计条数（同列对象）。只到 formal 的子对象按它正式内容指针那一修订给标题、
    修订序号、id 与 parent_ref，那一修订的 parent_ref 不指向这个对象的不列。"""
    levels = reading.judge_ids(child["object_id"] for child in view["children"])
    listed = [child for child in view["children"] if _listable(child, levels[child["object_id"]])]
    heads = reading._formal_heads(child["object_id"] for child in listed
                                  if levels[child["object_id"]].level is not Access.FULL)
    kept = []
    for child in listed:
        head = heads.get(child["object_id"])
        if head is None:
            kept.append(child)
        elif (head["parent_ref"] or {}).get("object_id") == view["object_id"]:
            kept.append({**child, "title": head["title"], "version": head["version"], "revision_id": head["revision_id"],
                         "ref": f"{child['object_id']}@{head['version']}", "parent_ref": readers.cited(head["parent_ref"])})
    kept_ids = {child["object_id"] for child in kept}
    reading._hide("children", [child["object_id"] for child in view["children"] if child["object_id"] not in kept_ids])
    return {**view, "children": kept}


def _event_views(reading: Reading, views: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """cited_by 只留可见的引用事件，不计条数（同事件检索不给总数）。"""
    visible = reading.visible_events(item["event_id"] for view in views for item in view["cited_by"])
    reading.seen_events.update(view["event_id"] for view in views)
    shaped = []
    for view in views:
        kept = [item for item in view["cited_by"] if item["event_id"] in visible]
        reading._withhold("cited_by", len(view["cited_by"]) - len(kept))
        shaped.append({**view, "cited_by": kept})
    return shaped


def shape_events(reading: Reading, views: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """事件投影的 cited_by 只留可见的（总是整形；shadow 与 enforce 怎么出由调用方定，见取上下文）。"""
    return _event_views(reading, views)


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
