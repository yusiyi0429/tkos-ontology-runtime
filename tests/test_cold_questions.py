"""冷问题回归集（scripts/cold_questions/）：起草、挑定后推数据集的计划、取材层的命中判据、两次对比。

不连库、不连 Langfuse。命中判据另按取上下文渲染器（world_v03_context）的真实输出核；经远程 MCP 调工具的那一段在进程里
起 tkos-world-mcp-remote，让它打一个假的 HTTP 面，和 Agent 走的是同一条路。
"""
from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import UUID

import pytest

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "scripts" / "cold_questions"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"cold_questions_{name}", HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 要在 sys.modules 里找到模块
    spec.loader.exec_module(module)
    return module


draft, run, sync, compare = (_load(name) for name in ("draft", "run", "sync", "compare"))
cold = sys.modules["cold"]


def u(n: int) -> str:
    return str(UUID(int=n))


COMPANY, STRATEGY, LTG, PG, MISSION, TASK, SNAP, SNAP_OLD = (u(n) for n in range(1, 9))
MEET, MEET_OUT, NOTE, CORR, GATE, TEST_MEET, OLD_MEET = (u(n) for n in range(101, 108))
SINCE, UNTIL = "2026-11-12T16:00:00+00:00", "2026-11-19T16:00:00+00:00"


def obj(object_id, object_type, version, title, refs=None, **extra):
    return {"t": "object", "object_id": object_id, "object_type": object_type, "version": version, "title": title,
            "subject_id": None, "as_of": None, "refs": refs or {}, **extra}


def ev(event_id, kind, at, subject, *, category=None, in_window=True, test=False, cites=(), supersedes=None,
       outcome=None, text="正文"):
    return {"t": "event", "event_id": event_id, "kind": kind, "category": category, "outcome": outcome,
            "occurred_at": at, "recorded_at": at, "subject_id": subject, "supersedes_event_id": supersedes,
            "cites": list(cites), "in_window": in_window, "test": test, "text": text}


def facts_rows():
    return [
        {"t": "extracted", "at": "2026-11-19T10:00:00+00:00", "since": SINCE, "until": UNTIL},
        obj(COMPANY, "Company", 3, "示例公司"),
        obj(STRATEGY, "Strategy", 2, "战略", {"parent_ref": COMPANY}),
        obj(LTG, "LongTermGoal", 4, "长期目标", {"parent_ref": STRATEGY}),
        obj(PG, "PeriodGoal", 1, "本期目标", {"goal_ref": LTG}),
        obj(MISSION, "Mission", 5, "冷问题回归", {"goal_ref": PG, "ru_ref": u(99)}),
        obj(TASK, "Task", 2, "测试身份碰过的任务", {"parent_ref": MISSION}),
        obj(SNAP, "StateSnapshot", 2, "进展", subject_id=MISSION, as_of="2026-11-18T00:00:00Z"),
        obj(SNAP_OLD, "StateSnapshot", 7, "旧进展", subject_id=MISSION, as_of="2026-11-01T00:00:00Z"),
        # 会议：11/18 10:00 新加坡时间（UTC 02:00）
        ev(MEET, "event.recorded", "2026-11-18T02:00:00Z", MISSION, category="meeting", text="周会定了三件事"),
        ev(OLD_MEET, "event.recorded", "2026-11-05T02:00:00Z", MISSION, category="meeting", in_window=False),
        ev(NOTE, "event.recorded", "2026-11-18T05:00:00Z", MISSION, category="other", cites=[OLD_MEET]),
        ev(CORR, "event.recorded", "2026-11-18T06:00:00Z", MISSION, category="correction", supersedes=OLD_MEET),
        ev(GATE, "confirm", "2026-11-17T03:00:00Z", MISSION, outcome="accepted"),
        ev(TEST_MEET, "event.recorded", "2026-11-18T02:00:00Z", TASK, category="meeting", test=True),
        {"t": "snapshot_write", "object_id": SNAP, "object_version": 2, "subject_id": MISSION,
         "recorded_at": "2026-11-18T00:00:00Z", "test": False},
    ]


