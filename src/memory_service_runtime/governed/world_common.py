"""world 各契约版本共用的件：UTC 时间戳的规范写法、取上下文的请求模型、上下文条目的渲染与排序键、角色持有判断。

不带版本号，因为 0.2、0.3 都直接用它们：放在某个版本的模块里，那个版本一退役，其余版本就起不来。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Callable, Optional

from pydantic import AfterValidator, Field, StringConstraints

from .strict_types import NEStr, PositiveInt, StrictModel


def utc_text(value: str) -> str:
    """时间戳规范成 UTC 文本 `YYYY-MM-DDTHH:MM:SS[.ffffff]Z`，同一时刻只有一种写法（契约第 7 节）。"""
    moment = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    text = moment.strftime("%Y-%m-%dT%H:%M:%S")
    return text + (f".{moment.microsecond:06d}" if moment.microsecond else "") + "Z"


Timestamp = Annotated[str, StringConstraints(
    pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})$"),
    AfterValidator(utc_text)]


class ContextBudget(StrictModel):
    """取上下文的预算：渲染后 Markdown 的字符数与每个对象的事件条数上限；不给按默认。"""
    max_chars: Optional[PositiveInt] = None
    max_events_per_object: Optional[PositiveInt] = None


class WorldContextRequest(StrictModel):
    """取上下文（票 #25）：要回答的问题必填；预算与近期事件的天数不给按默认。每次调用落一行，问题与窗口都有上限。"""
    question: Annotated[NEStr, StringConstraints(max_length=2000)]
    budget: Optional[ContextBudget] = None
    recent_days: Optional[Annotated[PositiveInt, Field(le=3650)]] = None


def markdown(items: list[dict[str, Any]], lead: Callable[[set[str]], str] | None = None) -> str:
    texts = [item["text"] for item in items]
    if lead is not None:  # 紧跟标题，由留下的条目渲染
        texts.insert(sum(item["kind"] == "title" for item in items), lead({item["key"] for item in items}))
    return "\n\n".join(texts)


def moment(item: dict[str, Any]) -> tuple[datetime, str]:
    # UTC 规范文本按字符串比较不保序（同一秒里 …00Z 排在 …00.5Z 之后），比较前先解析。
    return datetime.fromisoformat(item["occurred_at"].replace("Z", "+00:00")), item["key"]


def holds_role(conn: Any, ctx: Any, principal_id: str, domain_id: str, role: str) -> bool:
    """该身份当前在该域持有这个角色（生效中的指派）。"""
    return conn.execute(
        """SELECT 1 FROM gov_role_assignments
            WHERE scope_id=%s AND principal_id=%s AND domain_id=%s AND role=%s AND active
              AND valid_from<=clock_timestamp() AND (valid_to IS NULL OR clock_timestamp()<valid_to)""",
        (ctx.scope_id, principal_id, domain_id, role)).fetchone() is not None
