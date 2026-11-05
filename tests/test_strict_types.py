"""strict_types 的四个共用定义：规范 UUID、非空白字符串、严格正整数、禁止多余字段与 NaN。

World 0.2、0.3 与其他协议版本的模型都建在这四个定义上，它们的拒绝规则一变，已落库的载荷校验就变。
这里直接按拒绝/放行两面钉住，不经任何协议家族的模型。
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from memory_service_runtime.governed.strict_types import CanonicalUUID, NEStr, PositiveInt, StrictModel

GOOD_UUID = "11111111-2222-3333-4444-5555555555ab"


class Probe(StrictModel):
    uid: CanonicalUUID
    text: NEStr
    n: PositiveInt


def probe(**override):
    return Probe.model_validate({"uid": GOOD_UUID, "text": "x", "n": 1, **override})


def test_valid_values_pass_unchanged():
    assert probe().model_dump() == {"uid": GOOD_UUID, "text": "x", "n": 1}
    assert probe(text="  留白在两侧  ").text == "  留白在两侧  "


@pytest.mark.parametrize("uid", [
    GOOD_UUID.upper(), "{" + GOOD_UUID + "}", GOOD_UUID.replace("-", ""), "urn:uuid:" + GOOD_UUID, "nope", 5,
])
def test_uuid_must_be_the_lowercase_hyphenated_form(uid):
    with pytest.raises(ValidationError):
        probe(uid=uid)


@pytest.mark.parametrize("text", ["", " ", "\t\n", 1, None])
def test_text_must_be_a_non_blank_string(text):
    with pytest.raises(ValidationError):
        probe(text=text)


@pytest.mark.parametrize("n", [0, -1, True, 1.0, "1", None])
def test_positive_int_is_strict(n):
    with pytest.raises(ValidationError):
        probe(n=n)


class Floaty(StrictModel):
    x: float


def test_models_reject_unknown_fields():
    with pytest.raises(ValidationError):
        probe(extra=1)


@pytest.mark.parametrize("x", [float("nan"), float("inf"), float("-inf")])
def test_models_reject_non_finite_floats(x):
    with pytest.raises(ValidationError):
        Floaty.model_validate({"x": x})
    assert Floaty.model_validate({"x": 1.5}).x == 1.5