def drafted():
    """每种题型一道（这份事实里每种正好一道）。"""
    found = draft.draft(draft.load(facts_rows()), date(2026, 11, 19))
    assert len(found) == len(cold.KINDS)
    return {item["input"]["type"]: item for item in found}


def test_each_template_drafts_its_question_with_the_tool_and_standard_source():
    got = drafted()
    assert set(got) == set(cold.KINDS)
    meeting = got["meeting"]
    assert meeting["input"]["question"] == "11/18 在「冷问题回归」上开的会定了什么"
    assert meeting["input"]["tool"] == "world_find_events"
    assert meeting["input"]["arguments"] == {"category": "meeting", "occurred_from": "2026-11-18T00:00:00+08:00",
                                             "occurred_to": "2026-11-18T23:59:59+08:00", "limit": 100}
    assert meeting["expected_output"]["keys"] == [f"event:{MEET}"] and meeting["metadata"]["stable"]
    corrected = got["corrected"]
    assert corrected["input"]["arguments"] == {"cites": f"event:{OLD_MEET}"}
    assert corrected["expected_output"]["keys"] == [f"event:{NOTE}", f"event:{CORR}"]
    assert "11/5「冷问题回归」上那条会议记录后来补充或更正过吗" == corrected["input"]["question"]
    why = got["why"]
    assert why["input"] == {"question": "为什么要做「冷问题回归」", "type": "why", "subject_id": MISSION,
                            "tool": "world_get_context", "arguments": {"object_id": MISSION}}
    # 主干由近及远：本期目标、长期目标、战略、公司，各自最新修订的定义类块；ru_ref 不是 Mission 的主干
    assert why["expected_output"]["keys"] == [
        f"{PG}@1#alignment", f"{PG}@1#target", f"{LTG}@4#alignment", f"{LTG}@4#target",
        f"{STRATEGY}@2#strategy_core", f"{STRATEGY}@2#business_logic", f"{STRATEGY}@2#responsibility_structure",
        f"{COMPANY}@3#identity"]
    assert got["who"]["input"]["tool"] == "world_get_object" and got["who"]["expected_output"]["keys"] == [f"{MISSION}@5"]
    assert got["confirmed"]["input"]["question"] == "「冷问题回归」确认了没有"
    assert got["confirmed"]["expected_output"] == {"keys": [f"event:{GATE}"], "note": "11/17 记的确认（接受）"}
    progress = got["progress"]
    assert progress["expected_output"]["keys"] == [f"{SNAP}@2"] and progress["metadata"]["stable"] is False
    assert all(item["id"] == cold.question_id(kind, item["metadata"]["drafted_from"]) for kind, item in got.items())


def test_drafting_skips_test_principals_and_people_and_is_deterministic(tmp_path, capsys):
    facts = tmp_path / "private" / "facts.jsonl"
    facts.parent.mkdir()
    facts.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in facts_rows()), encoding="utf-8")
    outputs = []
    for name in ("a", "b"):
        assert draft.main(["--facts", str(facts), "--out", str(tmp_path / name)]) == 0
        outputs.append((tmp_path / name / "candidates.jsonl").read_text(encoding="utf-8"))
        assert stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o700
        assert stat.S_IMODE((tmp_path / name / "candidates.jsonl").stat().st_mode) == 0o600
    assert outputs[0] == outputs[1]
    printed = capsys.readouterr().out
    assert "周会定了三件事" not in printed and "冷问题回归" not in printed  # stdout 只出条数
    assert json.loads(printed.splitlines()[0])["by_type"]["meeting"] == 1  # 窗口外的旧会、测试身份记的会不起草
    candidates = [json.loads(line) for line in outputs[0].splitlines()]
    # 测试身份记的会、只被测试身份碰过的任务都不出题
    assert all(item["input"]["subject_id"] != TASK for item in candidates)
    assert all(item["pick"] is False and "local" in item for item in candidates)
    assert any(item["local"].get("text") == "周会定了三件事" for item in candidates)  # 正文只在本机文件里


