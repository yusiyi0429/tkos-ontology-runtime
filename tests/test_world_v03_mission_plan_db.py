"""#170：Mission 计划成立后的修订、一轮带计划与 Task 全景、基线差异，经真 API 在隔离栈上测（契约 0.3 第 3.2、9.3、10.4、
12、15.1 节，决 0.3-3、0.3-6）。

一个随机 tenant 的 0.2 scope：照 tests/test_world_v03_lifecycle_db.py 经 HTTP 播种各状态的对象，另在 0.2 里立项一个 Mission
计划与 Task 全景都带组件的 Mission，然后照原地升级把整个 scope 切到 0.3（tests/world_v03_fixture.py）。之后的写入都声明
0.3，断言：

- DRI 维护块（Mission 计划）：草稿时同正式块（主干上的责任人直接改，Agent 不能）；已承诺时先由确认人退回；成立后只有
  Mission DRI 本人直接修订，RU DRI、CEO、下级责任人与 Agent 都是 FORBIDDEN；终态不改。Task 全景照旧由下级责任人与 Agent
  直接修订。
- 一轮：候选可带 Mission 计划与 Task 全景，不能带外部引用；升级前成立、没有 Task 全景的 Mission 在开轮的候选里补上 Task
  全景；写回时候选带了的块整块取候选，没带的取写回时的当前值；写回钉住的版本成为新基线；升级前开的一轮在 0.3 写回同样如此。
- 基线：还没成立的 Mission 与其余类型为 null；最近一次立项确认、再确认或写回钉住的版本，再确认后前移，差异列 Mission 计划
  与 Task 全景里新增、删除、改写的组件；撤回立项确认后回到 null；升级前成立的 Mission 以 0.2 的立项确认为基线，0.2 写下的
  组件经 0.3 的修订重存一遍不算改写。

对照值取自播种时的回执、取事件里事件钉住的版本与契约，不从被测函数推。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from memory_service_runtime.governed import db
from tests.test_world_v03_lifecycle_db import SPEC, World, _install, _seed, provision
from tests.world_v03_fixture import DOCS, V02, World03, upgrade

pytestmark = [pytest.mark.db, pytest.mark.owner]


def _seed_components(w: World03, made: dict[str, str], pid: dict[str, str]) -> dict[str, str]:
    """升级前在 0.2 里立项一个 Mission：Mission 计划里一条里程碑、Task 全景里一条计划条目，都按 0.2 的形状存（0.3 给这两种
    组件加了可选属性）。"""
    mission = w.act("dri", "world_create_object", contract=V02, params={
        "domain_id": w.ids["domains"]["eo"], "object_type": "Mission",
        "payload": {"title": "合成 Mission M_comp", "goal_ref": w.ref(made["P1"]), "blocks": {
            "mission_plan": {"components": [{"id": "ms-1", "type": "milestone", "text": "合成：样机"}]},
            "execution_plan": {"components": [{"id": "task-a", "type": "plan_item", "text": "Task A：合成",
                                               "attributes": {"responsible": pid["ic"]}}]}}}})["object_id"]
    w.act("dri", "world_assign", mission, {"principal_id": pid["owner"]}, contract=V02)
    w.act("owner", "world_commit_mission", mission, contract=V02)
    confirmed = w.act("dri", "world_confirm_mission", mission, {"outcome": "accepted"}, contract=V02)
    return {"M_comp": mission, "M_comp.confirm": confirmed["event_id"]}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-03-mission-plan")
    spec = {**SPEC, "tenant_id": f"runtime-acceptance-world-03-mission-plan-{uuid4().hex[:12]}"}
    (tmp / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    patch.setattr(provision, "DOCS", DOCS)
    patch.setattr(sys, "argv", ["provision.py", str(tmp / "spec.json"), str(tmp / "out")])
    try:
        provision.main()
        ids, tokens = _install(tmp / "out", tmp)
        made, at = _seed(World(ids, tokens))
        w = World03(ids, tokens)
        pid = {key: p["principal_id"] for key, p in ids["principals"].items()}
        made.update(_seed_components(w, made, pid))
        upgrade(ids, tmp)
        yield SimpleNamespace(ids=ids, made=made, at=at, w=w, pid=pid)
    finally:
        db._close_pool()
        patch.undo()


def _declared(w: World03, oid: str, **acceptance) -> dict:
    return {"scene": w.ref(oid), "trigger": "合成：同步计划", "human_acceptance": {"required": False, **acceptance}}


def _baseline(world, oid: str) -> dict | None:
    return world.w.read(oid)["business"]["baseline"]


def _events(world, oid: str) -> dict[str, dict]:
    response = world.w.clients["ceo"].get(f"/v1/world/objects/{oid}/events")
    assert response.status_code == 200, response.text
    return {event["event_id"]: event for event in response.json()["events"]}


def _block(view: dict, block_id: str) -> dict:
    return next(block for block in view["business"]["blocks"] if block["id"] == block_id)


def _ids(world, oid: str, block_id: str) -> list[str]:
    return [item["id"] for item in _block(world.w.read(oid), block_id)["components"]]


def _new_mission(world, title: str) -> str:
    """按 0.3 建一个 Mission（草稿），已指派 Mission DRI：Mission 计划一条核心路径、一条里程碑，Task 全景一条写明 Task DRI
    的计划条目（承诺时的守卫 task_panorama_present 要它）。"""
    w, pid = world.w, world.pid
    mission = w.act("dri", "world_create_object", params={
        "domain_id": world.ids["domains"]["eo"], "object_type": "Mission",
        "payload": {"title": title, "goal_ref": w.ref(world.made["P1"]), "blocks": {
            "mission_plan": {"components": [{"id": "cp-1", "type": "core_path", "text": "合成：核心路径"},
                                            {"id": "ms-1", "type": "milestone", "text": "合成：样机",
                                             "attributes": {"target_date": "2041-03-01"}}]},
            "execution_plan": {"components": [{"id": "task-a", "type": "plan_item", "text": "Task A：合成",
                                               "attributes": {"responsible": pid["ic"]}}]}}}})["object_id"]
    w.act("dri", "world_assign", mission, {"principal_id": pid["owner"]})
    return mission


def _establish(world, mission: str) -> dict:
    world.w.act("owner", "world_commit_mission", mission)
    return world.w.act("dri", "world_confirm_mission", mission, {"outcome": "accepted"})


# ------------------------------------------------------------------ DRI 维护块的直接修订
def test_once_established_only_the_mission_dri_revises_the_mission_plan_directly(world):
    """M_est 在 0.2 成立，下面挂着 Task（Task DRI 是 ic）。"""
    w, mission = world.w, world.made["M_est"]
    plan = {"blocks": {"mission_plan": {"components": [{"id": "kt-1", "type": "key_trade_off",
                                                        "text": "合成：先样机后量产"}]}}}
    for who in ("dri", "ceo", "ic"):  # RU DRI、CEO 在主干上一级，Task DRI 在下一级：成立后都不能直接改
        error = w.refused("FORBIDDEN", who, "world_revise_object", mission, {"payload": plan})
        assert "DRI-maintained" in error["message"], who
    for acceptance in ({}, {"required": True, "acceptor": world.pid["owner"]}):  # Agent 要不要人工验收都不能改
        w.refused("FORBIDDEN", "agent", "world_revise_object", mission,
                  {"payload": plan, "declaration": _declared(w, mission, **acceptance)})
    before = w.read(mission)["business"]["version"]
    revised = w.act("owner", "world_revise_object", mission, {"payload": plan})
    view = w.read(mission)
    assert revised["version"] == view["business"]["version"] == before + 1
    assert view["records"]["lifecycle"]["status"] == "established"  # 不开轮、不走门
    assert _events(world, mission)[revised["event_id"]]["kind"] == "object.revised"
    assert "Formal blocks" in w.refused("INVALID_STATE", "owner", "world_revise_object", mission, {  # 战役定义仍经门改
        "payload": {"blocks": {"definition": {"text": "合成：改战役定义"}}}})["message"]
    panorama = {"execution_plan": {"text": "合成：Task 全景"}}
    w.refused("FORBIDDEN", "ic", "world_revise_object", mission,  # 连带 Mission 计划的，下级责任人不能改
              {"payload": {"blocks": {**plan["blocks"], **panorama}}})
    w.act("ic", "world_revise_object", mission, {"payload": {"blocks": panorama}})  # Task 全景照旧
    w.act("agent", "world_revise_object", mission,
          {"payload": {"blocks": {"execution_plan": {"text": "合成：Agent 同步"}}}, "declaration": _declared(w, mission)})


def test_before_it_is_established_the_mission_plan_follows_the_formal_rules(world):
    w = world.w
    mission = _new_mission(world, "合成 Mission（成立前的 Mission 计划）")
    assert _baseline(world, mission) is None  # 还没成立

    def plan(text: str) -> dict:
        return {"payload": {"blocks": {"mission_plan": {"text": text}}}}
    w.act("dri", "world_revise_object", mission, plan("合成：RU DRI 在草稿里改"))  # 草稿时同正式块：主干上的责任人
    w.act("owner", "world_revise_object", mission, plan("合成：Mission DRI 在草稿里改"))
    w.refused("FORBIDDEN", "agent", "world_revise_object", mission,
              {**plan("合成：Agent 改"), "declaration": _declared(w, mission)})
    w.act("owner", "world_commit_mission", mission)
    error = w.refused("INVALID_STATE", "owner", "world_revise_object", mission, plan("合成：已承诺时改"))
    assert "returned by its confirmer" in error["message"]
    assert _baseline(world, mission) is None
    # 升级前承诺、带候选的同样在已承诺；升级前已关闭的不再改，但它成立过，有基线
    w.refused("INVALID_STATE", "owner", "world_revise_object", world.made["M_cand"], plan("合成：已承诺时改"))
    assert _baseline(world, world.made["M_cand"]) is None
    w.refused("INVALID_STATE", "owner", "world_revise_object", world.made["M_closed"], plan("合成：已关闭时改"))
    assert _baseline(world, world.made["M_closed"])["confirmed_event_id"] == world.at["M_closed.confirm"]
    assert _baseline(world, world.made["P1"]) is None  # 其余类型没有基线


# ------------------------------------------------------------------ 基线与差异
def test_a_mission_established_before_the_upgrade_has_its_0_2_confirmation_as_baseline(world):
    w, mission, confirmed = world.w, world.made["M_comp"], world.made["M_comp.confirm"]
    version = _events(world, mission)[confirmed]["subject_refs"][0]["object_version"]
    assert _baseline(world, mission) == {"confirmed_event_id": confirmed, "confirmed_version": version,
                                         "current_version": version, "changes": []}
    revised = w.act("owner", "world_revise_object", mission, {"payload": {"blocks": {"mission_plan": {"components": [
        {"id": "cp-1", "type": "core_path", "text": "合成：核心路径"}]}}}})
    # 这次修订把整份载荷按 0.3 重存一遍：0.2 写下的里程碑多出 0.3 的可选属性（值为空），内容没变，不算改写
    old = w.clients["ceo"].get(f"/v1/world/objects/{mission}", params={"version": version}).json()
    milestone = {item["id"]: item for item in _block(w.read(mission), "mission_plan")["components"]}["ms-1"]
    assert _block(old, "mission_plan")["components"][0]["attributes"] == {}
    assert milestone["attributes"] == {"target_date": None, "window_start": None}
    assert _baseline(world, mission) == {
        "confirmed_event_id": confirmed, "confirmed_version": version, "current_version": revised["version"],
        "changes": [{"block": "mission_plan", "component_id": "cp-1", "change": "added"}]}


def test_the_baseline_lists_what_changed_since_and_moves_on_reconfirmation(world):
    w, pid = world.w, world.pid
    mission = _new_mission(world, "合成 Mission（基线与差异）")
    confirmed = _establish(world, mission)
    assert _baseline(world, mission) == {"confirmed_event_id": confirmed["event_id"],
                                         "confirmed_version": confirmed["version"],
                                         "current_version": confirmed["version"], "changes": []}
    w.act("owner", "world_revise_object", mission, {"payload": {"blocks": {"mission_plan": {"components": [
        {"id": "ms-1", "type": "milestone", "text": "合成：样机", "attributes": {"target_date": "2041-03-15"}},
        {"id": "cp-1", "removed": True}, {"id": "kt-1", "type": "key_trade_off", "text": "合成：先样机"}]}}}})
    revised = w.act("agent", "world_revise_object", mission, {"declaration": _declared(w, mission), "payload": {
        "blocks": {"execution_plan": {"components": [{"id": "task-b", "type": "plan_item", "text": "Task B：合成",
                                                      "attributes": {"responsible": pid["ic"]}}]}}}})
    assert _baseline(world, mission) == {
        "confirmed_event_id": confirmed["event_id"], "confirmed_version": confirmed["version"],
        "current_version": revised["version"],
        "changes": [{"block": "mission_plan", "component_id": "ms-1", "change": "rewritten"},
                    {"block": "mission_plan", "component_id": "kt-1", "change": "added"},
                    {"block": "mission_plan", "component_id": "cp-1", "change": "removed"},
                    {"block": "execution_plan", "component_id": "task-b", "change": "added"}]}
    reconfirmed = w.act("dri", "world_reconfirm_mission", mission, {"content": {"text": "合成：定为新基线"}})
    assert reconfirmed["version"] == revised["version"]  # 再确认不出新修订，钉当时的最新修订
    assert _baseline(world, mission) == {"confirmed_event_id": reconfirmed["event_id"],
                                         "confirmed_version": revised["version"],
                                         "current_version": revised["version"], "changes": []}


def test_a_withdrawn_confirmation_takes_the_baseline_back_even_after_a_reconfirmation(world):
    """再确认是自环，不换推出已成立的事件，所以立项确认还能撤回；撤回收回正式内容，基线随之没有。"""
    w = world.w
    mission = _new_mission(world, "合成 Mission（撤回立项确认）")
    confirmed = _establish(world, mission)
    reconfirmed = w.act("dri", "world_reconfirm_mission", mission)
    assert _baseline(world, mission)["confirmed_event_id"] == reconfirmed["event_id"]
    w.act("dri", "world_confirm_mission", mission,
          {"outcome": "withdrawn", "supersedes_event_id": confirmed["event_id"]})
    assert w.read(mission)["records"]["lifecycle"]["status"] == "committed"
    assert _baseline(world, mission) is None
    again = w.act("dri", "world_confirm_mission", mission, {"outcome": "accepted"})
    assert _baseline(world, mission)["confirmed_event_id"] == again["event_id"]


# ------------------------------------------------------------------ 一轮带 Mission 计划与 Task 全景
def test_a_round_carries_the_mission_plan_and_the_task_panorama_and_its_write_back_is_the_new_baseline(world):
    """M_prog 在 0.2 成立、开始，没有 Task 全景（0.2 承诺时不要求）。"""
    w, pid, mission = world.w, world.pid, world.made["M_prog"]
    plan = {"mission_plan": {"components": [{"id": "cp-9", "type": "core_path", "text": "合成：换路径"}]}}
    panorama = {"execution_plan": {"components": [{"id": "task-z", "type": "plan_item", "text": "Task Z：合成",
                                                    "attributes": {"responsible": pid["ic"]}}]}}
    # 开轮的承诺同样过 task_panorama_present：升级前成立的 Mission 没有 Task 全景，在候选里补上
    error = w.refused("INVALID_STATE", "owner", "world_commit_mission", mission, {"payload": {"blocks": plan}})
    assert "task_panorama_present" in error["message"]
    w.refused("INVALID_REQUEST", "owner", "world_commit_mission", mission, {"payload": {  # 活动属性不进候选
        "blocks": {**plan, **panorama}, "external_refs": [{"system": "tianshu", "id": "battle-9"}]}})
    committed = w.act("owner", "world_commit_mission", mission, {"payload": {"blocks": {**plan, **panorama}}})
    view = w.read(mission)
    assert view["business"]["round"]["opened_by_event_id"] == committed["event_id"]
    assert view["records"]["lifecycle"]["status"] == "in_progress"  # 一轮不改生命周期段
    accepted = w.act("dri", "world_confirm_mission", mission, {"outcome": "accepted"})
    assert w.read(mission)["business"]["round"] is None
    assert (_ids(world, mission, "mission_plan"), _ids(world, mission, "execution_plan")) == (["cp-9"], ["task-z"])
    assert _baseline(world, mission) == {"confirmed_event_id": accepted["event_id"],
                                         "confirmed_version": accepted["version"],
                                         "current_version": accepted["version"], "changes": []}


def test_a_write_back_takes_the_carried_block_whole_and_keeps_the_task_panorama_edited_during_the_round(world):
    w, pid = world.w, world.pid
    mission = _new_mission(world, "合成 Mission（一轮之中的直接修订）")
    _establish(world, mission)
    w.act("owner", "world_commit_mission", mission, {"payload": {"blocks": {"mission_plan": {"components": [
        {"id": "ms-2", "type": "milestone", "text": "合成：试点", "attributes": {"target_date": "2041-04-01"}}]}}}})
    # 一轮之中：Agent 同步 Task 全景（候选没带这一块），Mission DRI 直接改 Mission 计划（候选带了这一块）
    w.act("agent", "world_revise_object", mission, {"declaration": _declared(w, mission), "payload": {"blocks": {
        "execution_plan": {"components": [{"id": "task-b", "type": "plan_item", "text": "Task B：合成",
                                           "attributes": {"responsible": pid["ic"]}}]}}}})
    w.act("owner", "world_revise_object", mission, {"payload": {"blocks": {"mission_plan": {"components": [
        {"id": "kt-9", "type": "key_trade_off", "text": "合成：一轮之中加的取舍"}]}}}})
    accepted = w.act("dri", "world_confirm_mission", mission, {"outcome": "accepted"})
    assert _ids(world, mission, "execution_plan") == ["task-a", "task-b"]  # 没带：取写回时的当前值
    assert _ids(world, mission, "mission_plan") == ["cp-1", "ms-1", "ms-2"]  # 带了：整块取候选，kt-9 不留
    assert _baseline(world, mission)["confirmed_event_id"] == accepted["event_id"]


def test_a_round_opened_before_the_upgrade_is_written_back_in_0_3_and_becomes_the_baseline(world):
    """M_round 在 0.2 成立后开了一轮，候选只带 Mission 计划（0.2 里它是正式块）。"""
    w, mission = world.w, world.made["M_round"]
    assert _baseline(world, mission)["confirmed_event_id"] == world.at["M_round.confirm"]
    accepted = w.act("dri", "world_confirm_mission", mission, {"outcome": "accepted"})
    assert _block(w.read(mission), "mission_plan")["text"] == "候选：换打法"  # 0.2 那条承诺的候选
    assert _baseline(world, mission) == {"confirmed_event_id": accepted["event_id"],
                                         "confirmed_version": accepted["version"],
                                         "current_version": accepted["version"], "changes": []}


def test_the_agent_revises_the_mission_plan_on_behalf_of_the_mission_dri_but_not_of_the_ru_dri(world):
    """代记修订 DRI 维护块算被代记的人本人（契约 0.3 第 10.4、12、14 节，#173 的修订族）：代 Mission DRI 改得进，代 RU DRI
    改是 FORBIDDEN（成立后 RU DRI 本人也改不了）。"""
    w, pid, eo = world.w, world.pid, world.ids["domains"]["eo"]
    mission = _new_mission(world, "合成 Mission（代记修订 Mission 计划）")
    _establish(world, mission)
    soon = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(timespec="seconds")
    for person in ("owner", "dri"):
        w.act(person, "world_grant_delegation", params={"delegate_principal_id": pid["agent"], "families": ["revise"],
                                                        "domain_ids": [eo], "valid_until": soon})

    def on_behalf(person: str) -> dict:
        return {"principal_id": pid[person], "external_record_id": f"synthetic:{person}",
                "external_confirmed_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")}
    plan = {"blocks": {"mission_plan": {"components": [{"id": "kt-5", "type": "key_trade_off", "text": "合成：代记"}]}}}
    error = w.refused("FORBIDDEN", "agent", "world_revise_object", mission, {"payload": plan, "on_behalf_of": on_behalf("dri")})
    assert "DRI-maintained" in error["message"]
    revised = w.act("agent", "world_revise_object", mission, {"payload": plan, "on_behalf_of": on_behalf("owner")})
    assert revised["on_behalf_of"]["principal_id"] == pid["owner"] and revised["responsible_through"] == mission
    assert w.read(mission)["business"]["baseline"]["changes"] == [
        {"block": "mission_plan", "component_id": "kt-5", "change": "added"}]
