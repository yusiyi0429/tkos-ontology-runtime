#!/usr/bin/env python3
"""两次冷问题取材层按题对比：读 run.py 写在本机的两份结果（<label>.jsonl），列出要人看的题。不设门槛，退出码恒为 0。

列四样：
- 前有后无：前一次命中、后一次没命中的标准出处（附后一次没命中的原因）；
- 字数变化超过两成（CHARS_CHANGE）：Agent 收到的返回字数；
- 耗时变差（SLOWER_RATIO 且 SLOWER_MS）：后一次比前一次慢一半以上、且多出半秒以上；
- 只在一次里有的题（中间加题、归档或换了稳不稳）。

不连 Langfuse、不连 world：换版前后两份结果都留在跑的那台机器上（run.py --out 的目录）。

用法（仓库根目录）：

    uv run python scripts/cold_questions/compare.py DIR/<构建号>-before.jsonl DIR/<构建号>-after.jsonl
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

CHARS_CHANGE = 0.2
SLOWER_RATIO, SLOWER_MS = 1.5, 500


def _load(path: Path) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for row in (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                                       if line.strip())}


def compare(before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]]) -> dict[str, Any]:
    lost, chars, slower = [], [], []
    for qid in sorted(before.keys() & after.keys()):
        old, new = before[qid], after[qid]
        gone = [key for key in old["hit_keys"] if key not in new["hit_keys"]]
        if gone:
            why = {item["key"]: item["why"] for item in new["missing"]}
            lost.append({"id": qid, "type": new["type"], "keys": [{"key": key, "why": why.get(key, "absent")}
                                                                   for key in gone]})
        if old["chars"] and abs(new["chars"] - old["chars"]) / old["chars"] > CHARS_CHANGE or \
                (not old["chars"] and new["chars"]):
            chars.append({"id": qid, "type": new["type"], "before": old["chars"], "after": new["chars"]})
        if new["elapsed_ms"] >= old["elapsed_ms"] * SLOWER_RATIO and new["elapsed_ms"] - old["elapsed_ms"] >= SLOWER_MS:
            slower.append({"id": qid, "type": new["type"], "before_ms": old["elapsed_ms"], "after_ms": new["elapsed_ms"]})
    return {"questions": {"both": len(before.keys() & after.keys()), "before_only": sorted(before.keys() - after.keys()),
                          "after_only": sorted(after.keys() - before.keys())},
            "hit": {"before": sum(row["hit"] for row in before.values()), "after": sum(row["hit"] for row in after.values())},
            "lost": lost, "chars_changed": chars, "slower": slower}


def render(report: dict[str, Any], before: str, after: str) -> str:
    lines = [f"# 冷问题取材层对比：{before} → {after}", "",
             f"两次都有的题 {report['questions']['both']} 道；命中 {report['hit']['before']} → {report['hit']['after']}。", ""]
    lines += ["## 前有后无", ""] + ([f"- {item['id']}（{item['type']}）：" + "、".join(
        f"{key['key']} {key['why']}" for key in item["keys"]) for item in report["lost"]] or ["- 无"])
    lines += ["", f"## 字数变化超过 {CHARS_CHANGE:.0%}", ""] + ([
        f"- {item['id']}（{item['type']}）：{item['before']} → {item['after']}" for item in report["chars_changed"]]
        or ["- 无"])
    lines += ["", f"## 耗时变差（慢 {SLOWER_RATIO} 倍以上且多 {SLOWER_MS} 毫秒以上）", ""] + ([
        f"- {item['id']}（{item['type']}）：{item['before_ms']} → {item['after_ms']} 毫秒" for item in report["slower"]]
        or ["- 无"])
    only = [f"- 只在前一次：{qid}" for qid in report["questions"]["before_only"]]
    only += [f"- 只在后一次：{qid}" for qid in report["questions"]["after_only"]]
    lines += ["", "## 只在一次里有的题", ""] + (only or ["- 无"])
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--json", action="store_true", help="出 JSON，不出 Markdown")
    args = parser.parse_args(argv)
    report = compare(_load(args.before), _load(args.after))
    print(json.dumps(report, ensure_ascii=False, indent=1) if args.json else
          render(report, args.before.stem, args.after.stem), end="" if not args.json else "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