def test_a_candidate_becomes_a_dataset_item_without_its_local_fields_and_keys_are_canonical():
    line = {**drafted()["why"], "pick": True}
    line["expected_output"] = {"keys": [f"block:{PG}@1#target", f"snapshot:{SNAP}@2", f"event:{GATE}"], "note": "x"}
    item = cold.item(line)
    assert set(item) == {"id", "status", "input", "expected_output", "metadata"}
    assert item["expected_output"]["keys"] == [f"{PG}@1#target", f"{SNAP}@2", f"event:{GATE}"]
    for broken, message in (({"status": "DELETED"}, "status"), ({"input": {**line["input"], "tool": "world_get_object"}},
                                                                 "走 world_get_context"),
                            ({"expected_output": {"keys": ["not-a-key"]}}, "不是 event"),
                            ({"expected_output": {"keys": []}}, "没有标准出处")):
        with pytest.raises(ValueError, match=message):
            cold.item({**line, **broken})


def test_sync_plans_create_update_archive_and_unchanged_by_question_id():
    base = drafted()
    lines = [{**base["why"], "pick": True}, {**base["who"], "pick": True},
             {**base["meeting"], "pick": True, "status": "ARCHIVED"}, {**base["progress"], "pick": False},
             {**base["confirmed"], "pick": True}]
    items = sync.picked(lines)
    assert [item["id"] for item in items] == [base[kind]["id"] for kind in ("why", "who", "meeting", "confirmed")]
    existing = {base["who"]["id"]: {key: cold.item(base["who"])[key] for key in ("status", "input", "expected_output",
                                                                               "metadata")},
                base["meeting"]["id"]: {**{key: cold.item(base["meeting"])[key] for key in ("input", "expected_output",
                                                                                         "metadata")}, "status": "ACTIVE"},
                base["confirmed"]["id"]: {**{key: cold.item(base["confirmed"])[key] for key in ("status", "input",
                                                                                             "metadata")},
                                          "expected_output": {"keys": [], "note": "old"}}}
    actions = {step["id"]: step["action"] for step in sync.plan(items, existing)}
    assert actions == {base["why"]["id"]: "create", base["who"]["id"]: "unchanged", base["meeting"]["id"]: "archive",
                       base["confirmed"]["id"]: "update"}
    with pytest.raises(ValueError, match="两次"):
        sync.picked([lines[0], lines[0]])


class Api:
    """sync.apply 只用到的几样 LangfuseAPI：记下调了什么。"""

    def __init__(self, configs=()):
        self.calls = []
        outer = self

        class Part:
            def __init__(self, name):
                self.name = name

            def __getattr__(self, method):
                def call(**kwargs):
                    outer.calls.append((self.name, method, kwargs))
                    if (self.name, method) == ("score_configs", "get"):
                        return type("Page", (), {"data": [type("C", (), {"name": n, "is_archived": False})()
                                                          for n in configs]})()
                return call
        self.datasets, self.dataset_items, self.score_configs = Part("datasets"), Part("dataset_items"), Part("score_configs")


def test_sync_apply_creates_the_dataset_and_missing_score_configs_then_upserts_changed_items_only():
    base = drafted()
    steps = sync.plan(sync.picked([{**base["why"], "pick": True}, {**base["who"], "pick": True}]),
                      {base["who"]["id"]: {key: cold.item(base["who"])[key]
                                           for key in ("status", "input", "expected_output", "metadata")}})
    api = Api(configs=["cold_hit"])
    sync.apply(api, steps, dataset_exists=False)
    names = [(part, method) for part, method, _ in api.calls]
    assert names == [("datasets", "create"), ("score_configs", "get"), ("score_configs", "create"),
                     ("dataset_items", "create")]
    assert api.calls[2][2]["name"] == "cold_covered" and api.calls[2][2]["data_type"] == "BOOLEAN"
    upsert = api.calls[3][2]
    assert upsert["id"] == base["why"]["id"] and upsert["dataset_name"] == "world-cold-questions"
    assert "local" not in json.dumps(upsert, ensure_ascii=False) and upsert["status"] == "ACTIVE"


# ------------------------------------------------------------------ 命中判据
ctx = importlib.import_module("memory_service_runtime.governed.world_v03_context")
join_markdown = importlib.import_module("memory_service_runtime.governed.world_common").markdown


