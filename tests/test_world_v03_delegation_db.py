"""#173：委托族加「建对象」「修订」，经真 API 在隔离栈上测（契约 0.3 第 1.4、14 节，#159 R5）。

一个随机 tenant 的 scope：按 0.2 供给，升级前建 Company 并由 Task DRI 把生命周期族委托给执行 Agent（0.2 的登记行），然后照
原地升级切到 0.3（tests/world_v03_fixture.py），之后按 0.3 建骨架到 Task。断言：

- 0.2 登记的委托族 id 不变、照常有效，但不覆盖 0.3 新增的族，要另行登记；
- 0.3 登记的建对象、修订两族让 Agent 代记建对象与修订：按被代记的人判权，事件与回执记下被代记的人、外部记录与用到的委托；
- Agent 自己仍不能建对象；没有委托、委托不覆盖那个域、被代记的人本人没有这份权限，都是 FORBIDDEN；撤销即时生效。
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


def _moment(**delta) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat(timespec="seconds")


def _create(w: World03, who: str, object_type: str, domain: str, payload: dict, **options) -> dict:
    return w.act(who, "world_create_object", params={"domain_id": w.ids["domains"][domain], "object_type": object_type,
                                                     "payload": {"blocks": {}, **payload}}, **options)


def _skeleton(w: World03, pid: dict[str, str], company: str) -> dict[str, str]:
    """升级后按 0.3 建骨架：战略、单元、长期目标、周期目标、已成立的 Mission 与指派给 Task DRI 的 Task。"""
    strategy = _create(w, "ceo", "Strategy", "company", {
        "title": "合成战略", "parent_ref": w.ref(company),
        "blocks": {"responsibility_structure": {"text": "一个责任单元。", "components": [
            {"id": "eo", "type": "unit_entry", "text": "E&O"}]}}})["object_id"]
    unit = _create(w, "ceo", "ResponsibilityUnit", "eo", {
        "title": "E&O", "unit_kind": "domain", "architecture_ref": f"{w.ref(strategy)}#responsibility_structure/eo",
        "blocks": {"definition": {"text": "合成责任单元。"}}})["object_id"]
    w.act("ceo", "world_assign", unit, {"principal_id": pid["dri"]})
    company_goal = _create(w, "ceo", "LongTermGoal", "company", {
        "title": "合成公司长期目标", "scope": "company", "horizon": "2028", "parent_ref": w.ref(company)})["object_id"]
    w.act("ceo", "world_confirm_long_term_goal", company_goal, {"outcome": "accepted"})
    unit_goal = _create(w, "dri", "LongTermGoal", "eo", {
        "title": "合成单元长期目标", "scope": "unit", "horizon": "2027", "parent_ref": w.ref(unit),
        "goal_ref": w.ref(company_goal)})["object_id"]
    w.act("ceo", "world_confirm_long_term_goal", unit_goal, {"outcome": "accepted"})
    goal = _create(w, "dri", "PeriodGoal", "eo", {"title": "合成周期目标", "period": "2041-02",
                                                  "goal_ref": w.ref(unit_goal)})["object_id"]
    w.act("dri", "world_commit_period_goal", goal)
    w.act("ceo", "world_confirm_period_goal", goal, {"outcome": "accepted"})
    mission = _create(w, "dri", "Mission", "eo", {
        "title": "合成 Mission", "goal_ref": w.ref(goal), "blocks": {"execution_plan": {"components": [
            {"id": "task-a", "type": "plan_item", "text": "Task A", "attributes": {"responsible": pid["ic"]}}]}}})["object_id"]
    w.act("dri", "world_assign", mission, {"principal_id": pid["owner"]})
    w.act("owner", "world_commit_mission", mission)
    w.act("dri", "world_confirm_mission", mission, {"outcome": "accepted"})
    task = _create(w, "owner", "Task", "eo", {"title": "合成 Task", "parent_ref": w.ref(mission)})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": pid["ic"]})
    return {"company": company, "goal": goal, "mission": mission, "task": task}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-03-delegation")
    spec = {**SPEC, "tenant_id": f"runtime-acceptance-world-03-delegation-{uuid4().hex[:12]}"}
    (tmp / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    patch.setattr(provision, "DOCS", DOCS)
    patch.setattr(sys, "argv", ["provision.py", str(tmp / "spec.json"), str(tmp / "out")])
    try:
        provision.main()
        ids, tokens = _install(tmp / "out", tmp)
        w = World03(ids, tokens)
        pid = {key: p["principal_id"] for key, p in ids["principals"].items()}
        company = _create(w, "ceo", "Company", "company", {"title": "合成公司"}, contract=V02)["object_id"]
        old_grant = w.act("ic", "world_grant_delegation", contract=V02, params={
            "delegate_principal_id": pid["agent"], "families": ["lifecycle"], "domain_ids": [ids["domains"]["eo"]],
            "valid_until": _moment(days=1)})["event_id"]
        assert upgrade(ids, tmp) == [company]
        yield SimpleNamespace(w=w, pid=pid, ids=ids, old_grant=old_grant, made=_skeleton(w, pid, company))
    finally:
        db._close_pool()
        patch.undo()


def _on_behalf(person: str, record: str) -> dict:
    return {"principal_id": person, "external_record_id": f"synthetic:{record}", "external_confirmed_at": _moment(minutes=-1)}


def _activity(world, title: str) -> dict:
    return {"title": title, "parent_ref": world.w.ref(world.made["task"])}


def test_a_family_granted_before_the_upgrade_keeps_its_id_but_does_not_cover_the_new_families(world):
    w = world.w
    delegations = w.read(world.made["task"])["identity"]["delegations"]
    assert [(item["event_id"], item["families"]) for item in delegations] == [(world.old_grant, ["lifecycle"])]
    w.refused("FORBIDDEN", "agent", "world_create_object", params={
        "domain_id": world.ids["domains"]["eo"], "object_type": "Activity",
        "payload": {"blocks": {}, **_activity(world, "合成：0.2 的委托代建")}, "on_behalf_of": _on_behalf(world.pid["ic"], "old")})


def test_the_new_families_let_the_agent_create_and_revise_on_behalf_of_the_person_until_revoked(world):
    w, pid, eo = world.w, world.pid, world.ids["domains"]["eo"]
    grant = w.act("ic", "world_grant_delegation", params={
        "delegate_principal_id": pid["agent"], "families": ["create", "revise"], "domain_ids": [eo],
        "valid_until": _moment(days=1)})
    assert grant["detail"]["families"] == ["create", "revise"]
    created = w.act("agent", "world_create_object", params={
        "domain_id": eo, "object_type": "Activity", "on_behalf_of": _on_behalf(pid["ic"], "create"),
        "payload": {"blocks": {}, **_activity(world, "合成：代 Task DRI 建的 Activity")}})
    assert created["on_behalf_of"]["delegation_event_id"] == grant["event_id"]
    event = {item["event_id"]: item for item in w.clients["ceo"].get(
        f"/v1/world/objects/{created['object_id']}/events").json()["events"]}[created["event_id"]]
    assert (event["kind"], event["principal"]["principal_id"], event["on_behalf_of"]["principal_id"]) == (
        "object.created", pid["agent"], pid["ic"])
    assert event["external_confirmation"]["external_record_id"] == "synthetic:create"
    revised = w.act("agent", "world_revise_object", world.made["task"], {
        "payload": {"blocks": {"plan": {"text": "合成：代 Task DRI 改的 Activity 全景"}}},
        "on_behalf_of": _on_behalf(pid["ic"], "revise")})
    assert revised["on_behalf_of"]["principal_id"] == pid["ic"]
    w.act("ic", "world_revoke_delegation", params={"delegation_event_id": grant["event_id"]})
    w.refused("FORBIDDEN", "agent", "world_create_object", params={
        "domain_id": eo, "object_type": "Activity", "payload": {"blocks": {}, **_activity(world, "合成：撤销之后")},
        "on_behalf_of": _on_behalf(pid["ic"], "after-revoke")})


def test_creating_on_behalf_still_needs_a_covering_delegation_and_the_person_s_own_authority(world):
    w, pid, eo = world.w, world.pid, world.ids["domains"]["eo"]
    grant = w.act("ic", "world_grant_delegation", params={
        "delegate_principal_id": pid["agent"], "families": ["create"], "domain_ids": [eo], "valid_until": _moment(days=1)})
    activity = {"domain_id": eo, "object_type": "Activity", "payload": {"blocks": {}, **_activity(world, "合成：被拒")}}
    declared = {"scene": w.ref(world.made["task"]), "trigger": "合成", "human_acceptance": {"required": False}}
    no_delegation = "No delegation in force"
    assert "does not create objects" in w.refused(  # Agent 自己不建对象
        "FORBIDDEN", "agent", "world_create_object", params={**activity, "declaration": declared})["message"]
    assert no_delegation in w.refused("FORBIDDEN", "agent", "world_create_object", params={  # 这个人没有委托
        **activity, "on_behalf_of": _on_behalf(pid["owner"], "no-grant")})["message"]
    assert no_delegation in w.refused("FORBIDDEN", "agent", "world_create_object", params={  # 委托不覆盖公司域
        "domain_id": world.ids["domains"]["company"], "object_type": "LongTermGoal",
        "on_behalf_of": _on_behalf(pid["ic"], "other-domain"),
        "payload": {"blocks": {}, "title": "合成：越域", "scope": "company", "horizon": "2029",
                    "parent_ref": w.ref(world.made["company"])}})["message"]
    assert "responsible person up the spine" in w.refused(  # 按被代记的人判：Task DRI 本人不能在周期目标下建 Mission
        "FORBIDDEN", "agent", "world_create_object", params={
            "domain_id": eo, "object_type": "Mission", "on_behalf_of": _on_behalf(pid["ic"], "no-authority"),
            "payload": {"blocks": {}, "title": "合成：越权", "goal_ref": w.ref(world.made["goal"])}})["message"]
    w.refused("INVALID_REQUEST", "agent", "world_create_object", params={
        **activity, "on_behalf_of": _on_behalf(pid["ic"], "both"), "declaration": declared})
    w.act("ic", "world_revoke_delegation", params={"delegation_event_id": grant["event_id"]})
