#!/usr/bin/env python3
"""world 写入的规则分：从 extract.sql 取出的事实（JSONL）算每条写入的四项分数，并汇总基线。

纯计算，不连库、不连 Langfuse。写入有两类：外部事件（event.recorded）与状态快照修订。四项分数：

- has_basis：事件看 content.refs、content.artifacts 至少一项（同服务守卫 evidence_cited，问题组件也算）；
  快照看各块的 refs、artifacts 至少一项（不看 source_event_refs，按它算的数只在基线里并列）。
- attached_right：三条都满足才过，不过的原因写进 comment——
  主体是责任对象（RESPONSIBLE_TYPES）；写的人是主体的 DRI 或被指派人（登记 responsible 规则，按写入时的修订与指派），
  或写入时在主体所在域持有任一生效指派；写入时主体还没走到终态（生命周期用服务自己的推导引擎，只喂写入之前记的事件）。
  按属性认的责任人同读侧（world_v03_readers.responsible_principals）还须在主体所在域持登记要求的角色。
  事件的主体是 subject_refs 第一项；第一项是快照里的问题组件时取快照的主体。
- later_read：写入后 7 天内出现在某次取上下文里（gov_world_context_packs 的 plan.taken，没被裁掉的条目，含形成时带入的
  问题处置事件与公司复盘快照）。给了排除名单（--exclude-readers 指的文件、环境变量 RULE_SCORES_EXCLUDE_READERS，两处取并集）
  的，名单上的主体取的上下文不算读到：冷问题回归用运维主体在生产上取上下文，每跑一次都在 gov_world_context_packs
  落行（scripts/cold_questions/）。名单只有主体 id，不进仓库；没给就和以前一样。
- later_cited：写入后 7 天内被之后的事件（content.refs、subject_refs）或快照（来源事件、块内与组件里的引用）引用。

later_* 两项要写入满 7 天才打；不满的这次不出分，下次重跑再补。满不满按取数时刻（extract.sql 输出的 extracted 行）算，
不能晚于它：之后的读与引用不在事实里。测试身份（显示名含「测试」）的写入不进母体，
它们的读与引用也不算。母体只取判定时刻往前 RETENTION（30 天）内、且不早于 SINCE_FLOOR（新加坡 11/01 0 点）的写入，
事实的起算日（extracted 行的 since，extract.sql 按同样的规则从取数时刻算）晚于这个窗口的开头就拒绝。

用法（仓库根目录）：

    uv run python scripts/rule_scores/rule_scores.py --facts facts.jsonl --out DIR [--as-of 2026-11-17T12:00:00+08:00] \
        [--exclude-readers FILE]

DIR 里写 scores.jsonl（每条写入每项一行）、baseline.json 与 baseline.md。
"""
from __future__ import annotations

import argparse
import json
import os
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from memory_service_runtime.governed import (
    world_v02_registry,
    world_v03_lifecycle,
    world_v03_registry,
)

WINDOW = timedelta(days=7)
# 只给最近 30 天的写入打分：Langfuse 生产 trace 满 30 天整条删（scripts/langfuse_daily/expire.py），更老的写入再打分，
# publish.py 找不到它的 trace，会在 rule-scores-backfill 里把删掉的补建回来。同 lf_common.RETENTION 与 extract.sql 里
# 算 since 的间隔，测试守着三处一致。
RETENTION = timedelta(days=30)
# 起算日的下限（新加坡 11/01 0 点）：窗口开头取「判定时刻减 RETENTION」与它里晚的那个。第一轮人标取样的母体只取 11 月，
# 第二轮标注抽样（E2）与健康基线（E1）也按这个口径，掺进 10 月的写入会改变这两份。2026-11-30T16:00Z 以后减 30 天
# 就晚于它，自然不起作用，留着无害。同 extract.sql 里 GREATEST 的字面量，测试守着一致。
SINCE_FLOOR = datetime(2026, 10, 31, 16, tzinfo=timezone.utc)
# 责任对象：有责任人、有生命周期的执行与目标类对象。Company、Strategy、ResponsibilityUnit 是顶层与结构，不算。
RESPONSIBLE_TYPES = frozenset({"LongTermGoal", "PeriodGoal", "Mission", "Task", "Activity"})
SCORE_NAMES = ("has_basis", "attached_right", "later_read", "later_cited")
# 取上下文不算 later_read 的读取主体：环境变量里写主体 id，逗号或空白分隔；文件一行一个，# 起的是注释。
EXCLUDE_READERS_ENV = "RULE_SCORES_EXCLUDE_READERS"