def _block(ref, text="正文", refs=(), components=()):
    return {"ref": ref, "text": text, "value": {"refs": [{"ref": item} for item in refs], "artifacts": []},
            "components": list(components)}


def _event(event_id, supersedes=None):
    return {"ref": f"event:{event_id}", "event_id": event_id, "kind": "event.recorded", "category": "meeting",
            "outcome": None, "disposition": None, "principal": {"display_name": "某人"}, "on_behalf_of": None,
            "assignee": None, "supersedes_event_id": supersedes, "late": False, "content": {"text": "会上定的"},
            "occurred_at": "2026-11-18T02:00:00Z"}


def rendered_markdown():
    """按渲染器的真实写法拼一份取上下文 Markdown：块（带块内引用与组件）、快照（带来源事件）、事件（带原事件）、
    带入的长期目标（带生命周期事件）。"""
    kinds = {item["kind"]: item["display_name"] for item in ctx.world_registry.registry()["event_kinds"]}
    component = {"type": "outcome", "ref": f"{PG}@1#target/o1", "text": "结果", "attributes": {}, "scope": None,
                 "refs": [], "artifacts": []}
    state = {"payload_type": {"display_name": "执行状态"}, "period": None, "generator": {"display_name": "某 Agent"},
             "source_event_refs": [{"ref": f"event:{NOTE}"}], "as_of": "2026-11-18T00:00:00Z", "ref": f"{SNAP}@2",
             "blocks": [{**_block(f"{SNAP}@2#progress"), "display_name": "进展"}]}
    goal = {"lifecycle": {"display_name": "进行中", "event_id": GATE}, "definition_refs": [{"ref": f"{LTG}@4#target",
                                                                                            "empty": False}],
            "title": "长期目标", "ref": f"{LTG}@4"}
    layers = [{"level": level, "object": {"type_display_name": name, "title": title, "ref": ref,
                                          "responsible": {"source": "attribute", "principals": [{"display_name": "某人"}]}}}
              for level, name, title, ref in ((0, "Mission", "冷问题回归", f"{MISSION}@5"), (1, "周期目标", "本期", f"{PG}@1"))]
    texts = ["# 上下文\n\n问题：为什么\n\n出发对象：`" + f"{MISSION}@5`", "## 谁负责\n" + ctx._who_text(layers),
             ctx._block_text(_block(f"{PG}@1#target", refs=[f"{STRATEGY}@2#strategy_core"], components=[component]),
                             f"### 本期目标·目标定义 `{PG}@1#target`"),
             ctx._state_text(state, "Mission"),
             ctx._event_text(_event(MEET, supersedes=OLD_MEET), "Mission", kinds),
             ctx._goal_text(goal)]
    return join_markdown([{"text": text} for text in texts])


def test_the_markdown_reader_counts_only_what_came_back_with_its_content():
    refs, events = run.markdown_content(rendered_markdown())
    assert refs == {f"{MISSION}@5", f"{PG}@1", f"{PG}@1#target", f"{PG}@1#target/o1", f"{SNAP}@2", f"{SNAP}@2#progress"}
    assert events == {MEET}
    # 只以引用形式出现的不算：块内引用、快照的来源事件、原事件、带入的长期目标与它的生命周期事件
    assert f"{STRATEGY}@2#strategy_core" not in refs and f"{LTG}@4" not in refs and f"{LTG}@4#target" not in refs
    assert not events & {NOTE, OLD_MEET, GATE}


def test_quoted_markers_and_reference_only_lists_are_not_counted_as_delivered():
    """正文里抄来的事件行、「凭什么」逐层清单与六问指引里的组件、带入问题的标题都只是引用；处置行的事件算读到。"""
    component = f"{PG}@1#target/o1"
    quoted = {**_event(NOTE), "content": {"text": f"抄一句：（事件 `event:{GATE}`，某人 记）"}}
    kinds = {item["kind"]: item["display_name"] for item in ctx.world_registry.registry()["event_kinds"]}
    markdown = "\n".join([
        ctx._event_text(quoted, "Mission", kinds),
        f"- 当前对象 Mission《冷问题回归》：约束 `{component}`（约束）",
        f"- 凭什么：验收标准与约束 `{component}`",
        f"### 待带入的问题 `{component}`：问题正文",
        f"处置：带入下次形成（事件 `event:{CORR}`，某人 记，2026-11-18T06:00:00Z）"])
    refs, events = run.markdown_content(markdown)
    assert events == {NOTE, CORR} and refs == set()


