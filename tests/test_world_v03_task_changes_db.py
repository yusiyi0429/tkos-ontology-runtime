"""#171：Task 计划确认之后的两处例外，经真 API 在隔离栈上测（契约 0.3 第 9.1、9.2、10.5、11、12、15.1 节，决 0.3-4、
0.3-5、0.3-6）。

一个随机 tenant 的 scope：按 0.2 供给，按 0.2 建骨架到已成立的 Mission（Mission DRI 是 owner），另建一个 Task 计划写在 0.2
的 Task，然后照原地升级切到 0.3（tests/world_v03_fixture.py）。之后每条用例在这个 Mission 下按 0.3 另建自己的 Task（Task DRI
默认是 ic）。断言：

- 确认治理点变更：Task 计划确认过才能记；判断人是 Mission DRI 的治理点由 Mission DRI 记，其余由 Task DRI 记，记的人不对是
  INVALID_STATE（守卫 checkpoint_authority），Task DRI、Mission DRI 都不是的是 FORBIDDEN，一人兼两者都能记，用到的指派是
  有权的那一类的；策略外的角色与 Agent 被拒；checkpoint_ref 不是目标 Task 当前版本 Task 计划里的治理点是 INVALID_REQUEST，
  先于守卫；不出新修订，事件钉住治理点、detail 写四项说明；按被代记的人判，可以代记。
- 修订守卫：Task 计划确认之后删治理点、改判断人（含去掉判断人、清空整块）要有对这个治理点的确认在先，一条确认放行一次
  删改，别的治理点的确认不算；只改文字、加治理点不拦；确认 Task 计划之前不拦；主干上一级改也拦。
- 确认 Task 改动：有待确认的改动才能记，按委托代 Mission DRI 记过之后 Task 能确认完成（Mission DRI 本人记、Task DRI 被拒在
  tests/test_world_v03_actions_db.py）。
- 读侧：Task 的 business 给 plan_confirmation（草稿或已确认、确认版、当前版、Task 计划与 Activity 全景相对确认版的变化）与
  pending_change，按对象现在的样子算；其余类型两段都是 None。
- 跨版本：Task 计划写在 0.2 的组件没有 0.3 加的属性，经 0.3 的修订重存后多出值为空的键，不算改写、也不算改了判断人；
  钉在 0.2 存的修订上的确认照样放行。

对照值取自回执与契约，不从被测函数推。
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
from tests.test_world_v03_lifecycle_db import SPEC, _install, provision
from tests.world_v03_fixture import DOCS, V02, World03, upgrade

pytestmark = [pytest.mark.db, pytest.mark.owner]
EXPLANATION = {"purpose": "合成：上线前由人把关", "evidence": "合成：已有自动化回归记录",
               "residual_risk": "合成：边界场景没人看", "fallback": "合成：出问题回滚到上一版"}
EVIDENCE = {"text": "合成：验收记录", "artifacts": ["https://example.invalid/acceptance.pdf"]}


def _moment(**delta) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat(timespec="seconds")


def _create(w: World03, who: str, object_type: str, domain: str, payload: dict, **options) -> dict:
    return w.act(who, "world_create_object", params={"domain_id": w.ids["domains"][domain], "object_type": object_type,
                                                     "payload": {"blocks": {}, **payload}}, **options)


def _skeleton(w: World03, pid: dict[str, str]) -> dict[str, str]:
    """升级前按 0.2 建骨架：公司、战略、单元、长期目标、周期目标、已成立的 Mission（Mission DRI 是 owner），以及一个 Task
    计划写在 0.2 的 Task（治理点、计划条目都没有 0.3 加的属性；Task DRI 是 ic）。"""
    def act(who, action, oid=None, params=None):
        return w.act(who, action, oid, params, contract=V02)

    def create(who, object_type, domain, payload):
        return _create(w, who, object_type, domain, payload, contract=V02)["object_id"]

    company = create("ceo", "Company", "company", {"title": "合成公司"})
    strategy = create("ceo", "Strategy", "company", {
        "title": "合成战略", "parent_ref": w.ref(company),
        "blocks": {"responsibility_structure": {"text": "一个责任单元。", "components": [
            {"id": "eo", "type": "unit_entry", "text": "E&O"}]}}})
    unit = create("ceo", "ResponsibilityUnit", "eo", {
        "title": "E&O", "unit_kind": "domain", "architecture_ref": f"{w.ref(strategy)}#responsibility_structure/eo",
        "blocks": {"definition": {"text": "合成责任单元。"}}})
    act("ceo", "world_assign", unit, {"principal_id": pid["dri"]})
    company_goal = create("ceo", "LongTermGoal", "company", {
        "title": "合成公司长期目标", "scope": "company", "horizon": "2028", "parent_ref": w.ref(company)})
    act("ceo", "world_confirm_long_term_goal", company_goal, {"outcome": "accepted"})
    unit_goal = create("dri", "LongTermGoal", "eo", {
        "title": "合成单元长期目标", "scope": "unit", "horizon": "2027", "parent_ref": w.ref(unit),
        "goal_ref": w.ref(company_goal)})
    act("ceo", "world_confirm_long_term_goal", unit_goal, {"outcome": "accepted"})
    goal = create("dri", "PeriodGoal", "eo", {"title": "合成周期目标", "period": "2041-03", "goal_ref": w.ref(unit_goal)})
    act("dri", "world_commit_period_goal", goal)
    act("ceo", "world_confirm_period_goal", goal, {"outcome": "accepted"})
    mission = create("dri", "Mission", "eo", {"title": "合成 Mission", "goal_ref": w.ref(goal)})
    act("dri", "world_assign", mission, {"principal_id": pid["owner"]})
    act("owner", "world_commit_mission", mission)
    act("dri", "world_confirm_mission", mission, {"outcome": "accepted"})
    planned = create("owner", "Task", "eo", {
        "title": "合成 Task（计划写在 0.2）", "parent_ref": w.ref(mission),
        "blocks": {"task_plan": {"components": [{"id": "gp-1", "type": "governance_point", "text": "合成：上线前评审"}]},
                   "plan": {"components": [{"id": "act-1", "type": "plan_item", "text": "合成：起草",
                                            "attributes": {"responsible": pid["ic"]}}]}}})
    act("owner", "world_assign", planned, {"principal_id": pid["ic"]})
    return {"mission": mission, "planned": planned}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-03-task-changes")
    spec = {**SPEC, "tenant_id": f"runtime-acceptance-world-03-task-changes-{uuid4().hex[:12]}"}
    (tmp / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    patch.setattr(provision, "DOCS", DOCS)
    patch.setattr(sys, "argv", ["provision.py", str(tmp / "spec.json"), str(tmp / "out")])
    try:
        provision.main()
        ids, tokens = _install(tmp / "out", tmp)
        w = World03(ids, tokens)
        pid = {key: p["principal_id"] for key, p in ids["principals"].items()}
        made = _skeleton(w, pid)
        assert {made["mission"], made["planned"]} <= set(upgrade(ids, tmp))
        yield SimpleNamespace(w=w, pid=pid, ids=ids, made=made)
    finally:
        db._close_pool()
        patch.undo()


def _point(world, cid: str, judge: str | None = None, text: str | None = None) -> dict:
    """一个治理点组件；judge 是判断人的主体键（不给即没写判断人）。"""
    return {"id": cid, "type": "governance_point", "text": text or f"合成治理点 {cid}",
            "attributes": {"judge": world.pid[judge]} if judge else {}}


def _task(world, points: list[dict] | None = None, responsible: str = "ic") -> str:
    """Mission 下新建一个 Task（Task 计划里放这几个治理点），由 Mission DRI 指派给 responsible。"""
    blocks = {"task_plan": {"components": points}} if points else {}
    task = _create(world.w, "owner", "Task", "eo", {"title": "合成 Task", "parent_ref": world.w.ref(world.made["mission"]),
                                                    "blocks": blocks})["object_id"]
    world.w.act("owner", "world_assign", task, {"principal_id": world.pid[responsible]})
    return task


def _change(world, task: str, cid: str, **extra) -> dict:
    """确认治理点变更的参数：治理点钉在 Task 的当前版本上，带四项说明。"""
    return {"checkpoint_ref": f"{world.w.ref(task)}#task_plan/{cid}", "explanation": EXPLANATION, **extra}


def _plan(components) -> dict:
    """只改 Task 计划块的修订补丁；给 None 即清空整块。"""
    return {"payload": {"blocks": {"task_plan": components if components is None else {"components": components}}}}


def _events(world, oid: str) -> dict[str, dict]:
    response = world.w.clients["ceo"].get(f"/v1/world/objects/{oid}/events")
    assert response.status_code == 200, response.text
    return {event["event_id"]: event for event in response.json()["events"]}


# ------------------------------------------------------------------ 确认治理点变更
def test_who_confirms_a_checkpoint_change_follows_the_judge_of_the_checkpoint(world):
    w = world.w
    task = _task(world, [_point(world, "gp-own"), _point(world, "gp-ic", "ic"), _point(world, "gp-up", "owner"),
                         _point(world, "gp-ru", "dri"), _point(world, "gp-ceo", "ceo")])
    error = w.refused("INVALID_STATE", "ic", "world_confirm_checkpoint_change", task, _change(world, task, "gp-own"))
    assert "task_plan_confirmed" in error["message"]  # Task 计划确认之前不能记
    w.act("ic", "world_confirm_task_plan", task)
    # 有权 DRI 是另一位；判断人在 Mission 之上（RU DRI、CEO）的同样由 Mission DRI 记
    for who, cid in (("ic", "gp-up"), ("ic", "gp-ru"), ("ic", "gp-ceo"), ("owner", "gp-own"), ("owner", "gp-ic")):
        error = w.refused("INVALID_STATE", who, "world_confirm_checkpoint_change", task, _change(world, task, cid))
        assert "checkpoint_authority" in error["message"], (who, cid)
    w.refused("FORBIDDEN", "dri", "world_confirm_checkpoint_change", task, _change(world, task, "gp-up"))  # 策略：IC、OWNER
    w.refused("FORBIDDEN", "agent", "world_confirm_checkpoint_change", task, _change(world, task, "gp-own"))
    before = w.read(task)["business"]
    own = w.act("ic", "world_confirm_checkpoint_change", task,
                _change(world, task, "gp-own", content={"text": "合成：上线评审改成抽查"}))
    up = w.act("owner", "world_confirm_checkpoint_change", task, _change(world, task, "gp-up"))
    for cid in ("gp-ru", "gp-ceo"):
        assert w.act("owner", "world_confirm_checkpoint_change", task,
                     _change(world, task, cid))["responsible_through"] == world.made["mission"]
    after = w.read(task)
    assert (after["business"]["version"], after["business"]["revision_id"]) == (before["version"], before["revision_id"])
    assert after["records"]["lifecycle"]["status"] == "assigned"  # 自环，不推出状态
    assert (own["responsible_through"], up["responsible_through"]) == (task, world.made["mission"])
    event = _events(world, task)[own["event_id"]]
    assert (event["kind"], event["class"], event["action"]) == (
        "checkpoint_change.confirmed", "gate", "world_confirm_checkpoint_change")
    assert [ref["ref"] for ref in event["subject_refs"]] == [f"{task}@{before['version']}",
                                                            f"{task}@{before['version']}#task_plan/gp-own"]
    assert event["detail"] == {"explanation": EXPLANATION} and event["content"]["text"] == "合成：上线评审改成抽查"
    # Task DRI 也是 Mission DRI：两种治理点都能记，判断人在上一级的记下 Mission DRI 的那条指派；ic 两者都不是
    shared = _task(world, [_point(world, "gp-up", "owner"), _point(world, "gp-own")], responsible="owner")
    w.act("owner", "world_confirm_task_plan", shared)
    w.refused("FORBIDDEN", "ic", "world_confirm_checkpoint_change", shared, _change(world, shared, "gp-own"))
    assert w.act("owner", "world_confirm_checkpoint_change", shared,
                 _change(world, shared, "gp-up"))["responsible_through"] == world.made["mission"]
    assert w.act("owner", "world_confirm_checkpoint_change", shared,
                 _change(world, shared, "gp-own"))["responsible_through"] == shared


def test_a_checkpoint_ref_names_a_checkpoint_in_the_task_plan_of_the_targeted_revision(world):
    w = world.w
    task = _task(world, [_point(world, "gp-up", "owner")])
    other = _task(world, [_point(world, "gp-up", "owner")])
    w.act("ic", "world_confirm_task_plan", task)
    old = w.ref(task)
    w.act("ic", "world_revise_object", task, _plan([{"id": "seq-1", "type": "execution_sequence", "text": "合成：先后"}]))
    now = w.ref(task)
    for ref in (f"{old}#task_plan/gp-up",  # 不是目标修订（旧版本）
                f"{now}#task_plan/seq-1",  # 不是治理点
                f"{now}#task_plan/gp-9",  # 没有这个组件
                f"{w.ref(other)}#task_plan/gp-up"):  # 别的 Task
        # ic 也不是 gp-up 的有权 DRI：参数错先于守卫
        w.refused("INVALID_REQUEST", "ic", "world_confirm_checkpoint_change", task,
                  {"checkpoint_ref": ref, "explanation": EXPLANATION})
    w.refused("INVALID_REQUEST", "owner", "world_confirm_checkpoint_change", task,
              {"checkpoint_ref": f"{now}#task_plan/gp-up", "explanation": {**EXPLANATION, "fallback": " "}})
    w.act("owner", "world_confirm_checkpoint_change", task, _change(world, task, "gp-up"))


def test_a_checkpoint_change_is_recorded_on_behalf_of_its_authorized_dri(world):
    w, pid = world.w, world.pid
    task = _task(world, [_point(world, "gp-own"), _point(world, "gp-up", "owner")])
    w.act("ic", "world_confirm_task_plan", task)
    grant = w.act("ic", "world_grant_delegation", params={
        "delegate_principal_id": pid["agent"], "families": ["gate"], "domain_ids": [world.ids["domains"]["eo"]],
        "valid_until": _moment(days=1)})["event_id"]
    on_behalf = {"principal_id": pid["ic"], "external_record_id": "synthetic:checkpoint:1",
                 "external_confirmed_at": _moment(minutes=-1)}
    error = w.refused("INVALID_STATE", "agent", "world_confirm_checkpoint_change", task,
                      _change(world, task, "gp-up", on_behalf_of=on_behalf))  # 按被代记的 Task DRI 判
    assert "checkpoint_authority" in error["message"]
    done = w.act("agent", "world_confirm_checkpoint_change", task, _change(world, task, "gp-own", on_behalf_of=on_behalf))
    assert done["on_behalf_of"]["delegation_event_id"] == grant
    event = _events(world, task)[done["event_id"]]
    assert event["principal"]["principal_id"] == pid["agent"] and event["on_behalf_of"]["principal_id"] == pid["ic"]
    w.act("ic", "world_revise_object", task, _plan([{"id": "gp-own", "removed": True}]))  # 代记的确认同样放行


# ------------------------------------------------------------------ 修订守卫
def test_removing_a_checkpoint_or_changing_its_judge_needs_one_confirmation_per_change(world):
    w = world.w
    task = _task(world, [_point(world, "gp-a"), _point(world, "gp-b"), _point(world, "gp-c", "owner")])
    # Task 计划确认之前不拦
    w.act("ic", "world_revise_object", task, _plan([{"id": "gp-b", "removed": True}]))
    w.act("ic", "world_revise_object", task, _plan([_point(world, "gp-a", "ic")]))
    w.act("ic", "world_confirm_task_plan", task)
    for who, patch in (("ic", _plan([{"id": "gp-a", "removed": True}])),
                       ("ic", _plan([_point(world, "gp-a", "owner")])),  # 改判断人
                       ("ic", _plan([_point(world, "gp-a")])),  # 去掉判断人也是改
                       ("ic", _plan(None)),  # 清空整块即删掉全部治理点
                       ("owner", _plan([{"id": "gp-a", "removed": True}]))):  # 主干上一级改也拦
        error = w.refused("INVALID_STATE", who, "world_revise_object", task, patch)
        assert "checkpoint_change_confirmed" in error["message"] and "gp-a" in error["message"], (who, patch)
    # 只改文字、加治理点不拦
    w.act("ic", "world_revise_object", task, _plan([_point(world, "gp-a", "ic", "合成：改了说明"),
                                                     _point(world, "gp-d", "owner")]))
    # gp-c 的确认只放行 gp-c
    w.act("owner", "world_confirm_checkpoint_change", task, _change(world, task, "gp-c"))
    error = w.refused("INVALID_STATE", "ic", "world_revise_object", task,
                      _plan([{"id": "gp-c", "removed": True}, {"id": "gp-a", "removed": True}]))
    assert "gp-a" in error["message"] and "gp-c" not in error["message"]
    w.act("ic", "world_revise_object", task, _plan([{"id": "gp-c", "removed": True}]))
    # 一条确认放行一次删改：改过一次判断人，再改要再确认，判断人改成 Mission DRI 之后由他确认
    w.act("ic", "world_confirm_checkpoint_change", task, _change(world, task, "gp-a"))
    w.act("ic", "world_revise_object", task, _plan([_point(world, "gp-a", "owner", "合成：改了说明")]))
    w.refused("INVALID_STATE", "ic", "world_revise_object", task, _plan([_point(world, "gp-a", "ic", "合成：改了说明")]))
    assert "checkpoint_authority" in w.refused("INVALID_STATE", "ic", "world_confirm_checkpoint_change", task,
                                               _change(world, task, "gp-a"))["message"]
    w.act("owner", "world_confirm_checkpoint_change", task, _change(world, task, "gp-a"))
    w.act("ic", "world_revise_object", task, _plan([{"id": "gp-a", "removed": True}]))
    plan = next(block for block in w.read(task)["business"]["blocks"] if block["id"] == "task_plan")
    assert [item["id"] for item in plan["components"]] == ["gp-d"]


# ------------------------------------------------------------------ 确认 Task 改动
def test_a_changed_acceptance_criterion_is_confirmed_on_behalf_of_the_mission_dri_and_the_task_completes(world):
    w, pid = world.w, world.pid
    task = _task(world)
    w.act("ic", "world_confirm_task_plan", task)
    w.act("ic", "world_start", task)
    assert "task_change_pending" in w.refused("INVALID_STATE", "owner", "world_confirm_task_change", task)["message"]
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"definition": {"components": [
        {"id": "acc-1", "type": "acceptance_criterion", "text": "合成：改后的验收标准"}]}}}})
    assert "task_change_confirmed" in w.refused("INVALID_STATE", "ic", "world_confirm_completion", task,
                                                {"content": EVIDENCE})["message"]
    grant = w.act("owner", "world_grant_delegation", params={
        "delegate_principal_id": pid["agent"], "families": ["gate"], "domain_ids": [world.ids["domains"]["eo"]],
        "valid_until": _moment(days=1)})["event_id"]
    on_behalf = {"principal_id": pid["owner"], "external_record_id": "synthetic:task-change:1",
                 "external_confirmed_at": _moment(minutes=-1)}
    w.refused("FORBIDDEN", "agent", "world_confirm_task_change", task,  # 被代记的 Task DRI 不是 Mission DRI
              {"on_behalf_of": {**on_behalf, "principal_id": pid["ic"]}})
    done = w.act("agent", "world_confirm_task_change", task, {"on_behalf_of": on_behalf})
    assert done["on_behalf_of"]["delegation_event_id"] == grant
    assert w.read(task)["business"]["pending_change"] is None
    completed = w.act("ic", "world_confirm_completion", task, {"content": EVIDENCE})
    assert w.read(task)["records"]["lifecycle"]["event_id"] == completed["event_id"]


# ------------------------------------------------------------------ 读侧
def test_the_task_view_marks_its_plan_and_lists_changes_since_the_confirmed_version(world):
    w = world.w
    task = _task(world, [_point(world, "gp-1")])
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"plan": {"components": [
        {"id": "act-1", "type": "plan_item", "text": "合成：起草"}]}}}})
    business = w.read(task)["business"]
    at = business["version"]
    assert business["plan_confirmation"] == {"status": "草稿", "confirmed_event_id": None, "confirmed_version": None,
                                             "current_version": at, "changes": []}
    assert business["pending_change"] is None
    confirmed = w.act("ic", "world_confirm_task_plan", task)
    assert w.read(task)["business"]["plan_confirmation"] == {
        "status": "已确认", "confirmed_event_id": confirmed["event_id"], "confirmed_version": at, "current_version": at,
        "changes": []}
    # 确认之后直接维护：Task 计划改写一条、加一条，Activity 全景加一条、删一条；任务定义改了工作结果
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {
        "task_plan": {"components": [_point(world, "gp-1", text="合成：改了说明"),
                                     {"id": "seq-1", "type": "execution_sequence", "text": "合成：先样机后试点"}]},
        "plan": {"components": [{"id": "act-1", "removed": True}, {"id": "act-2", "type": "plan_item", "text": "合成：评审"}]},
        "definition": {"components": [{"id": "out-1", "type": "outcome", "text": "合成：改后的工作结果"}]}}}})
    business = w.read(task)["business"]
    assert business["plan_confirmation"] == {
        "status": "已确认", "confirmed_event_id": confirmed["event_id"], "confirmed_version": at, "current_version": at + 1,
        "changes": [{"block": "task_plan", "component_id": "gp-1", "change": "rewritten"},
                    {"block": "task_plan", "component_id": "seq-1", "change": "added"},
                    {"block": "plan", "component_id": "act-2", "change": "added"},
                    {"block": "plan", "component_id": "act-1", "change": "removed"}]}
    assert business["pending_change"] == {"since_version": at, "components": ["out-1"]}
    # 指定旧版本读，两段仍按对象现在的样子算
    response = w.clients["ceo"].get(f"/v1/world/objects/{task}", params={"version": at})
    assert response.status_code == 200, response.text
    old = response.json()["business"]
    assert (old["version"], old["plan_confirmation"]["current_version"], old["pending_change"]) == (
        at, at + 1, business["pending_change"])
    w.act("owner", "world_confirm_task_change", task)
    assert w.read(task)["business"]["pending_change"] is None
    mission = w.read(world.made["mission"])["business"]
    assert (mission["plan_confirmation"], mission["pending_change"]) == (None, None)


# ------------------------------------------------------------------ 跨版本
def _component(view: dict, block_id: str, cid: str) -> dict:
    block = next(block for block in view["business"]["blocks"] if block["id"] == block_id)
    return next(item for item in block["components"] if item["id"] == cid)


def test_a_task_plan_written_under_0_2_reads_no_false_changes_after_0_3_revisions(world):
    """0.2 写下的治理点没有类型属性、计划条目少了 #172 加的五个；0.3 的修订把每个组件按 0.3 的存储模型重存，属性多出值为空
    的键：不算改写，也不算改了判断人（契约 0.3 第 1.4、4 节）。"""
    w, pid, task = world.w, world.pid, world.made["planned"]
    assert _component(w.read(task), "task_plan", "gp-1")["attributes"] == {}
    confirmed = w.act("ic", "world_confirm_task_plan", task)
    w.act("ic", "world_confirm_checkpoint_change", task, _change(world, task, "gp-1"))  # 钉在 0.2 存的修订上
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"definition": {"text": "合成：补一句任务定义"}}}})
    view = w.read(task)
    assert _component(view, "task_plan", "gp-1")["attributes"] == {"judge": None, "on_pass": None, "on_fail": None}
    assert _component(view, "plan", "act-1")["attributes"]["start_date"] is None
    confirmation = view["business"]["plan_confirmation"]
    assert (confirmation["confirmed_event_id"], confirmation["changes"]) == (confirmed["event_id"], [])
    # 真改了的照样列出；删掉 gp-1 放行用的是重存之前记的那条确认
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {
        "task_plan": {"components": [{"id": "gp-1", "removed": True}]},
        "plan": {"components": [{"id": "act-1", "type": "plan_item", "text": "合成：起草",
                                 "attributes": {"responsible": pid["ic"], "start_date": "2041-03-02"}}]}}}})
    assert w.read(task)["business"]["plan_confirmation"]["changes"] == [
        {"block": "task_plan", "component_id": "gp-1", "change": "removed"},
        {"block": "plan", "component_id": "act-1", "change": "rewritten"}]
