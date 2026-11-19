#!/usr/bin/env python3
"""把本人挑定的冷问题推进 Langfuse 数据集 world-cold-questions（默认生产项目 tkos-prod-world-ontology）。

输入是本人挑过的题目文件（JSONL，draft.py 的 candidates.jsonl 改出来的那一份）：pick 为 true 的行才推；措辞、标准
出处都以文件为准。每行先过 cold.item 的校验，只推数据集要的字段（id、status、input、expected_output、metadata），
pick 与 local（正文、标题）留在本机。

- 幂等：数据集项按题目 id upsert，已在的照文件更新，没变的不动；
- 划掉：本人把那一行的 status 改成 ARCHIVED（pick 仍是 true），推上去就是归档，不删；
- 文件里没有的已有题目不动（不会因为这次没挑就归档）。

默认只读：读数据集现有的项，写出计划（DIR/sync-plan.json，600），stdout 只出各动作的条数与题目 id，不出题目原文。
加 --apply 才写：数据集不在就建，两个分数配置 cold_hit、cold_covered（BOOLEAN）不在就建，再逐项 upsert。
钥匙只从 ~/.tkos/langfuse/ 的文件读，不打印。

用法（仓库根目录）：

    uv run python scripts/cold_questions/sync.py --picked DIR/picked.jsonl --out DIR           # 只读，出计划
    uv run python scripts/cold_questions/sync.py --picked DIR/picked.jsonl --out DIR --apply   # 写
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cold

SCORE_CONFIGS = {
    "cold_hit": "冷问题取材层：标准出处的键都在 Agent 收到的返回里（run.py 打）。",
    "cold_covered": "冷问题取材层：取上下文时问的那一问 coverage.answered（run.py 打，只对取上下文的题）。",
}
DESCRIPTION = "world 冷问题回归集：本人挑定的题，取材层由 scripts/cold_questions/run.py 跑（设计稿 11/19）。"


def picked(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """pick 为 true 的行校验成数据集项；同一个 id 出现两次报错。"""
    items, seen = [], set()
    for line in lines:
        if line.get("pick") is not True:
            continue
        item = cold.item(line)
        if item["id"] in seen:
            raise ValueError(f"题目 {item['id']} 在文件里出现了两次")
        seen.add(item["id"])
        items.append(item)
    return items


def _same(item: dict[str, Any], existing: dict[str, Any]) -> bool:
    return all(existing.get(name) == item[name] for name in ("status", "input", "expected_output", "metadata"))


def plan(items: list[dict[str, Any]], existing: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """每项要做的事：create（新题）、update（已在、有变化）、archive（改成 ARCHIVED）、unchanged。"""
    steps = []
    for item in items:
        old = existing.get(item["id"])
        if old is None:
            action = "create"
        elif _same(item, old):
            action = "unchanged"
        elif item["status"] == "ARCHIVED" and old.get("status") != "ARCHIVED":
            action = "archive"
        else:
            action = "update"
        steps.append({"id": item["id"], "action": action, "item": item})
    return steps


def _existing(api: Any) -> tuple[bool, dict[str, dict[str, Any]]]:
    """数据集在不在，以及现有各项（id → status、input、expected_output、metadata）。"""
    from langfuse.api import NotFoundError

    try:
        api.datasets.get(dataset_name=cold.DATASET)
    except NotFoundError:
        return False, {}
    found: dict[str, dict[str, Any]] = {}
    page = 1
    while True:
        batch = api.dataset_items.list(dataset_name=cold.DATASET, page=page, limit=100)
        for item in batch.data:
            found[item.id] = {"status": getattr(item.status, "value", item.status), "input": item.input,
                              "expected_output": item.expected_output, "metadata": item.metadata}
        if page >= batch.meta.total_pages:
            return True, found
        page += 1


def apply(api: Any, steps: list[dict[str, Any]], dataset_exists: bool) -> None:
    if not dataset_exists:
        api.datasets.create(name=cold.DATASET, description=DESCRIPTION)
    configs = {config.name for config in api.score_configs.get(limit=100).data if not config.is_archived}
    for name, description in SCORE_CONFIGS.items():
        if name not in configs:
            api.score_configs.create(name=name, data_type="BOOLEAN", description=description)
    for step in steps:
        if step["action"] == "unchanged":
            continue
        item = step["item"]
        api.dataset_items.create(dataset_name=cold.DATASET, id=item["id"], status=item["status"], input=item["input"],
                                 expected_output=item["expected_output"], metadata=item["metadata"])


def _api(project: str) -> Any:
    from langfuse.api import LangfuseAPI

    public, secret = cold.langfuse_keys(project)
    return LangfuseAPI(base_url=cold.HOST, username=public, password=secret, timeout=30)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--picked", type=Path, required=True, help="本人挑过的题目文件（pick 为 true 的才推）")
    parser.add_argument("--out", type=Path, required=True, help="计划写到这里（目录 700、文件 600）")
    parser.add_argument("--project", default=cold.PROJECT, help=f"Langfuse 项目，默认 {cold.PROJECT}")
    parser.add_argument("--apply", action="store_true", help="真的写 Langfuse（先看计划、经本人同意）")
    args = parser.parse_args(argv)
    lines = [json.loads(line) for line in args.picked.read_text(encoding="utf-8").splitlines() if line.strip()]
    items = picked(lines)
    api = _api(args.project)
    exists, existing = _existing(api)
    steps = plan(items, existing)
    counts = Counter(step["action"] for step in steps)
    summary = {"project": args.project, "dataset": cold.DATASET, "dataset_exists": exists, "picked": len(items),
               **{action: counts.get(action, 0) for action in ("create", "update", "archive", "unchanged")},
               "ids": {action: [step["id"] for step in steps if step["action"] == action]
                       for action in ("create", "update", "archive")}}
    cold.write_private(cold.private_dir(args.out) / "sync-plan.json",
                       json.dumps({"summary": summary, "steps": steps}, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps(summary, ensure_ascii=False))
    if args.apply:
        apply(api, steps, exists)
        print("applied")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
