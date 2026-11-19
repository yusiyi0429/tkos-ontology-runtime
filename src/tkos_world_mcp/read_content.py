"""返回里带着内容回来的引用与事件（_content）：world-mcp 运行日志与工具节点的 read_refs、read_event_ids，runtime-api
直调读的请求节点上的同名两项（memory_service_runtime.tracing.read_content），用的是这同一份判据。

从 server.py、tools_v02.py 原样挪来（11/19）。runtime-api 进程也 import 这个模块，所以只用标准库，不 import mcp、httpx、
jsonschema、anyio。引用的业务形式见契约第 5 节：0.1 只有对象与块（server 的 _REF）；0.2、0.3 另有组件与事件两种
（REF、COMPONENT）。
"""
from __future__ import annotations

import re
from typing import Any

_UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_VERSION, _BLOCK, _COMPONENT = "@[1-9][0-9]*", "#[a-z][a-z0-9_]*", "/[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"
REF = re.compile(f"{_UUID}{_VERSION}(?:{_BLOCK}(?:{_COMPONENT})?)?|event:{_UUID}")
COMPONENT = re.compile(f"{_UUID}{_VERSION}{_BLOCK}{_COMPONENT}")


def _event_ids(value: Any) -> set[str]:
    if isinstance(value, dict):
        found = {value["event_id"]} if isinstance(value.get("event_id"), str) else set()
        return found.union(*(_event_ids(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_event_ids(item) for item in value))
    return set()


def _content(value: Any, ref: re.Pattern[str], component: re.Pattern[str] | None) -> tuple[set[str], set[str]]:
    """返回里带着内容回来的引用与事件：对象视图（带块的对象、取对象顺带的最新快照、上下文包里一层的对象与状态）、
    块视图、块里的组件视图（0.2）、事件视图。块内引用、关系、referenced_by、supersedes、生命周期里钉的事件只以引用
    形式出现，不算读到；0.2 的投影项里只给标题与引用的下级对象（给了正文的组件照算读到）与形成时带入的长期目标
    （只给对象表头、不带块的内容）也一样（#84）。ref 是这个契约版本的引用形式，component 是组件形式（0.1 没有，为 None）。"""
    refs: set[str] = set()
    events: set[str] = set()

    def walk(item: Any) -> None:
        if isinstance(item, list):
            for entry in item:
                walk(entry)
            return
        if not isinstance(item, dict):
            return
        # 对象视图（带 object_id 与 version）、包里的状态（带 ref 与块）、包里一层的对象（带 ref 与标题）；
        # 包里的一层本身也带块，但它没有 ref，也没有 object_id，不算一个对象。
        if isinstance(item.get("blocks"), list) and {"object_id", "version"} <= item.keys():
            refs.add(f"{item['object_id']}@{item['version']}")
        elif isinstance(item.get("blocks"), list) and "ref" in item or {"title", "ref"} <= item.keys():
            refs.add(str(item["ref"]))
        if {"empty", "text", "ref"} <= item.keys() and ref.fullmatch(str(item["ref"])):  # 块视图（空块读到的是标准句）
            refs.add(item["ref"])
        if component and {"id", "type", "ref"} <= item.keys() and component.fullmatch(str(item["ref"])):
            refs.add(item["ref"])  # 组件视图：随所在的块带着内容回来
        if isinstance(item.get("event_id"), str) and "occurred_at" in item:  # 事件视图
            events.add(item["event_id"])
        for key, entry in item.items():
            if key == "projection" and isinstance(entry, dict):
                # 投影项（0.2）：下级对象只给标题与引用，只以引用形式出现；给了正文的组件照组件视图算读到。
                walk([part for child in entry.get("items") or [] for part in child.get("components") or []])
            elif key == "long_term_goals" and isinstance(entry, list):
                # 形成时带入的长期目标（0.2）：只给对象表头与定义类块的引用、不带块的内容，表头只以引用形式出现。
                walk([part for goal in entry if isinstance(goal, dict) for part in goal.values()])
            else:
                walk(entry)

    walk(value)
    return refs, events