def _time(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)


@dataclass(frozen=True)
class Write:
    kind: str  # event | snapshot
    write_id: str  # 事件 id 或快照修订 id
    receipt_id: str | None
    principal_id: str
    at: datetime
    category: str  # 事件类别；快照写 snapshot
    subject_id: str | None
    refs: int
    artifacts: int
    source_event_refs: int = 0
    read_key: str = ""  # 取上下文 plan.taken 里的键
    cite_key: str = ""  # 引用里的目标


@dataclass(frozen=True)
class Assignment:
    principal_id: str
    domain_id: str
    role: str
    valid_from: datetime
    valid_to: datetime | None
    active: bool
    revoked_at: datetime | None

    def in_force(self, at: datetime) -> bool:
        """写入时生效：在有效期内，且那时还没撤。撤了但没有撤销时刻的（名册历史之前撤的）按已撤算。"""
        if at < self.valid_from or (self.valid_to is not None and at >= self.valid_to):
            return False
        return self.active or (self.revoked_at is not None and at < self.revoked_at)


@dataclass(frozen=True)
class Use:
    by_id: str
    principal_id: str
    at: datetime
    via: str
    receipt_id: str | None = None  # 同一回执（同一事务）里的引用不算「之后」：快照被记下它的 state.refreshed 事件钉着


@dataclass
class Facts:
    principals: dict[str, dict[str, Any]] = field(default_factory=dict)
    domains: dict[str, str] = field(default_factory=dict)
    assignments: list[Assignment] = field(default_factory=list)
    objects: dict[str, dict[str, Any]] = field(default_factory=dict)
    revisions: dict[str, list[tuple[datetime, int, str | None]]] = field(default_factory=lambda: defaultdict(list))
    lifecycle: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    writes: list[Write] = field(default_factory=list)
    reads: dict[str, list[Use]] = field(default_factory=lambda: defaultdict(list))
    cites: dict[str, list[Use]] = field(default_factory=lambda: defaultdict(list))
    extracted_at: datetime | None = None
    since: datetime | None = None  # 事实的起算日：比它早的写入、读与引用都不在事实里
    excluded_readers: frozenset[str] = frozenset()
    excluded_reads: int = 0  # 因读取主体在排除名单上而去掉的读（一次取上下文里的一个条目算一次）

    def is_test(self, principal_id: str) -> bool:
        return bool(self.principals.get(principal_id, {}).get("test"))

    def principal_type(self, principal_id: str) -> str:
        return self.principals.get(principal_id, {}).get("principal_type", "unknown")

    def exclude_readers(self, principals: frozenset[str]) -> None:
        """名单上的主体取的上下文不算读到：从读里去掉，later_read 与基线的并列口径都按去掉之后的算。"""
        self.excluded_readers = principals
        for key, uses in self.reads.items():
            kept = [use for use in uses if use.principal_id not in principals]
            self.excluded_reads += len(uses) - len(kept)
            self.reads[key] = kept


def readers_to_exclude(path: Path | None, environ: dict[str, str]) -> frozenset[str]:
    """排除名单：文件（一行一个主体 id，# 起是注释；一行写了几个的按逗号或空白分开）与环境变量 RULE_SCORES_EXCLUDE_READERS（逗号或空白分隔）的并集。
    都没给是空集，行为同以前。"""
    ids = set(re.split(r"[\s,]+", environ.get(EXCLUDE_READERS_ENV, "")))
    if path is not None:
        ids.update(part for line in path.read_text(encoding="utf-8").splitlines()
                   for part in re.split(r"[\s,]+", line.split("#", 1)[0]))
    return frozenset(ids - {""})


