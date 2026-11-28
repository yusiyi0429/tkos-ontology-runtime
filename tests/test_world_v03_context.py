"""tkos.world/0.3 取上下文裁掉事件时的覆盖与指引（A12 / 缺口 2），与每对象事件上限不计哪些事件（不连数据库）。

假连接上只有一个 Company 和它的几条外部事件：事件读取、裁剪、六问覆盖与指引都走真的 build。上限那几条用一条
Task → Mission → 周期目标 → 长期目标 → 责任单元 → 战略 → 公司的假主干，从 Mission 出发时它在第 0 层，从 Task 出发时
它在第 1 层。
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from memory_service_runtime.governed import world_v03_context as context
from memory_service_runtime.governed import world_v03_readers as readers
from memory_service_runtime.governed.world_common import WorldContextRequest

COMPANY, WRITER = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"
HEAD = {"object_id": COMPANY, "object_type": "Company", "domain_id": "company", "latest_revision_id": "r1",
        "lifecycle_status": "recorded"}
REVISION = {"revision_id": "r1", "object_id": COMPANY, "object_version": 1,
            "payload": {"title": "示例公司", "external_refs": [], "blocks": {}}}


def event(n: int, kind: str = "event.recorded") -> dict:
    return {"event_id": f"00000000-0000-4000-8000-{100 + n:012d}", "kind": kind,
            "category": "meeting" if kind == "event.recorded" else None,
            "outcome": None, "disposition": None, "supersedes_event_id": None, "late": False, "detail": None,
            "principal": {"principal_id": WRITER, "principal_type": "human", "display_name": "本人"},
            "on_behalf_of": None, "occurred_at": f"2026-11-{n + 1:02d}T02:00:00Z",
            "content": {"text": f"第 {n} 条进展", "refs": [], "artifacts": []}}


def ref(n: int) -> str:
    return f"event:{event(n)['event_id']}"


def stored(params: tuple) -> dict:
    """落包的 INSERT 读回存进去的四列（RETURNING），索引按它们算。"""
    return dict(zip(("pack", "plan", "coverage", "budget"), (value.obj for value in params[4:8])))


class Conn:
    def execute(self, sql, params=()):
        sql = " ".join(sql.split())
        if "make_interval" in sql:
            rows = [{"start": datetime(2026, 10, 1, tzinfo=timezone.utc)}]
        elif sql.startswith("SELECT * FROM gov_object_revisions"):
            rows = [REVISION]
        elif sql.startswith("INSERT INTO gov_world_context_packs"):
            rows = [{"context_pack_id": "00000000-0000-4000-8000-000000000099",
                     "created_at": datetime(2026, 11, 5, tzinfo=timezone.utc),
                     **stored(params)}]
        elif sql.startswith("INSERT INTO gov_world_context_pack_index"):  # 索引行（迁移 0070）
            rows = []
        else:
            raise AssertionError(f"unexpected query: {sql}")
        return SimpleNamespace(fetchone=lambda: rows[0], fetchall=lambda: rows)


def build(monkeypatch: pytest.MonkeyPatch, count: int, lifecycle: int = 0, **budget) -> dict:
    """窗口里有 count 条事件（第 0 条最早）的 Company 取上下文，最新的 lifecycle 条是开始事件，其余是外部事件。"""
    events = [event(n, "start" if n >= count - lifecycle else "event.recorded") for n in range(count)]
    monkeypatch.setattr(readers, "readable", lambda conn, ctx, object_id: (HEAD, {}))
    monkeypatch.setattr(readers, "lifecycle", lambda conn, ctx, head: None)
    monkeypatch.setattr(readers, "responsible_principals", lambda *args, **kwargs: [])
    monkeypatch.setattr(readers, "referenced_by", lambda conn, ctx, object_id: [])
    monkeypatch.setattr(readers, "projections", lambda conn, ctx, head: None)
    monkeypatch.setattr(readers, "latest_snapshot", lambda conn, ctx, subject, as_of=None: None)
    monkeypatch.setattr(readers, "events", lambda conn, ctx, object_id, since=None: {"object_id": object_id,
                                                                                   "events": events})
    request = WorldContextRequest.model_validate({"question": "我这几天的进展", **({"budget": budget} if budget else {})})
    return context.build(Conn(), SimpleNamespace(scope_id="00000000-0000-4000-8000-000000000000", principal_id=WRITER),
                         COMPANY, request)


def happened_line(result: dict) -> str:
    return next(line for line in result["context_pack"]["markdown"].splitlines() if line.startswith("- 发生了什么："))


def test_events_all_trimmed_are_counted_by_reason_and_never_reported_as_not_found(monkeypatch):
    result = build(monkeypatch, 5, max_events_per_object=2, max_chars=1)
    happened = result["coverage"]["happened"]
    assert not happened["answered"] and happened["evidence"] == []
    for text in (happened["gap"], happened_line(result)):
        assert "没有取到" not in text
        assert "5 条事件" in text and "每对象条数上限 3 条" in text and "超预算 2 条" in text
        assert "world_get_events" in text


def test_events_partly_trimmed_are_still_answered_and_the_guide_says_how_many_are_missing(monkeypatch):
    result = build(monkeypatch, 5, max_events_per_object=2)
    happened = result["coverage"]["happened"]
    assert happened["answered"] and happened["gap"] is None
    assert [item["ref"] for item in happened["evidence"]] == [ref(4), ref(3)]
    line = happened_line(result)
    assert ref(4) in line and ref(3) in line and ref(2) not in line
    assert "另有 3 条事件被裁掉" in line and "每对象条数上限 3 条" in line and "world_get_events" in line


def test_external_events_trimmed_away_are_not_reported_as_absent_when_only_other_events_stay(monkeypatch):
    result = build(monkeypatch, 5, lifecycle=2, max_events_per_object=2)
    line = happened_line(result)
    assert "窗口内没有外部事件" not in line
    assert "另有 3 条事件被裁掉" in line and "world_get_events" in line


def test_nothing_trimmed_adds_no_note(monkeypatch):
    result = build(monkeypatch, 5)
    assert result["coverage"]["happened"]["answered"] and result["coverage"]["happened"]["gap"] is None
    assert "world_get_events" not in happened_line(result) and "被裁掉" not in happened_line(result)


def test_a_window_without_events_keeps_the_not_found_gap(monkeypatch):
    result = build(monkeypatch, 0)
    assert result["coverage"]["happened"]["gap"] == "窗口内没有取到事件"
    assert happened_line(result) == "- 发生了什么：（缺口）窗口内没有取到事件"


# ------------------------------------------------------------ 每对象事件上限不计哪些事件
def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


TASK, MISSION = uid(11), uid(12)
# 主干：对象 -> (类型, 引用上一级的字段, 上一级)
SPINE = {TASK: ("Task", "parent_ref", MISSION), MISSION: ("Mission", "goal_ref", uid(13)),
         uid(13): ("PeriodGoal", "goal_ref", uid(14)), uid(14): ("LongTermGoal", "parent_ref", uid(15)),
         uid(15): ("ResponsibilityUnit", "architecture_ref", uid(16)), uid(16): ("Strategy", "parent_ref", COMPANY),
         COMPANY: ("Company", None, None)}


def happening(n: int, kind: str, day: int) -> dict:
    """第 n 条事件（id 由 n 定），11 月 day 日发生。"""
    return {**event(n, kind), "occurred_at": f"2026-11-{day:02d}T02:00:00Z"}


class Chain:
    def execute(self, sql, params=()):
        sql = " ".join(sql.split())
        if "make_interval" in sql:
            rows = [{"start": datetime(2026, 10, 1, tzinfo=timezone.utc)}]
        elif sql.startswith("SELECT * FROM gov_object_revisions"):
            object_id = params[1].removeprefix("r-")
            object_type, field, parent = SPINE[object_id]
            pinned = {field: {"object_id": parent, "object_version": 1, "revision_id": f"r-{parent}", "block": None,
                              "component": None}} if field else {}
            rows = [{"revision_id": params[1], "object_id": object_id, "object_version": 1,
                     "payload": {"title": object_type, "external_refs": [], "blocks": {}, **pinned}}]
        elif sql.startswith("INSERT INTO gov_world_context_packs"):
            rows = [{"context_pack_id": uid(99), "created_at": datetime(2026, 11, 20, tzinfo=timezone.utc),
                     **stored(params)}]
        elif sql.startswith("INSERT INTO gov_world_context_pack_index"):  # 索引行（迁移 0070）
            rows = []
        else:
            raise AssertionError(f"unexpected query: {sql}")
        return SimpleNamespace(fetchone=lambda: rows[0], fetchall=lambda: rows)


def chain(monkeypatch: pytest.MonkeyPatch, start: str, events: dict[str, list[dict]],
          stages: dict[str, dict] | None = None, **budget) -> dict:
    """从主干上的 start 出发取上下文；events 是各对象窗口里的事件（按发生时刻升序），stages 是各对象推出当前生命
    周期的事件（没给的没有生命周期）。"""
    def head(object_id):
        return {"object_id": object_id, "object_type": SPINE[object_id][0], "domain_id": "eo",
                "latest_revision_id": f"r-{object_id}", "lifecycle_status": "recorded"}

    def stage(conn, ctx, row):
        found = (stages or {}).get(row["object_id"])
        return found and {"status": "established", "display_name": "已成立", "event_id": found["event_id"],
                          "upgraded_from": None}
    monkeypatch.setattr(readers, "readable", lambda conn, ctx, object_id: (head(object_id), {}))
    monkeypatch.setattr(readers, "lifecycle", stage)
    monkeypatch.setattr(readers, "responsible_principals", lambda *args, **kwargs: [])
    monkeypatch.setattr(readers, "referenced_by", lambda conn, ctx, object_id: [])
    monkeypatch.setattr(readers, "projections", lambda conn, ctx, head: None)
    monkeypatch.setattr(readers, "latest_snapshot", lambda conn, ctx, subject, as_of=None: None)
    monkeypatch.setattr(readers, "issue_events", lambda conn, ctx, primary: [])
    monkeypatch.setattr(readers, "events", lambda conn, ctx, object_id, since=None: {
        "object_id": object_id, "events": events.get(object_id, [])})
    request = WorldContextRequest.model_validate({"question": "承诺了没有", **({"budget": budget} if budget else {})})
    return context.build(Chain(), SimpleNamespace(scope_id=uid(0), principal_id=WRITER), start, request)


def kept(result: dict, level: int) -> list[str]:
    return [item["ref"] for item in result["context_pack"]["layers"][level]["events"]]


def capped(result: dict) -> list[str]:
    return sorted(entry["key"] for entry in result["plan"]["trimmed"] if entry["reason"] == "over_level_cap")


def daily(first: int, days: range) -> list[dict]:
    """日进展：每天一条外部事件、一条状态刷新事件。"""
    return [happening(first + 2 * index + offset, kind, day) for index, day in enumerate(days)
            for offset, kind in enumerate(("event.recorded", "state.refreshed"))]


def test_a_commit_overtaken_by_the_confirmation_stays_and_only_the_latest_state_refresh_takes_no_slot(monkeypatch):
    """冷问题没命中的那道（11/19）：Mission 已成立，由确认推出；更早的承诺不推出当前生命周期。日进展每天写一条外部
    事件、一条状态刷新事件。门事件不占名额；状态刷新只留最新一条，也不占名额，更早的记 over_level_cap；其余事件在
    上限内全留下。"""
    created, commit, confirm = happening(1, "object.created", 2), happening(2, "commit", 2), happening(3, "confirm", 3)
    days = daily(10, range(4, 11))
    refreshes = [item for item in days if item["kind"] == "state.refreshed"]
    result = chain(monkeypatch, MISSION, {MISSION: [created, commit, confirm, *days]}, {MISSION: confirm})
    assert capped(result) == sorted(f"event:{item['event_id']}" for item in refreshes[:-1])
    assert sorted(kept(result, 0)) == sorted(f"event:{item['event_id']}" for item in [
        created, commit, confirm, refreshes[-1], *(item for item in days if item["kind"] == "event.recorded")])
    assert result["coverage"]["happened"]["answered"]
    assert f"每对象条数上限 {len(refreshes) - 1} 条" in happened_line(result)


def test_gate_events_on_the_current_object_take_no_slot_while_other_events_keep_the_newest(monkeypatch):
    """当前对象的承诺、确认、再确认都比十二条外部事件早，上限 10：三条门事件都留下，外部事件留最新的 10 条。"""
    gates = [happening(1, "commit", 2), happening(2, "confirm", 3), happening(3, "reconfirm", 4)]
    recorded = [happening(10 + n, "event.recorded", 5 + n) for n in range(12)]
    result = chain(monkeypatch, MISSION, {MISSION: [*gates, *recorded]}, {MISSION: gates[1]})
    assert capped(result) == sorted(f"event:{item['event_id']}" for item in recorded[:2])
    assert {f"event:{item['event_id']}" for item in gates} <= set(kept(result, 0))
    assert len(kept(result, 0)) == 3 + 10


def test_above_the_current_object_gates_count_against_the_cap_and_the_latest_refresh_still_takes_no_slot(monkeypatch):
    """从 Task 出发，Mission 在第 1 层：它的门事件照旧占名额、按上限裁；状态刷新事件的规则每个对象都生效，只留最新的
    一条且不占名额。"""
    gates = [happening(1, "commit", 2), happening(2, "confirm", 3)]
    refreshes = [happening(4 + n, "state.refreshed", 4 + n) for n in range(3)]
    recorded = [happening(10 + n, "event.recorded", 10 + n) for n in range(10)]
    result = chain(monkeypatch, TASK, {MISSION: [*gates, *refreshes, *recorded]}, {MISSION: gates[1]})
    assert capped(result) == sorted(f"event:{item['event_id']}" for item in [*gates, *refreshes[:-1]])
    assert sorted(kept(result, 1)) == sorted(f"event:{item['event_id']}" for item in [refreshes[-1], *recorded])


def test_the_budget_still_trims_the_oldest_events_first_and_does_not_spare_the_uncapped_ones(monkeypatch):
    """超预算的裁剪顺序不变：上溯各层不在 Why 链上的块（这条假主干上没有）之后是最旧的事件，不分层、按发生时刻，再往
    后才是别的；不占名额的门事件与最新状态刷新照样被预算裁。"""
    gates = [happening(1, "commit", 2), happening(2, "confirm", 3)]
    days = daily(10, range(4, 8))
    result = chain(monkeypatch, MISSION, {MISSION: [*gates, *days]}, {MISSION: gates[1]}, max_chars=10)
    over = [entry for entry in result["plan"]["trimmed"] if entry["reason"] == "over_budget"]
    kinds = [entry["kind"] for entry in over]
    first, last = kinds.index("event"), len(kinds) - 1 - kinds[::-1].index("event")
    assert all(entry["kind"] == "block" and entry["level"] > 0 for entry in over[:first])
    assert kinds[first:last + 1] == ["event"] * (last + 1 - first) and "event" not in kinds[last + 1:]
    times = {f"event:{item['event_id']}": item["occurred_at"] for item in [*gates, *days]}
    assert [entry["key"] for entry in over[first:last + 1]] == sorted(
        set(times) - set(capped(result)), key=lambda key: (times[key], key))
    assert {f"event:{gates[0]['event_id']}", f"event:{days[-1]['event_id']}"} <= {entry["key"] for entry in over}
