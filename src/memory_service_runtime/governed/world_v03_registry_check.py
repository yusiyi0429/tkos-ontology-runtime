"""tkos.world/0.3 登记自检：登记内部的引用都能对上，登记改错立刻报错。

纯函数，登记以参数传入，不读文件、不连数据库。返回错误描述的列表，空列表即通过。照 0.2 的自检（复制后扩展，0.2 模块不动），
核对 0.2 那几项，另核 0.3 新增的：

- 状态表的守卫是列表（一条转移可带多个守卫），每个都已定义；只差记录者（``by``）的两条转移算重复——「A 或 B 都能记」
  要写成一个合成的记录者类别，否则引擎不记事件按哪一行准入，撤回会交给没记它的人（契约 0.3 第 1.5 节）。
- 块的类别已登记（0.3 加了 ``dri_maintained`` DRI 维护块）；一轮的候选能带的块类别（``candidate_block_classes``）已登记。
- 修订守卫（``revision_guards``）与待确认的改动（``pending_changes``）：对象、块、组件对得上，守卫已定义，确认动作存在且以该类型为目标。
- 每个定义了的守卫都用在某处（状态表、修订守卫或待确认的改动）。
- 动作的 ``delegable`` 与委托族两边一致：列在某一族里的动作 ``delegable`` 就是那一族，没列的是 null。
- 结构化字段（#172）：属性的取值种类是运行时实现了的；修订守卫的触发条件 ``attribute:<属性>`` 里的属性已在该组件类型
  登记；指向组件 id 的属性（``component_id``、``component_ids``）写明指向哪里——同一块里的别的组件，或快照主体的某个块
  里的某类组件（这类组件只放在快照里）；``evidence_required`` 是真假值。
"""
from __future__ import annotations

from typing import Any

# 属性的取值种类（world_v03_models 逐个实现，测试核对两边一致）
VALUE_KINDS = frozenset({"text", "enum", "month", "boolean", "principal", "external_refs", "progress_entries", "date",
                         "component_id", "component_ids"})


def _lifecycle_errors(name: str, spec: dict[str, Any], actions: dict[str, Any], defined: dict[str, set[str]]) -> list[str]:
    errors = []
    ids = {item["id"] for item in spec["states"]}
    for state in [spec["initial"], *spec["terminal"]]:
        if state not in ids:
            errors.append(f"{name}: state {state} is not declared")
    seen = set()
    for item in spec["transitions"]:
        key = (item["action"], item["from"], item["outcome"], tuple(sorted(item["guards"])), item["disposition"])
        if key in seen:
            errors.append(f"{name}: duplicate transition {key} (rows that differ only in by need a composite recorder)")
        seen.add(key)
        action = actions.get(item["action"])
        if action is None:
            errors.append(f"{name}: transition on unknown action {item['action']}")
        else:
            if name != "Issue" and item["via"] is None and name not in action["target_types"]:
                errors.append(f"{name}: {item['action']} does not target {name}")
            if item["outcome"] is not None and item["outcome"] not in action["outcomes"]:
                errors.append(f"{name}: outcome {item['outcome']} is not allowed for {item['action']}")
        for state in (item["from"], item["to"]):
            if state not in ids:
                errors.append(f"{name}: {item['action']} uses undeclared state {state}")
        if item["from"] in spec["terminal"] and item["to"] != item["from"] and item["action"] != "world_reopen":
            errors.append(f"{name}: {item['action']} leaves terminal state {item['from']}")
        if item["by"] is not None and item["by"] not in defined["recorders"]:
            errors.append(f"{name}: {item['action']} by {item['by']} is not defined")
        if item["disposition"] is not None and item["disposition"] not in defined["dispositions"]:
            errors.append(f"{name}: {item['action']} disposition {item['disposition']} is not defined")
        if len(set(item["guards"])) != len(item["guards"]):
            errors.append(f"{name}: {item['action']} repeats a guard")
        for guard in item["guards"]:
            if guard not in defined["guards"]:
                errors.append(f"{name}: {item['action']} guard {guard} is not defined")
    reachable, frontier = {spec["initial"]}, [spec["initial"]]
    while frontier:
        state = frontier.pop()
        for item in spec["transitions"]:
            if item["from"] == state and item["to"] not in reachable:
                reachable.add(item["to"])
                frontier.append(item["to"])
    for state in sorted(ids - reachable):
        errors.append(f"{name}: state {state} is unreachable")
    return errors


def _blocks(registry: dict[str, Any], object_type: str) -> dict[str, Any]:
    for item in registry["objects"]:
        if item["type"] == object_type:
            return {block["id"]: block for block in item["blocks"]}
    return {}


