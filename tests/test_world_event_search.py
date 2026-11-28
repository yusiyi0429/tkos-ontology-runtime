"""事件检索（#201，锁版契约之外，ADR-0012）的 HTTP 参数与游标，不连数据库。

路由挂在假事务上：给了的筛选写成规范形式（时刻是 UTC 文本，id 是小写 UUID）交给 world_event_search.find_events；
不连库就能判的拒绝在进入事务之前（不认识的与重复的参数、不带时区的时刻、登记里没有的类别、起止颠倒、id 不是 UUID、
关键词为空……一律 422 INVALID_REQUEST，不学取事件那样静默忽略）。游标只认本端点、本 scope、本调用者、同一组筛选签出
的。连库的行为（各筛选、分页、迟记、更正、补记链、读权限）在 test_world_event_search_db.py。
"""
from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from memory_service_runtime.governed import list_query, world_event_search
from memory_service_runtime.governed.errors import GovernedError

EMPTY = {"category": None, "occurred_from": None, "occurred_to": None, "subject": None, "principal": None,
         "on_behalf_of": None, "cites": None, "q": None}


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


@pytest.fixture
def api(monkeypatch):
    """路由挂在假事务上：进入事务就记一次；检索换成记下参数的假函数。这个 scope 没有读策略（world_read_policy.load 为 None）。"""
    from memory_service_runtime.governed import db, routes, world_read_policy
    calls = SimpleNamespace(transactions=0, found=[])

    @contextmanager
    def transaction(token):
        calls.transactions += 1
        yield "conn", SimpleNamespace(scope_id=uid(0), principal_id=uid(9))

    def found(conn, ctx, given, limit, cursor, *, reading):
        assert reading.scope is None
        calls.found.append((given, limit, cursor))
        return {"items": [], "next_cursor": None}

    monkeypatch.setattr(db, "transaction", transaction)
    monkeypatch.setattr(world_read_policy, "load", lambda conn, ctx: None)
    monkeypatch.setattr(world_event_search, "find_events", found)
    app = FastAPI()
    app.include_router(routes.router)
    routes.install_errors(app)
    return TestClient(app, headers={"Authorization": "Bearer synthetic"}), calls


def test_each_filter_reaches_the_search_in_canonical_form(api):
    client, calls = api
    response = client.get("/v1/world/events")
    assert response.status_code == 200 and response.json() == {"items": [], "next_cursor": None}
    assert response.headers["cache-control"] == "no-store"
    client.get("/v1/world/events", params={
        "category": "meeting", "occurred_from": "2026-10-20T08:00:00+08:00", "occurred_to": "2026-10-20T10:00:00.5Z",
        "subject": uid(1).upper(), "principal": uid(2), "on_behalf_of": uid(3), "cites": uid(4).upper(),
        "q": "灯塔 周会", "limit": 7, "cursor": "abc"})
    client.get("/v1/world/events", params={"occurred_from": "2026-10-20T10:00:00Z", "occurred_to": "2026-10-20T18:00:00+08:00"})
    client.get("/v1/world/events", params={"cites": f"event:{uid(4).upper()}"})  # 引用形式也收，规范成同一个 id
    assert calls.found == [
        (EMPTY, 50, None),
        ({"category": "meeting", "occurred_from": "2026-10-20T00:00:00Z", "occurred_to": "2026-10-20T10:00:00.500000Z",
          "subject": uid(1), "principal": uid(2), "on_behalf_of": uid(3), "cites": uid(4), "q": "灯塔 周会"}, 7, "abc"),
        # 起止相等是一个时刻（两端都含），不算颠倒
        ({**EMPTY, "occurred_from": "2026-10-20T10:00:00Z", "occurred_to": "2026-10-20T10:00:00Z"}, 50, None),
        ({**EMPTY, "cites": uid(4)}, 50, None)]


@pytest.mark.parametrize("query", [
    {"since": "2026-10-20T00:00:00Z"}, {"object_id": uid(1)}, {"kind": "event.recorded"}, {"type": "Mission"},
    {"view": "tkos.world/0.3"},                                          # 不认识的参数不静默忽略（取事件的 since 也不认）
    [("category", "meeting"), ("category", "review")],                  # 重复的参数
    {"category": "Meeting"}, {"category": "issue"}, {"category": ""},   # 不是登记里的六类之一
    {"occurred_from": "2026-10-20T08:00:00"}, {"occurred_to": "2026-10-20"}, {"occurred_from": "yesterday"},  # 不带时区
    {"occurred_from": "2026-10-20T10:00:00Z", "occurred_to": "2026-10-20T09:59:59Z"},  # 起止颠倒
    {"subject": "not-a-uuid"}, {"principal": "x"}, {"on_behalf_of": "1"},
    {"cites": "event:x"}, {"cites": f"evt:{uid(4)}"}, {"cites": f"EVENT:{uid(4)}"}, {"cites": f"{uid(4)}@1"},
    {"q": ""}, {"q": "   "}, {"q": "字" * 257},
    {"limit": 0}, {"limit": 101}, {"limit": "many"}, {"cursor": "c" * (list_query.MAX_CURSOR_LENGTH + 1)},
])
def test_a_malformed_search_is_refused_before_touching_the_database(api, query):
    client, calls = api
    response = client.get("/v1/world/events", params=query)
    assert response.status_code == 422 and response.json()["error"]["code"] == "INVALID_REQUEST"
    assert calls.transactions == 0 and calls.found == []


def test_the_categories_are_the_registry_s_six():
    assert world_event_search.categories() == ["meeting", "review", "delivery", "acceptance", "other", "correction"]
    with pytest.raises(GovernedError) as refused:
        world_event_search.filters(category="decision")
    assert refused.value.status == 422 and "meeting, review" in refused.value.message


def test_a_cursor_is_honoured_only_for_the_endpoint_scope_caller_and_filters_it_was_issued_for():
    ctx = SimpleNamespace(scope_id=uid(0), principal_id=uid(9))
    given = {**EMPTY, "category": "meeting"}
    key = ["2026-10-20T01:00:00.000001+00:00", "2026-10-20T02:00:00+00:00", uid(5)]
    cursor = list_query.encode_cursor(world_event_search.ENDPOINT, ctx, given, key)
    occurred, recorded, event_id = world_event_search._cursor_key(ctx, given, cursor)
    assert (occurred.isoformat(), recorded.isoformat(), event_id) == tuple(key)
    signed = [list_query.encode_cursor(world_event_search.ENDPOINT, ctx, given, bad) for bad in (
        key[:2], [*key, uid(6)], ["2026-10-20T01:00:00", *key[1:]], [*key[:2], "x"])]  # 键不成形（少、多、不带时区、不是 UUID）
    refused_cases = [(SimpleNamespace(scope_id=uid(1), principal_id=uid(9)), given, cursor),  # 别的 scope
                     (SimpleNamespace(scope_id=uid(0), principal_id=uid(8)), given, cursor),  # 别的调用者
                     (ctx, {**given, "category": "review"}, cursor),                          # 换了筛选
                     (ctx, given, list_query.encode_cursor("world_objects", ctx, given, key)),  # 列对象签出的
                     *[(ctx, given, bad) for bad in signed]]
    for other_ctx, other_given, other_cursor in refused_cases:
        with pytest.raises(GovernedError) as refused:
            world_event_search._cursor_key(other_ctx, other_given, other_cursor)
        assert refused.value.status == 422
