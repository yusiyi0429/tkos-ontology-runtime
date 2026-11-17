#!/usr/bin/env python3
"""把 rule_scores.py 算出的分数挂到 Langfuse 生产项目 tkos-prod-world-ontology 上。

默认只读：按回执 id 找每条写入的 trace，写出计划（plan.json），不写 Langfuse。加 --apply 才写：
给没有 trace 的写入在环境 rule-scores-backfill 建一个只带 id 与元数据的 trace（不放正文），再写分数。

- 找 trace：插件那一路是写入工具（world_record_event、world_refresh_state）TOOL observation 的 output.result.receipt_id；
  直调那一路是 runtime-api 请求或事务节点 metadata 的 receipt_id。同一回执有几个 trace 取最早的。
- 第一轮 40 条样本（环境 eval-round1，trace id = sha256("w1:<事件或修订 id>") 的前 16 字节）各另打一份。
- 幂等：补建的 trace id = sha256("rule-scores:<写入 id>") 的前 16 字节，已经建过的不再建（不然同一个 trace 每跑一次多一个
  span）；分数 id = uuid5(NAMESPACE, "<main|eval>:<写入 id>:<分数名>")，不随挂在哪个 trace 变：重跑覆盖同一个分数，
  之前挂在补建 trace、后来找到生产 trace 的也只是挪过去，不出第二份。分数的 timestamp 是写入时刻。
- 钥匙只从 ~/.tkos/langfuse/ 的文件读，不打印。

用法（仓库根目录）：

    uv run python scripts/rule_scores/publish.py --scores DIR/scores.jsonl --eval-samples SAMPLES --out DIR          # 只读，出计划
    uv run python scripts/rule_scores/publish.py --scores DIR/scores.jsonl --eval-samples SAMPLES --out DIR --apply  # 写

SAMPLES 是第一轮样本的 traces.json（sample_id 列表；只用 sample_id，trace id 按种子重算并与文件核对）。
"""
from __future__ import annotations

import argparse
import base64
import json
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from collections.abc import Iterator
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

HOST = "https://langfuse.example.com"
PROJECT = "tkos-prod-world-ontology"
KEYS = Path.home() / ".tkos" / "langfuse"
SINCE = "2026-11-10T16:00:00Z"  # 生产追踪 11/11 起才有
BACKFILL_ENV = "rule-scores-backfill"
EVAL_ENV = "eval-round1"
WRITE_TOOLS = ("world_record_event", "world_refresh_state")
NAMESPACE = uuid.UUID("5d0c3f5e-6f3b-4c55-9a43-2f1d9e7b1a20")  # 规则分的 uuid5 命名空间，定了就不改


def trace_id(seed: str) -> str:
    """同 langfuse.Langfuse.create_trace_id(seed=...)。"""
    return sha256(seed.encode("utf-8")).digest()[:16].hex()


def score_id(role: str, write_id: str, name: str) -> str:
    """role 是 main（生产或补建的那个 trace）或 eval（第一轮样本那个 trace）。"""
    return str(uuid.uuid5(NAMESPACE, f"{role}:{write_id}:{name}"))


def _keys() -> tuple[str, str]:
    return ((KEYS / f"{PROJECT}.public-key").read_text(encoding="utf-8").strip(),
            (KEYS / f"{PROJECT}.secret-key").read_text(encoding="utf-8").strip())


def _get(path: str, params: dict[str, str]) -> dict[str, Any]:
    public, secret = _keys()
    request = urllib.request.Request(
        f"{HOST}{path}?{urllib.parse.urlencode(params)}", method="GET",
        headers={"Authorization": "Basic " + base64.b64encode(f"{public}:{secret}".encode()).decode()})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def _observations(**params: str) -> Iterator[dict[str, Any]]:
    cursor = None
    while True:
        page = _get("/api/public/v2/observations",
                    {"fromStartTime": SINCE, "limit": "1000", **params, **({"cursor": cursor} if cursor else {})})
        yield from page["data"]
        cursor = (page.get("meta") or {}).get("cursor")
        if not cursor:
            return


def receipts_to_traces() -> dict[str, str]:
    """回执 id → 最早的那个生产 trace。"""
    found: dict[str, tuple[str, str]] = {}

    def keep(receipt: Any, item: dict[str, Any]) -> None:
        if isinstance(receipt, str) and receipt and (receipt not in found or item["startTime"] < found[receipt][0]):
            found[receipt] = (item["startTime"], item["traceId"])
    for tool in WRITE_TOOLS:
        for item in _observations(name=tool, type="TOOL", fields="core,basic,io", environment="production"):
            output = item.get("output")
            output = json.loads(output) if isinstance(output, str) and output.startswith("{") else output
            keep(((output or {}).get("result") or {}).get("receipt_id"), item)
    for item in _observations(fields="core,basic,metadata", expandMetadata="receipt_id", environment="production",
                              filter=json.dumps([{"type": "stringObject", "column": "metadata", "key": "receipt_id",
                                                  "operator": "contains", "value": "-"}])):
        keep((item.get("metadata") or {}).get("receipt_id"), item)
    return {receipt: trace for receipt, (_, trace) in found.items()}


