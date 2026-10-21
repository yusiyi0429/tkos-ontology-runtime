"""天枢（Agent）以自己身份与按委托能改什么，经真 API 在隔离栈上测（契约 0.3 第 3.2、9.3、12、14 节）。
`docs/world-v03-tianshu-examples.md` 的「天枢能改什么」一节（deploy/world-02/examples.py 的 PERMISSIONS_V03）照这里写，
表里每一格对应下面的断言；Mission 计划一行见 tests/test_world_v03_mission_plan_db.py。

判权分两步：先看写入声明（Agent 的修订碰到正式块，声明要求人工验收并写验收人，不然 422），再看谁能改（该对象或它
主干上某一级的责任人，不然 403）；人工验收声明不给权限。登记里只有 Activity 的责任人可以是 Agent。按委托（修订族，
带 on_behalf_of、不带声明）判权按被代的人算，不放大他的权限；有门对象的正式块过了草稿仍是 409。

世界同 tests/test_world_v03_mission_plan_db.py（随机 tenant 的 0.2 scope 播种后原地升级到 0.3）：Agent 在 E&O 持 AGENT，
A_adj 是 Agent 负责的 Activity，T_assigned 是指派给 Task DRI（ic）的 Task，M_est 是已成立的 Mission。
"""
from __future__ import annotations

import pytest

from tests import test_world_v03_mission_plan_db as plan
from tests.test_world_v03_delegation_db import _moment, _on_behalf

pytestmark = [pytest.mark.db, pytest.mark.owner]
world = plan.world  # 同一份模块级夹具
_declared, _new_mission = plan._declared, plan._new_mission
SPINE = "Only a responsible person up the spine writes this object"


def _unit(world) -> str:
    response = world.w.clients["ceo"].get("/v1/world/objects?type=ResponsibilityUnit")
    assert response.status_code == 200, response.text
    return response.json()["items"][0]["object_id"]


def _definition(text: str) -> dict:
    return {"blocks": {"definition": {"text": text}}}


def test_by_itself_the_agent_revises_only_activity_content_of_gated_objects_and_its_own_activity(world):
    w = world.w
    accepted = {"required": True, "acceptor": world.pid["owner"]}
    mission = _new_mission(world, "合成 Mission（天枢以自己身份）")

    def own(oid: str, payload: dict, **acceptance) -> dict:
        return {"payload": payload, "declaration": _declared(w, oid, **acceptance)}
    # 有门对象的正式块：草稿也不能改；带了人工验收是 403（谁能改），没带先是 422（声明先判）
    assert SPINE in w.refused("FORBIDDEN", "agent", "world_revise_object", mission,
                              own(mission, _definition("合成：Agent 改战役定义"), **accepted))["message"]
    assert "human acceptance" in w.refused("INVALID_REQUEST", "agent", "world_revise_object", mission,
                                           own(mission, _definition("合成：Agent 改战役定义")))["message"]
    # 有门对象的活动块：带写入声明、不要求人工验收就能改
    w.act("agent", "world_revise_object", mission,
          own(mission, {"blocks": {"execution_plan": {"text": "合成：Agent 同步 Task 全景"}}}))
    # 无门对象：任何块与属性都不能改，连外部引用和 Task 的 plan 也不行
    unit, task = _unit(world), world.made["T_assigned"]
    for oid, payload, acceptance in (
            (unit, _definition("合成：Agent 改单元定义"), accepted),
            (unit, {"external_refs": [{"system": "synthetic", "id": "unit-ref"}]}, {}),
            (task, _definition("合成：Agent 改任务定义"), accepted),
            (task, {"blocks": {"plan": {"text": "合成：Agent 改 Activity 全景"}}}, {})):
        assert SPINE in w.refused("FORBIDDEN", "agent", "world_revise_object", oid,
                                  own(oid, payload, **acceptance))["message"]
    # 自己负责的 Activity：碰正式块要声明人工验收（人工验收声明真正起作用的地方）
    activity, instruction = world.made["A_adj"], {"blocks": {"instruction": {"text": "合成：Agent 改自己的指令"}}}
    w.refused("INVALID_REQUEST", "agent", "world_revise_object", activity, own(activity, instruction))
    w.act("agent", "world_revise_object", activity, own(activity, instruction, **accepted))


def test_on_behalf_the_agent_revises_what_the_person_may_and_no_more(world):
    w, pid, eo = world.w, world.pid, world.ids["domains"]["eo"]
    for person in ("owner", "dri", "ic"):  # Mission DRI、RU DRI、Task DRI 各把修订族委托给 Agent
        w.act(person, "world_grant_delegation", params={
            "delegate_principal_id": pid["agent"], "families": ["revise"], "domain_ids": [eo],
            "valid_until": _moment(days=1)})
    mission, unit, task = _new_mission(world, "合成 Mission（天枢按委托）"), _unit(world), world.made["T_assigned"]

    def behalf(person: str, text: str) -> dict:  # 代记写入不带写入声明
        return {"payload": _definition(text), "on_behalf_of": _on_behalf(pid[person], "permissions")}
    w.act("agent", "world_revise_object", mission, behalf("owner", "合成：代 Mission DRI 改草稿的战役定义"))
    w.act("agent", "world_revise_object", unit, behalf("dri", "合成：代 RU DRI 改单元定义"))
    w.act("agent", "world_revise_object", task, behalf("ic", "合成：代 Task DRI 改任务定义"))
    # 委托不放大被代的人的权限：Task DRI 不是单元的责任人
    assert SPINE in w.refused("FORBIDDEN", "agent", "world_revise_object", unit,
                              behalf("ic", "合成：代 Task DRI 改单元定义"))["message"]
    # 有门对象的正式块过了草稿，代 Mission DRI 也只能走门
    assert "Formal blocks" in w.refused("INVALID_STATE", "agent", "world_revise_object", world.made["M_est"],
                                        behalf("owner", "合成：代 Mission DRI 改已成立的战役定义"))["message"]
