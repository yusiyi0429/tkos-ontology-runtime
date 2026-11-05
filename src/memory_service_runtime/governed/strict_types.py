"""各协议版本共用的严格标量与模型基类。

World 0.2、0.3 的模型和其他协议版本用的是同一份定义，它们不属于任何一个协议家族，
所以放在这里，不放在某个家族的 `*_models` 里：家族退役时，这里不跟着删。
本模块只依赖 pydantic，不引用 governed 里的任何模块。
"""
from __future__ import annotations

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
)
from typing_extensions import Annotated as TypingAnnotated


def _reject_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("all-whitespace string is not allowed")
    return value


NEStr = TypingAnnotated[
    str,
    StringConstraints(min_length=1, pattern=r"\S"),
    AfterValidator(_reject_blank),
]
PositiveInt = TypingAnnotated[StrictInt, Field(ge=1)]


def _canonical_uuid(value: str) -> str:
    from uuid import UUID
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError(f"invalid UUID: {value!r}") from exc
    if str(parsed) != value:
        raise ValueError(
            f"non-canonical UUID representation {value!r}; expected {str(parsed)!r}"
        )
    return value


# 只接受小写连字符规范形 UUID，避免摘要输入被模型无声改写（对齐冻结 C05/C14）。
CanonicalUUID = TypingAnnotated[
    str,
    StringConstraints(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
    ),
    AfterValidator(_canonical_uuid),
]

_STRICT = ConfigDict(extra="forbid", allow_inf_nan=False)


class StrictModel(BaseModel):
    model_config = _STRICT
