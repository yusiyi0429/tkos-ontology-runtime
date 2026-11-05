"""按对象查事件走 gov_world_event_subjects（迁移 0061，需求 A5）：真库、应用角色、RLS 生效。

复用事件检索测试的场景（tests/test_world_event_search_db.py）：委托与代记、被撤回的门、更正与补充、多主体事件、组件引用。

1. 每条经治理路径写下的事件，索引表里的行恰好是 subject_refs 里每个带字符串 object_id 的项（不漏写入口）；
2. 对 scope 里每个对象，「任一项」「第一项」「第二项」三种找法，新旧写法（jsonb 的 @>、->>）取到同一批事件；
3. 应用角色在 RLS 下，这些读函数的计划里没有 subject_refs 的 jsonb 筛选，对象条件落在 gov_world_event_subjects 上：
   jsonb 运算符不是 leakproof，旧写法在这里只能按 scope 扫全部事件，这条是防它退回去的；另核迁移 0062 的两个索引在。
   用哪个索引由规划器按数据量定，这里不钉；千人公司上的前后对比见需求 A5 的测量产物。
"""
from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any
import uuid

import pytest
from psycopg.types.json import Jsonb

from memory_service_runtime.governed import control, db, world_company_context as company_context
from memory_service_runtime.governed import world_v03_readers as readers
from memory_service_runtime.governed import world_v03_strategy as world_strategy
from tests.test_world_event_search_db import world  # noqa: F401  复用同一个场景

pytestmark = [pytest.mark.db, pytest.mark.owner]

JSONB = {
    None: "SELECT e.event_id FROM gov_world_events e WHERE e.scope_id=%s AND e.subject_refs @> %s",
    0: "SELECT e.event_id FROM gov_world_events e WHERE e.scope_id=%s AND e.subject_refs->0->>'object_id'=%s",
    1: "SELECT e.event_id FROM gov_world_events e WHERE e.scope_id=%s AND e.subject_refs->1->>'object_id'=%s",
}


def _owner_rows(scope: str, statement: str, params: tuple) -> list[Any]:
    with control._connect() as conn:
        control._begin(conn, scope)
        return conn.execute(statement, params).fetchall()


def _objects(scope: str) -> list[str]:
    return [str(row["object_id"]) for row in _owner_rows(scope, "SELECT object_id FROM gov_objects WHERE scope_id=%s",
                                                        (scope,))]


def test_every_event_written_through_governance_has_exactly_its_subject_rows(world):  # noqa: F811
    scope = world.ids["scope_id"]
    events = _owner_rows(scope, "SELECT event_id, subject_refs FROM gov_world_events WHERE scope_id=%s", (scope,))
    assert len(events) >= 15 and any(len(row["subject_refs"]) > 1 for row in events)
    expected = {(str(row["event_id"]), ordinal, item["object_id"]) for row in events
                for ordinal, item in enumerate(row["subject_refs"]) if isinstance(item.get("object_id"), str)}
    stored = {(str(row["event_id"]), row["ordinal"], row["object_id"]) for row in _owner_rows(
        scope, "SELECT event_id, ordinal, object_id FROM gov_world_event_subjects WHERE scope_id=%s", (scope,))}
    assert stored == expected


@pytest.mark.parametrize("ordinal", [None, 0, 1])
def test_the_subject_table_finds_the_same_events_as_the_jsonb_operators(world, ordinal):  # noqa: F811
    scope = world.ids["scope_id"]
    ctx = SimpleNamespace(scope_id=scope)
    found = 0
    for object_id in _objects(scope):
        old_param = Jsonb([{"object_id": object_id}]) if ordinal is None else object_id
        old = {str(row["event_id"]) for row in _owner_rows(scope, JSONB[ordinal], (scope, old_param))}
        clause, params = readers.mentions(ctx, object_id, ordinal=ordinal)
        new = {str(row["event_id"]) for row in _owner_rows(
            scope, f"SELECT e.event_id FROM gov_world_events e WHERE e.scope_id=%s AND {clause}", (scope, *params))}
        assert new == old, (object_id, ordinal)
        found += len(old)
    assert found > 0


