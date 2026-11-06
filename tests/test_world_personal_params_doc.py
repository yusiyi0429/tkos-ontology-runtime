"""plugins/world/skills/world-personal/references/params.md：本人办门的 params 参数表，逐项对着服务端的动作模型。

不连数据库。支持清单（GET /v1/world-app/personal-actions）不给参数形状，prepare 对不合模型的参数只回一句固定的话，
参数表是 Agent 唯一的依据。服务端改了某个动作的字段、必填、取值或本入口的校验，这里变红，表跟着改。表里的例子照
prepare 入口的校验过一遍：动作的参数模型，加上本入口不代别人办、退回重开取消要写理由。
"""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Literal, get_args, get_origin

import pytest

from memory_service_runtime.governed.models import ActionRequest
from memory_service_runtime.governed.world_app_personal_routes import SUPPORTED, _validate_personal_command
from memory_service_runtime.governed.world_v03_models import (ACTION_PARAMS, ACTION_TARGETS, CheckpointExplanation,
                                                              check_candidate, component_model)

SKILL_DIR = Path(__file__).resolve().parents[1] / "plugins" / "world" / "skills" / "world-personal"
DOC = SKILL_DIR / "references" / "params.md"
ACTIONS = sorted(SUPPORTED)

OBJ = "10000000-0000-4000-8000-000000000001"
REV = "10000000-0000-4000-8000-000000000002"
PERSON = "10000000-0000-4000-8000-000000000003"
EVENT = "event:e4d458e1-bbf3-4925-9103-0dae07a83f59"
EVENT_ID = EVENT.removeprefix("event:")
# 表里不列的两个字段：本入口拒绝代记，写入声明属于 Agent 面。
NOT_FILLED = {"declaration", "on_behalf_of"}
# 模型本身不要求 content，本入口要求：取消和重开要写理由，确认完成要带证据（撤回除外）。
CONTENT_REQUIRED = {"world_confirm_completion", "world_reopen", "world_cancel"}
SAMPLES: dict[str, Any] = {
    "outcome": "accepted", "content": {"text": "理由", "refs": [EVENT]}, "payload": {"title": "标题"},
    "principal_id": PERSON, "principal_ids": [PERSON], "domain_id": OBJ, "object_type": "Mission",
    "checkpoint_ref": f"{OBJ}@3#task_plan/gp-1",
    "explanation": {"purpose": "目的", "evidence": "证据", "residual_risk": "风险", "fallback": "措施"},
    "delegate_principal_id": PERSON, "families": ["gate"], "domain_ids": [OBJ],
    "valid_until": "2026-12-28T23:59:59+08:00", "delegation_event_id": REV,
}


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _names(cell: str) -> list[str]:
    return re.findall(r"`([A-Za-z_]+)`", cell)


