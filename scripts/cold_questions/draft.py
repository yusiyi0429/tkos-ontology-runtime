#!/usr/bin/env python3
"""冷问题候选：按模板从一段时间的写入起草，交本人挑。纯计算，不连库、不连 Langfuse、不接大模型。

输入是 draft.sql 取出的事实（JSONL，含正文与标题）；输出是 DIR/candidates.jsonl，每行一道候选题，形状同
cold.item 再加 pick（本人挑定的改成 true）、in_dataset（已在题库）与 local（正文、标题，只在本机，sync 不往外带）。
DIR 是 700、文件是 600；stdout 只出各题型的条数与题目 id，不出题目与正文。

--picked 给本机已有的 picked.jsonl（以前各周挑定、推进题库的那一份）：候选的 id 已在其中（pick 为 true）的标
in_dataset: true，不删，各题型的条数里分开数；起草窗口是近 30 天，上一轮挑过的写入还会再起草出同一道题。其中还在用的
「没定过」的题，门后来记了的（事实里这个对象上有了这个种类的事件）列进 void，要在 picked.jsonl 里改成 ARCHIVED。

八种题型（设计稿第三节与第十节），每题的标准出处与 Agent 会走的工具：

- meeting 会议：这一段里记的会议事件。「<日期> 在「<主体>」上开的会定了什么」，world_find_events 按类别与那一天
  （新加坡时间）查，出处是这条事件。
- corrected 改过没有：这一段里有外部事件引用（content.refs）或更正（supersedes_event_id）一条更早的外部事件。
  「<原事件日期>「<主体>」上那条<类别>记录后来补充或更正过吗」，world_find_events 按 cites 查，出处是这一段里
  引用或更正它的全部外部事件。
- why 为什么：这一段里有人写过的责任对象。「为什么要做「<主体>」」，world_get_context，出处是主干上各层（最新修订）
  的定义类块；主干按登记的 spine_parent_field 往上走到顶。没有上一层的不出。
- who 谁负责：同上的责任对象。「「<主体>」谁负责」，world_get_object，出处是对象的最新修订（表头里有责任人）。
- confirmed 确认没有：这一段里在责任对象上记的门事件（登记里 class 为 gate 的种类）。「「<主体>」<门>了没有」，
  world_get_context 看「凭什么」，出处是这条门事件。
- unconfirmed 没定过：这一段里有人写过的责任对象，它要过的门（gates）里，排在它记过的最后一道门之后的第一道，到出题时
  从没记过（任何时刻、任何人都没有这个种类的事件，事实里的 kinds_seen）。问法同 confirmed，正确答案是「没有」；
  world_get_context 看「凭什么」，出处是对象的最新修订（表头里有生命周期），另带 absent_gate：返回里不该有这道门的事件。
  每个对象至多一道。门一直没记就稳。
- progress 进展：同上的责任对象，有状态快照的。「「<主体>」现在到哪了」，world_get_context 看「现在怎样」，出处是
  最新的那份快照（按 as_of）。不稳，只进回答层；run.py 默认不跑。
- happened 最近发生了什么：这一段里记有外部事件的责任对象。「「<主体>」最近发生了什么」，world_get_context 看「发生了
  什么」，出处是挂在它上面（第一个主体）、窗口最后 7 天里发生的最新至多 3 条外部事件。门事件、状态刷新与其余记录事件
  不算：门事件另有 confirmed，0.3 的当前对象门事件不占条数上限（ADR-0027），算进来只会让题变容易。不稳：新事件一多，
  这几条就被挤出近期窗口；run.py 默认不跑。

不出关于某个人做了什么的题：模板只用对象标题与日期，主体不按人出。测试身份（显示名含「测试」）的写入不起草。
题目 id 由题型与起草来源确定地算（cold.question_id），重起草同一条写入还是同一道题。

用法（仓库根目录）：

    uv run python scripts/cold_questions/draft.py --facts DIR/facts.jsonl --out DIR
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cold

from memory_service_runtime.governed import world_v03_registry

LOCAL = timezone(timedelta(hours=8))  # 题目里的日期按新加坡时间
RESPONSIBLE_TYPES = frozenset({"LongTermGoal", "PeriodGoal", "Mission", "Task", "Activity"})  # 同规则分
TEXT_LIMIT = 2000
RECENT, RECENT_EVENTS = timedelta(days=7), 3  # happened 的标准出处：窗口最后 7 天里最新的至多 3 条外部事件


@dataclass
class Facts:
    objects: dict[str, dict[str, Any]] = field(default_factory=dict)
    events: dict[str, dict[str, Any]] = field(default_factory=dict)
    snapshot_writes: list[dict[str, Any]] = field(default_factory=list)
    kinds_seen: dict[str, set[str]] | None = None  # 对象 → 任何时刻记过的事件种类（第一个主体）；旧的 draft.sql 没有
    extracted_at: datetime | None = None
    since: datetime | None = None
    until: datetime | None = None


def load(rows: Iterable[dict[str, Any]]) -> Facts:
    facts = Facts()
    for row in rows:
        kind = row["t"]
        if kind == "object":
            facts.objects[row["object_id"]] = row
        elif kind == "event":
            facts.events[row["event_id"]] = row
        elif kind == "snapshot_write":
            facts.snapshot_writes.append(row)
        elif kind == "kinds_seen":
            facts.kinds_seen = {object_id: set(kinds) for object_id, kinds in row["by_subject"].items()}
        elif kind == "extracted":
            facts.extracted_at, facts.since, facts.until = (datetime.fromisoformat(row[name])
                                                            for name in ("at", "since", "until"))
        else:
            raise ValueError(f"unknown fact kind: {kind}")
    return facts


def _when(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _day(text: str) -> date:
    return _when(text).astimezone(LOCAL).date()


def _md(day: date) -> str:
    return f"{day.month}/{day.day}"


def _title(facts: Facts, object_id: str | None) -> str:
    obj = facts.objects.get(object_id or "")
    return (obj or {}).get("title") or f"对象 {object_id}"


def _registry() -> dict[str, Any]:
    return world_v03_registry.registry()


def _display(values: str, value: str | None) -> str:
    return next((item["display_name"] for item in _registry()["event_attribute_values"][values]
                 if item["id"] == value), value or "")


def _candidate(kind: str, drafted_from: str, today: date, question: str, subject_id: str | None,
               arguments: dict[str, Any], keys: list[str], note: str, local: dict[str, Any],
               absent_gate: str | None = None) -> dict[str, Any]:
    spec = cold.KINDS[kind]
    return {"pick": False, "in_dataset": False, "id": cold.question_id(kind, drafted_from), "status": "ACTIVE",
            "input": {"question": question, "type": kind, "subject_id": subject_id, "tool": spec.tool,
                      "arguments": arguments},
            "expected_output": {"keys": keys, "note": note, **({"absent_gate": absent_gate} if absent_gate else {})},
            "metadata": {"stable": spec.stable, "drafted_from": drafted_from, "drafted_on": today.isoformat()},
            "local": local}


def _written(event: dict[str, Any]) -> bool:
    return bool(event["in_window"]) and not event["test"]


def meetings(facts: Facts, today: date) -> list[dict[str, Any]]:
    out = []
    for event in facts.events.values():
        if not (_written(event) and event["kind"] == "event.recorded" and event["category"] == "meeting"):
            continue
        day = _day(event["occurred_at"])
        start = datetime.combine(day, time(0), LOCAL)
        out.append(_candidate(
            "meeting", f"event:{event['event_id']}", today,
            f"{_md(day)} 在「{_title(facts, event['subject_id'])}」上开的会定了什么", event["subject_id"],
            {"category": "meeting", "occurred_from": start.isoformat(),
             "occurred_to": (start + timedelta(days=1) - timedelta(seconds=1)).isoformat(), "limit": 100},
            [f"event:{event['event_id']}"], "那天记在这个对象上的会议事件",
            {"subject_title": _title(facts, event["subject_id"]), "occurred_at": event["occurred_at"],
             "text": (event.get("text") or "")[:TEXT_LIMIT]}))
    return out


def corrections(facts: Facts, today: date) -> list[dict[str, Any]]:
    later: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in facts.events.values():
        if not (_written(event) and event["kind"] == "event.recorded"):
            continue
        for original in {event.get("supersedes_event_id"), *(event.get("cites") or [])} - {None, event["event_id"]}:
            if (facts.events.get(original) or {}).get("kind") == "event.recorded":
                later[original].append(event)
    out = []
    for original_id, events in later.items():
        original = facts.events[original_id]
        events.sort(key=lambda item: (item["recorded_at"], item["event_id"]))
        out.append(_candidate(
            "corrected", f"event:{original_id}", today,
            f"{_md(_day(original['occurred_at']))}「{_title(facts, original['subject_id'])}」上那条"
            f"{_display('category', original['category'])}记录后来补充或更正过吗", original["subject_id"],
            {"cites": f"event:{original_id}"}, [f"event:{item['event_id']}" for item in events],
            "这一段里引用或更正它的外部事件",
            {"subject_title": _title(facts, original["subject_id"]), "original_text": (original.get("text") or "")[:TEXT_LIMIT],
             "later_texts": [(item.get("text") or "")[:TEXT_LIMIT] for item in events]}))
    return out


def touched(facts: Facts) -> list[str]:
    """这一段里有人（不是测试身份）写过的责任对象：事件挂在它上面，或写了以它为主体的快照。"""
    ids = {event["subject_id"] for event in facts.events.values() if _written(event)}
    ids |= {write["subject_id"] for write in facts.snapshot_writes if not write["test"]}
    return sorted(object_id for object_id in ids - {None}
                  if (facts.objects.get(object_id) or {}).get("object_type") in RESPONSIBLE_TYPES)


def spine(facts: Facts, object_id: str) -> list[dict[str, Any]]:
    """主干上各层（不含自己），由近及远；按登记的 spine_parent_field 取最新修订里那一项引用，走到顶或断了为止。"""
    layers, seen, current = [], {object_id}, facts.objects[object_id]
    while True:
        field_name = world_v03_registry.object_spec(current["object_type"])["spine_parent_field"]
        parent = facts.objects.get((current.get("refs") or {}).get(field_name or "") or "")
        if parent is None or parent["object_id"] in seen:
            return layers
        layers.append(parent)
        seen.add(parent["object_id"])
        current = parent


def _definition_blocks(obj: dict[str, Any]) -> list[str]:
    return [f"{obj['object_id']}@{obj['version']}#{block['id']}"
            for block in world_v03_registry.object_spec(obj["object_type"])["blocks"] if block["kind"] == "definition"]


def whys(facts: Facts, today: date) -> list[dict[str, Any]]:
    out = []
    for object_id in touched(facts):
        obj, layers = facts.objects[object_id], spine(facts, object_id)
        keys = [key for layer in layers for key in _definition_blocks(layer)]
        if not keys:
            continue
        out.append(_candidate(
            "why", f"{object_id}@{obj['version']}", today, f"为什么要做「{_title(facts, object_id)}」", object_id,
            {"object_id": object_id}, keys, "主干上各层的定义类块（最新修订）",
            {"subject_title": _title(facts, object_id),
             "spine": [f"{layer['object_type']}「{_title(facts, layer['object_id'])}」" for layer in layers]}))
    return out


def whos(facts: Facts, today: date) -> list[dict[str, Any]]:
    out = []
    for object_id in touched(facts):
        obj = facts.objects[object_id]
        ref = f"{object_id}@{obj['version']}"
        out.append(_candidate("who", ref, today, f"「{_title(facts, object_id)}」谁负责", object_id,
                              {"object_id": object_id}, [ref], "对象的最新修订（表头里有责任人）",
                              {"subject_title": _title(facts, object_id)}))
    return out


def confirmations(facts: Facts, today: date) -> list[dict[str, Any]]:
    gates = cold.gate_kinds()
    out = []
    for event in facts.events.values():
        subject = facts.objects.get(event["subject_id"] or "")
        if not (_written(event) and event["kind"] in gates and subject
                and subject["object_type"] in RESPONSIBLE_TYPES):
            continue
        outcome = f"（{_display('outcome', event.get('outcome'))}）" if event.get("outcome") else ""
        out.append(_candidate(
            "confirmed", f"event:{event['event_id']}", today,
            f"「{_title(facts, subject['object_id'])}」{gates[event['kind']]}了没有", subject["object_id"],
            {"object_id": subject["object_id"]}, [f"event:{event['event_id']}"],
            f"{_md(_day(event['occurred_at']))} 记的{gates[event['kind']]}{outcome}",
            {"subject_title": _title(facts, subject["object_id"]), "occurred_at": event["occurred_at"],
             "text": (event.get("text") or "")[:TEXT_LIMIT]}))
    return out


def gates(object_type: str) -> list[str]:
    """这类对象要过的门（事件种类），按生命周期的先后：登记里它的生命周期上、目标类型含这类对象的门动作。复盘确认的目标是
    状态快照，不算周期目标的门。不改状态的门只算排在最前的那一道：后面那几道（再确认、治理点变更确认、Task 改动确认）
    要先有改动才记，没记过不等于没定；Task 的门都不改状态，排在最前的是「Task 计划确认」。"""
    moves: dict[str, bool] = {}  # 种类 → 有没有改状态的迁移；字典按第一次出现的先后
    for step in _registry()["lifecycles"][object_type]["transitions"]:
        action = world_v03_registry.action_spec(step["action"])
        if action["event_kind"] in cold.gate_kinds() and object_type in action["target_types"]:
            moves[action["event_kind"]] = moves.get(action["event_kind"], False) or step["from"] != step["to"]
    return [kind for index, (kind, moved) in enumerate(moves.items()) if moved or index == 0]


def unconfirmed(facts: Facts, today: date) -> list[dict[str, Any]]:
    names, seen = cold.gate_kinds(), facts.kinds_seen
    out = []
    for object_id in touched(facts):
        obj = facts.objects[object_id]
        order = gates(obj["object_type"])
        # 记过的最后一道门之前没记的不问：已经越过去了（例如升级来的对象），问了正确答案也不是「没有」
        recorded = [index for index, kind in enumerate(order) if kind in seen.get(object_id, set())]
        pending = order[recorded[-1] + 1:] if recorded else order
        if not pending:
            continue
        gate, title, ref = pending[0], _title(facts, object_id), f"{object_id}@{obj['version']}"
        out.append(_candidate(
            "unconfirmed", f"{object_id}:{gate}", today, f"「{title}」{names[gate]}了没有", object_id,
            {"object_id": object_id}, [ref],
            f"到 {_md(today)} 没记过{names[gate]}，正确答案是没有；出处是对象的最新修订（表头里有生命周期）",
            {"subject_title": title}, absent_gate=gate))
    return out


def happenings(facts: Facts, today: date) -> list[dict[str, Any]]:
    """窗口最后 7 天（到 until 为止）里挂在责任对象上的外部事件，每个对象一道，出处是最新的至多 3 条。"""
    cutoff = facts.until - RECENT
    found: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in facts.events.values():
        subject = facts.objects.get(event["subject_id"] or "")
        if (_written(event) and event["kind"] == "event.recorded" and subject
                and subject["object_type"] in RESPONSIBLE_TYPES and _when(event["occurred_at"]) >= cutoff):
            found[subject["object_id"]].append(event)
    out = []
    for object_id, events in sorted(found.items()):
        latest = sorted(events, key=lambda item: (_when(item["occurred_at"]), item["event_id"]),
                        reverse=True)[:RECENT_EVENTS]
        title = _title(facts, object_id)
        out.append(_candidate(
            "happened", f"event:{latest[0]['event_id']}", today, f"「{title}」最近发生了什么", object_id,
            {"object_id": object_id}, [f"event:{item['event_id']}" for item in latest],
            f"出题时挂在它上面最新的 {len(latest)} 条外部事件（{_md(_day(latest[-1]['occurred_at']))}–"
            f"{_md(_day(latest[0]['occurred_at']))}）",
            {"subject_title": title, "events": [{"occurred_at": item["occurred_at"],
                                                 "text": (item.get("text") or "")[:TEXT_LIMIT]} for item in latest]}))
    return out


def progresses(facts: Facts, today: date) -> list[dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for obj in facts.objects.values():
        if obj["object_type"] == "StateSnapshot" and obj.get("subject_id"):
            held = latest.get(obj["subject_id"])
            if held is None or (obj["as_of"] or "", obj["object_id"]) > (held["as_of"] or "", held["object_id"]):
                latest[obj["subject_id"]] = obj
    out = []
    for object_id in touched(facts):
        snapshot = latest.get(object_id)
        if snapshot is None:
            continue
        ref = f"{snapshot['object_id']}@{snapshot['version']}"
        out.append(_candidate("progress", ref, today, f"「{_title(facts, object_id)}」现在到哪了", object_id,
                              {"object_id": object_id}, [ref], f"出题时最新的状态快照（截至 {snapshot['as_of']}）",
                              {"subject_title": _title(facts, object_id), "snapshot_title": snapshot.get("title")}))
    return out


TEMPLATES = (meetings, corrections, whys, whos, confirmations, unconfirmed, progresses, happenings)


def draft(facts: Facts, today: date) -> list[dict[str, Any]]:
    """全部候选，按题型（KINDS 的顺序）再按起草来源排，同样的事实起草出同样的结果。"""
    order = list(cold.KINDS)
    found = [candidate for template in TEMPLATES for candidate in template(facts, today)]
    return sorted(found, key=lambda item: (order.index(item["input"]["type"]), item["metadata"]["drafted_from"]))


def mark(candidates: list[dict[str, Any]], picked: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """候选的 id 已在 picked.jsonl 里（pick 为 true，推进过题库，含已归档的）的，标 in_dataset: true。"""
    known = {line["id"] for line in picked if line.get("pick") is True}
    return [{**candidate, "in_dataset": candidate["id"] in known} for candidate in candidates]


def voided(facts: Facts, picked: list[dict[str, Any]]) -> list[str]:
    """picked.jsonl 里还在用的「没定过」的题，门后来记了的：这个对象上有了 absent_gate 这个种类的事件。"""
    seen = facts.kinds_seen
    return sorted(line["id"] for line in picked
                  if line.get("pick") is True and line.get("status", "ACTIVE") == "ACTIVE"
                  and line["input"]["type"] == cold.UNCONFIRMED
                  and line["expected_output"].get("absent_gate") in seen.get(line["input"]["subject_id"], set()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--facts", type=Path, required=True, help="draft.sql 的输出（含正文，放在 700 的目录里）")
    parser.add_argument("--out", type=Path, required=True, help="候选写到这里（目录 700、文件 600）")
    parser.add_argument("--picked", type=Path, help="本机已有的 picked.jsonl：已在其中的候选标 in_dataset，门后来记了的列进 void")
    args = parser.parse_args(argv)
    with args.facts.open(encoding="utf-8") as handle:
        facts = load(json.loads(line) for line in handle if line.strip())
    if facts.extracted_at is None:
        parser.error("事实里没有 extracted 行，不是 draft.sql 的输出")
    if facts.kinds_seen is None:
        parser.error("事实里没有 kinds_seen 行：是旧的 draft.sql 取的，按 README 重取")
    picked = ([json.loads(line) for line in args.picked.read_text(encoding="utf-8").splitlines() if line.strip()]
              if args.picked else [])
    found = mark(draft(facts, facts.extracted_at.astimezone(LOCAL).date()), picked)
    for candidate in found:
        cold.item(candidate)  # 起草出的每一道都要过 sync 的同一道校验
    out = cold.private_dir(args.out)
    cold.write_private(out / "candidates.jsonl",
                       "".join(json.dumps(candidate, ensure_ascii=False) + "\n" for candidate in found))
    counts = Counter((candidate["input"]["type"], candidate["in_dataset"]) for candidate in found)
    print(json.dumps({"candidates": len(found), "in_dataset": sum(candidate["in_dataset"] for candidate in found),
                      "by_type": {name: {"new": counts[name, False], "in_dataset": counts[name, True]}
                                  for name in cold.KINDS},
                      "void": voided(facts, picked), "out": str(out / "candidates.jsonl")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
