"""tkos.world/0.2 契约正文与 world 登记（#103 补 0.1 的 UT-01、UT-02）。

期望值逐条抄自契约正文里不由登记生成的部分（第 3.1、3.3、6、7、8.1、8.2 取值、9.3、10、11、14 节的文字），不从登记
本身推导。契约里由登记生成的 13 张表（块清单、组件、payload、事件词表、动作、各状态表与处置）与登记逐字一致，由
test_world_v02_contract_tables 守着；块清单这里另按第 3.2 节抄一遍，它与登记同在锁版里。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "docs/contracts/world-registry-0.2.json"
CONTRACT_PATH = ROOT / "docs/contracts/tkos-world-0.2.md"
SUPPORT_PATH = ROOT / "docs/runtime-world-support-0.2.json"

# 第 3.1 节的类型表，加第 7 节的状态快照（时间记录）。
TYPES = {"Company": "公司", "Strategy": "战略", "ResponsibilityUnit": "责任单元", "LongTermGoal": "长期目标",
         "PeriodGoal": "周期目标", "Mission": "Mission", "Task": "Task", "Activity": "Activity"}


def registry():
    return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


def objects():
    return {item["type"]: item for item in registry()["objects"]}


def test_the_registry_is_canonical_json_naming_the_types_of_the_contract():
    text = REGISTRY_PATH.read_text(encoding="utf-8")
    assert text == json.dumps(json.loads(text), ensure_ascii=False, sort_keys=True, indent=1) + "\n"
    data = registry()
    assert (data["registry_id"], data["revision"], data["protocol_id"], data["contract_version"], data["status"]) == (
        "tkos.world-registry", "0.2.0", "tkos.world", "tkos.world/0.2", "frozen")
    assert [item["type"] for item in data["objects"]] == [*TYPES, "StateSnapshot"]
    assert {t: item["display_name"] for t, item in objects().items() if t in TYPES} == TYPES
    # 有门类型（第 3.1、12 节）；Activity 是正式类型，各类型都不是候选（第 3.1 节）。
    assert {t for t, item in objects().items() if item["gated"]} == {"Strategy", "LongTermGoal", "PeriodGoal", "Mission"}
    assert not any(item["candidate"] for item in data["objects"])
    assert {t for t, item in objects().items() if item["category"] == "business_object"} == set(TYPES)
    assert objects()["StateSnapshot"]["category"] == "time_record"
    assert data["evidence_upload"] is False


# 第 3.3 节：Company、Strategy、LongTermGoal 为 CEO；ResponsibilityUnit、PeriodGoal 为该单元的 DOMAIN_DRI；Mission、Task、
# Activity 由 responsible 属性给出，被指派者须在对象所在域持 OWNER、IC、IC 或 AGENT。
RESPONSIBLE = {
    "Company": {"source": "role", "role": "CEO"},
    "Strategy": {"source": "role", "role": "CEO"},
    "ResponsibilityUnit": {"source": "role", "role": "DOMAIN_DRI"},
    "LongTermGoal": {"source": "role", "role": "CEO"},
    "PeriodGoal": {"source": "role", "role": "DOMAIN_DRI"},
    "Mission": {"source": "attribute", "roles": {"human": "OWNER"}},
    "Task": {"source": "attribute", "roles": {"human": "IC"}},
    "Activity": {"source": "attribute", "roles": {"human": "IC", "agent": "AGENT"}},
}

# 第 3.3 节：title 必填、external_refs 可选；各类型另有的属性；title 与各类型属性是正式属性，external_refs 是活动属性，
# responsible、core_battle 只由事件写。
ATTRIBUTES = {
    "Company": {"title": "formal", "external_refs": "activity"},
    "Strategy": {"title": "formal", "external_refs": "activity"},
    "ResponsibilityUnit": {"title": "formal", "unit_kind": "formal", "external_refs": "activity"},
    "LongTermGoal": {"title": "formal", "scope": "formal", "horizon": "formal", "external_refs": "activity"},
    "PeriodGoal": {"title": "formal", "period": "formal", "external_refs": "activity"},
    "Mission": {"title": "formal", "core_battle": "server", "responsible": "server", "external_refs": "activity"},
    "Task": {"title": "formal", "responsible": "server", "external_refs": "activity"},
    "Activity": {"title": "formal", "responsible": "server", "external_refs": "activity"},
}


def test_who_is_responsible_and_the_attributes_with_their_classes_per_type():
    for object_type, rule in RESPONSIBLE.items():
        assert objects()[object_type]["responsible"] == rule, object_type
    for object_type, expected in ATTRIBUTES.items():
        attributes = {a["id"]: a for a in objects()[object_type]["attributes"]}
        assert {key: a["class"] for key, a in attributes.items()} == expected, object_type
        assert attributes["title"]["required"] is True and attributes["external_refs"]["required"] is False
    assert [v["id"] for v in {a["id"]: a for a in objects()["ResponsibilityUnit"]["attributes"]}["unit_kind"]["values"]] \
        == ["battlefield", "domain"]
    assert [v["id"] for v in {a["id"]: a for a in objects()["LongTermGoal"]["attributes"]}["scope"]["values"]] \
        == ["company", "unit"]
    assert {a["id"]: a["set_by"] for a in objects()["Mission"]["attributes"]
            if a["class"] == "server"} == {"core_battle": "core_battle.marked", "responsible": "assign"}


# 第 3.2 节的块清单：正式块与活动块（Mission 的 Task 全景、Task 的 Activity 全景是活动块）。
BLOCKS = {
    "Company": [("identity", "formal")],
    "Strategy": [("strategy_core", "formal"), ("business_logic", "formal"), ("responsibility_structure", "formal")],
    "ResponsibilityUnit": [("definition", "formal")],
    "LongTermGoal": [("alignment", "formal"), ("target", "formal")],
    "PeriodGoal": [("alignment", "formal"), ("target", "formal")],
    "Mission": [("definition", "formal"), ("mission_plan", "formal"), ("execution_plan", "activity")],
    "Task": [("definition", "formal"), ("task_plan", "formal"), ("plan", "activity")],
    "Activity": [("instruction", "formal")],
}


def test_blocks_carry_their_class_and_formal_blocks_are_definition_kind():
    for object_type, expected in BLOCKS.items():
        blocks = objects()[object_type]["blocks"]
        assert [(b["id"], b["class"]) for b in blocks] == expected, object_type
        # 第 3.2 节：业务对象的正式块是 definition 定义类，活动块是 plan 计划类。
        assert all(b["kind"] == ("definition" if b["class"] == "formal" else "plan") for b in blocks), object_type
    assert [item["id"] for item in registry()["block_classes"]] == ["formal", "activity"]


def test_the_spine_and_the_relation_fields():
    data = registry()
    # 第 6 节：主干 Activity → Task → Mission → 周期目标 → 长期目标 → 责任单元 → Strategy → Company。
    assert data["spine"] == ["Activity", "Task", "Mission", "PeriodGoal", "LongTermGoal", "ResponsibilityUnit",
                             "Strategy", "Company"]
    assert {t: item["spine_parent_field"] for t, item in objects().items() if t in TYPES} == {
        "Company": None, "Strategy": "parent_ref", "ResponsibilityUnit": "architecture_ref",
        "LongTermGoal": "parent_ref", "PeriodGoal": "goal_ref", "Mission": "goal_ref", "Task": "parent_ref",
        "Activity": "parent_ref"}
    fields = {(t, r["field"]): r for t, item in objects().items() for r in item["relation_fields"]}
    # defines：责任单元的 architecture_ref 指到 Strategy 责任结构块里的责任单元条目。
    unit = fields[("ResponsibilityUnit", "architecture_ref")]
    assert (unit["relation"], unit["targets"], unit["target_block"], unit["target_component"]) == (
        "defines", ["Strategy"], "responsibility_structure", "unit_entry")
    # based_on_review：周期目标的 review_ref 指向公司复盘快照，建对象时写。
    review = fields[("PeriodGoal", "review_ref")]
    assert (review["relation"], review["targets"], review["target_payload"], review["written_by"]) == (
        "based_on_review", ["StateSnapshot"], "company_review", "world_create_object")
    # 跨链关系只经 world_relate 写：周期目标的 depends_on 指向周期目标或 Mission，其余同 0.1。
    assert {key: (r["targets"], r["many"]) for key, r in fields.items() if r["written_by"] == "world_relate"} == {
        ("PeriodGoal", "depends_on"): (["PeriodGoal", "Mission"], True),
        ("Mission", "depends_on"): (["Mission"], True),
        ("Mission", "contributes_to"): (["PeriodGoal", "LongTermGoal"], True),
        ("Task", "depends_on"): (["Task"], True)}
    assert {r["id"] for r in data["relations"]} >= {"defines", "based_on_review", "depends_on", "contributes_to"}


# 第 8.1 节的事件字段与三类事件；第 8.2 节的取值；第 11 节可补记的两种。
EVENT_FIELDS = ["event_id", "scope", "kind", "class", "category", "outcome", "disposition", "subject_refs", "principal",
                "on_behalf_of", "external_confirmation", "occurred_at", "recorded_at", "late", "content", "detail",
                "action_id", "supersedes_event_id"]
KINDS_BY_CLASS = {
    "gate": {"commit", "confirm", "reconfirm", "agreement", "review.confirmed"},
    "lifecycle": {"start", "deliver", "accept", "reject", "reopen", "cancel"},
    "record": {"object.created", "object.revised", "state.refreshed", "event.recorded", "assign", "relate",
               "core_battle.marked", "issue.raised", "issue.routed", "issue.owned", "issue.disposed",
               "issue.returned", "delegation.granted", "delegation.revoked"},
}


def test_event_fields_classes_kinds_and_values():
    data = registry()
    assert data["event_fields"] == EVENT_FIELDS
    assert [item["id"] for item in data["event_classes"]] == ["gate", "lifecycle", "record"]
    by_class = {}
    for item in data["event_kinds"]:
        by_class.setdefault(item["class"], set()).add(item["kind"])
    assert by_class == KINDS_BY_CLASS
    values = data["event_attribute_values"]
    assert [v["id"] for v in values["category"]] == ["meeting", "review", "delivery", "acceptance", "other", "correction"]
    assert [v["id"] for v in values["outcome"]] == ["accepted", "returned", "withdrawn"]
    assert len(values["disposition"]) == 6
    assert sorted(data["rules"]["ordering"]["backdated_kinds"]) == ["event.recorded", "state.refreshed"]


def test_actions_the_agent_face_and_the_delegable_families():
    data = registry()
    actions = {item["action"]: item for item in data["actions"]}
    kinds = {item["kind"]: item["class"] for item in data["event_kinds"]}
    # 协议动作即事件类型（第 9.1 节）：每个动作写一种事件，动作的类就是那种事件的类；已实现的就是登记的全部。
    assert all(item["class"] == kinds[item["event_kind"]] for item in actions.values())
    assert set(json.loads(SUPPORT_PATH.read_text(encoding="utf-8"))["actions"]) == set(actions)
    # 第 9.3 节的 Agent 面：读五个、写八个；门事件不在 Agent 面上。
    assert data["agent_face"] == {
        "reads": ["get_object", "get_context", "get_events", "get_state", "list_objects"],
        "writes": sorted(["world_record_event", "world_refresh_state", "world_revise_object", "world_raise_issue",
                          "world_route_issue", "world_return_issue", "world_start", "world_deliver"])}
    assert {name for name, item in actions.items() if item["agent_face"]} == set(data["agent_face"]["writes"])
    assert not any(item["agent_face"] for item in actions.values() if item["class"] == "gate")
    # 第 14 节：动作族是门、指派、生命周期与议题；建对象不在本版；代记写入不带写入声明。
    families = {item["id"]: set(item["actions"]) for item in data["delegation"]["families"]}
    assert list(families) == ["gate", "assign", "lifecycle", "issue"]
    assert families["issue"] == {"world_own_issue", "world_dispose_issue", "world_return_issue"}
    assert families["lifecycle"] == {"world_start", "world_deliver", "world_accept", "world_reject", "world_reopen",
                                     "world_cancel"}
    assert families["assign"] == {"world_assign", "world_assign_strategy_round"}
    assert {name for name, item in actions.items() if item["class"] == "gate"} <= families["gate"]
    assert data["delegation"]["declaration"] is False
    assert not any("world_create_object" in members for members in families.values())


# 第 10 节各状态表的状态名（文字里的叫法）与初始段；Company、ResponsibilityUnit 没有生命周期。
STATES = {
    "Strategy": [("draft", "草稿"), ("agreed", "已达成判断"), ("effective", "已生效")],
    "LongTermGoal": [("draft", "草稿"), ("confirmed", "已确认"), ("terminated", "已终止")],
    "PeriodGoal": [("draft", "草稿"), ("committed", "已承诺"), ("confirmed", "已确认"), ("closed", "已关闭"),
                   ("cancelled", "已取消")],
    "Mission": [("draft", "草稿"), ("committed", "已承诺"), ("established", "已成立"), ("in_progress", "进行中"),
                ("delivered", "已交付"), ("adjusting", "调整中"), ("closed", "已关闭"), ("cancelled", "已取消")],
    "Task": [("unassigned", "未指派"), ("assigned", "已指派"), ("in_progress", "进行中"), ("delivered", "已交付"),
             ("adjusting", "调整中"), ("closed", "已关闭"), ("cancelled", "已取消")],
}
STATES["Activity"] = STATES["Task"]  # 第 10.6 节：与 Task 同一张表


def test_lifecycle_states_and_the_withdrawal_rules():
    data = registry()
    lifecycles = data["lifecycles"]
    assert set(lifecycles) == set(STATES)
    for object_type, states in STATES.items():
        assert [(s["id"], s["display_name"]) for s in lifecycles[object_type]["states"]] == states, object_type
        assert lifecycles[object_type]["initial"] == states[0][0]
    # 第 11 节：只撤推出当前状态的门事件或生命周期事件，由同一动作、同一角色记，以 supersedes_event_id 引用原事件，
    # 状态回到原事件之前；撤回事件本身、再确认、没有推出状态的 Agreement、公司复盘确认、一轮重走中的承诺与确认、
    # 一轮重走写回过之后让内容成为正式的那条确认，都不能撤回。
    withdrawal = data["rules"]["withdrawal"]
    assert withdrawal["classes"] == ["gate", "lifecycle"]
    assert (withdrawal["only"], withdrawal["recorded_by"], withdrawal["references"], withdrawal["outcome"],
            withdrawal["reverts_to"]) == ("event_that_produced_current_state", "same_action_same_role",
                                         "supersedes_event_id", "withdrawn", "state_before_original")
    assert set(withdrawal["never"]) == {"withdrawal", "reconfirm", "agreement_not_producing_state",
                                        "review_confirmed_on_company", "round_events", "formal_confirm_after_write_back"}
    # 第 10 节：表里没有列出的组合一律拒绝，自环不换段也不换推出它的事件，上层不改变下层。
    assert (data["rules"]["unlisted"], data["rules"]["self_loop"], data["rules"]["cascade"]) == (
        "reject", "keeps_stage_and_producer", "none")


def terms_missing_from(text):
    """登记里代码与数据会引用的名字（类型、块、属性及其取值、关系、组件类型、payload 类型、事件 kind 与属性取值、
    动作、各状态表与 Issue 的状态名）都必须在契约正文里作为完整的词出现，正文与登记不能各说各话。"""
    data = registry()
    names = set()
    for item in data["objects"]:
        names.add(item["type"])
        names |= {b["id"] for b in item["blocks"]}
        for a in item["attributes"]:
            names.add(a["id"])
            names |= {v["id"] for v in a["values"] or []}
    names |= {r["id"] for r in data["relations"]} | {r["name"] for r in data["relations"]}
    names |= {c["id"] for c in data["components"]["types"]}
    names |= {p["id"] for p in data["state"]["payload_types"]}
    names |= {k["kind"] for k in data["event_kinds"]}
    names |= {v["id"] for values in data["event_attribute_values"].values() for v in values}
    names |= {a["action"] for a in data["actions"]}
    names |= {s["display_name"] for m in data["lifecycles"].values() for s in m["states"]}
    names |= {s["display_name"] for s in data["issue"]["lifecycle"]["states"]}
    return sorted(name for name in names
                  if not re.search(rf"(?<![A-Za-z0-9_.]){re.escape(name)}(?![A-Za-z0-9_])", text))


# 0.2 正文第 6 节「沿用 0.1 第 6 节，改三处」，第 7 节只写中文名「状态快照」：关系的 id 与名字、类型名 StateSnapshot
# 不在 0.2 正文里，写在它沿用的 0.1 正文里。这一份清单固定下来，别的名字缺了照样失败。
INHERITED_FROM_0_1 = ["StateSnapshot", "advances", "contributes_to", "decomposed_into", "decomposes_to",
                      "decomposes_to / allocates_to", "has", "has / contains", "responsible_for", "serves", "supersedes"]


def test_contract_text_names_everything_the_registry_declares():
    assert terms_missing_from(CONTRACT_PATH.read_text(encoding="utf-8")) == INHERITED_FROM_0_1
    v01 = (ROOT / "docs/contracts/tkos-world-0.1.md").read_text(encoding="utf-8")
    assert [name for name in INHERITED_FROM_0_1
            if not re.search(rf"(?<![A-Za-z0-9_.]){re.escape(name)}(?![A-Za-z0-9_])", v01)] == []