def load(rows: Iterable[dict[str, Any]]) -> Facts:
    facts = Facts()
    for row in rows:
        kind = row["t"]
        if kind == "principal":
            facts.principals[row["principal_id"]] = row
        elif kind == "domain":
            facts.domains[row["domain_id"]] = row["name"]
        elif kind == "assignment":
            facts.assignments.append(Assignment(row["principal_id"], row["domain_id"], row["role"],
                                                _time(row["valid_from"]), _time(row["valid_to"]), row["active"],
                                                _time(row["revoked_at"])))
        elif kind == "object":
            facts.objects[row["object_id"]] = row
        elif kind == "revision":
            facts.revisions[row["object_id"]].append((_time(row["valid_from"]), row["object_version"],
                                                      row["responsible"]))
        elif kind == "lifecycle":
            facts.lifecycle[row["object_id"]].append(row)
        elif kind == "event":
            facts.writes.append(Write(
                "event", row["event_id"], row["receipt_id"], row["principal_id"], _time(row["recorded_at"]),
                row["category"], row["snapshot_subject_id"] or row["subject_id"], row["refs"], row["artifacts"],
                read_key=f"event:{row['event_id']}", cite_key=f"event:{row['event_id']}"))
        elif kind == "snapshot":
            ref = f"{row['object_id']}@{row['object_version']}"
            facts.writes.append(Write(
                "snapshot", row["revision_id"], row["receipt_id"], row["principal_id"], _time(row["recorded_at"]),
                "snapshot", row["subject_id"], row["refs"], row["artifacts"], row["source_event_refs"],
                read_key=f"snapshot:{ref}", cite_key=f"object:{ref}"))
        elif kind == "read":
            facts.reads[row["key"]].append(Use(row["context_pack_id"], row["principal_id"], _time(row["at"]), "pack"))
        elif kind == "cite":
            target = row["target"]
            facts.cites[target].append(Use(row["by_id"], row["principal_id"], _time(row["at"]), row["via"],
                                           row.get("receipt_id")))
        elif kind == "extracted":
            facts.extracted_at = _time(row["at"])
            facts.since = _time(row.get("since"))
        else:
            raise ValueError(f"unknown fact kind: {kind}")
    for items in facts.revisions.values():
        items.sort()
    for items in facts.lifecycle.values():
        items.sort(key=lambda item: (item["recorded_at"], item["event_id"]))
    return facts


@dataclass(frozen=True)
class Score:
    name: str
    value: bool
    comment: str
    reasons: tuple[str, ...] = ()  # 不过的原因代码（attached_right 用），基线按它数


def has_basis(write: Write) -> Score:
    if write.refs or write.artifacts:
        return Score("has_basis", True, f"引用 {write.refs} 项、材料 {write.artifacts} 项")
    where = "content 没有 refs、artifacts" if write.kind == "event" else "各块都没有 refs、artifacts"
    return Score("has_basis", False, where)


def _responsible_at(facts: Facts, obj: dict[str, Any], at: datetime) -> str | None:
    """主体写入时生效的那一版修订上的 responsible 属性（按属性认责任人的类型用）。"""
    revisions = [item for item in facts.revisions.get(obj["object_id"], []) if item[0] <= at]
    return revisions[-1][2] if revisions else None


def _holds(facts: Facts, principal_id: str, domain_id: str, at: datetime, role: str | None = None) -> bool:
    return any(item.principal_id == principal_id and item.domain_id == domain_id and item.in_force(at)
               and (role is None or item.role == role) for item in facts.assignments)


def _lifecycle_at(facts: Facts, obj: dict[str, Any], at: datetime) -> dict[str, Any] | None:
    events = [{key: value for key, value in item.items() if key not in {"t", "object_id", "recorded_at"}}
              for item in facts.lifecycle.get(obj["object_id"], []) if _time(item["recorded_at"]) < at]
    return world_v03_lifecycle.derive(world_v03_registry.registry(), obj["object_type"], events,
                                      registry_02=world_v02_registry.registry())


def attached_right(facts: Facts, write: Write) -> Score:
    obj = facts.objects.get(write.subject_id or "")
    if obj is None:
        return Score("attached_right", False, f"主体 {write.subject_id} 不在对象表里", ("subject_missing",))
    object_type, domain_id = obj["object_type"], obj["domain_id"]
    reasons: dict[str, str] = {}
    if object_type not in RESPONSIBLE_TYPES:
        reasons[f"not_responsible_type:{object_type}"] = f"主体是 {object_type}，不是责任对象"
    rule = world_v03_registry.object_spec(object_type)["responsible"]
    if rule["source"] == "attribute":
        role = rule["roles"].get(facts.principal_type(write.principal_id))
        is_dri = (_responsible_at(facts, obj, write.at) == write.principal_id and role is not None
                  and _holds(facts, write.principal_id, domain_id, write.at, role))
    elif rule["source"] == "role":
        is_dri = _holds(facts, write.principal_id, domain_id, write.at, rule["role"])
    else:
        is_dri = False
    if not is_dri and not _holds(facts, write.principal_id, domain_id, write.at):
        unit = facts.domains.get(domain_id, domain_id)
        reasons["writer_outside"] = f"写的人不是主体的 DRI 或被指派人，写入时也不在主体所在单元「{unit}」"
    try:
        stage = _lifecycle_at(facts, obj, write.at)
    except ValueError as exc:  # 推导引擎对不该出现的事件序列 fail closed（EraOrder 等都是 ValueError），这里如实记下
        reasons["lifecycle_unknown"] = f"写入时主体的生命周期推不出（{type(exc).__name__}）"
    else:
        terminal = world_v03_registry.registry()["lifecycles"].get(object_type, {}).get("terminal", [])
        if stage is not None and stage["status"] in terminal:
            reasons[f"subject_ended:{stage['status']}"] = f"写入时主体已是「{stage.get('display_name') or stage['status']}」"
    if reasons:
        return Score("attached_right", False, "；".join(reasons.values()), tuple(reasons))
    return Score("attached_right", True, f"{object_type}，写的人是{'责任人' if is_dri else '所在单元的人'}，主体进行中")


