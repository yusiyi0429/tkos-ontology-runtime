"""按对象查事件的读法（迁移 0061，需求 A5）：走 gov_world_event_subjects 的 btree，不用 subject_refs 的 jsonb 运算符。

应用角色在 RLS 下，jsonb 的 ``@>``、``->>`` 不是 leakproof，数据库不许把它们推到行级安全条件下面当索引条件，只能按 scope 扫
全部事件再逐行过滤；text、uuid 的等值是 leakproof，可以。所以按对象找事件的新查询都用这里的条件。表由 gov_world_events 上的
触发器随事件同事务写入，不需要写路径配合。无版本号：0.2、0.3 的读侧都可以用，冻结的 0.2 模块不改。
"""
from __future__ import annotations

from typing import Any


def mentions(ctx: Any, object_id: str, *, alias: str = "e", ordinal: int | None = None) -> tuple[str, list[Any]]:
    """事件 alias 的 subject_refs 钉着该对象的条件（SQL 片段与参数）：ordinal 不给是任一项（含它的组件），给了只看
    subject_refs 的这一项（0 是事件的目标，1 是快照的主体、问题的主受影响对象）。
    语义同 ``subject_refs @> [{"object_id": ...}]`` 与 ``subject_refs->N->>'object_id' = ...``。"""
    clause = (f"{alias}.event_id IN (SELECT s.event_id FROM gov_world_event_subjects s "
              "WHERE s.scope_id=%s AND s.object_id=%s")
    params: list[Any] = [ctx.scope_id, object_id]
    if ordinal is not None:
        clause += " AND s.ordinal=%s"
        params.append(ordinal)
    return clause + ")", params