def _structured_field_errors(registry: dict[str, Any]) -> list[str]:
    errors = []
    components = {item["id"]: item for item in registry["components"]["types"]}
    object_blocks = {(item["type"], block["id"]): block for item in registry["objects"] for block in item["blocks"]}
    in_objects = {component for block in object_blocks.values() for component in block["components"]}
    payload_subjects = {component: payload["subjects"] for payload in registry["state"]["payload_types"]
                        for block in payload["blocks"] for component in block["components"]}
    # 状态快照的外壳字段由快照模型单独实现（契约第 7 节），不在这里核
    owners = [(item["type"], item["attributes"]) for item in registry["objects"] if item["category"] != "time_record"] + [
        (f"component {item['id']}", item["attributes"]) for item in components.values()]
    for owner, attributes in owners:
        for attribute in attributes:
            where = f"{owner}.{attribute['id']}"
            if attribute["value"] not in VALUE_KINDS:
                errors.append(f"{where}: value kind {attribute['value']} is not implemented")
            target = attribute.get("target")
            if attribute["value"] not in {"component_id", "component_ids"}:
                if target is not None:
                    errors.append(f"{where}: only an attribute naming component ids has a target")
                continue
            if not owner.startswith("component ") or target is None:
                errors.append(f"{where}: an attribute naming component ids belongs to a component type and names its target")
                continue
            component = owner.removeprefix("component ")
            if target.get("within") == "same_block":
                if target.get("type") not in components:
                    errors.append(f"{where}: target type {target.get('type')} is not registered")
            elif target.get("within") == "subject":
                if component in in_objects or component not in payload_subjects:
                    errors.append(f"{where}: a subject target is for components that only snapshots carry")
                subjects = payload_subjects.get(component, [])
                if not any(target.get("type") in object_blocks.get((subject, target.get("block")), {}).get("components", [])
                           for subject in subjects):
                    errors.append(f"{where}: no subject of its snapshot has a {target.get('block')} block allowing "
                                  f"{target.get('type')}")
            else:
                errors.append(f"{where}: target within {target.get('within')} is neither same_block nor subject")
    for item in components.values():
        if not isinstance(item.get("evidence_required", False), bool):
            errors.append(f"component {item['id']}: evidence_required is true or false")
    for item in registry["revision_guards"]:
        names = {attribute["id"] for attribute in components.get(item["component"], {}).get("attributes", [])}
        for trigger in item["triggers"]:
            if trigger != "removed" and not (trigger.startswith("attribute:") and trigger.removeprefix("attribute:") in names):
                errors.append(f"revision guard {item['guard']}: trigger {trigger} names no attribute of {item['component']}")
    return errors