def _within(facts: Facts, write: Write, uses: list[Use]) -> list[Use]:
    end = write.at + WINDOW
    return sorted((use for use in uses if write.at < use.at <= end and use.by_id != write.write_id
                   and (use.receipt_id is None or use.receipt_id != write.receipt_id)
                   and not facts.is_test(use.principal_id)), key=lambda use: use.at)


def later_read(facts: Facts, write: Write) -> Score:
    hits = _within(facts, write, facts.reads.get(write.read_key, []))
    if not hits:
        return Score("later_read", False, "7 天内没有出现在取上下文里")
    others = sum(use.principal_id != write.principal_id for use in hits)
    return Score("later_read", True, f"7 天内被取上下文 {len(hits)} 次（他人 {others} 次），首次 {hits[0].at.isoformat()}")


def later_cited(facts: Facts, write: Write) -> Score:
    hits = _within(facts, write, facts.cites.get(write.cite_key, []))
    if not hits:
        return Score("later_cited", False, "7 天内没有被之后的事件或快照引用")
    via = Counter(use.via for use in hits)
    return Score("later_cited", True, f"7 天内被引用 {len(hits)} 次（" +
                 "、".join(f"{name} {count}" for name, count in sorted(via.items())) + "）")


def window_start(as_of: datetime) -> datetime:
    return max(as_of - RETENTION, SINCE_FLOOR)


def population(facts: Facts, as_of: datetime) -> list[Write]:
    since = window_start(as_of)
    return sorted((write for write in facts.writes if write.at >= since and not facts.is_test(write.principal_id)),
                  key=lambda write: (write.at, write.write_id))


def score_write(facts: Facts, write: Write, as_of: datetime) -> list[Score]:
    scores = [has_basis(write), attached_right(facts, write)]
    if write.at + WINDOW <= as_of:
        scores += [later_read(facts, write), later_cited(facts, write)]
    return scores


def score_all(facts: Facts, as_of: datetime) -> list[dict[str, Any]]:
    rows = []
    for write in population(facts, as_of):
        for score in score_write(facts, write, as_of):
            rows.append({"write_kind": write.kind, "write_id": write.write_id, "receipt_id": write.receipt_id,
                         "principal_type": facts.principal_type(write.principal_id), "category": write.category,
                         "recorded_at": write.at.isoformat(), "name": score.name, "value": score.value,
                         "comment": score.comment, "reasons": list(score.reasons)})
    return rows


def _rate(values: list[bool]) -> dict[str, Any]:
    return {"pass": sum(values), "total": len(values), "rate": round(sum(values) / len(values), 4) if values else None}


