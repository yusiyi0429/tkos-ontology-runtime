#!/usr/bin/env python3
"""world 的 Langfuse 生产项目：整条删掉满 30 天的 trace。默认只出计划，加 --apply 才删。

DELETE /api/public/traces 删的是整条 trace：它的全部节点和全部分数。所以按整条判：一个 trace 的全部节点和全部分数都在
白名单环境里、全部节点都早于阈值，才删。

- 白名单是 ENVIRONMENTS（production、rule-scores-backfill），写死在这里；命令行不收环境、项目、现在的时刻，也不收缩写
  （--app 不等于 --apply），没有办法放宽。eval-round1 和以后的样本环境一律不删。
- 取数之前先用钥匙调 /api/public/projects，钥匙所属的项目不是 tkos-prod-world-ontology 就停（退出码 5，只出计划时也停），
  什么都不取、不删。计划里写上项目名。
- 阈值 = 现在减 30 天（lf_common.RETENTION），到秒。
- 第一步找候选：取 startTime 早于阈值的根节点（isRootObservation），不按环境筛，好看到要保留的环境；本地再按 startTime
  早于阈值筛一遍，不全信服务端；traceId 不是非空字符串的根跳过。按 traceId 归组，根全在白名单环境里的是候选。
- 第二步对候选每 BATCH 个一批，各取一遍全部节点（filter 按 traceId，不给时间范围、不按环境筛）和全部分数
  （v3 scores，fields=subject 才带得出 trace id）。按 KEEP_REASONS 的顺序判，第一个成立的就是留下的原因，记进 keep：
  root_environment（有早于阈值的根在别的环境）、node_or_score_environment（有节点或分数在别的环境）、
  newer_node（有节点不早于阈值：runtime-api 把客户端带来的 32 位十六进制 X-Request-ID 直接当 trace id，
  同一个 id 后来可能又有新根）。都不成立的才删。候选自己的根没出现在取回的节点里，说明没取全，抛错。
- 取数不是 200 就抛，一条都不删。
- 汇总覆盖：要删的 production trace 按最早的 production 根所在的新加坡日子数（同 daily.py 的算法），每一天都要在
  --data 的 summary-*.jsonl 里有一行（daily.py 写的），且那一行的 traces 不少于这天要删的条数。缺行（missing_row）
  或条数不够（fewer_traces，含 0）的列在 uncovered_days，退出码 3，一条都不删（只出计划时也是 3）。这些日子已进删除
  范围，daily.py 不再重算，要人来看。
- 计划打印成 JSON：项目名、阈值、要删的条数与各环境的条数和最早最晚根节点时刻、保留的（按原因，各自同样分环境）、production 每天
  要删的条数、没被汇总覆盖的日子（缺行还是条数不够、汇总的与要删的条数）、批数。不带 --apply 到此为止，不调 DELETE。
- --apply：每 BATCH 条一批调 DELETE /api/public/traces，遇到非 2xx 或抛了异常（连不上、超时、答复读到一半断了……）就停，
  退出码 4；异常记成状态码 None、答复体是异常类名和消息。不管成败都往 --data 下的
  deleted-YYYY-MM.jsonl（运行时刻所在的月）追加一行：时刻、阈值、条数、各环境条数与时刻范围、每批的状态码和答复体。
  删除由 Langfuse 的 worker 异步做；还没删掉的下次照样列出来，再删一次无害。

用法（仓库根目录；钥匙在 ~/.tkos/langfuse/tkos-prod-world-ontology.{public,secret}-key）：

    uv run python scripts/langfuse_daily/expire.py --data DIR            # 只出计划
    uv run python scripts/langfuse_daily/expire.py --data DIR --apply    # 删（第一次删之前经本人同意）
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lf_common import (PRODUCTION, RETENTION, WRONG_PROJECT, Client, day_of, deleted_path, iso, other_project,
                       parse_time, summarized_traces)

ENVIRONMENTS = frozenset({"production", "rule-scores-backfill"})
SUMMARIZED = "production"  # daily.py 汇总的环境：它要删的日子先得有汇总
FIELDS = "core,basic"
BATCH = 100
UNCOVERED, DELETE_FAILED = 3, 4

KEEP_REASONS = ("root_environment", "node_or_score_environment", "newer_node")

Roots = dict[str, list[dict[str, Any]]]  # trace id → 它早于阈值的根节点


def _environment(item: dict[str, Any]) -> str:
    return item.get("environment") or "default"  # Langfuse 没设环境的叫 default


def score_trace(score: dict[str, Any]) -> str:
    """分数挂在哪个 trace：trace 级的取 subject.id（或 subject.traceId），节点级的取 subject.traceId；取不到就抛。"""
    subject = score.get("subject") or {}
    trace = (subject.get("id") or subject.get("traceId")) if subject.get("kind") == "trace" else subject.get("traceId")
    if not isinstance(trace, str) or not trace:
        raise RuntimeError(f"scores: 分数 {score.get('id')} 找不到 trace id（subject 是 {subject}）")
    return trace


def by_environment(traces: Roots) -> dict[str, dict[str, Any]]:
    """每个环境：有根在这个环境的 trace 数，与这些根最早、最晚的开始时刻。"""
    counts: Counter[str] = Counter()
    times: dict[str, list[datetime]] = defaultdict(list)
    for roots in traces.values():
        counts.update({_environment(root) for root in roots})
        for root in roots:
            times[_environment(root)].append(parse_time(root["startTime"]))
    return {environment: {"traces": counts[environment], "earliest": iso(min(moments)), "latest": iso(max(moments))}
            for environment, moments in sorted(times.items())}


def old_roots(roots: Iterable[dict[str, Any]], threshold: datetime) -> Roots:
    old: Roots = defaultdict(list)
    for root in roots:
        trace = root.get("traceId")
        # 带逗号的 id 不收：分数按逗号拼成一批去取，它会被拆开、分数取不回来，别的环境的分数就核不到
        if (isinstance(trace, str) and trace and "," not in trace and root.get("isRootObservation") is True
                and parse_time(root["startTime"]) < threshold):
            old[trace].append(root)
    return old


def candidates(old: Roots) -> list[str]:
    """根全在白名单环境里的 trace（排好序）：要取全部节点和分数再判。"""
    return sorted(trace for trace, roots in old.items() if all(_environment(root) in ENVIRONMENTS for root in roots))


def members(client: Any, traces: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """这些 trace 的全部节点与全部分数，每 BATCH 个 trace 一批。"""
    nodes: list[dict[str, Any]] = []
    scores: list[dict[str, Any]] = []
    for offset in range(0, len(traces), BATCH):
        chunk = traces[offset:offset + BATCH]
        nodes += client.observations(filter=json.dumps([{"type": "stringOptions", "column": "traceId",
                                                         "operator": "any of", "value": chunk}]), fields=FIELDS)
        scores += client.scores(traceId=",".join(chunk), fields="subject")
    return nodes, scores


def keep_reason(roots: list[dict[str, Any]], nodes: list[dict[str, Any]], scores: list[dict[str, Any]],
                threshold: datetime) -> str | None:
    """按 KEEP_REASONS 的顺序，第一个成立的留下原因；该删的是 None。"""
    if not all(_environment(root) in ENVIRONMENTS for root in roots):
        return "root_environment"
    if not {root["id"] for root in roots} <= {node["id"] for node in nodes}:
        raise RuntimeError(f"observations: trace {roots[0]['traceId']} 的根没在按 traceId 取回的节点里，节点没取全")
    if not all(_environment(item) in ENVIRONMENTS for item in (*nodes, *scores)):
        return "node_or_score_environment"
    if any(parse_time(node["startTime"]) >= threshold for node in nodes):
        return "newer_node"
    return None


def production_day(roots: list[dict[str, Any]]) -> str | None:
    """daily.py 把这个 trace 算在哪一天：最早的 production 根所在的新加坡日子；没有 production 根是 None。"""
    starts = [parse_time(root["startTime"]) for root in roots if _environment(root) == SUMMARIZED]
    return day_of(min(starts)).isoformat() if starts else None


def plan(old: Roots, nodes: Iterable[dict[str, Any]], scores: Iterable[dict[str, Any]], threshold: datetime,
         summaries: dict[str, int]) -> tuple[dict[str, Any], list[str]]:
    """计划与要删的 trace id（排好序）。nodes、scores 是候选的全部节点与分数，summaries 是汇总过的日子 → traces。"""
    nodes_of: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in nodes:
        nodes_of[item["traceId"]].append(item)
    scores_of: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in scores:
        scores_of[score_trace(item)].append(item)
    doomed: Roots = {}
    kept: dict[str, Roots] = {reason: {} for reason in KEEP_REASONS}
    for trace, roots in old.items():
        reason = keep_reason(roots, nodes_of[trace], scores_of[trace], threshold)
        (kept[reason] if reason else doomed)[trace] = roots
    days = Counter(day for roots in doomed.values() if (day := production_day(roots)))
    summary = {"threshold": iso(threshold), "environments": sorted(ENVIRONMENTS),
               "delete": {"traces": len(doomed), "by_environment": by_environment(doomed)},
               "keep": {"traces": sum(map(len, kept.values())),
                        "by_reason": {reason: {"traces": len(traces), "by_environment": by_environment(traces)}
                                      for reason, traces in kept.items()}},
               "production_days": dict(sorted(days.items())),
               "uncovered_days": [{"day": day, "reason": "missing_row" if day not in summaries else "fewer_traces",
                                   "summary_traces": summaries.get(day), "delete_traces": count}
                                  for day, count in sorted(days.items()) if summaries.get(day, -1) < count],
               "batches": -(-len(doomed) // BATCH)}
    return summary, sorted(doomed)


def _ok(status: int | None) -> bool:
    return status is not None and 200 <= status < 300


def delete(client: Any, ids: list[str]) -> list[dict[str, Any]]:
    """分批删，遇到非 2xx 或异常就停：交回每批的条数、状态码与答复体（异常的状态码是 None）。"""
    batches = []
    for offset in range(0, len(ids), BATCH):
        chunk = ids[offset:offset + BATCH]
        try:
            status, body = client.delete_traces(chunk)
        except Exception as exc:  # 不只 OSError（URLError、超时）：http.client.HTTPException 等也得记进日志再停
            status, body = None, f"{type(exc).__name__}: {exc}"
        batches.append({"traces": len(chunk), "status": status, "body": body})
        if not _ok(status):
            break
    return batches


def main(argv: list[str] | None = None, *, client: Any = None, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)  # 不收缩写：--app 不等于 --apply
    parser.add_argument("--data", type=Path, required=True, help="daily.py 的汇总所在目录；删除记录也写在这里")
    parser.add_argument("--apply", action="store_true", help="真删（第一次删之前经本人同意）")
    args = parser.parse_args(argv)
    now = now or datetime.now(timezone.utc)
    threshold = (now - RETENTION).replace(microsecond=0)
    client = client or Client()
    projects = other_project(client)
    if projects is not None:
        print(f"停下：钥匙所属的项目是 {projects}，不是 {PRODUCTION}；什么都没取、没删", file=sys.stderr)
        return WRONG_PROJECT
    old = old_roots(client.observations(isRootObservation="true", toStartTime=iso(threshold), fields=FIELDS), threshold)
    nodes, scores = members(client, candidates(old))
    summary, ids = plan(old, nodes, scores, threshold, summarized_traces(args.data))
    summary = {"project": PRODUCTION, **summary}
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if summary["uncovered_days"]:
        gaps = "；".join(f"{gap['day']} 没有汇总" if gap["summary_traces"] is None
                        else f"{gap['day']} 汇总 {gap['summary_traces']} 条、要删 {gap['delete_traces']} 条"
                        for gap in summary["uncovered_days"])
        print(f"停下：production 要删的日子汇总没覆盖（{gaps}），一条都没删。这些日子已进删除范围，daily.py 不再重算，"
              "要人来看", file=sys.stderr)
        return UNCOVERED
    if not args.apply:
        return 0
    batches = delete(client, ids)
    deleted = sum(batch["traces"] for batch in batches if _ok(batch["status"]))
    complete = deleted == len(ids)
    record = {"at": iso(now), "threshold": summary["threshold"], "traces": len(ids),
              "by_environment": summary["delete"]["by_environment"], "complete": complete, "batches": batches}
    args.data.mkdir(parents=True, exist_ok=True)
    with deleted_path(args.data, now).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"deleted {deleted}/{len(ids)} traces in {len(batches)} batches; complete={complete}")
    return 0 if complete else DELETE_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
