"""#172：结构化字段（契约 0.3 第 4 节，#129 第 5 条；不连数据库）。

登记里新加的属性与组件类型、三种新取值（日期、一个组件 id、一组组件 id）的校验、登记自检的新核对。写入与读回在真实库上
测（tests/test_world_v03_structured_db.py）。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from memory_service_runtime.governed import world_v03_models as models
from memory_service_runtime.governed import world_v03_registry_check as registry_check

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = json.loads((ROOT / "docs/contracts/world-registry-0.3.json").read_text(encoding="utf-8"))
REGISTRY_02 = json.loads((ROOT / "docs/contracts/world-registry-0.2.json").read_text(encoding="utf-8"))
TYPES = {item["id"]: item for item in REGISTRY["components"]["types"]}
# 组件类型 -> 0.3 新加的属性 -> 取值种类
ADDED = {
    "plan_item": {"start_date": "date", "finish_date": "date", "depends_on": "component_ids", "handoff": "text",
                  "type_label": "text"},
    "governance_point": {"judge": "principal", "on_pass": "text", "on_fail": "text"},
    "milestone": {"target_date": "date", "window_start": "date"},
    "constraint_dependency": {"committed_by": "principal", "commitment": "text", "commitment_scope": "text",
                              "commitment_due": "text"},
    "business_input": {"authority": "text", "priority": "text"},
    "autonomy_boundary": {},
    "milestone_status": {"milestone": "component_id", "achieved": "boolean"},
}


def _blocks(owner: str) -> dict[str, list[str]]:
    found = next(item for item in REGISTRY["objects"] + REGISTRY["state"]["payload_types"]
                 if owner in (item.get("type"), item.get("id")))
    return {block["id"]: block["components"] for block in found["blocks"]}


def test_the_registry_adds_the_structured_fields_and_only_the_milestone_status_requires_anything():
    before = {item["id"]: {attribute["id"] for attribute in item["attributes"]}
              for item in REGISTRY_02["components"]["types"]}
    assert set(TYPES) - set(before) == {"business_input", "autonomy_boundary", "milestone_status"}
    for type_id, kinds in ADDED.items():
        added = {attribute["id"]: attribute for attribute in TYPES[type_id]["attributes"]
                 if attribute["id"] not in before.get(type_id, set())}
        assert {key: attribute["value"] for key, attribute in added.items()} == kinds
        assert all(attribute["required"] is (type_id == "milestone_status") for attribute in added.values())
    assert [item["id"] for item in TYPES.values() if item.get("evidence_required")] == ["milestone_status"]
    assert TYPES["autonomy_boundary"]["context_role"] == "constraint"
    assert {"business_input", "autonomy_boundary"} <= set(_blocks("Activity")["instruction"])
    assert _blocks("execution_state")["milestones"] == ["milestone_status"]


def test_every_component_attribute_of_0_2_is_kept_unchanged():
    """0.3 的组件是 0.2 的超集：0.2 已有的属性一条不改，0.2 写下的修订照样合法（契约 0.3 第 1.4 节）。"""
    for item in REGISTRY_02["components"]["types"]:
        assert item["attributes"] == TYPES[item["id"]]["attributes"][:len(item["attributes"])], item["id"]


def test_every_value_kind_the_registry_check_allows_is_implemented_by_the_models():
    for kind in registry_check.VALUE_KINDS:
        assert models._value_type({"value": kind, "values": [{"id": "only"}]}) is not None


def _plan_item(**attributes):
    return models.component_model("plan_item").model_validate(
        {"type": "plan_item", "text": "合成条目", "attributes": attributes}).attributes


def test_dates_are_calendar_dates_written_as_yyyy_mm_dd():
    assert _plan_item(start_date="2041-01-05", finish_date="2041-02-28").finish_date == "2041-02-28"
    for wrong in ("2041-02-30", "2041/01/05", "2041-1-5", "2041-01-05T09:00:00Z", ""):
        with pytest.raises(ValueError):
            _plan_item(start_date=wrong)


def test_a_list_of_component_ids_names_at_least_one_each_once():
    assert _plan_item(depends_on=["a1", "a2"]).depends_on == ["a1", "a2"]
    for wrong in ([], ["a1", "a1"], "a1", ["bad id"]):
        with pytest.raises(ValueError):
            _plan_item(depends_on=wrong)


def test_a_milestone_status_names_its_milestone_and_whether_it_holds():
    status = models.component_model("milestone_status")
    assert status.model_validate({"type": "milestone_status",
                                  "attributes": {"milestone": "ms-1", "achieved": False}}).attributes.achieved is False
    for wrong in ({"achieved": True}, {"milestone": "ms-1"}, {"milestone": "ms-1", "achieved": "yes"}):
        with pytest.raises(ValueError):
            status.model_validate({"type": "milestone_status", "attributes": wrong})


def _broken(change) -> list[str]:
    registry = copy.deepcopy(REGISTRY)
    change(registry)
    return registry_check.check(registry)


def _type(registry, type_id):
    return next(item for item in registry["components"]["types"] if item["id"] == type_id)


def test_the_registry_check_holds_today():
    assert registry_check.check(REGISTRY) == []


def test_a_revision_guard_trigger_must_name_an_attribute_of_its_component_type():
    assert REGISTRY["revision_guards"][0]["triggers"] == ["removed", "attribute:judge"]

    def renamed(registry):
        registry["revision_guards"][0]["triggers"] = ["removed", "attribute:judges"]
    assert _broken(renamed) == [
        "revision guard checkpoint_change_confirmed: trigger attribute:judges names no attribute of governance_point"]


def test_an_attribute_naming_component_ids_states_a_target_the_registry_can_resolve():
    def untargeted(registry):
        del _type(registry, "plan_item")["attributes"][-3]["target"]
    assert any("names its target" in error for error in _broken(untargeted))

    def nowhere(registry):
        _type(registry, "milestone_status")["attributes"][0]["target"]["block"] = "no_such_block"
    assert any("no subject of its snapshot" in error for error in _broken(nowhere))

    def subject_on_an_object(registry):
        _type(registry, "plan_item")["attributes"][-3]["target"] = {"within": "subject", "block": "mission_plan",
                                                                   "type": "milestone"}
    assert any("only snapshots carry" in error for error in _broken(subject_on_an_object))

    def stray(registry):
        _type(registry, "milestone")["attributes"][0]["target"] = {"within": "same_block", "type": "milestone"}
    assert any("only an attribute naming component ids has a target" in error for error in _broken(stray))


def test_an_attribute_value_kind_must_be_one_the_runtime_implements():
    def unknown(registry):
        _type(registry, "milestone")["attributes"][0]["value"] = "datetime_range"
    assert _broken(unknown) == ["component milestone.target_date: value kind datetime_range is not implemented"]