def _question(kind, keys):
    return cold.item({**drafted()[kind], "expected_output": {"keys": keys, "note": ""}})


def _shown(markdown, trimmed=None, answered=True):
    return json.dumps({"context_pack_id": u(500), "markdown": markdown,
                       "coverage": {name: {"answered": answered if name == "why" else True} for name in cold.SIX},
                       "budget": {"used_chars": len(markdown), "trimmed": trimmed or {}}}, ensure_ascii=False)


def test_hit_trimmed_other_version_and_absent_for_a_context_question():
    markdown = rendered_markdown()
    hit = run.judge(_question("why", [f"{PG}@1#target", f"event:{MEET}"]), text=_shown(markdown), is_error=False,
                    elapsed_ms=120)
    assert hit["hit"] and hit["hit_keys"] == [f"{PG}@1#target", f"event:{MEET}"] and hit["covered"] is True
    assert hit["chars"] == len(_shown(markdown)) and "markdown" not in hit and hit["elapsed_ms"] == 120
    trimmed = run.judge(_question("why", [f"{LTG}@4#target", f"event:{OLD_MEET}", f"{PG}@2#target"]),
                        text=_shown(markdown, {"over_budget": {"block": 2}, "over_level_cap": {"event": 3}},
                                    answered=False), is_error=False, elapsed_ms=1)
    assert not trimmed["hit"] and trimmed["covered"] is False
    assert trimmed["missing"] == [
        {"key": f"{LTG}@4#target", "why": "trimmed", "trimmed": {"over_budget": 2}},
        {"key": f"event:{OLD_MEET}", "why": "trimmed", "trimmed": {"over_level_cap": 3}},
        {"key": f"{PG}@2#target", "why": "other_version", "delivered": [f"{PG}@1#target"]}]  # 换了版本，不是被裁
    absent = run.judge(_question("why", [f"{LTG}@4#target", f"{PG}@2#target"]), text=_shown(markdown),
                       is_error=False, elapsed_ms=1)
    assert absent["missing"] == [{"key": f"{LTG}@4#target", "why": "absent"},
                                 {"key": f"{PG}@2#target", "why": "other_version", "delivered": [f"{PG}@1#target"]}]


def test_other_tools_use_the_same_content_rule_as_the_tool_node():
    events = json.dumps({"items": [{"event_id": NOTE, "occurred_at": "2026-11-18T05:00:00Z",
                                    "content": {"refs": [{"event_id": OLD_MEET}]}}], "next_cursor": "c2"})
    got = run.judge(_question("corrected", [f"event:{NOTE}", f"event:{CORR}"]), text=events, is_error=False,
                    elapsed_ms=5)
    assert got["hit_keys"] == [f"event:{NOTE}"] and got["missing"] == [{"key": f"event:{CORR}", "why": "more_pages"}]
    assert got["covered"] is None and got["trimmed"] is None
    view = json.dumps({"object_id": MISSION, "version": 5, "blocks": [], "responsible": {"principals": []}})
    assert run.judge(_question("who", [f"{MISSION}@5"]), text=view, is_error=False, elapsed_ms=5)["hit"]
    error = run.judge(_question("who", [f"{MISSION}@5"]), text=json.dumps({"error": {"code": "NOT_FOUND"}}),
                      is_error=True, elapsed_ms=5)
    assert error["error_code"] == "NOT_FOUND" and error["missing"] == [{"key": f"{MISSION}@5", "why": "error"}]


def test_only_active_stable_questions_run_unless_all_and_context_calls_carry_the_question():
    base = drafted()
    questions = [cold.item(base["why"]), cold.item(base["progress"]), cold.item({**base["who"], "status": "ARCHIVED"})]
    assert [item["input"]["type"] for item in run.chosen(questions, False)] == ["why"]
    assert [item["input"]["type"] for item in run.chosen(questions, True)] == ["why", "progress"]
    edited = cold.item({**base["why"], "input": {**base["why"]["input"], "question": "改过的措辞"}})
    assert run.arguments(edited) == {"object_id": MISSION, "question": "改过的措辞"}
    assert run.arguments(cold.item(base["who"])) == {"object_id": MISSION}