class _Explained:
    """读函数只调 execute：先对每条查询取一份 EXPLAIN，再照常执行。"""

    def __init__(self, conn) -> None:
        self.conn, self.plans = conn, []

    def execute(self, statement, params=None, **kwargs):
        if str(statement).lstrip().upper().startswith("SELECT"):
            self.conn.execute("SELECT set_config('enable_seqscan', 'off', true)")
            self.plans.append(self.conn.execute("EXPLAIN (FORMAT JSON) " + str(statement), params).fetchone())
            self.conn.execute("SELECT set_config('enable_seqscan', 'on', true)")
        return self.conn.execute(statement, params, **kwargs)


CONDITION_KEYS = ("Index Cond", "Recheck Cond", "Filter", "Join Filter", "Hash Cond", "Merge Cond")
JSONB_SUBJECT_FILTER = re.compile(r"subject_refs @>|subject_refs -> \d\) ->> 'object_id'")


def _nodes(plan: Any) -> list[dict]:
    found = [plan] if isinstance(plan, dict) and "Node Type" in plan else []
    for value in (plan.values() if isinstance(plan, dict) else plan if isinstance(plan, list) else ()):
        found += _nodes(value)
    return found


def _conditions(node: dict) -> str:
    return " ".join(str(node.get(key, "")) for key in CONDITION_KEYS)


def _filters_events_by_jsonb(plans: list) -> bool:
    return any(JSONB_SUBJECT_FILTER.search(_conditions(node)) for plan in plans for node in _nodes(plan))


def _reads_the_subject_table_by_object(plans: list) -> bool:
    return any(node.get("Relation Name") == "gov_world_event_subjects" and "object_id" in _conditions(node)
               for plan in plans for node in _nodes(plan))


def test_the_plan_check_tells_the_old_jsonb_filter_from_the_subject_table(world):  # noqa: F811
    """对照：旧写法（jsonb 的 @>、->> 当筛选）被检出，新写法的条件落在 gov_world_event_subjects 的 object_id 上。"""
    with db.transaction(world.tokens["ceo"]) as (conn, ctx):
        strategy = world.made["strategy"]
        old = _Explained(conn)
        old.execute(JSONB[None], (ctx.scope_id, Jsonb([{"object_id": strategy}])))
        old.execute(JSONB[0], (ctx.scope_id, strategy))
        assert _filters_events_by_jsonb(old.plans) and not _reads_the_subject_table_by_object(old.plans)
        new = _Explained(conn)
        clause, params = readers.mentions(ctx, strategy)
        new.execute(f"SELECT e.event_id FROM gov_world_events e WHERE e.scope_id=%s AND {clause}", (ctx.scope_id, *params))
        assert _reads_the_subject_table_by_object(new.plans) and not _filters_events_by_jsonb(new.plans)


def test_under_rls_the_application_role_reads_events_by_object_through_the_subject_table(world):  # noqa: F811
    with db.transaction(world.tokens["ceo"]) as (conn, ctx):
        strategy = world.made["strategy"]
        queries = {
            "events": lambda c: readers.events(c, ctx, strategy),
            "lifecycle_events": lambda c: readers.lifecycle_events(c, ctx, strategy),
            "issue_events": lambda c: readers.issue_events(c, ctx, strategy),
            "gate_events": lambda c: readers._gate_events(c, ctx, strategy, ["world_confirm_task_plan"]),
            "review_confirmed": lambda c: readers.review_confirmed(c, ctx, strategy),
            "confirmed_review": lambda c: readers.confirmed_review(c, ctx, strategy),
            "strategy_events": lambda c: world_strategy.events(c, ctx, strategy),
            "company_context_events": lambda c: company_context._events(
                c, ctx, strategy, "2000-01-01T00:00:00+00:00", "2100-01-01T00:00:00+00:00", 5),
        }
        for name, call in queries.items():
            spy = _Explained(conn)
            call(spy)
            assert _reads_the_subject_table_by_object(spy.plans) and not _filters_events_by_jsonb(spy.plans), name


def test_the_kind_and_superseded_event_indexes_exist():
    """迁移 0062 的两个索引：委托、复盘、门事件按种类找，列出更正撤回它的事件按 supersedes_event_id 找。"""
    definitions = {row["indexname"]: row["indexdef"] for row in _owner_rows(
        str(uuid.uuid4()), "SELECT indexname, indexdef FROM pg_indexes WHERE tablename='gov_world_events'", ())}
    assert "(scope_id, kind)" in definitions["ix_gov_world_events_scope_kind"]
    assert ("(scope_id, supersedes_event_id) WHERE (supersedes_event_id IS NOT NULL)"
            in definitions["ix_gov_world_events_supersedes"])
