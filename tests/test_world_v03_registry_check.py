"""tkos.world/0.3 登记自检：现有登记通过，故意改坏的登记被指出来；状态表与契约逐格双向一致。

登记直接读 docs/contracts/world-registry-0.3.json；每个改坏的用例改一处，断言自检报出这一处。逐格用例的期望值抄自
契约 0.3 第 10.4–10.6 节（不从登记推）：登记的转移集合必须与抄来的格完全相等——多一行（例如让 Agent 确认完成）、
少一个守卫都会失败。周期目标、长期目标、Strategy 与 Issue 的状态表除守卫改成列表外与 0.2 相同。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from memory_service_runtime.governed.world_v03_registry_check import check

CONTRACTS = Path(__file__).resolve().parents[1] / "docs" / "contracts"
R02 = json.loads((CONTRACTS / "world-registry-0.2.json").read_text(encoding="utf-8"))


@pytest.fixture
def registry():
    return json.loads((CONTRACTS / "world-registry-0.3.json").read_text(encoding="utf-8"))


def broken(registry, edit):
    copied = copy.deepcopy(registry)
    edit(copied)
    return check(copied)


def test_the_registry_passes_its_self_check(registry):
    assert check(registry) == []


def test_two_rows_that_differ_only_in_who_records_are_caught(registry):
    # 可行性验证的评审实测：只差谁记的两行，撤回会交给没记它的人；要写成合成的记录者类别
    def edit(reg):
        spec = reg["lifecycles"]["Task"]
        reopen = next(item for item in spec["transitions"] if item["action"] == "world_reopen")
        spec["transitions"].append({**reopen, "by": "parent"})

    assert any("duplicate transition" in error and "world_reopen" in error for error in broken(registry, edit))


def test_an_undefined_guard_in_a_list_is_caught(registry):
    def edit(reg):
        reg["lifecycles"]["Task"]["transitions"][5]["guards"].append("moon_is_full")

    assert any("moon_is_full" in error for error in broken(registry, edit))


def test_a_repeated_guard_is_caught(registry):
    def edit(reg):
        item = next(i for i in reg["lifecycles"]["Mission"]["transitions"] if i["action"] == "world_commit_mission")
        item["guards"].append(item["guards"][0])

    assert any("repeats a guard" in error for error in broken(registry, edit))


def test_an_unregistered_block_class_is_caught(registry):
    def edit(reg):
        reg["block_classes"] = [item for item in reg["block_classes"] if item["id"] != "dri_maintained"]

    errors = broken(registry, edit)
    assert any("Mission.mission_plan" in error and "dri_maintained" in error for error in errors)
    assert any("candidate block class dri_maintained" in error for error in errors)


def test_a_revision_guard_on_a_component_the_block_does_not_allow_is_caught(registry):
    def edit(reg):
        reg["revision_guards"][0]["component"] = "milestone"

    assert any("does not allow milestone" in error for error in broken(registry, edit))


def test_a_pending_change_confirmed_by_an_action_on_another_type_is_caught(registry):
    def edit(reg):
        reg["pending_changes"][0]["confirmed_by"] = "world_reconfirm_mission"

    assert any("does not target Task" in error for error in broken(registry, edit))


def test_an_unused_guard_is_caught(registry):
    def edit(reg):
        reg["guards"].append({"id": "orphan", "description": "没人用"})

    assert any("guard orphan is used nowhere" in error for error in broken(registry, edit))


def test_delegable_must_match_the_delegation_families(registry):
    def edit(reg):
        next(item for item in reg["actions"] if item["action"] == "world_create_object")["delegable"] = None

    assert any("world_create_object" in error and "delegable" in error for error in broken(registry, edit))

    def edit_reverse(reg):
        next(item for item in reg["actions"] if item["action"] == "world_relate")["delegable"] = "gate"

    assert any("world_relate" in error and "delegable" in error for error in broken(registry, edit_reverse))


def test_removing_the_new_action_is_caught(registry):
    def edit(reg):
        reg["actions"] = [item for item in reg["actions"] if item["action"] != "world_confirm_completion"]

    assert any("world_confirm_completion" in error for error in broken(registry, edit))


# ------------------------------------------------------------------ 逐格（契约 0.3 第 10.4–10.6 节）

OPEN_MISSION = ["draft", "committed", "established", "in_progress"]
OPEN_EXECUTION = ["unassigned", "assigned", "in_progress"]
# (起始状态, 动作, 结果, 进入状态, 谁记, 守卫)
CELLS = {
    "Mission": {
        ("draft", "world_commit_mission", None, "committed", "self", ("parent_goal_confirmed", "task_panorama_present")),
        ("committed", "world_confirm_mission", "accepted", "established", "gate_role", ("parent_goal_confirmed",)),
        ("committed", "world_confirm_mission", "returned", "draft", "gate_role", ()),
        ("established", "world_reconfirm_mission", None, "established", "gate_role", ()),
        ("in_progress", "world_reconfirm_mission", None, "in_progress", "gate_role", ()),
        ("established", "world_start", None, "in_progress", "self_or_agent", ()),
        ("in_progress", "world_confirm_completion", None, "closed", "self", ("evidence_cited",)),
        ("closed", "world_reopen", None, "in_progress", "self_or_parent", ("evidence_or_issue_cited",)),
        *{(s, "world_cancel", None, "cancelled", "parent", ()) for s in OPEN_MISSION},
        *{(s, "world_mark_core_battle", None, s, "gate_role", ("once",)) for s in OPEN_MISSION},
    },
    "Task": {
        ("unassigned", "world_assign", None, "assigned", "parent", ()),
        ("assigned", "world_assign", None, "assigned", "parent", ()),
        ("in_progress", "world_assign", None, "in_progress", "parent", ()),
        ("assigned", "world_confirm_task_plan", None, "assigned", "self", ()),
        ("in_progress", "world_confirm_task_plan", None, "in_progress", "self", ()),
        ("assigned", "world_start", None, "in_progress", "self", ("task_plan_confirmed",)),
        ("assigned", "world_confirm_checkpoint_change", None, "assigned", "self_or_parent",
         ("task_plan_confirmed", "checkpoint_authority")),
        ("in_progress", "world_confirm_checkpoint_change", None, "in_progress", "self_or_parent",
         ("task_plan_confirmed", "checkpoint_authority")),
        ("assigned", "world_confirm_task_change", None, "assigned", "parent", ("task_change_pending",)),
        ("in_progress", "world_confirm_task_change", None, "in_progress", "parent", ("task_change_pending",)),
        ("in_progress", "world_confirm_completion", None, "closed", "self", ("evidence_cited", "task_change_confirmed")),
        ("closed", "world_reopen", None, "in_progress", "self_or_parent", ("evidence_or_issue_cited",)),
        *{(s, "world_cancel", None, "cancelled", "parent", ()) for s in OPEN_EXECUTION},
    },
    "Activity": {
        ("unassigned", "world_assign", None, "assigned", "parent", ()),
        ("assigned", "world_assign", None, "assigned", "parent", ()),
        ("in_progress", "world_assign", None, "in_progress", "parent", ()),
        ("assigned", "world_start", None, "in_progress", "self", ()),
        ("in_progress", "world_deliver", None, "closed", "self", ()),
        ("closed", "world_reopen", None, "in_progress", "parent", ("evidence_or_issue_cited",)),
        *{(s, "world_cancel", None, "cancelled", "parent", ()) for s in OPEN_EXECUTION},
    },
}
STATES = {
    "Mission": {"draft", "committed", "established", "in_progress", "closed", "cancelled"},
    "Task": {"unassigned", "assigned", "in_progress", "closed", "cancelled"},
    "Activity": {"unassigned", "assigned", "in_progress", "closed", "cancelled"},
}


@pytest.mark.parametrize("object_type", list(CELLS))
def test_the_state_table_is_exactly_the_contract_cells(registry, object_type):
    spec = registry["lifecycles"][object_type]
    rows = {(item["from"], item["action"], item["outcome"], item["to"], item["by"], tuple(item["guards"]))
            for item in spec["transitions"]}
    assert rows == CELLS[object_type]
    assert {item["id"] for item in spec["states"]} == STATES[object_type]
    assert all(item["disposition"] is None and item["via"] is None for item in spec["transitions"])


def test_mission_rounds_and_candidate_blocks(registry):
    rounds = registry["lifecycles"]["Mission"]["rounds"]
    assert rounds["allowed_in"] == ["established", "in_progress"]
    assert rounds["candidate_block_classes"] == ["formal", "dri_maintained", "activity"]
    mission = next(item for item in registry["objects"] if item["type"] == "Mission")
    assert {block["id"]: block["class"] for block in mission["blocks"]}["mission_plan"] == "dri_maintained"


@pytest.mark.parametrize("object_type", ["PeriodGoal", "LongTermGoal", "Strategy", "Issue"])
def test_the_unchanged_lifecycles_equal_0_2_apart_from_the_guard_list(registry, object_type):
    def lifecycle(reg):
        return reg["issue"]["lifecycle"] if object_type == "Issue" else reg["lifecycles"][object_type]

    def normalised(spec):
        spec = copy.deepcopy(spec)
        for item in spec["transitions"]:
            item["guards"] = item.pop("guards", None) or ([item.pop("guard")] if item.get("guard") else [])
            item.pop("guard", None)
        if spec.get("rounds"):
            spec["rounds"].pop("candidate_block_classes", None)
        return spec

    assert normalised(lifecycle(registry)) == normalised(lifecycle(R02))


def test_accept_and_reject_are_gone_and_the_new_actions_are_delegable(registry):
    actions = {item["action"]: item for item in registry["actions"]}
    assert "world_accept" not in actions and "world_reject" not in actions
    families = {item["id"]: set(item["actions"]) for item in registry["delegation"]["families"]}
    assert {"world_confirm_task_plan", "world_reconfirm_mission", "world_confirm_checkpoint_change",
            "world_confirm_task_change"} <= families["gate"]
    assert "world_confirm_completion" in families["lifecycle"]
    assert families["create"] == {"world_create_object"} and families["revise"] == {"world_revise_object"}
    assert registry["delegation"]["pending_families"] == []
    assert all(not actions[name]["agent_face"] for name in ("world_confirm_completion", "world_confirm_task_plan"))
    assert "world_confirm_completion" not in registry["agent_face"]["writes"]