class _Item:
    """数据集项（langfuse.api.DatasetItem）里 run_experiment 用到的几样。"""

    def __init__(self, question):
        self.id, self.dataset_id = question["id"], "ds-cold"
        self.input, self.expected_output, self.metadata = (question["input"], question["expected_output"],
                                                           question["metadata"])


@pytest.fixture()
def experiment(monkeypatch):
    """真的 SDK 与 run_experiment：节点导到内存里，分数与项目 id 截下来，不发网络请求。"""
    from langfuse import Langfuse
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    monkeypatch.setattr(cold, "langfuse_keys", lambda project: ("pk-lf-cold-test", "sk-lf-cold-test"))
    monkeypatch.setattr(cold, "HOST", "http://127.0.0.1:9")
    exporter, scores = InMemorySpanExporter(), []
    real = Langfuse
    monkeypatch.setattr("langfuse.Langfuse", lambda **kwargs: real(**kwargs, span_exporter=exporter,
                                                                  tracer_provider=TracerProvider()))
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    client = run._client("tkos-test-world-ontology")
    assert "LANGFUSE_SECRET_KEY" not in os.environ  # 钥匙不经环境变量
    monkeypatch.setattr(client, "_get_project_id", lambda: "project-test")
    monkeypatch.setattr(client, "create_score", lambda **kwargs: scores.append(kwargs))
    yield client, exporter, scores
    client.shutdown()


def test_publish_tags_and_names_each_trace_by_type_in_one_experiment_and_binds_score_configs(experiment):
    from langfuse._client.attributes import LangfuseOtelSpanAttributes as A
    from langfuse._client.constants import LANGFUSE_SDK_EXPERIMENT_ENVIRONMENT

    client, exporter, scores = experiment
    base, markdown = drafted(), rendered_markdown()
    why = run.judge(_question("why", [f"{PG}@1#target"]), text=_shown(markdown), is_error=False, elapsed_ms=3)
    who = run.judge(_question("who", [f"{MISSION}@9"]), text=json.dumps({"object_id": MISSION, "version": 5,
                                                                          "blocks": []}), is_error=False, elapsed_ms=4)
    items = [_Item(_question("who", [f"{MISSION}@9"])), _Item(_question("why", [f"{PG}@1#target"])),
             _Item(cold.item(base["meeting"]))]  # 没有结果的题不挂
    configs = {"cold_hit": "cfg-hit", "cold_covered": "cfg-covered"}
    results = run.publish(client, items, {why["id"]: why, who["id"]: who}, "20261119.1-before", configs)
    client.flush()
    assert len(results) == 2 and results[0].experiment_id == results[1].experiment_id  # 两批，同一个实验
    roots = [span for span in exporter.get_finished_spans() if span.name == "experiment-item-run"]
    got = {span.attributes[A.TRACE_NAME]: span.attributes for span in roots}
    assert set(got) == {"冷问题·为什么", "冷问题·谁负责"}  # 按 KINDS 的顺序分批：为什么在谁负责前
    assert list(got["冷问题·为什么"][A.TRACE_TAGS]) == ["eval-cold", "run:20261119.1-before", "type:why"]
    assert list(got["冷问题·谁负责"][A.TRACE_TAGS]) == ["eval-cold", "run:20261119.1-before", "type:who"]
    assert {attributes[A.ENVIRONMENT] for attributes in got.values()} == {LANGFUSE_SDK_EXPERIMENT_ENVIRONMENT}
    assert run.EXPERIMENT_ENV == LANGFUSE_SDK_EXPERIMENT_ENVIRONMENT == client._environment  # 分数跟着客户端
    assert {attributes[A.EXPERIMENT_NAME] for attributes in got.values()} == {"20261119.1-before"}
    written = sorted((score["name"], score["value"], score["config_id"], score["trace_id"]) for score in scores)
    trace = {span.attributes[A.TRACE_NAME]: format(span.context.trace_id, "032x") for span in roots}
    assert written == sorted([("cold_hit", True, "cfg-hit", trace["冷问题·为什么"]),
                              ("cold_covered", True, "cfg-covered", trace["冷问题·为什么"]),
                              ("cold_hit", False, "cfg-hit", trace["冷问题·谁负责"])])
    assert all("markdown" not in json.dumps(dict(span.attributes), ensure_ascii=False) for span in roots)


