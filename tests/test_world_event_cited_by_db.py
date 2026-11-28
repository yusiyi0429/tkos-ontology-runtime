"""事件的被引用 cited_by（需求 A15，迁移 0064）：真库、应用角色、RLS 生效，经真 API 读。

复用事件检索测试的场景（tests/test_world_event_search_db.py）：会 M、引用 M 的补充 S1、引用 S1 的补充的补充 S2，另在 E1 上
记一条首行很长、有第二行的说明 N。

1. 取事件与事件检索读回的每条事件带 cited_by：content.refs 引用它的事件，只一层，带记录者、记录时刻与正文首行；
2. 首行截到 300 字，第二行不出现；没人引用的为空列表；
3. 应用角色在 RLS 下，cited_by 与检索的 cites 不用 content.refs 的 jsonb 筛选，条件落在 gov_world_event_citations 上。
"""
from __future__ import annotations

import pytest

from memory_service_runtime.governed import db, world_event_search, world_read_policy
from memory_service_runtime.governed import world_v03_readers as readers
from tests.test_world_event_search_db import _all, _events, world  # noqa: F401  复用同一个场景
from tests.test_world_event_subjects_db import _conditions, _Explained, _nodes

pytestmark = [pytest.mark.db, pytest.mark.owner]
LONG_FIRST_LINE = "代录说明：" + "长" * 400


@pytest.fixture(scope="module")
def noted(world):  # noqa: F811
    world.ev["N"] = world.w.act("dri", "world_record_event", params={
        "category": "other", "subject_refs": [f"{world.made['strategy']}@1"], "occurred_at": world.at["U1"],
        "content": {"text": f"{LONG_FIRST_LINE}\n第二行不读回", "refs": [f"event:{world.ev['E1']}"]}})["event_id"]
    return world


def _by_id(items: list[dict]) -> dict[str, dict]:
    return {item["event_id"]: item for item in items}


def _citing(event: dict, text: str) -> dict:
    return {"event_id": event["event_id"], "principal": event["principal"], "recorded_at": event["recorded_at"],
            "text": text}


def test_get_events_lists_the_events_citing_each_event_one_level_deep(noted):
    ev = noted.ev
    events = _by_id(_events(noted.w.clients["ceo"], noted.made["strategy"]))
    assert events[ev["M"]]["cited_by"] == [_citing(events[ev["S1"]], "会后补充：接口文档见链接")]
    assert events[ev["S1"]]["cited_by"] == [_citing(events[ev["S2"]], "补充的补充：modelhub 的测试环境")]
    assert events[ev["S1"]]["principal"]["display_name"] == "Synthetic E&O DRI"
    assert events[ev["E1"]]["cited_by"] == [_citing(events[ev["N"]], LONG_FIRST_LINE[:300])]
    assert all(events[ev[key]]["cited_by"] == [] for key in ("S2", "C1", "E2", "N"))


def test_find_events_reads_back_the_same_cited_by(noted):
    ev, ceo = noted.ev, noted.w.clients["ceo"]
    on_strategy = _by_id(_events(ceo, noted.made["strategy"]))
    found = _by_id(_all(ceo, cites=ev["M"]) + _all(ceo, cites=ev["E1"]))
    assert {key: found[ev[key]]["cited_by"] for key in ("M", "S1", "E1", "N")} == {
        key: on_strategy[ev[key]]["cited_by"] for key in ("M", "S1", "E1", "N")}
    assert [item["event_id"] for item in found[ev["M"]]["cited_by"]] == [ev["S1"]]


def _reads_citations_by_cited_event(plans: list) -> bool:
    return any(node.get("Relation Name") == "gov_world_event_citations" and "cited_event_id" in _conditions(node)
               for plan in plans for node in _nodes(plan))


def _filters_events_by_refs(plans: list) -> bool:
    return any("'refs'" in _conditions(node) for plan in plans for node in _nodes(plan))


def test_under_rls_cited_by_and_cites_read_the_citation_table(noted):
    with db.transaction(noted.tokens["ceo"]) as (conn, ctx):
        for call in (lambda c: readers.events(c, ctx, noted.made["strategy"]),
                     lambda c: world_event_search.find_events(c, ctx, world_event_search.filters(cites=noted.ev["M"]), 50, None,
                                                              reading=world_read_policy.Reading(c, ctx, None, "test"))):
            spy = _Explained(conn)
            call(spy)
            assert _reads_citations_by_cited_event(spy.plans) and not _filters_events_by_refs(spy.plans)
