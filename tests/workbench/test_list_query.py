"""游标编解码与查询参数检查的纯逻辑测试（无数据库）。

list_query 是 workbench、world 列表与各路由共用的一份，拒绝规则一变，所有列表接口的 422 边界就变。
"""
from __future__ import annotations

import base64
import json

import pytest

from memory_service_runtime.governed import list_query
from memory_service_runtime.governed.errors import GovernedError

from fakes import CTX, uid


def encode_raw(body) -> str:
    return base64.urlsafe_b64encode(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).decode()


def test_cursor_roundtrip_preserves_filters_and_key():
    filters = {"domain_id": uid(1), "object_type": None}
    cursor = list_query.encode_cursor("objects", CTX, filters, ["2026-09-01T00:00:00+00:00", uid(2)])
    assert list_query.decode_cursor(cursor, "objects", CTX, filters) == ["2026-09-01T00:00:00+00:00", uid(2)]
    assert list_query.decode_cursor(None, "objects", CTX, filters) is None


def _valid_body(**overrides):
    body = {"v": 1, "ep": "domains", "scope": CTX.scope_id, "pid": CTX.principal_id,
            "f": {}, "k": [uid(3)]}
    body.update(overrides)
    return body


@pytest.mark.parametrize("cursor", [
    "!!!not-base64!!!",
    base64.urlsafe_b64encode(b"not json").decode(),
    base64.urlsafe_b64encode(b"[1, 2]").decode(),
    base64.urlsafe_b64encode(b'{"v": 1}').decode(),
    encode_raw(_valid_body(v=2)),
    encode_raw(_valid_body(v=True)),   # JSON true 不是 v1
    encode_raw(_valid_body(v=1.0)),    # JSON 1.0 不是 integer 1
    encode_raw(_valid_body(v="1")),
    encode_raw(_valid_body(ep="objects")),
    encode_raw(_valid_body(scope=uid(9999))),
    encode_raw(_valid_body(pid=uid(9998))),
    encode_raw(_valid_body(f={"domain_id": uid(1)})),
    encode_raw(_valid_body(k="not-a-list")),
    encode_raw(_valid_body(extra="field")),
    encode_raw(_valid_body())[:-4] + "====" + "A" * 5000,
    "A" * (list_query.MAX_CURSOR_LENGTH + 1),
])
def test_malicious_or_foreign_cursors_are_invalid_request(cursor):
    with pytest.raises(GovernedError) as caught:
        list_query.decode_cursor(cursor, "domains", CTX, {})
    assert caught.value.code == "INVALID_REQUEST"
    assert caught.value.status == 422


def test_cursor_from_another_endpoint_is_rejected():
    cursor = list_query.encode_cursor("domains", CTX, {}, [uid(3)])
    with pytest.raises(GovernedError) as caught:
        list_query.decode_cursor(cursor, "objects", CTX, {"domain_id": uid(1), "object_type": None})
    assert caught.value.code == "INVALID_REQUEST"


def test_cursor_wire_form_is_unchanged():
    # 已签发给客户端的书签要继续能用：键排序、紧凑分隔符、url-safe base64。
    cursor = list_query.encode_cursor("domains", CTX, {}, [uid(3)])
    assert json.loads(base64.urlsafe_b64decode(cursor)) == _valid_body()
    assert list_query.decode_cursor(encode_raw(_valid_body()), "domains", CTX, {}) == [uid(3)]


def test_key_uuid_normalises_and_rejects_non_uuid():
    assert list_query.key_uuid(uid(255).upper()) == uid(255)
    for bad in ("nope", 5, None):
        with pytest.raises(GovernedError) as caught:
            list_query.key_uuid(bad)
        assert caught.value.code == "INVALID_REQUEST"


def test_key_timestamp_requires_an_aware_iso_string():
    parsed = list_query.key_timestamp("2026-09-01T00:00:00Z")
    assert parsed.utcoffset().total_seconds() == 0
    for bad in ("2026-09-01T00:00:00", "yesterday", 5, None):
        with pytest.raises(GovernedError) as caught:
            list_query.key_timestamp(bad)
        assert caught.value.code == "INVALID_REQUEST"


class _Params:
    def __init__(self, items):
        self._items = items

    def multi_items(self):
        return self._items


def test_strict_query_allows_only_listed_non_repeated_parameters():
    list_query.strict_query(_Params([]), {"limit", "cursor"})
    list_query.strict_query(_Params([("limit", "5")]), {"limit", "cursor"})
    for items in ([("other", "1")], [("limit", "1"), ("limit", "2")]):
        with pytest.raises(GovernedError) as caught:
            list_query.strict_query(_Params(items), {"limit", "cursor"})
        assert (caught.value.code, caught.value.status) == ("INVALID_REQUEST", 422)
