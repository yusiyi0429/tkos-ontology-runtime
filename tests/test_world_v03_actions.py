"""#169：0.3 的动作表与参数模型对着 0.3 登记（契约 0.3 第 9.1、10、12、14 节；不连数据库）。

行为在真实库上测（tests/test_world_v03_actions_db.py）；这里钉的是表与登记一致、参数的必带项与块类的处理。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from memory_service_runtime.governed import world_v02_models, world_v03_models as models, world_v03_registry

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = json.loads((ROOT / "docs/contracts/world-registry-0.3.json").read_text(encoding="utf-8"))
ACTIONS = {item["action"]: item for item in REGISTRY["actions"]}
# 0.3 登记里有、还没实现的动作，各随它的票加进来（支持登记只列已实现的）；#171 之后登记里的动作都已实现
LATER: dict[str, str] = {}
EVIDENCE = {"text": "验收记录见附件", "artifacts": ["https://example.invalid/acceptance.pdf"]}


def test_the_action_table_is_the_registry_minus_the_actions_of_later_tickets():
    assert set(models.ACTION_PARAMS) == set(ACTIONS) - set(LATER)
    assert set(ACTIONS) - set(world_v02_models.ACTION_PARAMS) - set(LATER) == {
        "world_confirm_completion", "world_confirm_task_plan", "world_reconfirm_mission",
        "world_confirm_checkpoint_change", "world_confirm_task_change"}
    assert set(world_v02_models.ACTION_PARAMS) - set(models.ACTION_PARAMS) == {"world_accept", "world_reject"}


@pytest.mark.parametrize("action", sorted(models.ACTION_PARAMS))
def test_each_action_takes_the_targets_the_registry_lists(action):
    assert models.ACTION_TARGETS[action] == set(ACTIONS[action]["target_types"])


def test_lifecycle_and_gate_actions_follow_the_registry_classes():
    classes = {action: spec["class"] for action, spec in ACTIONS.items() if action not in LATER}
    assert set(models.LIFECYCLE_ACTIONS) == {action for action, kind in classes.items() if kind == "lifecycle"}
    gates = {action for action, kind in classes.items() if kind == "gate"}
    # 同 0.2：关注标记与指定本轮是记录事件，但和门一样按目标类型拆名、走门的判权
    assert set(models.GATE_ACTIONS) - gates == {"world_mark_core_battle", "world_assign_strategy_round"}
    assert gates <= set(models.GATE_ACTIONS)
    for action, target in models.GATE_ACTIONS.items():
        assert models.ACTION_TARGETS[action] == {target}


def test_the_agent_face_is_unchanged_and_carries_neither_completion_nor_the_new_gates():
    assert REGISTRY["agent_face"] == json.loads(
        (ROOT / "docs/contracts/world-registry-0.2.json").read_text(encoding="utf-8"))["agent_face"]
    for action in ("world_confirm_completion", "world_confirm_task_plan", "world_reconfirm_mission",
                   "world_confirm_checkpoint_change", "world_confirm_task_change"):
        assert action not in REGISTRY["agent_face"]["writes"] and not ACTIONS[action]["agent_face"]


@pytest.mark.parametrize("action", models.CITING_ACTIONS)
def test_completion_and_reopening_carry_content_unless_they_withdraw(action):
    params = models.ACTION_PARAMS[action]
    with pytest.raises(ValueError, match="cites its evidence"):
        params.model_validate({})
    assert params.model_validate({"content": EVIDENCE}).content.artifacts == EVIDENCE["artifacts"]
    withdrawal = {"outcome": "withdrawn", "supersedes_event_id": "00000000-0000-4000-8000-000000000001"}
    assert params.model_validate(withdrawal).content is None
    assert models.ACTION_PARAMS["world_start"].model_validate({}).content is None


@pytest.mark.parametrize("action", ["world_confirm_task_plan", "world_reconfirm_mission", "world_confirm_task_change"])
def test_the_new_gates_take_optional_content_and_no_outcome(action):
    params = models.ACTION_PARAMS[action]
    assert params.model_validate({}).content is None
    assert params.model_validate({"content": {"text": "计划已核对"}}).content.text == "计划已核对"
    with pytest.raises(ValueError):
        params.model_validate({"outcome": "withdrawn", "supersedes_event_id": "00000000-0000-4000-8000-000000000001"})
    with pytest.raises(ValueError):
        params.model_validate({"payload": {"blocks": {}}})


def test_a_checkpoint_change_names_the_checkpoint_and_explains_itself_in_four_parts():
    """确认治理点变更（契约 0.3 第 9.1 节）：必带治理点的组件引用与四项说明，各是非空文字；可选内容，不带结果。"""
    params = models.ACTION_PARAMS["world_confirm_checkpoint_change"]
    ref = "00000000-0000-4000-8000-000000000001@3#task_plan/gp-1"
    explanation = {"purpose": "上线前把关", "evidence": "已有自动化回归", "residual_risk": "边界场景无人看",
                   "fallback": "出问题回滚到上一版"}
    given = params.model_validate({"checkpoint_ref": ref, "explanation": explanation, "content": {"text": "合成"}})
    assert (given.checkpoint_ref, given.explanation.fallback) == (ref, "出问题回滚到上一版")
    for wrong in ({"explanation": explanation},  # 没指治理点
                  {"checkpoint_ref": "00000000-0000-4000-8000-000000000001@3", "explanation": explanation},  # 不是组件引用
                  {"checkpoint_ref": ref},  # 没有说明
                  {"checkpoint_ref": ref, "explanation": {k: v for k, v in explanation.items() if k != "evidence"}},
                  {"checkpoint_ref": ref, "explanation": {**explanation, "residual_risk": "  "}},
                  {"checkpoint_ref": ref, "explanation": {**explanation, "owner": "多出来的"}},
                  {"checkpoint_ref": ref, "explanation": explanation, "outcome": "withdrawn",
                   "supersedes_event_id": "00000000-0000-4000-8000-000000000002"}):
        with pytest.raises(ValueError):
            params.model_validate(wrong)


def test_the_delegation_families_are_the_registry_ones_and_their_actions_take_on_behalf_of():
    assert models.DELEGATION_FAMILIES == tuple(family["id"] for family in REGISTRY["delegation"]["families"])
    assert REGISTRY["delegation"]["pending_families"] == []
    for family in REGISTRY["delegation"]["families"]:
        for action in set(family["actions"]) - set(LATER):
            assert ACTIONS[action]["delegable"] == family["id"]
            assert "on_behalf_of" in models.ACTION_PARAMS[action].model_fields, action


@pytest.mark.parametrize("action", ["world_create_object", "world_revise_object"])
def test_creating_and_revising_on_behalf_of_a_person_carry_no_declaration(action):
    on_behalf = {"principal_id": "00000000-0000-4000-8000-000000000001", "external_record_id": "synthetic:1",
                 "external_confirmed_at": "2026-10-14T00:00:00Z"}
    declaration = {"scene": "00000000-0000-4000-8000-000000000002@1", "trigger": "合成",
                   "human_acceptance": {"required": False}}
    base = {"payload": {"title": "合成"}}
    if action == "world_create_object":
        base.update(domain_id="00000000-0000-4000-8000-000000000003", object_type="Activity")
    params = models.ACTION_PARAMS[action]
    assert params.model_validate({**base, "on_behalf_of": on_behalf}).on_behalf_of.external_record_id == "synthetic:1"
    with pytest.raises(ValueError, match="carries no declaration"):
        params.model_validate({**base, "on_behalf_of": on_behalf, "declaration": declaration})


def test_the_dri_maintained_block_is_a_class_of_its_own():
    """#170：Mission 计划是 DRI 维护块，不算正式块，也不算活动块（契约 0.3 第 3.2、12 节，决 0.3-3）。"""
    mission = world_v03_registry.object_spec("Mission")
    assert {block["id"]: block["class"] for block in mission["blocks"]}["mission_plan"] == "dri_maintained"
    plan, panorama = {"blocks": {"mission_plan": {"text": "换打法"}}}, {"blocks": {"execution_plan": {"text": "Task 全景"}}}
    assert not models.touches_formal("Mission", plan) and models.touches_dri_maintained("Mission", plan)
    assert not models.touches_formal("Mission", panorama) and not models.touches_dri_maintained("Mission", panorama)
    assert models.touches_formal("Mission", {"blocks": {"definition": {"text": "战役定义"}}})


