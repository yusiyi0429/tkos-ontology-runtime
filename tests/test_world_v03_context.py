"""tkos.world/0.3 取上下文裁掉事件时的覆盖与指引（A12 / 缺口 2；不连数据库）。

假连接上只有一个 Company 和它的几条外部事件：事件读取、裁剪、六问覆盖与指引都走真的 build。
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


class Conn:
    def execute(self, sql, params=()):
        sql = " ".join(sql.split())
        if "make_interval" in sql:
            rows = [{"start": datetime(2026, 10, 1, tzinfo=timezone.utc)}]
        elif sql.startswith("SELECT * FROM gov_object_revisions"):
            rows = [REVISION]
        elif sql.startswith("INSERT INTO gov_world_context_packs"):
            rows = [{"context_pack_id": "00000000-0000-4000-8000-000000000099",
                     "created_at": datetime(2026, 11, 5, tzinfo=timezone.utc)}]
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