def _rows() -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for line in DOC.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| `world_"):
            continue
        action, target, required, optional, notes = _cells(line)
        name = _names(action)[0]
        assert name not in rows, f"{name} 有不止一行"
        rows[name] = {"target": target, "required": _names(required), "optional": _names(optional),
                      "notes": set(re.findall(r"`([^`]+)`", notes))}
    return rows


def accepted(action: str, params: dict[str, Any]) -> bool:
    """prepare 入口会不会收下：先按动作模型解析 params，再过本入口的校验。"""
    target = {"object_id": OBJ, "revision_id": REV, "expected_version": 1} if ACTION_TARGETS[action] else None
    try:
        command = ActionRequest.model_validate({
            "contract_version": "tkos.world/0.3", "action_type": action, "target": target, "expected_versions": [],
            "params": params, "idempotency_key": "world-app-personal:fixed-key", "reason": "personal operation"})
        _validate_personal_command(command)
    except ValueError:
        return False
    return True


def required_params(action: str) -> dict[str, Any]:
    return {name: SAMPLES[name] for name in _rows()[action]["required"]}


def test_every_supported_action_has_one_row_naming_its_target_types():
    rows = _rows()
    assert set(rows) == SUPPORTED
    for action, row in rows.items():
        expected = ACTION_TARGETS[action]
        assert (row["target"] == "不带") if not expected else (set(_names(row["target"])) == expected), action


@pytest.mark.parametrize("action", ACTIONS)
def test_the_row_lists_the_model_fields_and_marks_the_required_ones(action):
    row, model = _rows()[action], ACTION_PARAMS[action]
    fields = model.model_fields
    required = {name for name, field in fields.items() if field.is_required()}
    assert not any(fields[name].is_required() for name in NOT_FILLED & set(fields))
    assert not set(row["required"]) & set(row["optional"])
    assert set(row["required"]) | set(row["optional"]) == set(fields) - NOT_FILLED
    assert required <= set(row["required"])
    assert set(row["required"]) - required == ({"content"} if action in CONTENT_REQUIRED else set())


def test_a_row_has_a_required_field_exactly_when_empty_params_are_refused():
    for action, row in _rows().items():
        assert accepted(action, {}) == (not row["required"]), action


@pytest.mark.parametrize("action", ACTIONS)
def test_the_required_fields_alone_are_enough(action):
    assert accepted(action, required_params(action)), action


@pytest.mark.parametrize("action", sorted(CONTENT_REQUIRED))
def test_content_is_required_by_the_entry_though_the_model_leaves_it_open(action):
    assert not accepted(action, {})
    assert accepted(action, {"content": {"text": "理由", "refs": [EVENT]}})


def _literals(annotation: Any) -> set[Any]:
    if get_origin(annotation) is Literal:
        return set(get_args(annotation))
    return set().union(*(_literals(arg) for arg in get_args(annotation)))


@pytest.mark.parametrize("action", ACTIONS)
def test_the_row_writes_down_every_value_a_field_can_take(action):
    row = _rows()[action]
    for name, field in ACTION_PARAMS[action].model_fields.items():
        for value in _literals(field.annotation):
            assert value in row["notes"], (action, name, value)


def test_the_checkpoint_row_names_the_four_explanation_items():
    assert set(CheckpointExplanation.model_fields) <= _rows()["world_confirm_checkpoint_change"]["notes"]


def test_content_takes_text_refs_and_artifacts_not_components_and_not_nothing():
    refs = [f"{OBJ}@3", f"{OBJ}@3#definition", f"{OBJ}@3#definition/ac-1", EVENT]
    for content in ({"text": "x"}, {"refs": refs}, {"artifacts": ["https://example.com/a", "http://example.com/b"]}):
        assert accepted("world_mark_core_battle", {"content": content}), content
    for content in ({}, {"components": [{"id": "a", "type": "plan_item", "text": "x"}]},
                    {"refs": [OBJ]}, {"artifacts": ["ftp://example.com/a"]}):
        assert not accepted("world_mark_core_battle", {"content": content}), content


def test_only_the_actions_that_take_an_outcome_can_be_withdrawn_and_it_needs_the_original_event():
    for action in ACTIONS:
        fields = ACTION_PARAMS[action].model_fields
        assert ("outcome" in fields) == ("supersedes_event_id" in fields), action
        if "outcome" not in fields:
            continue
        base = {**required_params(action), "content": {"text": "撤回"}}
        base.pop("outcome", None)
        withdrawn = {"outcome": "withdrawn", "supersedes_event_id": EVENT_ID}
        assert accepted(action, {**base, **withdrawn}), action
        assert not accepted(action, {**base, "outcome": "withdrawn"}), action
        assert not accepted(action, {**base, "supersedes_event_id": EVENT_ID}), action
        assert not accepted(action, {**base, **withdrawn, "supersedes_event_id": EVENT}), action


def test_the_candidate_and_returns_to_rules_in_the_table_hold():
    candidate = {"blocks": {"definition": {"components": [{"id": "ac-1", "type": "acceptance_criterion", "text": "x"}]}}}
    withdrawn = {"outcome": "withdrawn", "supersedes_event_id": EVENT_ID}
    assert accepted("world_commit_mission", {"payload": candidate})
    assert not accepted("world_commit_mission", {**withdrawn, "payload": candidate})
    assert accepted("world_confirm_long_term_goal", {"outcome": "accepted", "payload": candidate, "returns_to": "strategy"})
    assert not accepted("world_confirm_long_term_goal",
                        {"outcome": "returned", "payload": candidate, "content": {"text": "理由"}})
    assert not accepted("world_confirm_long_term_goal", {**withdrawn, "returns_to": "strategy"})
    assert accepted("world_reconfirm_long_term_goal", {"returns_to": "strategy"})
    assert not accepted("world_confirm_mission", {"outcome": "accepted", "payload": candidate})


def test_the_entry_refuses_acting_on_behalf_of_someone_else():
    behalf = {"principal_id": PERSON, "external_record_id": "r1", "external_confirmed_at": "2026-10-09T15:00:00+08:00"}
    for action in ACTIONS:
        if "on_behalf_of" not in ACTION_PARAMS[action].model_fields:
            continue
        params = {**required_params(action), "on_behalf_of": behalf}
        ACTION_PARAMS[action].model_validate(params)
        assert not accepted(action, params), action


def test_returning_reopening_and_cancelling_state_a_reason_in_content_text():
    withdrawn = {"outcome": "withdrawn", "supersedes_event_id": EVENT_ID}
    assert not accepted("world_confirm_mission", {"outcome": "returned"})
    assert accepted("world_confirm_mission", {"outcome": "returned", "content": {"text": "理由"}})
    assert not accepted("world_cancel", {"content": {"artifacts": ["https://example.com/a"]}})
    assert not accepted("world_reopen", {**withdrawn, "content": {"refs": [EVENT]}})
    assert accepted("world_reopen", {**withdrawn, "content": {"text": "撤回重开", "refs": [EVENT]}})


_EXAMPLE = re.compile(r"<!-- validate: (\w+) -->\s*```json\n(.*?)\n```", re.S)


def test_the_examples_pass_what_prepare_checks_and_show_the_two_named_spellings():
    examples = [(action, json.loads(body)) for action, body in _EXAMPLE.findall(DOC.read_text(encoding="utf-8"))]
    for action, params in examples:
        assert accepted(action, params), action
        if action == "world_commit_mission" and "payload" in params:  # 候选本身也要是登记认的补丁
            check_candidate("Mission", params["payload"])
            for block in params["payload"]["blocks"].values():
                for item in block["components"]:
                    component_model(item["type"]).model_validate(item)
    assert any(action == "world_commit_mission" and "payload" in params for action, params in examples)
    assert any(action.startswith("world_confirm_") and any(
        ref.startswith("event:") for ref in params.get("content", {}).get("refs", [])) for action, params in examples)
    text = DOC.read_text(encoding="utf-8")
    assert "放进 `params.payload`" in text.split("\n## 带候选承诺\n")[1].split("\n## ")[0]
    assert "`params.content.refs` 加 `event:<请求事件 id>`" in text.split("\n## 回应一条请求\n")[1].split("\n## ")[0]


def test_the_skill_points_at_the_params_file():
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "[references/params.md](references/params.md)" in skill and DOC.is_file()