def baseline(facts: Facts, rows: list[dict[str, Any]], as_of: datetime) -> dict[str, Any]:
    """各项的通过率，按人与 Agent、按写入类别分开；另并列默认口径之外的几个数。"""
    by: dict[tuple[str, str], list[bool]] = defaultdict(list)
    for row in rows:
        group = row["category"] if row["write_kind"] == "event" else "snapshot"
        for key in ("all", f"principal:{row['principal_type']}", f"category:{group}",
                    f"principal:{row['principal_type']}/category:{group}"):
            by[(row["name"], key)].append(row["value"])
    writes = population(facts, as_of)
    mature = [write for write in writes if write.at + WINDOW <= as_of]
    snapshots = [write for write in writes if write.kind == "snapshot"]
    reasons = Counter(code for row in rows if row["name"] == "attached_right" for code in row["reasons"])
    parallel = {
        "has_basis_snapshot_by_source_event_refs": _rate([write.source_event_refs > 0 for write in snapshots]),
        "has_basis_snapshot_by_blocks_or_source_event_refs": _rate(
            [bool(write.refs or write.artifacts or write.source_event_refs) for write in snapshots]),
        "later_read_by_others": _rate([any(use.principal_id != write.principal_id
                                           for use in _within(facts, write, facts.reads.get(write.read_key, [])))
                                       for write in mature]),
        "later_cited_without_source_event_refs": _rate([any(use.via != "source_event_refs"
                                                            for use in _within(facts, write,
                                                                               facts.cites.get(write.cite_key, [])))
                                                        for write in mature]),
        "assignments_revoked_without_time": sum(not item.active and item.revoked_at is None
                                                for item in facts.assignments),
    }
    return {"as_of": as_of.isoformat(), "window_days": WINDOW.days, "retention_days": RETENTION.days,
            "writes": {"total": len(writes), "events": len(writes) - len(snapshots), "snapshots": len(snapshots),
                       "mature": len(mature)},
            "excluded_readers": {"principals": len(facts.excluded_readers), "reads": facts.excluded_reads},
            "rates": {name: {key: _rate(values) for (score, key), values in sorted(by.items()) if score == name}
                      for name in SCORE_NAMES},
            "attached_right_fail_reasons": dict(reasons.most_common()),
            "parallel": parallel}


def render(report: dict[str, Any]) -> str:
    lines = [f"# world 写入规则分基线（截至 {report['as_of']}，窗口 {report['window_days']} 天）", "",
             (f"母体：最近 {report['retention_days']} 天的写入 {report['writes']['total']} 条（事件 {report['writes']['events']}、快照 "
              f"{report['writes']['snapshots']}），满 7 天的 {report['writes']['mature']} 条。"),
             (f"later_read 排除的读取主体 {report['excluded_readers']['principals']} 个，去掉的读 "
              f"{report['excluded_readers']['reads']} 次。"), ""]
    for name, groups in report["rates"].items():
        lines += [f"## {name}", "", "| 分组 | 通过 | 总数 | 通过率 |", "| --- | --- | --- | --- |"]
        lines += [f"| {key} | {item['pass']} | {item['total']} | "
                  f"{'—' if item['rate'] is None else format(item['rate'], '.1%')} |" for key, item in groups.items()]
        lines.append("")
    lines += ["## attached_right 不过的原因", ""]
    lines += [f"- {reason}：{count}" for reason, count in report["attached_right_fail_reasons"].items()] or ["- 无"]
    lines += ["", "## 并列口径", ""]
    for key, value in report["parallel"].items():
        text = value if not isinstance(value, dict) else (
            f"{value['pass']}/{value['total']}" + ("" if value["rate"] is None else f"（{value['rate']:.1%}）"))
        lines.append(f"- {key}：{text}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--facts", type=Path, required=True)
    parser.add_argument("--as-of", help="满 7 天的判定时刻，带时区；默认取数时刻，不能晚于它")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--exclude-readers", type=Path,
                        help=f"取上下文不算 later_read 的读取主体名单，一行一个 id；另可用环境变量 {EXCLUDE_READERS_ENV}")
    args = parser.parse_args(argv)
    with args.facts.open(encoding="utf-8") as handle:
        facts = load(json.loads(line) for line in handle if line.strip())
    facts.exclude_readers(readers_to_exclude(args.exclude_readers, dict(os.environ)))
    as_of = datetime.fromisoformat(args.as_of) if args.as_of else facts.extracted_at
    if as_of is None:
        parser.error("事实里没有取数时刻（extracted 行），要给 --as-of")
    if as_of.tzinfo is None:
        parser.error("--as-of 要带时区")
    if facts.extracted_at is not None and as_of > facts.extracted_at:
        parser.error(f"--as-of 晚于取数时刻 {facts.extracted_at.isoformat()}")
    if facts.since is not None and facts.since > window_start(as_of):
        parser.error(f"事实从 {facts.since.isoformat()} 起，不够从 {window_start(as_of).isoformat()} 起的母体"
                     f"（{as_of.isoformat()} 往前 {RETENTION.days} 天，不早于 {SINCE_FLOOR.isoformat()}）")
    rows = score_all(facts, as_of)
    report = baseline(facts, rows, as_of)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "scores.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                                           encoding="utf-8")
    (args.out / "baseline.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (args.out / "baseline.md").write_text(render(report), encoding="utf-8")
    print(f"{len(rows)} scores for {report['writes']['total']} writes -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