def test_a_candidate_carries_the_block_classes_its_round_lists_and_formal_attributes_only():
    """候选能带的块按登记 rounds.candidate_block_classes（契约 0.3 第 12 节，补 33）：Mission 可带 Mission 计划与 Task
    全景，其余有门类型只有正式块；活动属性（外部引用）不进候选。"""
    rounds = {object_type: spec["rounds"]["candidate_block_classes"]
              for object_type, spec in REGISTRY["lifecycles"].items() if spec.get("rounds")}
    assert rounds == {"Strategy": ["formal"], "LongTermGoal": ["formal"], "PeriodGoal": ["formal"],
                      "Mission": ["formal", "dri_maintained", "activity"]}
    models.check_candidate("Mission", {"title": "新标题", "blocks": {
        "definition": {"text": "战役定义"}, "mission_plan": {"text": "换打法"}, "execution_plan": {"text": "Task 全景"}}})
    models.check_candidate("PeriodGoal", {"blocks": {"target": {"text": "本期目标"}}})
    refs = {"external_refs": [{"system": "tianshu", "id": "battle-1"}]}
    for object_type in ("Mission", "PeriodGoal"):
        with pytest.raises(ValueError, match="external_refs"):
            models.check_candidate(object_type, refs)


GOAL_REF = "00000000-0000-4000-8000-0000000000a1@3"
PINS = {GOAL_REF: {"object_id": GOAL_REF[:-2], "object_version": 3, "revision_id": "00000000-0000-4000-8000-0000000000a2",
                   "block": None, "component": None}}