def test_score_configs_are_read_across_pages_and_archived_or_other_names_are_skipped():
    def config(name, cid, archived=False):
        return type("C", (), {"name": name, "id": cid, "is_archived": archived})()
    pages = {1: [config("cold_hit", "old", archived=True), config("basis", "x")], 2: [config("cold_hit", "new"),
                                                                                    config("cold_covered", "cov")]}

    class Api:
        class score_configs:
            @staticmethod
            def get(page, limit):
                return type("P", (), {"data": pages[page], "meta": type("M", (), {"total_pages": 2})()})()
    assert run.score_configs(type("L", (), {"api": Api})()) == {"cold_hit": "new", "cold_covered": "cov"}


# ------------------------------------------------------------------ 对比
def _row(qid, hits, chars, elapsed, missing=()):
    return {"id": qid, "type": "why", "hit": not missing, "hit_keys": list(hits), "chars": chars, "elapsed_ms": elapsed,
            "missing": [{"key": key, "why": why} for key, why in missing]}


def test_compare_lists_lost_sources_big_size_changes_slowdowns_and_one_sided_questions(tmp_path, capsys):
    before = {"q1": _row("q1", ["k1", "k2"], 1000, 100), "q2": _row("q2", ["k3"], 1000, 1000),
              "q3": _row("q3", ["k4"], 1000, 1000), "gone": _row("gone", [], 1, 1)}
    after = {"q1": _row("q1", ["k1"], 1100, 140, [("k2", "trimmed")]), "q2": _row("q2", ["k3"], 1300, 1400),
             "q3": _row("q3", ["k4"], 790, 1600), "new": _row("new", [], 1, 1)}
    report = compare.compare(before, after)
    assert report["lost"] == [{"id": "q1", "type": "why", "keys": [{"key": "k2", "why": "trimmed"}]}]
    assert [item["id"] for item in report["chars_changed"]] == ["q2", "q3"]  # 1100 是一成，不列
    assert [item["id"] for item in report["slower"]] == ["q3"]  # q2 慢了 400 毫秒，不到半秒
    assert report["questions"]["before_only"] == ["gone"] and report["questions"]["after_only"] == ["new"]
    for name, rows in (("a.jsonl", before), ("b.jsonl", after)):
        (tmp_path / name).write_text("".join(json.dumps(row) + "\n" for row in rows.values()), encoding="utf-8")
    assert compare.main([str(tmp_path / "a.jsonl"), str(tmp_path / "b.jsonl")]) == 0
    text = capsys.readouterr().out
    assert "q1（why）：k2 trimmed" in text and "只在后一次：new" in text


# ------------------------------------------------------------------ 经远程 MCP 调工具
pytest.importorskip("mcp")
import uvicorn

from tkos_world_mcp.remote import create_app

OPS_TOKEN = "ops-verify-read-token-for-tests"
OPS = u(700)


class FakeApi(ThreadingHTTPServer):
    def __init__(self, markdown: str) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.markdown = markdown
        self.context_bodies: list[dict] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


