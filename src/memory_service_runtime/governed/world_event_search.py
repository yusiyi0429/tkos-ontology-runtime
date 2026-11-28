"""事件检索（#201，ADR-0012）：``GET /v1/world/events`` 跨对象查事件，分页。

在锁版契约 tkos.world/0.3 之外：只读，不改任何写入与事件语义，不动绑定门、profile 与登记。每条事件与取事件（契约
第 15.1 节）是同一个投影，由 world_v03_readers 的 ``event_rows``、``event_views`` 给出：迟记、被更正与被撤回关系、代记
信息、产生它的动作都一样。

- 读的是本 scope 里按 0.2、0.3 记下的事件（``ERAS``，0.3 读侧解释的两段）；0.1 的事件行不在其内。读权限同取事件：scope
  内有任一生效指派即可读，没有是 403。装了读策略的 scope（ADR-0029）按路由开的 ``Reading``（world_read_policy）收窄：
  enforce 时只列任一主体对象是 full 的事件，``subject`` 要 full、``cites`` 要可见，否则 404，``q`` 只在可见事件里匹配，
  不给总数；引用它的事件（cited_by）只留可见的。
- 筛选都可以不给、可以组合：
  - ``category``：外部事件的类别，取登记里的六类；
  - ``occurred_from``、``occurred_to``：发生时刻的起止，带时区，两端都含；
  - ``subject``：对象 id，subject_refs 含这个对象或它的组件；须是本 scope 的 world 对象（否则 404，同取事件）；
  - ``principal``：记录者；``on_behalf_of``：被代记的人；
  - ``cites``：一条事件，写事件 id 或引用形式 ``event:<事件 id>``，须是本 scope 的事件（否则 404）。取三样，只看一层：
    这条事件本身；content.refs 引用了它的事件；supersedes_event_id 指向它的事件，也就是更正它的外部事件，以及撤回它的
    门事件、生命周期事件。其余筛选对这几条照样生效；
  - ``q``：content.text 里的子串，原样匹配（区分大小写，中文不分词）。
- 迟记按 ``event_rows``：给了 subject 按它算，与取事件逐条相同；没给按这条事件自己挂的任一对象算。enforce 时只比调用者
  看得见的事件（``late_among``），看不见的事件不让迟记变真。
- 分页同列对象：``limit``（1 至 100，默认 50）与不透明的 ``cursor``（上一页的 next_cursor，绑定端点、scope、调用者与
  筛选）；按发生时刻、记录时刻、事件 id 升序。返回 ``{"items": [...], "next_cursor"}``。
- 子串与类别是扫本 scope 的事件行；按 ``subject`` 找走 gov_world_event_subjects 的索引（迁移 0061），按 ``cites`` 找引用
  它的事件走 gov_world_event_citations（迁移 0064）。
"""
from __future__ import annotations

from typing import Any
import uuid

from . import db, list_query, world_read_policy
from . import world_v03_registry as world_registry
from .errors import GovernedError
from .world_common import utc_text
from .world_v03_readers import ERAS, event_rows, event_views, mentions

ENDPOINT = "world_events"
# 查询参数的白名单：不认识的与重复的参数一律 INVALID_REQUEST，不静默忽略（同列对象）。
QUERY = frozenset({"category", "occurred_from", "occurred_to", "subject", "principal", "on_behalf_of", "cites", "q",
                   "limit", "cursor"})


def _invalid(message: str) -> GovernedError:
    return GovernedError("INVALID_REQUEST", message, status=422)


def categories() -> list[str]:
    """外部事件的六类，取 0.3 登记（与 0.2 相同）。"""
    return [item["id"] for item in world_registry.registry()["event_attribute_values"]["category"]]


def _event_id(value: str | None) -> str | None:
    """cites 收事件 id，也收引用的业务形式 event:<事件 id>（读回与取上下文里事件都这样写）。"""
    if value is None:
        return None
    try:
        return str(uuid.UUID(value.removeprefix("event:")))
    except ValueError:
        raise _invalid("cites is an event id or event:<event id>.") from None