def _mission(blocks: dict, *, version: int, previous: dict | None = None) -> dict:
    """一份存储形式的 Mission：第一版直接存，之后的版本是对上一版的合并修订（同服务里的修订）。"""
    if previous is None:
        written = models.validate_input("Mission", {"title": "合成 Mission", "goal_ref": GOAL_REF, "blocks": blocks})
        return models.stored_payload("Mission", written, PINS, version=version)
    return models.stored_payload("Mission", models.merge_revision("Mission", previous, {"blocks": blocks}), PINS,
                                 version=version, ledger=previous["component_ledger"])


def _ids(written: dict, block: str) -> list[str]:
    return [item["id"] for item in written["blocks"][block]["components"]]


def test_a_write_back_takes_the_blocks_the_candidate_carries_whole_and_the_rest_as_they_are_now():
    """写回（契约第 12 节，补 33）：候选是对它所钉的修订（开轮时的 base）的合并补丁。候选带了的块整块取 base 合并候选的
    结果，一轮进行中对这一块的直接修订不留；没带的 Task 全景、Mission 计划取写回时的当前值。"""
    base = _mission({"mission_plan": {"components": [{"id": "cp-1", "type": "core_path", "text": "原路径"}]},
                     "execution_plan": {"components": [{"id": "t-a", "type": "plan_item", "text": "Task A"}]}},
                    version=2)
    meanwhile = _mission({"execution_plan": {"components": [{"id": "t-b", "type": "plan_item", "text": "Task B"}]},
                          "mission_plan": {"components": [{"id": "kt-1", "type": "key_trade_off", "text": "取舍"}]}},
                         version=3, previous=base)
    plan = {"blocks": {"mission_plan": {"components": [{"id": "cp-2", "type": "core_path", "text": "新路径"}]}}}
    written = models.written_back("Mission", base, plan, meanwhile)
    assert _ids(written, "mission_plan") == ["cp-1", "cp-2"]  # 带了：base 合并候选，kt-1 不留
    assert _ids(written, "execution_plan") == ["t-a", "t-b"]  # 没带：取当前值
    panorama = {"blocks": {"execution_plan": {"components": [{"id": "t-c", "type": "plan_item", "text": "Task C"}]}}}
    written = models.written_back("Mission", base, panorama, meanwhile)
    assert _ids(written, "execution_plan") == ["t-a", "t-c"] and _ids(written, "mission_plan") == ["cp-1", "kt-1"]
    gone = _mission({"execution_plan": {"components": [{"id": "t-a", "removed": True}]}}, version=4, previous=meanwhile)
    with pytest.raises(ValueError, match="not reused"):  # 带了的块里有此后删掉的组件：对不上台账，由确认人退回重来
        models.written_back("Mission", base, panorama, gone)


@pytest.mark.parametrize("object_type", sorted(models.BUSINESS_TYPES))
def test_every_field_a_0_2_payload_can_carry_is_accepted_by_0_3(object_type):
    """0.3 的块、组件与属性是 0.2 的超集（契约 0.3 第 1.4 节），0.2 写下的修订在 0.3 下照样合法、不迁移。"""
    for stored in (False, True):
        before, after = world_v02_models._model(object_type, stored), models._model(object_type, stored)
        assert set(before.model_fields) <= set(after.model_fields)
        blocks_before = before.model_fields["blocks"].annotation.model_fields
        assert set(blocks_before) <= set(after.model_fields["blocks"].annotation.model_fields)