class Handler(BaseHTTPRequestHandler):
    server: FakeApi

    def log_message(self, *args: object) -> None:
        pass

    def answer(self, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.headers.get("Authorization") != f"Bearer {OPS_TOKEN}":
            return self.answer(401, {"error": {"code": "UNAUTHENTICATED", "message": "no"}})
        if self.path == "/v1/whoami":
            return self.answer(200, {"principal": {"principal_id": OPS, "principal_type": "agent",
                                                   "display_name": "world 运维核对（读取）"},
                                     "credential": {"access_level": "read", "expires_at": "2027-01-01T00:00:00+00:00"},
                                     "scope": {"scope_id": u(800)},
                                     "assignments": [{"domain_id": u(801), "role": "AGENT", "valid_to": None}]})
        if self.path.startswith("/v1/world/objects?"):
            return self.answer(200, {"items": [{"object_id": MISSION, "contract_version": "tkos.world/0.3"}]})
        if self.path.startswith("/v1/world/events?"):
            return self.answer(200, {"items": [{"event_id": MEET, "occurred_at": "2026-11-18T02:00:00Z"}],
                                     "next_cursor": None})
        return self.answer(404, {"error": {"code": "NOT_FOUND", "message": self.path}})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == f"/v1/world/objects/{MISSION}/context":
            self.server.context_bodies.append(body)
            pack = {"markdown": self.server.markdown, "layers": [{"blocks": [{"ref": f"{LTG}@4#target", "text": "x",
                                                                              "empty": False}]}]}
            return self.answer(200, {"context_pack_id": u(501), "context_pack": pack,
                                     "plan": {"taken": [], "trimmed": [{"key": f"block:{LTG}@4#target", "kind": "block",
                                                                        "level": 2, "reason": "over_budget"}]},
                                     "coverage": {name: {"answered": True} for name in cold.SIX},
                                     "budget": {"used_chars": 10}})
        return self.answer(404, {"error": {"code": "NOT_FOUND", "message": self.path}})


@pytest.fixture()
def world(tmp_path):
    import socket

    api = FakeApi(rendered_markdown())
    threading.Thread(target=api.serve_forever, daemon=True).start()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    public = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(uvicorn.Config(create_app(api.url, public, tmp_path / "logs"), host="127.0.0.1", port=port,
                                           log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.02)
    yield api, public
    server.should_exit = True
    thread.join(5)
    api.shutdown()


def test_questions_are_asked_through_the_remote_mcp_and_judged_on_what_the_agent_got(world, tmp_path, capsys):
    api, public = world
    base = drafted()
    picked = tmp_path / "picked.jsonl"
    lines = [{**base["why"], "pick": True, "expected_output": {"keys": [f"{PG}@1#target", f"{LTG}@4#target"],
                                                               "note": ""}},
             {**base["meeting"], "pick": True}, {**base["progress"], "pick": True}]
    picked.write_text("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8")
    token = tmp_path / "ops-verify.token"
    token.write_text(OPS_TOKEN + "\n", encoding="utf-8")
    common = ["--world", public, "--token-file", str(token), "--label", "20261119.1-before", "--out",
              str(tmp_path / "out"), "--items", str(picked)]
    assert run.main(common) == 0  # 默认只出计划：不调 MCP
    assert api.context_bodies == [] and not (tmp_path / "out").exists()
    assert run.main([*common, "--apply"]) == 0
    printed = capsys.readouterr().out
    assert OPS_TOKEN not in printed and "周会" not in printed
    result = tmp_path / "out" / "20261119.1-before.jsonl"
    assert stat.S_IMODE(result.stat().st_mode) == 0o600
    rows = {row["type"]: row for row in map(json.loads, result.read_text(encoding="utf-8").splitlines())}
    assert set(rows) == {"why", "meeting"}  # 进展不稳，默认不跑
    # 取上下文：Agent 只拿到 _shown（Markdown、覆盖、裁剪条数），上下文包里的块不算交给了它
    assert rows["why"]["hit_keys"] == [f"{PG}@1#target"]
    assert rows["why"]["missing"] == [{"key": f"{LTG}@4#target", "why": "trimmed", "trimmed": {"over_budget": 1}}]
    assert rows["why"]["covered"] is True and rows["why"]["trimmed"] == {"over_budget": {"block": 1}}
    assert api.context_bodies == [{"question": "为什么要做「冷问题回归」"}]
    assert rows["meeting"]["hit"] and rows["meeting"]["covered"] is None
    with pytest.raises(SystemExit):  # 同一个 label 不跑第二次
        run.main([*common, "--apply"])
    with pytest.raises(SystemExit):  # 只补写 Langfuse 要从数据集取题
        run.main([*common, "--apply", "--publish-existing"])
    assert len(api.context_bodies) == 1
