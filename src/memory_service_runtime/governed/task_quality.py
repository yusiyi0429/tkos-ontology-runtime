"""Read-only findings against current Task content and explicitly chosen review cadence."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from .world_v03_models import component_spec


def repair_fields(task: dict[str, Any]) -> list[dict[str, Any]]:
    fields = []
    for block in task["business"]["blocks"]:
        for item in block["components"]:
            label = component_spec(item["type"])["display_name"]
            target = {"kind": "component", "block_id": block["id"], "component_id": item["id"], "create_type": None}
            fields.append({"key": f"{block['id']}/{item['id']}/text", "label": f"{label} · {item['text'][:60]}",
                           "kind": "text", "value": item["text"], "target": {**target, "attribute": None}})
            if item["type"] == "plan_item":
                for attribute, name in (("start_date", "开始时间"), ("finish_date", "完成时间")):
                    fields.append({"key": f"{block['id']}/{item['id']}/{attribute}", "label": f"{item['text'][:60]} · {name}",
                                   "kind": "date", "value": item["attributes"].get(attribute),
                                   "target": {**target, "attribute": attribute}})
    for block_id, kinds in (("definition", ("outcome", "acceptance_criterion", "scope_boundary", "time_boundary")),
                             ("task_plan", ("schedule", "execution_sequence"))):
        for kind in kinds:
            fields.append({"key": f"new:{block_id}/{kind}", "label": f"新增{component_spec(kind)['display_name']}",
                           "kind": "text", "value": None,
                           "target": {"kind": "component", "block_id": block_id, "component_id": None,
                                      "create_type": kind, "attribute": None}})
    state = task["records"]["latest_state"]
    state_blocks = {block["id"]: block["value"] for block in state["blocks"]} if state else {}
    for block_id, label in (("current_state", "当前进展"), ("blockers", "风险与阻塞"), ("materials", "证据材料")):
        block = state_blocks.get(block_id)
        fields.append({"key": f"state/{block_id}", "label": label,
                       "kind": "links" if block_id == "materials" else "text",
                       "value": (block["artifacts"] if block_id == "materials" else block["text"]) if block else None,
                       "target": {"kind": "state", "block_id": block_id}})
    dependencies = next((item["value"] or [] for item in task["business"].get("relations", []) if item["field"] == "depends_on"), [])
    fields.append({"key": "depends_on", "label": "前置依赖任务", "kind": "dependencies",
                   "value": [ref["ref"] for ref in dependencies], "target": {"kind": "depends_on"}})
    return fields


def inspect_task(task: dict[str, Any], freshness: list[dict[str, Any]], events: list[dict[str, Any]],
                 *, observed_at: datetime, max_age_hours: int | None) -> dict[str, Any]:
    business, records = task["business"], task["records"]
    blocks = {block["id"]: block for block in business["blocks"]}
    findings: list[dict[str, Any]] = []
    responsible = business["attributes"].get("responsible")

    def add(code: str, kind: str, path: str, message: str, action: str, *, refs: list[str] | None = None,
            role: str = "Task DRI") -> None:
        findings.append({"id": f"{code}:{path}", "code": code, "kind": kind, "path": path,
                         "message": message, "suggested_action": action, "evidence_refs": refs or [],
                         "handler": {"role": role, "principal_id": responsible if role == "Task DRI" else None}})

    if not responsible:
        add("missing_responsible", "missing", "responsible", "Task 尚未指派责任人。", "assign_task", role="Mission DRI")
    definitions = blocks["definition"]["components"]
    for component, code, label in (("outcome", "missing_outcome", "工作结果"),
                                    ("acceptance_criterion", "missing_acceptance", "验收标准")):
        if not any(item["type"] == component and item["text"].strip() for item in definitions):
            add(code, "missing", f"definition/{component}", f"尚未填写{label}。", "revise_component")
    has_schedule = any(item["type"] == "schedule" and item["text"].strip() for item in blocks["task_plan"]["components"])
    has_boundary = any(item["type"] == "time_boundary" and item["text"].strip() for item in definitions)
    has_activity_dates = any(item["attributes"].get("start_date") or item["attributes"].get("finish_date")
                             for item in blocks["plan"]["components"])
    if not (has_schedule or has_boundary or has_activity_dates):
        add("missing_schedule", "missing", "task_plan/schedule", "尚未填写任务或活动的时间安排。", "revise_component")
    if business["pending_change"]:
        add("pending_governance", "pending", "definition", "工作结果或验收标准已改写，仍待 Mission DRI 确认。",
            "confirm_task_change", role="Mission DRI")
    if max_age_hours is None:
        add("freshness_policy_unset", "unknown", "policy/max_age_hours", "未设置约定核对周期，不判定数据是否过期。", "set_review_window")

    state = records["latest_state"]
    state_blocks = {block["id"]: block["value"] for block in state["blocks"]} if state else {}

    def has_text(block: dict[str, Any] | None) -> bool:
        return bool(block and (block["text"].strip() or any(item["text"].strip() for item in block["components"])))

    if not any(has_text(state_blocks.get(name)) for name in ("current_state", "progress")):
        add("state_unknown", "unknown", "state", "尚无当前进展记录；不能据此判断没有进展。", "record_progress")
    if not has_text(state_blocks.get("blockers")):
        add("blockers_unknown", "unknown", "state/blockers", "尚未说明是否存在阻塞。", "record_progress")

    active = records["lifecycle"]["status"] not in {"closed", "cancelled"}
    supersedes = {event["event_id"]: event["supersedes_event_id"] for event in events}
    for field in freshness:
        sources = field["sources"]
        if not sources:
            add("source_unknown", "unknown", field["path"], "该内容尚未关联可核对的事实来源。", "link_source")
            continue
        valid = [source for source in sources if not source["corrected_by"] and not source["withdrawn_by"]]
        reconciled = set()
        for source in valid:
            original = supersedes.get(source["event_ref"].removeprefix("event:"))
            while original is not None:
                reconciled.add(f"event:{original}")
                original = supersedes.get(original)
        changed = [source["event_ref"] for source in sources
                   if (source["corrected_by"] or source["withdrawn_by"]) and source["event_ref"] not in reconciled]
        if changed:
            add("source_superseded", "conflict", field["path"], "所依据的来源已被更正或撤回，需要复核当前内容。",
                "reconcile_source", refs=changed)
        if active and field["path"].startswith("state/") and max_age_hours is not None and valid:
            latest = max(datetime.fromisoformat(source["occurred_at"].replace("Z", "+00:00")) for source in valid)
            if (observed_at - latest).total_seconds() > max_age_hours * 3600:
                add("stale_source", "stale", field["path"], "最新事实来源已超过约定核对周期，需要重新核对。",
                    "refresh_evidence", refs=[source["event_ref"] for source in valid])

    cited = {source["event_ref"] for field in freshness for source in field["sources"]}
    if state:
        cited.update(ref["ref"] for ref in state["source_event_refs"])
    unincorporated = [f"event:{event['event_id']}" for event in events
                     if event["action"] == "world_record_event" and not event["corrected_by"] and not event["withdrawn_by"]
                     and f"event:{event['event_id']}" not in cited]
    if unincorporated:
        add("unincorporated_sources", "pending", "sources", "已有来源事件尚未关联到任务字段或当前状态，需要逐项判断归位。",
            "review_conclusions", refs=unincorporated)
    return {"ruleset": "task-quality/0.1", "observed_at": observed_at.isoformat(), "active": active,
            "policy": {"max_age_hours": max_age_hours}, "findings": findings, "fields": repair_fields(task),
            "counts": {kind: sum(item["kind"] == kind for item in findings)
                       for kind in ("missing", "unknown", "stale", "conflict", "pending")},
            "meaning": "时效周期检查执行状态；定义与计划检查缺项、来源更正和新结论。待核对项不等于业务无效或任务完成。"}
