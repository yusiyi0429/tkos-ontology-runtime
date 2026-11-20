"""冷问题回归集的题目形状：draft.py 起草、sync.py 推进数据集、run.py 跑取材层，三处共用这一份。

一道题就是 Langfuse 数据集 world-cold-questions 的一项（设计稿第六节）：

    {"id": "cold-<12 位十六进制>", "status": "ACTIVE" | "ARCHIVED",
     "input": {"question": 题目, "type": 题型, "subject_id": 主体对象 id, "tool": 工具, "arguments": 参数},
     "expected_output": {"keys": [标准出处的键, ...], "note": 一句说明[, "absent_gate": 门的事件种类]},
     "metadata": {"stable": 稳不稳, "drafted_from": 从哪条写入起草, "drafted_on": 出题日期}}

题型（KINDS）定了 Agent 会走的工具、取上下文时问的是六问里的哪一问、稳不稳。标准出处的键用读侧判「读到」的同一套
写法（tkos_world_mcp.read_content）：事件 event:<id>，对象或快照 <id>@<版本>，块 <id>@<版本>#<块>。取上下文 plan.taken
里的 block:、snapshot: 前缀照收，去掉以后再比。

「没定过」（unconfirmed）的题另带 absent_gate：正确答案是「没有」的那道门（登记里 class 为 gate 的事件种类）。取材层
看返回里有没有这道门的事件，有就是题目作废了（门后来记了）。别的题型不带。

题目 id 由题型与起草来源确定地算出：同一条写入重新起草出的是同一道题，sync 按 id 幂等更新。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from memory_service_runtime.governed import world_v03_registry
from tkos_world_mcp.read_content import REF

DATASET = "world-cold-questions"
HOST = "https://langfuse.example.com"
PROJECT = "tkos-prod-world-ontology"
KEYS = Path.home() / ".tkos" / "langfuse"
STATUSES = ("ACTIVE", "ARCHIVED")
CONTEXT_TOOLS = frozenset({"world_get_context"})
SIX = ("why", "what", "who", "now", "happened", "basis")  # 取上下文 coverage 的六问


@dataclass(frozen=True)
class Kind:
    name: str
    display: str
    tool: str
    ask: str | None  # 取上下文时问的是六问里的哪一问（cold_covered 看它）；别的工具没有
    stable: bool  # 稳的进换版回归；不稳的只在出题那一周问（run.py 默认跳过，--all 才跑）


KINDS = {kind.name: kind for kind in (
    Kind("meeting", "会议", "world_find_events", None, True),
    Kind("corrected", "改过没有", "world_find_events", None, True),
    Kind("why", "为什么", "world_get_context", "why", True),
    Kind("who", "谁负责", "world_get_object", None, True),
    Kind("confirmed", "确认没有", "world_get_context", "basis", True),
    Kind("unconfirmed", "没定过", "world_get_context", "basis", True),
    Kind("progress", "进展", "world_get_context", "now", False),
    Kind("happened", "最近发生了什么", "world_get_context", "happened", False),
)}
UNCONFIRMED = "unconfirmed"  # 带 absent_gate 的题型
_PREFIXES = ("block:", "snapshot:")


def question_id(kind: str, drafted_from: str) -> str:
    return "cold-" + sha256(f"{kind}:{drafted_from}".encode()).hexdigest()[:12]


def canonical_key(key: str) -> str:
    """标准出处的键去掉 plan.taken 的 block:、snapshot: 前缀；不是读侧认得的引用形式就报错。"""
    text = key.strip()
    for prefix in _PREFIXES:
        text = text.removeprefix(prefix)
    if not REF.fullmatch(text):
        raise ValueError(f"标准出处的键 {key!r} 不是 event:<id>、<id>@<版本> 或 <id>@<版本>#<块>")
    return text


def item(line: dict[str, Any]) -> dict[str, Any]:
    """一行（起草出的候选或本人挑定的）校验成数据集的一项；不合形状报 ValueError。只留数据集要的字段：
    候选里的 pick 与 local（正文、标题，只在本机）不往外带。"""
    where = line.get("id", "?")
    try:
        source, expected, meta = line["input"], line["expected_output"], line["metadata"]
        kind = KINDS[source["type"]]
        status = line.get("status", "ACTIVE")
        if status not in STATUSES:
            raise ValueError(f"status 只能是 {'、'.join(STATUSES)}")
        if source["tool"] != kind.tool:
            raise ValueError(f"{kind.name} 题走 {kind.tool}，不是 {source['tool']}")
        if not isinstance(source["question"], str) or not source["question"].strip():
            raise ValueError("题目是空的")
        if not isinstance(source["arguments"], dict):
            raise ValueError("arguments 不是对象")
        keys = [canonical_key(key) for key in expected["keys"]]
        if not keys:
            raise ValueError("没有标准出处")
        absent = expected.get("absent_gate")
        if kind.name == UNCONFIRMED and (not isinstance(absent, str) or absent not in gate_kinds()):
            raise ValueError(f"{UNCONFIRMED} 题的 expected_output.absent_gate 要是登记里的门种类，不是 {absent!r}")
        if kind.name != UNCONFIRMED and absent is not None:
            raise ValueError(f"只有 {UNCONFIRMED} 题带 absent_gate")
        if not isinstance(meta["stable"], bool):
            raise ValueError("metadata.stable 不是真假值")
    except KeyError as exc:
        raise ValueError(f"题目 {where}：缺 {exc.args[0]}") from None
    except ValueError as exc:
        raise ValueError(f"题目 {where}：{exc}") from None
    return {"id": line["id"], "status": status,
            "input": {name: source[name] for name in ("question", "type", "subject_id", "tool", "arguments")},
            "expected_output": {"keys": keys, "note": expected.get("note", ""),
                                **({"absent_gate": absent} if absent is not None else {})},
            "metadata": {name: meta.get(name) for name in ("stable", "drafted_from", "drafted_on")}}


def gate_kinds() -> dict[str, str]:
    """登记里 class 为 gate 的事件种类 → 中文名。"""
    return {item["kind"]: item["display_name"] for item in world_v03_registry.registry()["event_kinds"]
            if item["class"] == "gate"}


def langfuse_keys(project: str) -> tuple[str, str]:
    """钥匙只从 ~/.tkos/langfuse/<项目>.{public,secret}-key 读，不打印。"""
    return ((KEYS / f"{project}.public-key").read_text(encoding="utf-8").strip(),
            (KEYS / f"{project}.secret-key").read_text(encoding="utf-8").strip())


def private_dir(path: Path) -> Path:
    """本机放候选与结果的目录：700；已有的也改成 700。"""
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def write_private(path: Path, text: str) -> None:
    """文件 600：先建成 600 再写，不经过一个别人读得到的瞬间。"""
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    path.write_text(text, encoding="utf-8")


_UUID_AT = re.compile(r"^([0-9a-f-]{36})@([1-9][0-9]*)(#.*)?$")


def split_ref(key: str) -> tuple[str, int, str] | None:
    """<id>@<版本>[#块...] 拆成 (id, 版本, 块那一段)；事件键是 None。"""
    match = _UUID_AT.match(key)
    return (match.group(1), int(match.group(2)), match.group(3) or "") if match else None
