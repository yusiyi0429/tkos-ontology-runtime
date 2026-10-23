"""#244：补守卫索引缺的 HTTP 边界；业务写入全部经过 prepare 与 actions。

复用随机 scope 的 0.3 夹具，验证只标一次、轮次与复盘主体边界。review_of_subject 的关系由快照主体保证，
负例验证不允许确认其他类型主体的复盘；round 两个守卫互补，负例验证尚未开轮时两者都不成立。
"""
import pytest

from tests.test_world_v03_task_changes_db import _create, _moment, world  # noqa: F401

pytestmark = [pytest.mark.db, pytest.mark.owner]


def test_once_allows_the_first_0_3_mark_and_refuses_a_second_one(world):
    w = world.w
    goal = next(item["value"]["object_id"] for item in w.read(world.made["mission"])["business"]["relations"]
                if item["field"] == "goal_ref")
    mission = _create(w, "dri", "Mission", "eo", {"title": "合成：只标一次", "goal_ref": w.ref(goal)})["object_id"]
    before = w.read(mission)
    marked = w.act("ceo", "world_mark_core_battle", mission)
    assert w.read(mission)["business"]["attributes"]["core_battle"] is True
    error = w.refused("INVALID_STATE", "ceo", "world_mark_core_battle", mission)
    assert "once" in error["message"]
    events = w.clients["ceo"].get(f"/v1/world/objects/{mission}/events").json()["events"]
    assert [event["event_id"] for event in events if event["kind"] == "core_battle.marked"] == [marked["event_id"]]
    assert w.read(mission)["records"]["lifecycle"] == before["records"]["lifecycle"]


def test_round_complete_and_round_incomplete_require_a_round_and_choose_opposite_transitions(world):
    w, pid = world.w, world.pid
    company = w.clients["ceo"].get("/v1/world/objects", params={"type": "Company"}).json()["items"][0]["object_id"]
    strategy = _create(w, "ceo", "Strategy", "company", {"title": "合成：两人的一轮", "parent_ref": w.ref(company)})[
        "object_id"]
    error = w.refused("INVALID_STATE", "dri", "world_agree_strategy", strategy)
    assert "round_complete" in error["message"] and "round_incomplete" in error["message"]
    w.act("ceo", "world_assign_strategy_round", strategy, {"principal_ids": [pid["dri"], pid["owner"]]})
    first = w.act("dri", "world_agree_strategy", strategy)
    view = w.read(strategy)
    assert view["records"]["lifecycle"]["status"] == "draft"
    assert view["business"]["round"]["pending"] == [pid["owner"]]
    w.refused("INVALID_STATE", "dri", "world_agree_strategy", strategy)  # 同人同内容不算第二份 Agreement
    last = w.act("owner", "world_agree_strategy", strategy)
    view = w.read(strategy)
    assert view["records"]["lifecycle"]["status"] == "agreed"
    assert view["records"]["lifecycle"]["event_id"] == last["event_id"]
    assert view["business"]["round"]["pending"] == []
    assert [item["event_id"] for item in view["business"]["round"]["agreements"]] == [first["event_id"], last["event_id"]]


def test_review_of_subject_closes_only_the_period_goal_named_by_the_snapshot(world):
    w = world.w
    goal = next(item["value"]["object_id"] for item in w.read(world.made["mission"])["business"]["relations"]
                if item["field"] == "goal_ref")
    other = w.read(world.made["mission"])["records"]["lifecycle"]
    source = w.act("dri", "world_record_event", params={"category": "review", "subject_refs": [w.ref(goal)],
                   "occurred_at": _moment(minutes=-2), "content": {"text": "合成：目标复盘依据"}})["event_id"]
    snapshot = w.act("dri", "world_refresh_state", params={"payload": {
        "title": "合成：目标复盘", "subject_ref": w.ref(goal), "as_of": _moment(minutes=-1),
        "payload_type": "goal_state", "source_event_refs": [f"event:{source}"],
        "blocks": {"progress": {"text": "合成：期末结果"}}}})
    target = {"object_id": snapshot["object_id"], "revision_id": snapshot["revision_id"], "expected_version": 1}
    done = w.act("ceo", "world_confirm_review", target=target)
    assert w.read(goal)["records"]["lifecycle"]["status"] == "closed"
    assert w.read(goal)["records"]["lifecycle"]["event_id"] == done["event_id"]
    assert w.read(world.made["mission"])["records"]["lifecycle"] == other
    events = w.clients["ceo"].get(f"/v1/world/objects/{goal}/events").json()["events"]
    event = next(item for item in events if item["event_id"] == done["event_id"])
    assert [ref["object_id"] for ref in event["subject_refs"]] == [snapshot["object_id"], goal]


def test_review_of_subject_refuses_a_snapshot_whose_subject_has_no_review_transition(world):
    w, mission = world.w, world.made["mission"]
    source = w.act("owner", "world_record_event", params={"category": "review", "subject_refs": [w.ref(mission)],
                   "occurred_at": _moment(minutes=-2), "content": {"text": "合成：Mission 复盘依据"}})["event_id"]
    snapshot = w.act("owner", "world_refresh_state", params={"payload": {
        "title": "合成：Mission 执行状态", "subject_ref": w.ref(mission), "as_of": _moment(minutes=-1),
        "payload_type": "execution_state", "source_event_refs": [f"event:{source}"],
        "blocks": {"progress": {"text": "合成：进展"}}}})
    target = {"object_id": snapshot["object_id"], "revision_id": snapshot["revision_id"], "expected_version": 1}
    before = w.read(mission)
    error = w.refused("INVALID_STATE", "ceo", "world_confirm_review", target=target)
    assert "snapshot of a period goal" in error["message"]
    assert w.read(mission) == before
