"""各协议版本共用的严格标量与模型基类。

World 0.2、0.3 的模型和其他协议版本用的是同一份定义，它们不属于任何一个协议家族，
所以放在这里，不放在某个家族的 `*_models` 里：家族退役时，这里不跟着删。
本模块只依赖 pydantic，不引用 governed 里的任何模块。
"""
from __future__ import annotations

from typing import Any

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


def _absent_is_not_a_default(schema: dict[str, Any]) -> None:
    for prop in schema.get("properties", {}).values():
        prop.pop("default", None)


class ResponseModel(BaseModel):
    """响应模型的基类（#20）：路由带 response_model 与 response_model_exclude_unset=True。

    FastAPI 先拿模型校验路由返回的 dict，再按模型序列化：多一个键、少一个必填键、类型不对都是 500，所以有库测试走到的
    每个响应都在核对模型是不是准确的。值本来就是 JSON 原生的（db.jsonable 已把 UUID、时刻转成文本），所以 id 与时刻
    写 str，不用 UUID、datetime，免得被重新格式化。有默认值的字段只表示「有的路径不给这个键」：exclude_unset 让它缺省时
    照旧不出现，默认值本身不会返回，契约里也不写。allow_inf_nan=False 与请求模型一致（test_governed_invariants 查
    models 与 world_v0*_models 里的每个模型）；响应里的 NaN 本来就过不了 JSONResponse（allow_nan=False），不改行为。"""
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False,
                              json_schema_extra=_absent_is_not_a_default)
