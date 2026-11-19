#!/usr/bin/env python3
"""world 的 Langfuse 生产数据每日汇总：一天一行、只含计数，长期留着；trace 本身满 30 天由 expire.py 删。

只读：用生产项目的钥匙经公开 API 取那一天 production 环境的节点，只要 FIELDS 那几组字段，不取 io（正文）。
取数之前先核钥匙所属的项目，不是 tkos-prod-world-ontology 就停（退出码 5），什么都不取、不写，免得拿别的项目的数盖掉汇总。

- 一天是新加坡自然日（lf_common.TZ）。取 startTime 在 [当天 0 点, 次日 0 点 + 1 小时) 的全部节点，按 traceId 归组，
  只算根节点（isRootObservation）落在当天的 trace：跨午夜的子节点靠多取的那一小时收齐，前一天开头的不算进来。
  一个 trace 有几个根的（测试项目里见过），按最早的那个根算。
- 一个 trace 是一次调用，按（caller, client, operation）分组：
  - caller：根是 TOOL 且 tags 有 path:plugin 的是 "path:plugin"（插件那一路）；否则取 tags 里的 caller:*（直调：
    tianshu、human、agent、nexus、ops……）；都没有（认证没过的直调）是 null。caller:ops 自成一组，用的时候自己排除。
  - client：插件取工具节点 metadata 的 client.name/client.version（缺版本只写名字）；直调取 metadata 的 client
    （User-Agent）；都没有是 null。
  - operation：根节点的名字。插件是工具名，直调是「方法 路由模板」。
- 每组：calls；failures {错误码: 次数}（根节点 level=ERROR 才算，码依次取 statusMessage、metadata 的 error_code、
  HTTP_<metadata 的 status>，都没有记 NO_RESPONSE）；latency_ms 的 p50、p95（根节点 latency×1000，缺了用结束减开始；
  最近秩法，不插值）；empty_reads（trace 里任一节点 metadata 的 empty 为 true）；context_fetches（成功的取上下文：
  工具在 tkos_world_mcp.tracing.CONTEXT_TOOLS，直调路由在 memory_service_runtime.tracing.CONTEXT_ROUTES）；
  receipts（trace 里不同 receipt_id 的个数）。
- 行里另有 traces、nodes 与 read_sample_rates：当天见到的读抽样比例。11/17 13:03 之前直调的读按 0.02 抽样记，
  那几天直调读的条数要除以它才约等于总数。
- 不带 userId、principal、principal_name、sessionId、trace id 和任何正文：行里只有这里拼出来的键。没有 trace 的日子也写
  一行（groups 为空），expire.py 靠它判汇总覆盖到了哪天。

写到 --data 下的 summary-YYYY-MM.jsonl（按那一天所在的月），重跑同一天替换那一行，不重复。
拒绝还没收齐的日子（次日 0 点 + 1 小时晚于现在），也拒绝已经进了删除范围的日子（当天 0 点早于现在减 30 天）：
那天的 trace 可能已被删了一部分，重算会拿残缺的数据盖掉原来那一行。

用法（仓库根目录；钥匙在 ~/.tkos/langfuse/tkos-prod-world-ontology.{public,secret}-key）：

    uv run python scripts/langfuse_daily/daily.py --data DIR                                    # 昨天
    uv run python scripts/langfuse_daily/daily.py --data DIR --from 2026-11-11 --to 2026-11-18  # 补跑，含两端

主机上每晚的 run.sh 给 --from 7 天前（到昨天），晚到的数据和漏跑的晚上第二天都补上。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from lf_common import (PRODUCTION, RETENTION, TZ, WRONG_PROJECT, Client, day_of, day_start, iso, other_project,
                       parse_time, summary_path)

from memory_service_runtime.tracing import CONTEXT_ROUTES
from tkos_world_mcp.tracing import CONTEXT_TOOLS

ENVIRONMENT = "production"
FIELDS = "core,basic,trace_context,metrics,metadata"  # 没有 io：不取正文
SPILL = timedelta(hours=1)  # 根在当天、跨过午夜的子节点，多取这么久收齐


def window(day: date) -> tuple[datetime, datetime, datetime]:
    """当天 0 点、次日 0 点、取数的终点（次日 0 点 + SPILL）。"""
    start = day_start(day)
    end = start + timedelta(days=1)
    return start, end, end + SPILL


@dataclass(frozen=True)
class Call:
    """一个 trace 汇总进分组的那几项；不带调用者是谁。"""
    caller: str | None
    client: str | None
    operation: str | None
    failure: str | None  # 错误码；成功是 None
    latency_ms: float | None
    empty: bool
    context: bool
    receipts: int


def _metadata(node: dict[str, Any]) -> dict[str, Any]:
    value = node.get("metadata")
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def caller_of(root: dict[str, Any]) -> str | None:
    tags = root.get("tags") or []
    if root.get("type") == "TOOL" and "path:plugin" in tags:
        return "path:plugin"
    return min((tag for tag in tags if tag.startswith("caller:")), default=None)


def client_of(root: dict[str, Any]) -> str | None:
    meta = _metadata(root)
    name = _text(meta.get("client.name"))
    if name:
        version = meta.get("client.version")
        return f"{name}/{version}" if version not in (None, "") else name
    return _text(meta.get("client"))


def failure_of(root: dict[str, Any]) -> str | None:
    if root.get("level") != "ERROR":
        return None
    meta = _metadata(root)
    code = _text(root.get("statusMessage")) or _text(meta.get("error_code"))
    if code:
        return code
    return f"HTTP_{meta['status']}" if meta.get("status") is not None else "NO_RESPONSE"


def latency_ms(root: dict[str, Any]) -> float | None:
    latency = root.get("latency")
    if isinstance(latency, (int, float)):
        return round(latency * 1000, 1)
    if root.get("endTime"):
        return round((parse_time(root["endTime"]) - parse_time(root["startTime"])).total_seconds() * 1000, 1)
    return None


def call_of(root: dict[str, Any], nodes: list[dict[str, Any]]) -> Call:
    metas = [_metadata(node) for node in nodes]
    failure = failure_of(root)
    return Call(caller_of(root), client_of(root), root.get("name"), failure, latency_ms(root),
                empty=any(meta.get("empty") is True for meta in metas),
                context=failure is None and (root.get("name") in CONTEXT_TOOLS
                                             or _metadata(root).get("route") in CONTEXT_ROUTES),
                receipts=len({receipt for meta in metas if (receipt := _text(meta.get("receipt_id")))}))


def nearest_rank(values: list[float], percent: int) -> float | None:
    """最近秩法：排好序的第 ⌈percent × n / 100⌉ 个，不插值。整数算秩，免得浮点把 19 算成 19.000000000000004。"""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[-(-percent * len(ordered) // 100) - 1]


def group_row(key: tuple[str | None, str | None, str | None], calls: list[Call]) -> dict[str, Any]:
    caller, client, operation = key
    latencies = [call.latency_ms for call in calls if call.latency_ms is not None]
    failures = Counter(call.failure for call in calls if call.failure is not None)
    return {"caller": caller, "client": client, "operation": operation, "calls": len(calls),
            "failures": dict(sorted(failures.items())),
            "latency_ms": {"p50": nearest_rank(latencies, 50), "p95": nearest_rank(latencies, 95)},
            "empty_reads": sum(call.empty for call in calls),
            "context_fetches": sum(call.context for call in calls),
            "receipts": sum(call.receipts for call in calls)}


def summarize(nodes: Iterable[dict[str, Any]], day: date, generated_at: datetime) -> dict[str, Any]:
    start, end, fetch_end = window(day)
    traces: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for node in nodes:  # 本地再按环境与时刻筛一遍，不全信服务端
        if node.get("environment") == ENVIRONMENT and start <= parse_time(node["startTime"]) < fetch_end:
            traces[node["traceId"]].append(node)
    calls: list[Call] = []
    counted = 0
    rates: set[float] = set()
    for members in traces.values():
        roots = [node for node in members if node.get("isRootObservation") is True]
        if not roots:
            continue
        root = min(roots, key=lambda node: (parse_time(node["startTime"]), node["id"]))
        if not start <= parse_time(root["startTime"]) < end:
            continue
        calls.append(call_of(root, members))
        counted += len(members)
        rates.update(rate for meta in map(_metadata, members)
                     if isinstance(rate := meta.get("sample_rate"), (int, float)))
    groups: dict[tuple[str | None, str | None, str | None], list[Call]] = defaultdict(list)
    for call in calls:
        groups[(call.caller, call.client, call.operation)].append(call)
    order = sorted(groups, key=lambda key: tuple((value is not None, value or "") for value in key))
    return {"day": day.isoformat(), "timezone": TZ.tzname(None), "environment": ENVIRONMENT,
            "from": iso(start), "to": iso(fetch_end), "generated_at": iso(generated_at),
            "traces": len(calls), "nodes": counted, "read_sample_rates": sorted(rates),
            "groups": [group_row(key, groups[key]) for key in order]}


def write_row(data: Path, row: dict[str, Any]) -> Path:
    """替换同一天的那一行：读旧文件、去掉同一天、按日子排好，写临时文件再换上去。"""
    path = summary_path(data, date.fromisoformat(row["day"]))
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()] if path.exists() else []
    rows = sorted([item for item in rows if item["day"] != row["day"]] + [row], key=lambda item: item["day"])
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in rows), encoding="utf-8")
    os.replace(temporary, path)
    return path


def main(argv: list[str] | None = None, *, client: Any = None, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)  # 不收缩写：--fr 不等于 --from
    parser.add_argument("--data", type=Path, required=True, help="汇总文件所在的目录")
    parser.add_argument("--from", dest="first", type=date.fromisoformat, help="第一天（新加坡日期），默认昨天")
    parser.add_argument("--to", dest="last", type=date.fromisoformat, help="最后一天（含），默认昨天")
    args = parser.parse_args(argv)
    now = now or datetime.now(timezone.utc)
    yesterday = day_of(now) - timedelta(days=1)
    first, last = args.first or yesterday, args.last or yesterday
    if first > last:
        parser.error(f"--from {first} 晚于 --to {last}")
    days = [first + timedelta(days=offset) for offset in range((last - first).days + 1)]
    for day in days:
        start, _, fetch_end = window(day)
        if fetch_end > now:
            parser.error(f"{day} 还没收齐：要到 {fetch_end.isoformat()} 以后才能汇总")
        if start < now - RETENTION:
            parser.error(f"{day} 已进删除范围（0 点早于现在减 {RETENTION.days} 天），那天的 trace 可能已删了一部分，不重算")
    client = client or Client()
    projects = other_project(client)
    if projects is not None:  # 钥匙装错了不能拿别的项目的数盖掉汇总
        print(f"停下：钥匙所属的项目是 {projects}，不是 {PRODUCTION}；什么都没取、没写", file=sys.stderr)
        return WRONG_PROJECT
    args.data.mkdir(parents=True, exist_ok=True)
    for day in days:
        start, _, fetch_end = window(day)
        row = summarize(client.observations(environment=ENVIRONMENT, fromStartTime=iso(start),
                                            toStartTime=iso(fetch_end), fields=FIELDS), day, now)
        path = write_row(args.data, row)
        print(f"{day}: {row['traces']} traces, {row['nodes']} nodes, {len(row['groups'])} groups -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