def plan(rows: list[dict[str, Any]], traced: dict[str, str], samples: set[str]) -> list[dict[str, Any]]:
    """每条分数要挂到哪些 trace：生产 trace（没有就补建），第一轮样本另挂 eval-round1 的那个。"""
    targets = []
    for row in rows:
        production = traced.get(row["receipt_id"] or "")
        places = [("main", production, "production", False)] if production else [
            ("main", trace_id(f"rule-scores:{row['write_id']}"), BACKFILL_ENV, True)]
        if row["write_id"] in samples:
            places.append(("eval", trace_id(f"w1:{row['write_id']}"), EVAL_ENV, False))
        for role, trace, environment, backfill in places:
            targets.append({**row, "trace_id": trace, "environment": environment, "backfill": backfill,
                            "score_id": score_id(role, row["write_id"], row["name"])})
    return targets


def apply(targets: list[dict[str, Any]]) -> None:
    import os

    public, secret = _keys()
    os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"] = public, secret
    from langfuse import Langfuse, propagate_attributes

    backfill = Langfuse(base_url=HOST, environment=BACKFILL_ENV, timeout=20)
    made = {item["traceId"] for item in _observations(environment=BACKFILL_ENV, fields="core")}
    for item in targets:
        if not item["backfill"] or item["trace_id"] in made:
            continue
        made.add(item["trace_id"])
        name = f"写入·事件·{item['category']}" if item["write_kind"] == "event" else "写入·快照"
        with propagate_attributes(tags=["rule-scores", f"{item['write_kind']}:{item['principal_type']}"], trace_name=name):
            span = backfill.start_observation(trace_context={"trace_id": item["trace_id"]}, name=name, as_type="span")
            span.update(metadata={key: item[key] for key in ("write_kind", "write_id", "receipt_id", "category",
                                                              "principal_type", "recorded_at")})
            span.end()
    backfill.flush()
    for item in targets:
        backfill.create_score(name=item["name"], value=1 if item["value"] else 0, data_type="BOOLEAN",
                              trace_id=item["trace_id"], score_id=item["score_id"], comment=item["comment"],
                              timestamp=datetime.fromisoformat(item["recorded_at"]), environment=item["environment"],
                              metadata={"write_kind": item["write_kind"], "write_id": item["write_id"],
                                        "rule": "rule_scores/v1"})
    backfill.flush()
    backfill.shutdown()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scores", type=Path, required=True)
    parser.add_argument("--eval-samples", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--apply", action="store_true", help="真的写 Langfuse 生产项目（先看计划、经本人同意）")
    args = parser.parse_args(argv)
    rows = [json.loads(line) for line in args.scores.read_text(encoding="utf-8").splitlines() if line.strip()]
    sample_file = json.loads(args.eval_samples.read_text(encoding="utf-8"))
    for item in sample_file:
        if trace_id(f"w1:{item['sample_id']}") != item["trace_id"]:
            raise SystemExit(f"第一轮样本 {item['sample_id']} 的 trace id 和种子算的不一致")
    samples = {item["sample_id"] for item in sample_file}
    traced = receipts_to_traces()
    targets = plan(rows, traced, samples)
    writes = {row["write_id"] for row in rows}
    summary = {
        "writes": len(writes), "scores": len(rows), "targets": len(targets),
        "writes_with_production_trace": len({t["write_id"] for t in targets if t["environment"] == "production"}),
        "backfill_traces": len({t["trace_id"] for t in targets if t["backfill"]}),
        "eval_round1_writes": len({t["write_id"] for t in targets if t["environment"] == EVAL_ENV}),
        "eval_round1_samples_missing": sorted(samples - writes),
        "by_environment_and_name": {f"{env}/{name}": count for (env, name), count in
                                    sorted(Counter((t["environment"], t["name"]) for t in targets).items())},
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "plan.json").write_text(json.dumps({"summary": summary, "targets": [
        {key: item[key] for key in ("write_id", "name", "trace_id", "environment", "backfill", "score_id")}
        for item in targets]}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if args.apply:
        apply(targets)
        print("applied")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
