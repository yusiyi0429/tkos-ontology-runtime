"""列表读取共用的游标与查询参数检查。

游标是不签名的不透明书签：绑定端点、主体、scope、过滤条件，以及适用时的来源 revision，
每翻一页都重查当前授权。被泄漏或重放的书签因此不能放宽访问，但它不是防篡改的审计凭证
（见 docs/workbench-read-api.md）。

World 0.2、0.3 的列表与各路由都从这里取游标和查询参数检查。本模块只依赖 errors，
不引用任何协议家族、工作台或读取层：家族退役时，这里不跟着删。
"""
from __future__ import annotations

import base64
import binascii
from datetime import datetime
import json
from typing import Any
from uuid import UUID

from .errors import GovernedError

MAX_CURSOR_LENGTH = 4096


def invalid_cursor() -> GovernedError:
    return GovernedError("INVALID_REQUEST", "The supplied cursor is not valid for this read.", status=422)


def encode_cursor(endpoint: str, ctx: Any, filters: dict[str, Any], key: list[Any]) -> str:
    body = {"v": 1, "ep": endpoint, "scope": ctx.scope_id, "pid": ctx.principal_id,
            "f": filters, "k": key}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return base64.urlsafe_b64encode(raw).decode()


def decode_cursor(cursor: str | None, endpoint: str, ctx: Any, filters: dict[str, Any]) -> list[Any] | None:
    """Return the raw key list, or None for the first page; never leaks why it failed."""
    if cursor is None:
        return None
    if not isinstance(cursor, str) or not cursor or len(cursor) > MAX_CURSOR_LENGTH:
        raise invalid_cursor()
    try:
        raw = base64.b64decode(cursor.encode("ascii"), altchars=b"-_", validate=True)
        body = json.loads(raw)
    except (ValueError, binascii.Error, UnicodeDecodeError, UnicodeEncodeError):
        raise invalid_cursor() from None
    if (not isinstance(body, dict) or set(body) != {"v", "ep", "scope", "pid", "f", "k"}
            or type(body["v"]) is not int or body["v"] != 1
            or not isinstance(body["ep"], str) or body["ep"] != endpoint
            or body["scope"] != ctx.scope_id or body["pid"] != ctx.principal_id
            or body["f"] != filters or not isinstance(body["k"], list)):
        raise invalid_cursor()
    return body["k"]


def key_uuid(value: Any) -> str:
    if not isinstance(value, str):
        raise invalid_cursor()
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise invalid_cursor() from None


def key_timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise invalid_cursor()
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        raise invalid_cursor() from None
    if parsed.tzinfo is None:
        raise invalid_cursor()
    return parsed


def strict_query(raw_params: Any, allowed: set[str]) -> None:
    """Reject unknown or repeated query parameters; allowlist only."""
    seen: set[str] = set()
    for key, _value in raw_params.multi_items():
        if key not in allowed or key in seen:
            raise GovernedError("INVALID_REQUEST", "The request does not satisfy the command schema.", status=422)
        seen.add(key)
