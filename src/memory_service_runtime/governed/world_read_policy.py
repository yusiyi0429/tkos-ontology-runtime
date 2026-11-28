"""world 读隔离的判级（ADR-0029，#163 第一步）：数据形状、静态规则 R1、R2、R5 的纯函数，以及在调用者的事务里装出判级要用的事实。

判级只在这里做：读面拿 ``load`` 装出的 ``ReadScope`` 调 ``access``，不自己判。本模块还没有接任何读面。scope 没有读策略行时
``load`` 返回 None，读面照旧：scope 内有生效指派就能读全部（0.3 契约第 15.1 节）。

三条静态规则取最高的一级：
- R1 本域成员：调用者在对象所在的域有任一生效指派，full。
- R2 主干上游：对象在公司域（Company 对象所在的域），开到策略的 ``upstream_level``，最高 formal。快照不在其内：快照与主体
  同域（契约第 7 节），只按 R1 与授权判。
- R5 显式授权：gov_read_grants 里发给调用者、还没到期也没撤销的授权，范围是整个 scope、一个域或一个对象，给授权写明的级别。
R3（公司复盘）、R4（问题承接人、本轮被指定的人、跨链关系）、R6（代读）要查事件或请求头，不在本模块。

import 层：「协议、生命周期与读取」层；只引 db、strict_types、world_structure_models 与 pydantic。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, StrictBool

from . import db
from .strict_types import StrictModel
from .world_structure_models import Role

POLICY_SCHEMA = "tkos.read-policy/0.1"
# 只按 R1 与授权判的对象类型：R2 不给它们级别。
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


def domain_access(scope: ReadScope, domain_id: str, *, upstream: bool = True) -> Access:
    """一个域里没有单独授权的对象得到的级别（R1、R2、scope 级与域级的 R5）；upstream 为假时不算 R2。"""
    if domain_id in scope.member_domains:
        return Access.FULL
    granted = max(scope.scope_level, scope.domain_levels.get(domain_id, Access.NONE))
    if upstream and domain_id == scope.company_domain:
        return max(granted, level(scope.policy.upstream_level))
    return granted


def access(scope: ReadScope, head: Mapping[str, Any]) -> Access:
    """静态规则给一行 gov_objects 的最高级。"""
    return max(scope.object_levels.get(str(head["object_id"]), Access.NONE),
               domain_access(scope, str(head["domain_id"]), upstream=head["object_type"] not in OWN_DOMAIN_ONLY))


def load(conn: Any, ctx: Any) -> ReadScope | None:
    """在调用者的事务里、拿到 scope 栅栏之后（db.authenticate 之后）装出 ReadScope。

    不跨事务缓存：撤指派、撤授权一提交，之后开始的读就按新权限判，同撤权栅栏。scope 没有读策略行时返回 None，什么都不查。
    调用者没有生效指派是 403，同各读面。ctx 只用 scope_id 与 principal_id。"""
    row = conn.execute("SELECT policy_seq, content FROM gov_read_policies WHERE scope_id=%s"
                       " ORDER BY policy_seq DESC LIMIT 1", (ctx.scope_id,)).fetchone()
    if row is None:
        return None
    members = frozenset(item["domain_id"] for item in db._assignments(conn, ctx))
    # 0.2、0.3 的写入都保证一个 scope 至多一个 Company。
    company = conn.execute("SELECT domain_id FROM gov_objects WHERE scope_id=%s AND object_type='Company'",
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
                     member_domains=members, scope_level=scope_level, domain_levels=domains, object_levels=objects)
