"""world_common 的共用件：UTC 时间戳规范写法、取上下文的请求模型、上下文条目的渲染与排序键、角色持有判断。

world 0.1 到 0.3 的模型、读侧和取上下文都建在这些定义上，它们的接受与拒绝规则一变，已落库的时间戳文本、
取上下文接口的 422 边界和上下文裁剪的先后顺序就变。这里直接按放行与拒绝两面钉住，不经任何一个版本的模型。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import TypeAdapter, ValidationError

from memory_service_runtime.governed import world_v01_models, world_v02_models, world_v03_models
from memory_service_runtime.governed.world_common import (
    ContextBudget, Timestamp, WorldContextRequest, holds_role, markdown, moment, utc_text)

CANONICAL = [
    ("2026-01-02T03:04:05Z", "2026-01-02T03:04:05Z"),
    ("2026-01-02T03:04:05+00:00", "2026-01-02T03:04:05Z"),
    ("2026-01-02T11:04:05+08:00", "2026-01-02T03:04:05Z"),
    ("2026-01-02T03:04:05-05:30", "2026-01-02T08:34:05Z"),
    ("2026-01-01T00:30:00+01:00", "2025-12-31T23:30:00Z"),
    ("2026-12-31T23:59:59-12:00", "2027-01-01T11:59:59Z"),
    ("2024-02-29T12:00:00Z", "2024-02-29T12:00:00Z"),
    ("2026-01-02T03:04:05.000000Z", "2026-01-02T03:04:05Z"),
    ("2026-01-02T03:04:05.5Z", "2026-01-02T03:04:05.500000Z"),
    ("2026-01-02T03:04:05.000001Z", "2026-01-02T03:04:05.000001Z"),
    ("2026-01-02T03:04:05.123456+14:00", "2026-01-01T13:04:05.123456Z"),
]
# 形状对但不是一个真实时刻：正则放行，规范化时才拒绝。
NOT_AN_INSTANT = ["2026-13-01T00:00:00Z", "2026-02-29T00:00:00Z", "2026-01-32T00:00:00Z", "2026-01-02T24:00:00Z",
                  "2026-01-02T03:60:00Z"]
# 形状就不对：只有 `YYYY-MM-DDTHH:MM:SS[.f{1,6}](Z|±HH:MM)` 一种写法。
MALFORMED = ["", "bad", "Z", "2026-01-02", "2026-01-02 03:04:05Z", "2026-01-02T03:04:05z", "2026-01-02T03:04:05",
             "2026-01-02T03:04:05+0800", "2026-01-02T03:04:05+08", "2026-01-02T03:04:05.Z",
             "2026-01-02T03:04:05.1234567Z", "20260102T030405Z", " 2026-01-02T03:04:05Z", "2026-01-02T03:04:05Z ",
             "2026-01-02T03:04:05Z\n", "２０２６-01-02T03:04:05Z"]


@pytest.mark.parametrize("written, canonical", CANONICAL)
def test_utc_text_gives_each_instant_one_spelling(written, canonical):
    assert utc_text(written) == canonical
    assert utc_text(canonical) == canonical


def test_utc_text_drops_the_fraction_only_when_it_is_zero():
    assert utc_text("2026-01-02T03:04:05.0Z") == "2026-01-02T03:04:05Z"
    assert utc_text("2026-01-02T03:04:05.1Z") == "2026-01-02T03:04:05.100000Z"


@pytest.mark.parametrize("written", NOT_AN_INSTANT + ["", "bad", "Z"])
def test_utc_text_refuses_what_is_not_an_instant(written):
    with pytest.raises(ValueError):
        utc_text(written)


@pytest.mark.parametrize("written, canonical", CANONICAL)
def test_timestamp_accepts_the_contract_forms_and_normalizes_them(written, canonical):
    assert TypeAdapter(Timestamp).validate_python(written) == canonical


@pytest.mark.parametrize("written", MALFORMED + NOT_AN_INSTANT)
def test_timestamp_refuses_other_spellings_and_impossible_instants(written):
    with pytest.raises(ValidationError):
        TypeAdapter(Timestamp).validate_python(written)


@pytest.mark.parametrize("value", [None, 0, 1.5, True, ["2026-01-02T03:04:05Z"]])
def test_timestamp_refuses_non_strings(value):
    with pytest.raises(ValidationError):
        TypeAdapter(Timestamp).validate_python(value)


def test_every_world_version_writes_times_in_the_same_canonical_form():
    on_behalf_of = {"principal_id": "11111111-2222-3333-4444-5555555555ab", "external_record_id": "r-1",
                    "external_confirmed_at": "2026-01-02T11:04:05.5+08:00"}
    ref = "11111111-2222-3333-4444-5555555555ab@1"
    event = {"category": "other", "subject_refs": [ref], "content": {"text": "x"},
             "occurred_at": "2026-01-02T11:04:05+08:00"}
    assert world_v01_models.WorldRecordEventParams.model_validate(event).occurred_at == "2026-01-02T03:04:05Z"
    for models in (world_v02_models, world_v03_models):
        assert models.OnBehalfOf.model_validate(on_behalf_of).external_confirmed_at == "2026-01-02T03:04:05.500000Z"


def test_a_context_request_needs_only_a_question():
    assert WorldContextRequest.model_validate({"question": "为什么？"}).model_dump(mode="json") == {
        "question": "为什么？", "budget": None, "recent_days": None}


def test_a_context_request_with_everything_reads_back_as_written():
    body = {"question": "为什么要做这件事？", "budget": {"max_chars": 3000, "max_events_per_object": 5}, "recent_days": 7}
    assert WorldContextRequest.model_validate(body).model_dump(mode="json") == body


@pytest.mark.parametrize("question", ["", " ", "\t\n", None, 5, ["q"]])
def test_the_question_is_a_non_blank_string(question):
    with pytest.raises(ValidationError):
        WorldContextRequest.model_validate({"question": question})


def test_the_question_is_required():
    with pytest.raises(ValidationError):
        WorldContextRequest.model_validate({})


def test_the_question_is_capped_at_2000_characters_not_bytes():
    assert WorldContextRequest.model_validate({"question": "界" * 2000}).question == "界" * 2000
    with pytest.raises(ValidationError):
        WorldContextRequest.model_validate({"question": "界" * 2001})


def test_the_recent_window_is_at_most_ten_years():
    assert WorldContextRequest.model_validate({"question": "q", "recent_days": 1}).recent_days == 1
    assert WorldContextRequest.model_validate({"question": "q", "recent_days": 3650}).recent_days == 3650
    for days in (3651, 0, -1, "5", True, 1.0):
        with pytest.raises(ValidationError):
            WorldContextRequest.model_validate({"question": "q", "recent_days": days})


@pytest.mark.parametrize("budget", [{"max_chars": 0}, {"max_events_per_object": 0}, {"max_chars": "5"},
                                    {"max_chars": True}, {"max_chars": 2.0}, {"max_events_per_object": -1},
                                    {"unknown": 1}, 5])
def test_the_budget_is_strict_positive_integers_and_nothing_else(budget):
    with pytest.raises(ValidationError):
        WorldContextRequest.model_validate({"question": "q", "budget": budget})


def test_an_empty_budget_means_the_defaults():
    assert ContextBudget.model_validate({}).model_dump() == {"max_chars": None, "max_events_per_object": None}
    assert WorldContextRequest.model_validate({"question": "q", "budget": {}}).budget == ContextBudget()


def test_a_context_request_refuses_unknown_fields():
    with pytest.raises(ValidationError):
        WorldContextRequest.model_validate({"question": "q", "extra": 1})


def event(key, occurred_at):
    return {"key": key, "kind": "event", "text": key, "occurred_at": occurred_at}


def test_moment_orders_by_instant_not_by_spelling():
    # 按字符串比较 `…05Z` 排在 `…05.5Z` 之后（'Z' 大于 '.'），按时刻则在其前。
    events = [event("late", "2026-01-02T03:04:05.5Z"), event("on_second", "2026-01-02T03:04:05Z"),
              event("micro", "2026-01-02T03:04:05.000001Z")]
    assert [item["key"] for item in sorted(events, key=moment)] == ["on_second", "micro", "late"]
    assert [item["key"] for item in sorted(events, key=moment, reverse=True)] == ["late", "micro", "on_second"]


def test_moment_reads_offsets_as_the_instants_they_name():
    # 按字符串比较是 utc、本地十点、本地十二点；按时刻是本地十点（02:00Z）、utc（03:04Z）、本地十二点（04:04Z）。
    events = [event("utc", "2026-01-02T03:04:05Z"), event("noon", "2026-01-02T12:04:05+08:00"),
              event("ten", "2026-01-02T10:00:00+08:00")]
    assert [item["key"] for item in sorted(events, key=moment)] == ["ten", "utc", "noon"]


def test_moment_breaks_a_tie_by_key():
    events = [event("z", "2026-01-02T03:04:05Z"), event("a", "2026-01-02T11:04:05+08:00")]
    assert [item["key"] for item in sorted(events, key=moment)] == ["a", "z"]
    assert moment(events[0])[1] == "z"


def entry(key, kind, text):
    return {"key": key, "kind": kind, "text": text}


def test_markdown_joins_entries_with_a_blank_line():
    assert markdown([entry("t", "title", "# 上下文"), entry("a", "block", "甲")]) == "# 上下文\n\n甲"
    assert markdown([]) == ""


def test_markdown_puts_the_lead_after_the_titles_and_renders_it_from_the_kept_keys():
    entries = [entry("t", "title", "# 上下文"), entry("a", "block", "甲"), entry("b", "block", "乙")]
    seen = []

    def lead(keys):
        seen.append(keys)
        return "指引：" + "、".join(sorted(keys))

    assert markdown(entries, lead) == "# 上下文\n\n指引：a、b、t\n\n甲\n\n乙"
    assert seen == [{"t", "a", "b"}]
    assert markdown(entries[1:], lead) == "指引：a、b\n\n甲\n\n乙"


class Connection:
    def __init__(self, found):
        self.found, self.statements = found, []

    def execute(self, sql, params):
        self.statements.append(params)
        return SimpleNamespace(fetchone=lambda: (1,) if self.found else None)


@pytest.mark.parametrize("found", [True, False])
def test_holds_role_is_whether_an_assignment_row_comes_back_for_this_scope_principal_domain_and_role(found):
    conn = Connection(found)
    assert holds_role(conn, SimpleNamespace(scope_id="scope-1"), "person-1", "domain-1", "OWNER") is found
    assert conn.statements == [("scope-1", "person-1", "domain-1", "OWNER")]