def filters(*, category: str | None = None, occurred_from: Any = None, occurred_to: Any = None, subject: Any = None,
            principal: Any = None, on_behalf_of: Any = None, cites: str | None = None,
            q: str | None = None) -> dict[str, Any]:
    """请求参数 → 筛选，写成规范形式（时刻是 UTC 文本，id 是小写 UUID），游标按它绑定；不连库就能判的在这里拒绝。"""
    if category is not None and category not in categories():
        raise _invalid(f"category is one of {', '.join(categories())}.")
    if occurred_from is not None and occurred_to is not None and occurred_from > occurred_to:
        raise _invalid("occurred_from must not be later than occurred_to.")
    return {"category": category,
            "occurred_from": occurred_from and utc_text(occurred_from.isoformat()),
            "occurred_to": occurred_to and utc_text(occurred_to.isoformat()),
            "subject": subject and str(subject), "principal": principal and str(principal),
            "on_behalf_of": on_behalf_of and str(on_behalf_of), "cites": _event_id(cites), "q": q}


def _cursor_key(ctx: Any, given: dict[str, Any], cursor: str | None) -> list[Any] | None:
    """游标里是上一页最后一条的（发生时刻, 记录时刻, 事件 id）；须是本端点、本 scope、本调用者、同一组筛选签出的。"""
    raw = list_query.decode_cursor(cursor, ENDPOINT, ctx, given)
    if raw is None:
        return None
    if len(raw) != 3:
        raise _invalid("The supplied cursor is not valid for this read.")
    return [list_query.key_timestamp(raw[0]), list_query.key_timestamp(raw[1]), list_query.key_uuid(raw[2])]


def find_events(conn: Any, ctx: Any, given: dict[str, Any], limit: int, cursor: str | None, *,
                reading: world_read_policy.Reading) -> dict[str, Any]:
    db._assignments(conn, ctx)  # scope 内没有任何生效指派的调用者是 403（同取事件）
    if given["subject"] is not None:
        reading.require_full(given["subject"])  # 不是本 scope 的 world 对象、看不见的是 404（同取事件）
    if given["cites"] is not None:
        if conn.execute("SELECT 1 FROM gov_world_events WHERE scope_id=%s AND event_id=%s",
                        (ctx.scope_id, given["cites"])).fetchone() is None:
            raise GovernedError("NOT_FOUND")
        reading.require_event(given["cites"])
    key = _cursor_key(ctx, given, cursor)
    where, params = ["e.contract_version = ANY(%s)"], [ERAS]
    for clause, value in (("e.category = %s", given["category"]),
                          ("e.occurred_at >= %s::timestamptz", given["occurred_from"]),
                          ("e.occurred_at <= %s::timestamptz", given["occurred_to"]),
                          ("e.principal_id = %s::uuid", given["principal"]),
                          ("e.on_behalf_of = %s::uuid", given["on_behalf_of"]),
                          ("strpos(e.content->>'text', %s) > 0", given["q"])):
        if value is not None:
            where.append(clause)
            params.append(value)
    if given["subject"] is not None:
        clause, clause_params = mentions(ctx, given["subject"])
        where.append(clause)
        params.extend(clause_params)
    if given["cites"] is not None:
        where.append("""(e.event_id = %s::uuid OR e.supersedes_event_id = %s::uuid OR e.event_id IN (
                          SELECT c.event_id FROM gov_world_event_citations c
                           WHERE c.scope_id=%s AND c.cited_event_id=%s))""")
        params.extend([given["cites"], given["cites"], ctx.scope_id, given["cites"]])
    if key is not None:
        where.append("(e.occurred_at, e.recorded_at, e.event_id) > (%s::timestamptz, %s::timestamptz, %s::uuid)")
        params.extend(key)
    visible = reading.events_condition("e")
    if visible is not None:
        where.append(visible[0])
        params.extend(visible[1])
    rows = event_rows(conn, ctx, " AND ".join(where), params, about=given["subject"], limit=limit + 1,
                      late_among=reading.events_condition("x"))
    more, rows = len(rows) > limit, reading.searched(rows[:limit])
    last = rows[-1] if rows else None
    return {"items": reading.event_views(event_views(conn, ctx, rows)),
            "next_cursor": list_query.encode_cursor(ENDPOINT, ctx, given, [
                last["occurred_at"], last["recorded_at"], last["event_id"]]) if more and last else None}
