"""#172：结构化字段经真 API 在隔离栈上写入与读回（契约 0.3 第 4 节，#129 第 5 条）。

一个随机 tenant 的 scope：照 0.2 供给后马上照原地升级切到 0.3（tests/world_v03_fixture.py），之后的对象都按 0.3 建——这也是
「新 scope 里的对象全按 0.3 建」的情形。骨架照 tests/test_world_v03_lifecycle_db.py（公司、战略、单元、长期目标、周期目标），
再建一个带里程碑与资源承诺的 Mission（已成立）、它下面的 Task 与 Activity。断言：新属性与新组件写得进、读得回、取上下文里
写成可读的文字；指不到的组件 id、自指的前置依赖、不存在的日子、不在 scope 里的判断人、不带证据的里程碑判定、主体没有
Mission 计划的里程碑判定都被拒（422）。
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
from tests.world_v03_fixture import DOCS, World03, upgrade

pytestmark = [pytest.mark.db, pytest.mark.owner]
NOWHERE = "00000000-0000-4000-8000-000000000999"


def _skeleton(w: World03, pid: dict[str, str]) -> dict[str, str]:
    made = {}

    def create(who, object_type, domain, payload):
        return w.act(who, "world_create_object", params={"domain_id": w.ids["domains"][domain], "object_type": object_type,
                                                         "payload": {"blocks": {}, **payload}})

    company = create("ceo", "Company", "company", {"title": "合成公司"})["object_id"]
    strategy = create("ceo", "Strategy", "company", {
        "title": "合成战略", "parent_ref": w.ref(company),
        "blocks": {"responsibility_structure": {"text": "一个责任单元。", "components": [
            {"id": "eo", "type": "unit_entry", "text": "E&O"}]}}})["object_id"]
    unit = create("ceo", "ResponsibilityUnit", "eo", {
        "title": "E&O", "unit_kind": "domain", "architecture_ref": f"{w.ref(strategy)}#responsibility_structure/eo",
        "blocks": {"definition": {"text": "合成责任单元。"}}})["object_id"]
    w.act("ceo", "world_assign", unit, {"principal_id": pid["dri"]})
    company_goal = create("ceo", "LongTermGoal", "company", {
        "title": "合成公司长期目标", "scope": "company", "horizon": "2028", "parent_ref": w.ref(company)})["object_id"]
    w.act("ceo", "world_confirm_long_term_goal", company_goal, {"outcome": "accepted"})
    unit_goal = create("dri", "LongTermGoal", "eo", {
        "title": "合成单元长期目标", "scope": "unit", "horizon": "2027", "parent_ref": w.ref(unit),
        "goal_ref": w.ref(company_goal)})["object_id"]
    w.act("ceo", "world_confirm_long_term_goal", unit_goal, {"outcome": "accepted"})
    goal = create("dri", "PeriodGoal", "eo", {"title": "合成周期目标", "period": "2041-01",
                                               "goal_ref": w.ref(unit_goal)})["object_id"]
    w.act("dri", "world_commit_period_goal", goal)
    w.act("ceo", "world_confirm_period_goal", goal, {"outcome": "accepted"})
    made["mission"] = create("dri", "Mission", "eo", {
        "title": "合成 Mission（带结构化字段）", "goal_ref": w.ref(goal),
        "blocks": {"mission_plan": {"components": [
            {"id": "ms-1", "type": "milestone", "text": "第一阶段：样机",
             "attributes": {"window_start": "2041-01-10", "target_date": "2041-01-20"}},
            {"id": "ms-2", "type": "milestone", "text": "第二阶段：试点", "attributes": {"target_date": "2041-01-31"}},
            {"id": "res-1", "type": "constraint_dependency", "text": "试点预算",
             "attributes": {"committed_by": pid["dri"], "commitment": "试点预算十万元", "commitment_scope": "E&O 试点",
                            "commitment_due": "1 月 15 日前到位"}}]},
                   "execution_plan": {"components": [
                       {"id": "task-a", "type": "plan_item", "text": "Task A：样机",
                        "attributes": {"responsible": pid["ic"], "start_date": "2041-01-05", "finish_date": "2041-01-20"}}]}}})[
        "object_id"]
    w.act("dri", "world_assign", made["mission"], {"principal_id": pid["owner"]})
    w.act("owner", "world_commit_mission", made["mission"])
    made["confirmed"] = w.act("dri", "world_confirm_mission", made["mission"], {"outcome": "accepted"})["event_id"]
    made["task"] = create("owner", "Task", "eo", {"title": "合成 Task A", "parent_ref": w.ref(made["mission"])})["object_id"]
    w.act("owner", "world_assign", made["task"], {"principal_id": pid["ic"]})
    made["activity"] = create("ic", "Activity", "eo", {
        "title": "合成 Activity", "parent_ref": w.ref(made["task"]),
        "blocks": {"instruction": {"components": [
            {"id": "in-1", "type": "business_input", "text": "客户的验收清单", "refs": [w.ref(made["mission"])],
             "attributes": {"authority": "客户签字版", "priority": "最高"}},
            {"id": "auto-1", "type": "autonomy_boundary", "text": "措辞可自行调整，范围变化要问 Task DRI"}]}}})["object_id"]
    return made


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-03-structured")
    spec = {**SPEC, "tenant_id": f"runtime-acceptance-world-03-structured-{uuid4().hex[:12]}"}
    (tmp / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    patch.setattr(provision, "DOCS", DOCS)
    patch.setattr(sys, "argv", ["provision.py", str(tmp / "spec.json"), str(tmp / "out")])
    try:
        provision.main()
        ids, tokens = _install(tmp / "out", tmp)
        assert upgrade(ids, tmp) == []  # 还没有对象：之后建的都直接绑在 0.3
        w = World03(ids, tokens)
        pid = {key: p["principal_id"] for key, p in ids["principals"].items()}
        yield SimpleNamespace(w=w, pid=pid, made=_skeleton(w, pid))
    finally:
        db._close_pool()
        patch.undo()


def _components(view: dict, block_id: str) -> dict[str, dict]:
    block = next(block for block in view["business"]["blocks"] if block["id"] == block_id)
    return {item["id"]: item for item in block["components"]}


def test_milestones_and_resource_commitments_read_back_on_the_mission(world):
    view = world.w.read(world.made["mission"])
    assert view["protocol"]["contract_version"] == "tkos.world/0.3"
    plan = _components(view, "mission_plan")
    assert plan["ms-1"]["attributes"] == {"target_date": "2041-01-20", "window_start": "2041-01-10"}
    assert plan["res-1"]["attributes"]["committed_by"] == world.pid["dri"]
    assert _components(view, "execution_plan")["task-a"]["attributes"]["finish_date"] == "2041-01-20"


def test_plan_items_carry_dates_dependencies_handoffs_and_labels(world):
    w, task = world.w, world.made["task"]
    items = [{"id": "a1", "type": "plan_item", "text": "收集需求", "attributes": {
                 "start_date": "2041-01-05", "finish_date": "2041-01-09", "handoff": "交给起草",
                 "type_label": "Human Activity"}},
             {"id": "a2", "type": "plan_item", "text": "起草", "attributes": {
                 "depends_on": ["a1"], "type_label": "Agent Activity"}}]
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"plan": {"components": items}}}})
    plan = _components(w.read(task), "plan")
    assert plan["a1"]["attributes"]["handoff"] == "交给起草" and plan["a2"]["attributes"]["depends_on"] == ["a1"]
    for wrong, said in (({"depends_on": ["a9"]}, "a9"), ({"depends_on": ["a3"]}, "a3"),  # 指不到、指自己
                        ({"start_date": "2041-02-30"}, "start_date"), ({"depends_on": []}, "depends_on")):
        error = w.refused("INVALID_REQUEST", "ic", "world_revise_object", task, {"payload": {"blocks": {"plan": {
            "components": [{"id": "a3", "type": "plan_item", "text": "不成立的条目", "attributes": wrong}]}}}})
        assert said in error["message"], error


def test_a_governance_point_names_a_judge_of_this_scope_and_where_each_outcome_goes(world):
    w, task = world.w, world.made["task"]
    point = {"id": "gp-1", "type": "governance_point", "text": "上线前评审",
             "attributes": {"judge": world.pid["owner"], "on_pass": "上线", "on_fail": "退回起草"}}
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"task_plan": {"components": [point]}}}})
    assert _components(w.read(task), "task_plan")["gp-1"]["attributes"]["judge"] == world.pid["owner"]
    error = w.refused("INVALID_REQUEST", "ic", "world_revise_object", task, {"payload": {"blocks": {"task_plan": {
        "components": [{**point, "id": "gp-2", "attributes": {"judge": NOWHERE}}]}}}})
    assert "judge" in error["message"]


def test_an_activity_states_its_business_inputs_and_autonomy_boundary(world):
    view = world.w.read(world.made["activity"])
    instruction = _components(view, "instruction")
    assert instruction["in-1"]["attributes"] == {"authority": "客户签字版", "priority": "最高"}
    assert instruction["auto-1"]["type"] == "autonomy_boundary"
    response = world.w.clients["ceo"].post(f"/v1/world/objects/{world.made['activity']}/context",
                                           json={"question": "这件事怎么做"})
    assert response.status_code == 200, response.text
    markdown = response.json()["context_pack"]["markdown"]
    assert "必要业务输入" in markdown and "权威来源：客户签字版" in markdown and "自主判断边界" in markdown


def _snapshot(w: World03, subject: str, components: list[dict], source: str) -> dict:
    as_of = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")
    return {"payload": {"title": "合成：执行状态", "subject_ref": w.ref(subject), "as_of": as_of,
                        "payload_type": "execution_state", "source_event_refs": [f"event:{source}"],
                        "blocks": {"milestones": {"components": components}}}}


def test_whether_a_milestone_holds_is_recorded_in_the_mission_state_with_evidence(world):
    w, mission, source = world.w, world.made["mission"], world.made["confirmed"]
    evidence = {"refs": [f"event:{source}"], "artifacts": ["https://example.invalid/prototype-demo"]}
    held = {"id": "ms-1-check", "type": "milestone_status", "text": "样机已演示", **evidence,
            "attributes": {"milestone": "ms-1", "achieved": True}}
    assert "cites its evidence" in w.refused("INVALID_REQUEST", "owner", "world_refresh_state", None, _snapshot(
        w, mission, [{**held, "refs": [], "artifacts": []}], source))["message"]
    assert "ms-9" in w.refused("INVALID_REQUEST", "owner", "world_refresh_state", None, _snapshot(
        w, mission, [{**held, "attributes": {"milestone": "ms-9", "achieved": True}}], source))["message"]
    assert "mission_plan" in w.refused("INVALID_REQUEST", "ic", "world_refresh_state", None, _snapshot(
        w, world.made["task"], [held], source))["message"]  # Task 没有 Mission 计划
    written = w.act("owner", "world_refresh_state", None, _snapshot(w, mission, [held], source))
    state = w.clients["ceo"].get(f"/v1/world/objects/{mission}/state").json()["snapshot"]
    assert state["object_id"] == written["object_id"]
    check, = next(block for block in state["blocks"] if block["id"] == "milestones")["components"]
    assert check["attributes"] == {"milestone": "ms-1", "achieved": True}
    markdown = w.clients["ceo"].post(f"/v1/world/objects/{mission}/context",
                                     json={"question": "里程碑到哪了"}).json()["context_pack"]["markdown"]
    assert "里程碑：`ms-1`" in markdown and "已成立：是" in markdown
