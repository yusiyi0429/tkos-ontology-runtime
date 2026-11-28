"""上下文包的索引行与引用行（迁移 0070，ADR-0030）：整包到期删除之后留下来的那部分。

一个包一行索引（不存提问原文，只存摘要）加它给 Agent 看过的每个引用一行。取上下文在落包的同一事务里写
（world_v03_context），控制面的补齐与到期清理也用这里的算法，三处算出来的必须一样。无版本号：0.1、0.2、0.3 的包形状
都认（0.1 的事件只带 event_id，没有 ref）。
"""
from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from . import canon


def content_digest(pack: dict[str, Any], plan: dict[str, Any], coverage: dict[str, Any],
                   budget: dict[str, Any]) -> str:
    """整包的摘要：包表的四列合起来按 tkos-json-v1 算。清理前用它核对库里的包没变，也能核对一份库外副本是不是原包。"""
    return canon.digest({"pack": pack, "plan": plan, "coverage": coverage, "budget": budget})


def citations(pack: dict[str, Any]) -> set[str]:
    """包里给 Agent 看过的引用：出发对象，每个 ``ref`` 键的字符串值，每个 ``event_id`` 键的字符串值写成 ``event:<id>``。"""
    found = {pack["start"]}

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "ref" and isinstance(item, str):
                    found.add(item)
                elif key == "event_id" and isinstance(item, str):
                    found.add(f"event:{item}")
                else:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(pack)
    return found


def write(conn: Any, *, scope_id: Any, context_pack_id: Any, principal_id: Any, object_id: Any, created_at: Any,
          question: str, pack: dict[str, Any], plan: dict[str, Any], coverage: dict[str, Any],
          budget: dict[str, Any]) -> None:
    """给一个包写索引行与引用行，在调用方的事务里。"""
    conn.execute(
        """INSERT INTO gov_world_context_pack_index (context_pack_id, scope_id, principal_id, object_id, created_at,
                                                     coverage, used_chars, content_digest, question_digest)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (context_pack_id, scope_id, principal_id, object_id, created_at,
         Jsonb({name: entry["answered"] for name, entry in coverage.items()}), budget["used_chars"],
         content_digest(pack, plan, coverage, budget), canon.digest(question)))
    conn.execute(
        """INSERT INTO gov_world_context_pack_refs (scope_id, context_pack_id, ref)
           SELECT %s, %s, unnest(%s::text[])""",
        (scope_id, context_pack_id, sorted(citations(pack))))