def check(registry: dict[str, Any]) -> list[str]:
    errors = []
    actions = {item["action"]: item for item in registry["actions"]}
    kinds = {item["kind"]: item for item in registry["event_kinds"]}
    types = {item["type"]: item for item in registry["objects"]}
    payloads = {item["id"]: item for item in registry["state"]["payload_types"]}
    component_types = {item["id"] for item in registry["components"]["types"]}
    block_classes = {item["id"] for item in registry["block_classes"]}
    defined = {"recorders": {item["id"] for item in registry["recorders"]},
               "guards": {item["id"] for item in registry["guards"]},
               "dispositions": {item["id"] for item in registry["issue"]["dispositions"]}}

    for action in registry["actions"]:
        kind = kinds.get(action["event_kind"])
        if kind is None:
            errors.append(f"action {action['action']}: event kind {action['event_kind']} is not in the vocabulary")
        else:
            if kind["class"] != action["class"]:
                errors.append(f"action {action['action']}: class {action['class']} differs from its event kind")
            for outcome in set(action["outcomes"]) - set(kind["outcomes"]):
                errors.append(f"action {action['action']}: outcome {outcome} is not allowed for {kind['kind']}")
        for target in action["target_types"]:
            if target not in types:
                errors.append(f"action {action['action']}: target type {target} is not registered")
    for kind in sorted(set(kinds) - {item["event_kind"] for item in registry["actions"]}):
        errors.append(f"event kind {kind} is produced by no action")

    allowed = set()
    for owner, blocks in ([(item["type"], item["blocks"]) for item in registry["objects"]]
                          + [(item["id"], item["blocks"]) for item in registry["state"]["payload_types"]]):
        for block in blocks:
            for component in block["components"]:
                allowed.add(component)
                if component not in component_types:
                    errors.append(f"{owner}.{block['id']}: component type {component} is not registered")
    for item in registry["objects"]:
        for block in item["blocks"]:
            if block["class"] not in block_classes:
                errors.append(f"{item['type']}.{block['id']}: block class {block['class']} is not registered")
    for component in sorted(component_types - allowed):
        errors.append(f"component type {component} is allowed in no block")
    roles = {item["id"] for item in registry["components"]["context_roles"]}
    in_objects = {component for item in registry["objects"] for block in item["blocks"] for component in block["components"]}
    for item in registry["components"]["types"]:
        role = item.get("context_role")
        if role is not None and role not in roles:
            errors.append(f"component type {item['id']}: context role {role} is not registered")
        if role is not None and item["id"] not in in_objects:
            errors.append(f"component type {item['id']}: has context role {role} but no object block allows it")
    for item in registry["objects"]:
        payload = item["state_payload"]
        if payload is not None and item["type"] not in payloads.get(payload, {}).get("subjects", []):
            errors.append(f"{item['type']}: payload {payload} does not list it as a subject")
        for field in item["relation_fields"]:
            for target in field["targets"]:
                if target not in types:
                    errors.append(f"{item['type']}.{field['field']}: target type {target} is not registered")
            if field["written_by"] not in actions:
                errors.append(f"{item['type']}.{field['field']}: written by unknown action {field['written_by']}")
    for payload in payloads.values():
        for subject in payload["subjects"]:
            if types.get(subject, {}).get("state_payload") != payload["id"]:
                errors.append(f"payload {payload['id']}: subject {subject} does not use it")

    used_guards = set()
    for name, spec in registry["lifecycles"].items():
        if name not in types:
            errors.append(f"lifecycle {name}: type is not registered")
        errors += _lifecycle_errors(name, spec, actions, defined)
        used_guards |= {guard for item in spec["transitions"] for guard in item["guards"]}
        states = {item["id"] for item in spec["states"]}
        if spec["formal_on"] is not None and spec["formal_on"] not in states:
            errors.append(f"{name}: formal_on {spec['formal_on']} is not declared")
        rounds = spec["rounds"] or {}
        for state in rounds.get("allowed_in", []) + rounds.get("voided_in", []):
            if state not in states:
                errors.append(f"{name}: round state {state} is not declared")
        for key in ("opened_by", "agreed_by", "closed_by", "candidate_carried_by"):
            if rounds.get(key) is not None and rounds[key] not in actions:
                errors.append(f"{name}: round {key} names unknown action {rounds[key]}")
        for block_class in rounds.get("candidate_block_classes", []):
            if block_class not in block_classes:
                errors.append(f"{name}: round candidate block class {block_class} is not registered")
        if rounds and not rounds.get("candidate_block_classes"):
            errors.append(f"{name}: round names no candidate block classes")
    for item in registry["objects"]:
        spec = registry["lifecycles"].get(item["type"])
        if item["gated"] and (spec is None or spec["formal_on"] is None or spec["rounds"] is None):
            errors.append(f"{item['type']}: gated type needs a lifecycle with formal_on and rounds")

    issue = registry["issue"]["lifecycle"]
    errors += _lifecycle_errors("Issue", issue, actions, defined)
    used_guards |= {guard for item in issue["transitions"] for guard in item["guards"]}
    issue_states = {item["id"] for item in issue["states"]}
    for disposition in registry["issue"]["dispositions"]:
        if disposition["to"] not in issue_states:
            errors.append(f"disposition {disposition['id']}: state {disposition['to']} is not declared")
        if not any(item["disposition"] == disposition["id"] and item["to"] == disposition["to"]
                   for item in issue["transitions"]):
            errors.append(f"disposition {disposition['id']}: no transition records it")

    for item in registry["revision_guards"]:
        where = f"revision guard {item['guard']} on {item['object']}.{item['block']}"
        block = _blocks(registry, item["object"]).get(item["block"])
        if block is None:
            errors.append(f"{where}: block is not registered")
        elif item["component"] not in block["components"]:
            errors.append(f"{where}: block does not allow {item['component']}")
        for guard in (item["guard"], item["after"]):
            if guard not in defined["guards"]:
                errors.append(f"{where}: guard {guard} is not defined")
            used_guards.add(guard)
    for item in registry["pending_changes"]:
        where = f"pending change {item['id']} on {item['object']}.{item['block']}"
        block = _blocks(registry, item["object"]).get(item["block"])
        if block is None:
            errors.append(f"{where}: block is not registered")
        else:
            for component in item["components"]:
                if component not in block["components"]:
                    errors.append(f"{where}: block does not allow {component}")
        if item["after"] not in defined["guards"]:
            errors.append(f"{where}: guard {item['after']} is not defined")
        used_guards.add(item["after"])
        action = actions.get(item["confirmed_by"])
        if action is None or item["object"] not in action["target_types"]:
            errors.append(f"{where}: confirmed by {item['confirmed_by']}, which does not target {item['object']}")
    for guard in sorted(defined["guards"] - used_guards):
        errors.append(f"guard {guard} is used nowhere")
    errors += _structured_field_errors(registry)

    listed: dict[str, list[str]] = {}
    for family in registry["delegation"]["families"]:
        for name in family["actions"]:
            listed.setdefault(name, []).append(family["id"])
            if name not in actions:
                errors.append(f"delegation family {family['id']}: unknown action {name}")
    for action in registry["actions"]:
        families = listed.get(action["action"], [])
        if len(families) > 1:
            errors.append(f"action {action['action']}: listed in more than one delegation family {families}")
        expected = families[0] if families else None
        if action["delegable"] != expected:
            errors.append(f"action {action['action']}: delegable {action['delegable']} but delegation families say {expected}")
    for name in registry["agent_face"]["writes"]:
        if name not in actions:
            errors.append(f"agent face: unknown action {name}")
    return errors
