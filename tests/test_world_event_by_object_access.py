"""按对象查事件只许走 gov_world_event_subjects（迁移 0061）：新写的读侧不能再用 subject_refs 的 jsonb 运算符当筛选条件。

应用角色在 RLS 下，``subject_refs @> ...`` 与 ``subject_refs->N->>'object_id' = ...`` 推不到行级安全条件下面，每次都扫整个
scope 的事件（见 world_event_subjects）。这条测试按源码文本数这两种写法在非冻结模块里的出现次数，和下面的清单对不上就失败：
新增一处要么改用 ``mentions``，要么在清单里写明为什么这一处不会扫全表。不连数据库。
"""
from __future__ import annotations

from pathlib import Path
import re

GOVERNED = Path(__file__).resolve().parents[1] / "src" / "memory_service_runtime" / "governed"
JSONB_PREDICATE = re.compile(r"subject_refs\s*@>|subject_refs\s*->\s*\d\s*->>\s*'object_id'\s*(?:=|<>)"
                             r"|content\s*->\s*'refs'\s*@>")  # 按被引用的事件找走 gov_world_event_citations（迁移 0064）
# 0.1、0.2 的读写模块已冻结（ADR-0011 决定 1），不改。
FROZEN = re.compile(r"world_v0[12](_|\.py)")
# 允许保留的出现次数：文件名 -> (次数, 为什么不会扫全表)
ALLOWED = {
    "world_v03.py": (2, "core_battle.marked 的 kind 条件走迁移 0062 的 (scope_id, kind)；review.confirmed 的 event_id 条件走主键"),
    "world_v03_context.py": (1, "_carried_issue 每个待带入的问题一次，gate 事件的 kind 条件走迁移 0062 的 (scope_id, kind)"),
}


def test_no_new_jsonb_subject_filters_outside_the_frozen_modules() -> None:
    found = {}
    for path in sorted(GOVERNED.glob("*.py")):
        if FROZEN.search(path.name) or path.name == "world_event_subjects.py":  # 后者的文档字符串在讲这两种写法
            continue
        count = len(JSONB_PREDICATE.findall(path.read_text(encoding="utf-8")))
        if count:
            found[path.name] = count
    assert found == {name: count for name, (count, _) in ALLOWED.items()}, (
        "按对象查事件请用 world_event_subjects.mentions；确实不会扫全表的，写进 ALLOWED 并说明原因")

