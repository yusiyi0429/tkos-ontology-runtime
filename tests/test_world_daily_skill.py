"""插件里的 world-daily（plugins/world/skills/world-daily）：每日进展写进本体的技能。

两件事不连数据库也能钉住：一是 references/payloads.md 里给 Agent 照抄的写入模板，逐段过 MCP 工具的参数 schema
与 0.2、0.3 两版的写入模型（外部事件、状态快照、写入声明；skill 在 scope 升级之前就装上，契约 0.3 第 1.6 节），连同
写引用时版本取修订序号、不建议 Agent 记确认完成或验收（#175），skill 与契约不会悄悄走样；二是 scripts/collect_sessions.py
从本机 Codex 与 Claude Code 会话里取当天请求与答复：按时区切日、跨日延续的会话、子 Agent 与旁支不算、
日进展任务自己的运行（三种调起法）只略去那几轮而同一会话里前后的工作照列、疑似密钥隐去而链接与 UUID 保留、长句截断。真实写入在 world-02 上由本人的 Agent 做。

它从老技能 skills/tkos-world-daily 搬来；老技能随 A13 从仓库删掉，只测老技能的用例一起删。
收集脚本仍认老技能名的调起（本机会话里留着的老运行照样略去），所以那些输入照留。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import jsonschema
import pytest

from memory_service_runtime.governed import world_v02_models, world_v03_models
from memory_service_runtime.governed.world_v02_readers import object_view

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_SKILL = ROOT / "plugins" / "world" / "skills" / "world-daily"
_TEMPLATE = re.compile(r"<!-- validate: (\w+) -->\s*```json\n(.*?)\n```", re.S)
TZ = timezone(timedelta(hours=8))
DAY = date(2026, 10, 9)
# 版本 -> (写入模型模块, 记外部事件的参数模型)；工具 schema 按版本另取（要 mcp 依赖）。
MODELS = {"0.2": (world_v02_models, world_v02_models.WorldV02RecordEventParams),
          "0.3": (world_v03_models, world_v03_models.WorldV03RecordEventParams)}


@pytest.fixture
def skill() -> Path:
    return PLUGIN_SKILL


def _templates(skill: Path) -> list[tuple[str, dict]]:
    text = (skill / "references" / "payloads.md").read_text(encoding="utf-8")
    return [(kind, json.loads(body)) for kind, body in _TEMPLATE.findall(text)]


def _docs(skill: Path) -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8")
            for path in (skill / "SKILL.md", *sorted((skill / "references").glob("*.md")))}


def _tools(version: str) -> dict:
    pytest.importorskip("mcp")
    from tkos_world_mcp import tools_v02, tools_v03
    return {"0.2": tools_v02, "0.3": tools_v03}[version].TOOLS


@pytest.mark.parametrize("version", list(MODELS))
def test_payload_templates_are_valid_agent_writes(skill, version):
    tools, (models, record_params) = _tools(version), MODELS[version]
    templates = _templates(skill)
    assert [kind for kind, _ in templates] == ["record_event", "refresh_state", "refresh_state", "refresh_state"]
    for kind, arguments in templates:
        assert "idempotency_key" not in arguments  # 由工具生成，只在重放时才给
        jsonschema.validate(arguments, tools[f"world_{kind}"][1])
        declaration = models.Declaration.model_validate(arguments["declaration"])
        assert declaration.human_acceptance.required is False
        if kind == "record_event":
            params = record_params.model_validate(arguments)
            assert params.category == "other" and params.content.text.startswith("【日进展】")
            continue
        written = models.validate_snapshot(arguments["payload"])
        assert written["subject_ref"] == declaration.scene
        assert written["source_event_refs"] and written["source_event_refs"][0].startswith("event:")


def test_the_skill_leaves_meeting_events_to_tianshu(skill):
    """2026-10-20 定：会议事件统一由天枢在主持人整卡确认后写，日进展不记会议事件、也不建议单独记；会上定下的进展照常
    并进日进展。meetings.md 里没有写入模板，各文档都不出现 `meeting` 类别的写法；不做的事里写明这一条。"""
    docs = {path.name: path.read_text(encoding="utf-8")
            for path in (skill / "SKILL.md", *sorted((skill / "references").glob("*.md")))}
    assert not _TEMPLATE.findall(docs["meetings.md"])
    for name, text in docs.items():
        assert '"category": "meeting"' not in text and "`meeting`、" not in text, name
    refusal, = [line for line in docs["SKILL.md"].splitlines() if line.startswith("- 不记会议事件")]
    assert "天枢" in refusal
    assert "日进展" in docs["meetings.md"] and "天枢" in docs["meetings.md"]


def test_the_skill_does_not_suggest_recording_completion_or_acceptance(skill):
    """0.3 里 Task、Mission 的完成只由对象 DRI 本人确认（契约 0.3 第 9.2、10.5 节，不在 Agent 面上），Activity 交付即
    关闭：日进展不记确认完成与验收，也不建议补记。外部事件的 acceptance 类别不再出现在建议里（写入声明的
    human_acceptance 不算）；不做的事里写明确认完成。"""
    docs = {path.name: path.read_text(encoding="utf-8")
            for path in (skill / "SKILL.md", *sorted((skill / "references").glob("*.md")))}
    for name, text in docs.items():
        assert not re.search(r"\bacceptance\b", text), name
        assert "world_confirm_completion" not in text and "world_accept" not in text, name
    refusal, = [line for line in docs["SKILL.md"].splitlines() if line.startswith("- 不记确认完成")]
    assert "也不记验收" in refusal and "不建议" in refusal
    suggested, = [line for line in docs["payloads.md"].splitlines() if "想单独记" in line]
    assert "`delivery`" in suggested and "验收" not in suggested


CELLS = ("00｜今日摘要", "01｜关键进展与结果", "02｜关键问题与不确定性", "03｜关键协同与待决事项")


def test_daily_event_follows_the_four_cell_template(skill):
    """日进展按方法侧的模板 v1 写：首行不变（判断写过没有、补写都靠它），下面四段按序出现；看不到的写「在已覆盖来源中未见」，
    不写「无」；Agent 自己的初步解释在句末标出。"""
    _, event = _templates(skill)[0]
    text = event["content"]["text"]
    assert text.startswith("【日进展】")
    positions = [text.index(cell) for cell in CELLS]
    assert positions == sorted(positions)
    payloads = (skill / "references" / "payloads.md").read_text(encoding="utf-8")
    write = (skill / "references" / "write.md").read_text(encoding="utf-8")
    for doc in (write, payloads):
        assert all(cell in doc for cell in CELLS)
        assert "在已覆盖来源中未见" in doc
    assert "（Agent 初步判断）" in write and "（Agent 初步判断）" in text


def test_execution_template_keeps_its_own_daily_item_and_carries_the_rest(skill):
    _, arguments = next(item for item in _templates(skill)
                        if item[1].get("payload", {}).get("payload_type") == "execution_state")
    blocks = arguments["payload"]["blocks"]
    items = {item["id"]: item for item in blocks["progress"]["components"]}
    own = items["daily:ed04d5f1"]
    assert own["attributes"]["principal_id"].startswith("ed04d5f1")
    assert "todo:7f3a2c" in items and blocks["issues"]["components"][0]["type"] == "issue"
    assert all("ref" not in item for item in blocks["progress"]["components"])  # 照抄时去掉读回才有的 ref


def test_refs_take_the_revision_number_not_the_concurrency_version(skill):
    """引用 `<对象 id>@<版本>` 按修订序号钉定（契约第 5 节），取对象把它给在 business.version；同组的 object_version
    是对象行的并发版本，门、开始这类动作不出修订也让它加一。在修订 2 上承诺的周期目标，并发版本是 3，拿 3 写的
    引用钉不住。写引用的句子都要取 version。"""
    object_id = "0f1e2d3c-4b5a-4968-8776-655443322110"
    head = {"object_id": object_id, "object_type": "PeriodGoal", "object_version": 3,
            "lifecycle_status": "committed", "effective_revision_id": None}
    revision = {"object_version": 2, "revision_id": "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d",
                "payload": {"title": "10 月目标", "blocks": {}}}
    business = object_view(head, revision, {}, responsible=[])["business"]
    assert (business["version"], business["object_version"]) == (2, 3)
    assert business["blocks"][0]["ref"].startswith(f"{object_id}@2#")  # 读投影自己给的引用也钉在修订序号上
    for doc in (skill / "references" / "write.md", skill / "references" / "payloads.md"):
        text = doc.read_text(encoding="utf-8")
        lines = [line for line in text.splitlines() if "引用写成" in line or "版本取" in line]
        assert lines and all("@<version>" in line or "`version`" in line for line in lines), doc.name
    for name, text in _docs(skill).items():
        assert "@<object_version>" not in text, name


# ---------------------------------------------------------------------------------------- collect_sessions


def _load(path: Path):
    spec = importlib.util.spec_from_file_location(f"daily_{path.parents[1].name}_{path.stem}".replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 解析注解要在 sys.modules 里找到模块
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # 插件目录整个打进包，不能留下 __pycache__
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def _collector(skill: Path):
    return _load(skill / "scripts" / "collect_sessions.py")


def test_collect_sessions_can_select_dates_without_collecting_or_writing(skill, tmp_path, capsys, monkeypatch):
    """已安装任务继续使用原有的只读收集命令入口；选日模式只输出 JSON。"""
    module = _collector(skill)
    monkeypatch.setattr(module, "collect", lambda *args: pytest.fail("选日时不应收集会话"))
    config = tmp_path / "daily.json"
    config.write_text('{"work_calendar": "weekdays"}', encoding="utf-8")
    out = tmp_path / "sessions.md"
    assert module.main(["--select-dates", "--date", "2026-10-01", "--config", str(config),
                        "--out", str(out)]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "calendar": "explicit", "date": "2026-10-01", "previous_workday": None, "mode": "write",
    }
    assert not out.exists()


SWITCH = {"confirmed_at": "2026-11-06T10:00:00+08:00", "selection_id": "4b1e5a0c-8d3f-4a62-9c17-2f6d0a9b7e11"}


def test_collect_sessions_select_dates_reports_check_only_for_a_switched_person(skill, tmp_path, capsys, monkeypatch):
    module = _collector(skill)
    monkeypatch.setattr(module, "collect", lambda *args: pytest.fail("选日时不应收集会话"))
    config = tmp_path / "daily.json"
    config.write_text(json.dumps({"work_calendar": "weekdays", "capture_switch": SWITCH}), encoding="utf-8")
    assert module.main(["--select-dates", "--date", "2026-10-01", "--config", str(config)]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "check_only"


@pytest.mark.parametrize("switch,code,mode", [(None, 0, "write"), (SWITCH, 0, "check_only"), ({"confirmed_at": "昨天"}, 2, None)])
def test_the_installed_command_entry_decides_the_mode_from_daily_json(skill, tmp_path, switch, code, mode):
    """已装好的任务就是这样调用的：退出码和标准输出是 Agent 唯一看得到的东西。"""
    config = tmp_path / "daily.json"
    config.write_text(json.dumps({"work_calendar": "weekdays", **({"capture_switch": switch} if switch else {})}),
                      encoding="utf-8")
    run = subprocess.run([sys.executable, str(skill / "scripts" / "collect_sessions.py"), "--select-dates", "--date", "2026-10-01",
                          "--config", str(config)], capture_output=True, text=True, encoding="utf-8")
    assert run.returncode == code
    if mode:
        assert json.loads(run.stdout)["mode"] == mode
    else:
        assert run.stdout == "" and "capture_switch" in run.stderr


def _write(path: Path, lines: list[dict], when: datetime) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8")
    os.utime(path, (when.timestamp(), when.timestamp()))


def _codex(at: str, kind: str, payload: dict) -> dict:
    return {"timestamp": at, "type": kind, "payload": payload}


def _item(at: str, item: dict) -> dict:
    return _codex(at, "event_msg", {"type": "item_completed", "item": item})


def _claude(at: str, kind: str, content, **extra) -> dict:
    return {"timestamp": at, "type": kind, "sessionId": "22222222-2222-4222-8222-222222222222", "cwd": "/work/beta",
            "isSidechain": False, "message": {"role": kind, "content": content}, **extra}


@pytest.fixture
def homes(tmp_path: Path) -> tuple[Path, Path]:
    codex, claude = tmp_path / "codex", tmp_path / "claude"
    noon = datetime(2026, 10, 9, 12, tzinfo=TZ)
    meta = {"id": "11111111-1111-4111-8111-111111111111", "cwd": "/work/alpha", "source": "vscode",
            "thread_source": "user"}
    final = "已发给王五，token=SuperSecretValue123456 读回一致"
    _write(codex / "sessions/2026/10/09/rollout-a.jsonl", [
        _codex("2026-10-09T01:00:00.000Z", "session_meta", meta),
        _codex("2026-10-09T01:00:01.000Z", "response_item", {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "# AGENTS.md instructions\n<INSTRUCTIONS>…</INSTRUCTIONS>"}]}),
        _item("2026-10-09T01:01:00.000Z", {"type": "UserMessage", "content": [{"type": "text", "text": "把接入说明发给王五"}]}),
        _item("2026-10-09T01:02:00.000Z", {"type": "AgentMessage", "phase": "commentary",
                                           "content": [{"type": "Text", "text": "我先读一下她的消息"}]}),
        _item("2026-10-09T01:05:00.000Z", {"type": "AgentMessage", "phase": "final_answer",
                                           "content": [{"type": "Text", "text": final}]}),
        _codex("2026-10-09T01:05:01.000Z", "event_msg", {"type": "task_complete", "last_agent_message": final}),
        _item("2026-10-09T16:30:00.000Z", {"type": "UserMessage", "content": [{"type": "text", "text": "第二天凌晨的事"}]}),
    ], noon)
    _write(codex / "sessions/2026/10/08/rollout-b.jsonl", [  # 昨天开的会话，过了零点还在用
        _codex("2026-10-08T15:00:00.000Z", "session_meta", {**meta, "id": "33333333-3333-4333-8333-333333333333"}),
        _item("2026-10-08T15:00:00.000Z", {"type": "UserMessage", "content": [{"type": "text", "text": "昨天的事"}]}),
        _item("2026-10-08T16:30:00.000Z", {"type": "UserMessage", "content": [{"type": "text", "text": "过了零点接着改"}]}),
    ], noon)
    _write(codex / "sessions/2026/10/09/rollout-sub.jsonl", [
        _codex("2026-10-09T02:00:00.000Z", "session_meta", {**meta, "id": "44444444-4444-4444-8444-444444444444",
                                                            "thread_source": "subagent"}),
        _item("2026-10-09T02:00:00.000Z", {"type": "UserMessage", "content": [{"type": "text", "text": "子 Agent 的活"}]}),
    ], noon)
    _write(codex / "sessions/2026/10/09/rollout-daily.jsonl", [  # 定时任务：整个会话只有这一次运行
        _codex("2026-10-09T12:30:00.000Z", "session_meta", {**meta, "id": "55555555-5555-4555-8555-555555555555"}),
        _item("2026-10-09T12:30:00.000Z", {"type": "UserMessage", "content": [
            {"type": "text", "text": "$tkos-world-daily 定时运行"}]}),
        _item("2026-10-09T12:35:00.000Z", {"type": "AgentMessage", "phase": "final_answer",
                                           "content": [{"type": "Text", "text": "已写入：昨天写过的进展"}]}),
    ], noon)
    _write(codex / "sessions/2026/10/09/rollout-ask.jsonl", [  # 用自然语言让 Codex 写：看它写了日进展事件
        _codex("2026-10-09T05:00:00.000Z", "session_meta", {**meta, "id": "66666666-6666-4666-8666-666666666666"}),
        _item("2026-10-09T05:00:00.000Z", {"type": "UserMessage", "content": [{"type": "text", "text": "写今天的进展"}]}),
        _item("2026-10-09T05:02:00.000Z", {"type": "McpToolCall", "server": "tkos-world", "tool": "world_record_event",
                                           "arguments": {"content": {"text": "【日进展】张三 2026-10-09"}}}),
        _item("2026-10-09T05:03:00.000Z", {"type": "AgentMessage", "phase": "final_answer",
                                           "content": [{"type": "Text", "text": "Codex 已写入事件与快照"}]}),
        _item("2026-10-09T06:00:00.000Z", {"type": "UserMessage", "content": [{"type": "text", "text": "再看看 CI"}]}),
        _item("2026-10-09T06:05:00.000Z", {"type": "AgentMessage", "phase": "final_answer",
                                           "content": [{"type": "Text", "text": "CI 全绿"}]}),
    ], noon)
    _write(claude / "projects/-work-beta/s.jsonl", [
        _claude("2026-10-09T02:00:00.000Z", "user",
                "改一下 README，对象 0c5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e06，密钥 AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"),
        _claude("2026-10-09T02:00:10.000Z", "assistant", [{"type": "text", "text": "先看一下"}]),
        _claude("2026-10-09T02:00:20.000Z", "user", [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]),
        _claude("2026-10-09T02:01:00.000Z", "assistant", [
            {"type": "text", "text": "README 已改好，见 https://github.com/x/y/pull/1 ，Bearer abcdefghijklmnop"}]),
        _claude("2026-10-09T02:02:00.000Z", "user", "<command-name>/model</command-name>"),
        _claude("2026-10-09T02:03:00.000Z", "user", "子任务", isSidechain=True),
        _claude("2026-10-09T03:00:00.000Z", "user", "再提交" + "，" * 400),
        _claude("2026-10-09T03:01:00.000Z", "assistant", [{"type": "text", "text": "已提交"}]),
        # 同一会话里手动 /tkos-world-daily：命令回显、载入 skill 的注入、写事件的工具调用与汇报都不列
        _claude("2026-10-09T12:00:00.000Z", "user", "<command-name>/tkos-world-daily</command-name>"),
        _claude("2026-10-09T12:00:01.000Z", "user", [{"type": "text", "text":
                "Base directory for this skill: /h/.claude/skills/tkos-world-daily\n\n# 每日进展写进本体"}], isMeta=True),
        _claude("2026-10-09T12:02:00.000Z", "assistant", [
            {"type": "tool_use", "id": "t2", "name": "mcp__tkos-world__world_record_event",
             "input": {"content": {"text": "【日进展】张三 2026-10-09"}}}]),
        _claude("2026-10-09T12:03:00.000Z", "assistant", [{"type": "text", "text": "已写入事件 e1、快照 s1"}]),
        _claude("2026-10-09T13:00:00.000Z", "user", "接着改 CLI"),
        _claude("2026-10-09T13:05:00.000Z", "assistant", [{"type": "text", "text": "CLI 改好了"}]),
    ], noon)
    return codex, claude


def test_collect_sessions_digest_for_one_day(skill, homes):
    codex, claude = homes
    module = _collector(skill)
    sessions = module.collect(DAY, TZ, codex, claude)
    text = module.render(sessions, DAY, TZ, max_chars=60, max_messages=12)

    for wanted in ("/work/alpha", "把接入说明发给王五", "00:30 过了零点接着改", "/work/beta", "改一下 README",
                   "0c5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e06", "README 已改好", "https://github.com/x/y/pull/1",
                   "再提交", "已提交", "写今天的进展", "再看看 CI", "CI 全绿", "接着改 CLI", "CLI 改好了",
                   "日进展任务自己的运行 3 次"):
        assert wanted in text, wanted
    for unwanted in ("AGENTS.md", "我先读一下", "昨天的事", "第二天凌晨", "子 Agent", "/model", "子任务", "先看一下",
                     "SuperSecretValue123456", "abcdefghijklmnop", "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789",
                     "昨天写过的进展", "Codex 已写入事件", "已写入事件 e1", "Base directory", "定时运行"):
        assert unwanted not in text, unwanted
    assert text.count("已发给王五") == 1  # 同一段最终答复在两处都有，只列一次
    assert "token=[已隐去]" in text and "Bearer [已隐去]" in text
    assert re.search(r"11:00 再提交，+…", text)  # 按 +08:00 显示时刻；长句截断


def test_collect_sessions_cli_writes_utf8_file(skill, homes, tmp_path):
    codex, claude = homes
    out = tmp_path / "digest.md"
    module = _collector(skill)
    assert module.main(["--date", "2026-10-09", "--tz", "+08:00", "--codex-home", str(codex),
                        "--claude-home", str(claude), "--out", str(out),
                        "--config", str(tmp_path / "no-daily.json")]) == 0  # 没有配置就全列
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# 本机会话 2026-10-09（UTC+08:00）") and "把接入说明发给王五" in text


@pytest.mark.parametrize("directory", ["/h/.claude/skills/tkos-world", "C:\\Users\\h\\.claude\\skills\\tkos-world",
                                       "/h/.claude/plugins/cache/m/world/0.12.0/skills/world-ask"])
def test_loading_another_skill_that_mentions_the_daily_task_keeps_the_answer(skill, tmp_path, directory):
    path = tmp_path / "s.jsonl"
    _write(path, [
        _claude("2026-10-09T02:00:00.000Z", "user", "这个 Mission 谁负责"),
        _claude("2026-10-09T02:00:01.000Z", "user", [{"type": "text", "text":
                f"Base directory for this skill: {directory}\n\n# world\n写进展请用 tkos-world-daily 或 world-daily。"}], isMeta=True),
        _claude("2026-10-09T02:01:00.000Z", "assistant", [{"type": "text", "text": "负责人是张三"}]),
    ], datetime(2026, 10, 9, 12, tzinfo=TZ))
    module = _collector(skill)
    start, end = module.day_window(DAY, TZ)
    session = module.claude_session(path, start, end)
    assert [text for _, text in session.answers] == ["负责人是张三"]
    assert session.daily_runs == 0


@pytest.mark.parametrize("directory", ["/h/.claude/skills/tkos-world-daily", "C:\\Users\\h\\.claude\\skills\\tkos-world-daily"])
def test_loading_the_daily_skill_itself_is_still_its_own_run(skill, tmp_path, directory):
    path = tmp_path / "s.jsonl"
    _write(path, [
        _claude("2026-10-09T02:00:01.000Z", "user", [{"type": "text", "text":
                f"Base directory for this skill: {directory}\n\n# 每日进展写进本体"}], isMeta=True),
        _claude("2026-10-09T02:01:00.000Z", "assistant", [{"type": "text", "text": "已写入事件 e1"}]),
    ], datetime(2026, 10, 9, 12, tzinfo=TZ))
    module = _collector(skill)
    start, end = module.day_window(DAY, TZ)
    session = module.claude_session(path, start, end)
    assert session.answers == [] and session.daily_runs == 1


def test_collect_sessions_without_any_history(skill, tmp_path):
    module = _collector(skill)
    text = module.render(module.collect(DAY, TZ, tmp_path / "none", tmp_path / "none"), DAY, TZ, 300, 12)
    assert "今天没有会话记录" in text


def test_collect_sessions_keeps_only_the_session_dirs_in_daily_json(skill, homes, tmp_path):
    codex, claude = homes
    module = _collector(skill)
    config = tmp_path / "daily.json"
    config.write_text(json.dumps({"person": {"name": "张三"}, "session_dirs": ["/work/be*"]}), encoding="utf-8")
    out = tmp_path / "digest.md"
    assert module.main(["--date", "2026-10-09", "--tz", "+08:00", "--codex-home", str(codex),
                        "--claude-home", str(claude), "--out", str(out), "--config", str(config)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "/work/beta" in text and "改一下 README" in text and "接着改 CLI" in text
    assert "/work/alpha" not in text and "把接入说明发给王五" not in text and "再看看 CI" not in text
    assert "Codex 0 个、Claude Code 1 个" in text and "另有 3 个会话不在其中" in text
    assert "日进展任务自己的运行 3 次" in text  # 略去的照样算


def test_session_dirs_match_the_directory_its_subdirectories_and_wildcards(skill, tmp_path):
    module = _collector(skill)
    config = tmp_path / "daily.json"
    config.write_text(json.dumps({"session_dirs": ["~/TKOS", "/work/tkos-*"]}), encoding="utf-8")
    dirs = module.session_dirs(config)
    home = os.path.expanduser("~")
    assert module.in_dirs(os.path.join(home, "TKOS"), dirs) and module.in_dirs(os.path.join(home, "TKOS", "a", "b"), dirs)
    assert module.in_dirs("/work/tkos-runtime/src", dirs)
    assert not module.in_dirs(os.path.join(home, "TKOS-other"), dirs)  # 只认整级目录，不按字符串前缀
    assert not module.in_dirs("/work/other", dirs) and not module.in_dirs("", dirs)  # 工作目录未知的不列
    assert module.in_dirs("/anything", []) and module.in_dirs("", [])  # 没写 session_dirs 就全列
    assert module.session_dirs(tmp_path / "missing.json") == []


@pytest.mark.parametrize("value", ['"~/TKOS"', "[1]", '[""]', "{}"])
def test_a_malformed_session_dirs_stops_the_collector(skill, homes, tmp_path, value, capsys):
    codex, claude = homes
    config = tmp_path / "daily.json"
    config.write_text('{"session_dirs": ' + value + '}', encoding="utf-8")
    module = _collector(skill)
    assert module.main(["--codex-home", str(codex), "--claude-home", str(claude), "--config", str(config)]) == 2
    assert "session_dirs 要写成目录的列表" in capsys.readouterr().err


def test_progress_is_scoped_by_the_work_itself_and_session_dirs_only_narrow_what_is_read(skill):
    """收集范围按方法侧 10/22 的写法：只写和本人负责的公司经营目标、Mission 及其相关 Task 直接相关的工作，按工作内容和
    任务的实际关联判，不按工具、本机目录，判断不了的不写。session_dirs（拆解侧 10/22 的建议）只缩小读取的范围，不是判断
    依据；建配置时照本人说的目录写，不自己猜。各处不再说「TKOS 项目」。"""
    docs = _docs(skill)
    for name, text in docs.items():
        assert "TKOS 项目" not in text and "TKOS 的工作" not in text and "TKOS 的目录" not in text, name
    skill = docs["SKILL.md"]
    assert "公司经营目标、Mission 及其相关 Task" in skill
    scope = skill.split("## 收集范围")[1].split("## 配置")[0]
    assert all(label in scope for label in ("**纳入**", "**不纳入**", "**怎么判**"))
    assert "不按会话在哪个工具" in scope and "判断不了" in scope and "不决定算不算进展" in scope
    config, setup = skill.split("## 配置")[1].split("## 每次运行")[0], docs["setup.md"]
    assert "不要替本人加它" not in config + setup and "不要自己猜" in config and "只缩小读取的范围" in config
    assert "要不要只读某些目录下的会话" in setup and "照着写进 `session_dirs`" in setup
    collect = docs["write.md"].split("## 1. 收集今天的进展")[1].split("## 2. 按目标对象整理")[0]
    assert "按「收集范围」判" in collect and "没有 `session_dirs`" in collect and "提醒" in collect


# ------------------------------------------------------------------------------- 两条路：capture_switch 与 mode


def _skill(skill: Path) -> str:
    return (skill / "SKILL.md").read_text(encoding="utf-8")


def _ref(skill: Path, name: str) -> str:
    return (skill / "references" / name).read_text(encoding="utf-8")


def _step_zero(text: str) -> str:
    return text.split("### 0. ")[1].split("\n## ")[0]


def test_step_zero_takes_the_route_from_the_scripts_mode_and_not_from_the_agents_own_judgement(skill):
    docs = _docs(skill)
    skill = docs["SKILL.md"]
    step_zero = _step_zero(skill)
    assert all(word in step_zero for word in ("`mode`", "`check_only`", "`write`", "`capture_switch`", "不自己判断"))
    rule, = [line for line in skill.split("## 不做的事")[1].split("## 收集范围")[0].splitlines()
             if line.startswith("- 不自己判断")]
    assert "capture_switch" in rule and "check_only" in rule
    for text in docs.values():
        assert "### 持续来源先核完整获准范围" not in text  # 并进第 0 步与只查漏，不留第二套说法
        assert "尚未启用持续来源" not in text and "已启用持续来源的人日终只核覆盖" not in text


def test_step_zero_tells_each_case_which_reference_to_read_now(skill):
    """定时运行没人在场，Agent 只读得到第 0 步写明要读的那份。切换不是一次运行，不经过选日，所以排在找 Python 之前。"""
    text = _skill(skill)
    lines = [line.strip() for line in _step_zero(text).splitlines()]

    def linked(line: str) -> set[str]:
        return set(re.findall(r"\]\(references/([\w-]+\.md)\)", line))

    missing, = [line for line in lines if "daily.json" in line and "现在去读" in line]
    assert linked(missing) == {"setup.md"} and "定时运行" in missing and "什么都不写" in missing
    assert any("按 `mode` 现在去读" in line for line in lines)
    write, = [line for line in lines if line.startswith("- `write`：")]
    check_only, = [line for line in lines if line.startswith("- `check_only`：")]
    assert linked(write) == {"write.md"} and linked(check_only) == {"check-only.md", "write.md"}
    switch, = [line for line in lines if "提出要切换到本机采集" in line]
    assert "现在去读" in switch and linked(switch) == {"switch-to-capture.md"} and "不跑下面的选日" in switch
    python = next(i for i, line in enumerate(lines) if line.startswith("- 先找 Python"))
    assert lines.index(missing) < python and lines.index(switch) < python
    for name in ("setup.md", "write.md", "check-only.md", "switch-to-capture.md"):
        assert (skill / "references" / name).is_file(), name
    for moved in ("## 切换到本机采集", "### 1. 收集今天的进展", "### 3. 写入", "### 已切换的人", "问一次本人的名字"):
        assert moved not in text, moved


def test_every_relative_link_in_the_skill_lands_on_a_file(skill):
    for path in (skill / "SKILL.md", *sorted((skill / "references").glob("*.md"))):
        for target in re.findall(r"\]\(([^)\s]+)\)", path.read_text(encoding="utf-8")):
            if not re.match(r"[a-z]+://", target):
                assert (path.parent / target.split("#")[0]).is_file(), (path.name, target)


def test_the_references_point_back_only_at_steps_that_are_still_where_they_say(skill):
    for path in sorted((skill / "references").glob("*.md")):
        text = path.read_text(encoding="utf-8")
        assert set(re.findall(r"SKILL\.md 第 (\d+) [步节]", text)) <= {"0"}, path.name
        assert set(re.findall(r"write\.md 第 (\d+) [步节]", text)) <= {"1", "2", "3", "4"}, path.name


def test_the_write_route_skips_what_the_local_capture_already_recorded(skill):
    from memory_service_runtime.governed.world_app_sources_engine import _source_content
    from memory_service_runtime.governed.world_app_sources_models import SourceItem

    write = _ref(skill, "write.md").split("## 3. 写入")[1].split("## 4. 汇报")[0]
    item = SourceItem.model_validate({"item_id": "one", "item_version": "v1", "classification": "fact",
                                      "field_key": "record/progress", "value": "A bounded source fact.",
                                      "quote": "Original words.", "occurred_at": "2026-11-02T00:00:00Z"})
    emitted = _source_content({"adapter": "a", "source_id": "s", "locator": "l"}, item)["format"]
    assert f"`{emitted}`" in write  # 技能认的格式串就是采集真正写进事件的那个
    assert "未重复" in write
    assert all(word in write for word in ("`world_record_event`", "`world_refresh_state`", "【日进展·补充】"))


def test_the_switch_flow_checks_the_prerequisites_and_needs_the_persons_consent(skill):
    flow = _ref(skill, "switch-to-capture.md")
    for word in ("`session_dirs`", "后台自动整理", "按人汇总视图", "明确同意", "不代停", "`world-record`", "未核实"):
        assert word in flow, word
    assert "不得自己判断" in flow
    assert "定时运行" in flow  # 定时运行没人可问，不写配置


def test_scheduling_keeps_to_the_same_switch_rule_as_the_skill(skill):
    scheduling = (skill / "references" / "scheduling.md").read_text(encoding="utf-8")
    assert "capture_switch" in scheduling and "`check_only`" in scheduling and "`write`" in scheduling
    assert "尚未启用持续来源" not in scheduling
    assert all(f"`{tool}`" in scheduling for tool in
               ("world_app_sources_list", "world_app_sources_runs", "world_app_sources_imports"))


def test_the_documented_capture_switch_is_what_the_script_accepts(skill):
    flow = _ref(skill, "switch-to-capture.md")
    block, = re.findall(r"```json\n(\"capture_switch\".*?)\n```", flow, re.S)
    documented = json.loads("{" + block + "}")["capture_switch"]
    filled = {"confirmed_at": "2026-11-06T10:00:00+08:00", "selection_id": "4b1e5a0c-8d3f-4a62-9c17-2f6d0a9b7e11"}
    assert set(documented) == set(filled)
    selector = _load(skill / "scripts" / "select_dates.py")
    assert selector.capture_mode({"capture_switch": {key: filled[key] for key in documented}}) == "check_only"


# --------------------------------------------------------------------------- 只属于插件 world-daily 的


def _plugin_docs() -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8")
            for path in (PLUGIN_SKILL / "SKILL.md", *sorted((PLUGIN_SKILL / "references").glob("*.md")))}


def test_the_plugin_skill_says_it_runs_on_the_plugin_connection_and_needs_python():
    skill = _plugin_docs()["SKILL.md"]
    head, body = skill.split("---")[1], skill.split("---", 2)[2]
    assert re.search(r"^description: \S.{40,}$", head, re.M)
    assert "tkos-world MCP" not in head
    assert "插件 world 连接" in body and "都要 Python" in _step_zero(skill)


def test_the_plugin_description_is_one_or_two_sentences_and_keeps_the_trigger_phrases():
    """技能清单超预算时先丢最少调用的技能的描述，描述越长越挤别的技能。"""
    description, = re.findall(r"^description: (.*)$", _plugin_docs()["SKILL.md"].split("---")[1], re.M)
    assert description.count("。") <= 2 and len(description) <= 150, len(description)
    for phrase in ("每日定时任务", "「写今天的进展」", "「把日进展写进本体」", "「同步今天的进展」", "「设一个每天写进展的定时任务」",
                   "切换到本机采集"):  # 切换流程只在正文第 0 步指到，描述里不提就匹配不到这个技能
        assert phrase in description, phrase


def test_the_plugin_skill_finds_python_and_stops_without_it():
    """先用 ~/.tkos-world/venv 的，没有再用系统的；都没有就停在第 0 步，汇报怎么在对话里先记。收集会话用同一个。
    只查漏也要先跑第 0 步的选日脚本才知道 mode，所以停机话术、排期文档和插件 README 都写「写日报、日终快照与查漏都要
    Python」。"""
    docs = _plugin_docs()
    skill = docs["SKILL.md"]
    step_zero = _step_zero(skill)
    order = ["~/.tkos-world/venv/bin/python", "`python3`", "\\.tkos-world\\venv\\Scripts\\python.exe", "`py -3`",
             "「world-daily（写日报、日终快照与查漏）都要 Python；没有就先用 world-record 在对话里记」",
             "`<python>` 运行 `<skill 目录>/scripts/collect_sessions.py --select-dates`"]
    positions = [step_zero.index(phrase) for phrase in order]
    assert positions == sorted(positions)
    collect = docs["write.md"].split("## 1. 收集今天的进展")[1].split("## 2. 按目标对象整理")[0]
    assert "`<python> <skill 目录>/scripts/collect_sessions.py`" in collect
    assert "& <python> <skill 目录>\\scripts\\collect_sessions.py" in collect
    assert "（写日报、日终快照与查漏）都要 Python" in step_zero
    assert "写日报、日终快照与查漏都要先跑它们" in docs["scheduling.md"].split("2. **备好 Python。**")[1].split("3. ")[0]
    assert "写日报、日终快照与查漏都要本机有 Python" in (PLUGIN_SKILL.parents[1] / "README.md").read_text(encoding="utf-8")


def test_without_python_the_local_capture_checks_are_said_to_go_unreported():
    """没有 Python 停在第 0 步：本机采集的三项查漏（后台轮失败、Codex 钩子没在跑、这台机器为什么不采集）都报不出来，要说出来。"""
    step_zero = _step_zero(_plugin_docs()["SKILL.md"])
    stop = step_zero.split("都没有就停下")[1].split("\n")[0]
    assert all(word in stop for word in ("后台轮", "Codex", "钩子", "不采集", "报不出来"))


def _switched_route() -> str:
    route = _plugin_docs()["check-only.md"]
    assert "`check_only`" in route.split("\n", 1)[0]
    return route


def test_the_switched_route_checks_the_local_capture_through_the_installed_command():
    """查本机采集也从收集脚本这条命令进（定时任务已放行它），读的是它交回的 selections 与 findings；每项选择都在 world 里核。"""
    route = _switched_route()
    assert "`<python>` 运行 `<skill 目录>/scripts/collect_sessions.py --capture-check" in route
    assert "`selections`" in route and "`findings`" in route and "/hooks" in route
    for tool in ("world_app_sources_list", "world_app_sources_runs", "world_app_sources_imports"):
        assert f"`{tool}`" in route, tool
    assert "capture_switch.selection_id" in route and "selection_version" in route
    assert "world-record" in route and "不转去" in route


def test_the_switched_route_records_what_capture_cannot_read_and_writes_the_snapshot_from_the_days_events():
    """决定十：会话进展由采集记，日进展不再从会话提四段事件；飞书、extra_sources、会上的结论照旧记事件；日终快照按当天
    本人名下进 world 的事件写，不重读会话；没有素材不写。会话只拿来列采集没盖到的缺口。"""
    route = _switched_route()
    for word in ("飞书", "`extra_sources`", "会", "`world_record_event`", "`world_refresh_state`", "world-source-evidence/0.1",
                 "`person.principal_id`", "`recorded_at`", "不重读会话", "只用来列缺口", "不写快照"):
        assert word in route, word
    plugin = _plugin_docs()
    assert all("这一路不读" not in text and "日终不再读它们" not in text for text in plugin.values())
    flow = plugin["switch-to-capture.md"]
    sources, = [line for line in flow.splitlines() if "`extra_sources`" in line]
    assert "照旧" in sources and "`world-record`" in sources


def _step(route: str, number: int) -> str:
    return route.split(f"\n{number}. **")[1].split(f"\n{number + 1}. **")[0]


def test_the_snapshot_window_starts_at_the_earlier_of_the_day_and_the_previous_snapshot():
    """定时任务 20:30 跑，之后到 24:00 记下的事实第二天也要进快照；同一天第二次写快照不能丢掉第一次的素材。
    所以素材窗口从「这一天 00:00（本机时区）」和「上一条快照记下的时刻」中更早的那个起，往前最多 7 天；
    当天本人在目标上记的日进展事件都算素材，不只这一次记的；被撤回、被更正的不算；别的来源的事实 source 取 other。"""
    snapshot = _step(_switched_route(), 5)
    for word in ("本机时区", "上一条快照记下的时刻", "`confirmed_at`", "更早的那个", "最多往前 7 天", "`corrected_by`",
                 "`【日进展`", "`other`"):
        assert word in snapshot, word
    assert "只留 `recorded_at` 落在 `date` 这一天" not in snapshot


def test_the_snapshot_reads_the_selected_tasks_under_each_target_and_filters_by_recorded_at():
    """world_get_events 只给主体就是这个对象的事件，采集事实多半记在所选的 Task 上：每个目标的素材还要加上本机采集选择
    所选目标里、parent_ref 指向它的 Task 的事件；不在任何日进展目标之下的，汇报里列出、不另写快照。since 过滤的是
    occurred_at：往前放宽（7 天或上一条快照更早的那个），再按 recorded_at 落在这一天筛，补送的旧事实才进得来。"""
    route = _switched_route()
    snapshot = _step(route, 5)
    for word in ("`world_app_sources_targets`", "`world_get_object`", "`parent_ref`", "7 天", "上一条快照", "`recorded_at`",
                 "`source_event_refs`", "`content.text`", "`source.source_id`", "`web`"):
        assert word in snapshot, word
    assert "`occurred_at` 或 `recorded_at` 落在" not in route  # since 按发生时刻筛，按记下时刻算这一天要放宽 since 再本地筛
    report = _step(route, 6)
    assert "不在任何日进展目标之下" in report and "漏跑" in report and "不会补" in report


def test_the_switched_route_names_the_session_command_apart_from_the_capture_check():
    route = _switched_route()
    assert "不带 `--capture-check`" in _step(route, 3)
    local = _step(route, 1)
    assert all(word in local for word in ("Claude Code 的采集钩子没在跑", "对不上 world 的导入", "读不了的会话文件"))


def test_the_skill_intro_and_scheduling_say_what_the_switched_route_does_now():
    docs = _plugin_docs()
    assert all("改为只查漏、提醒，不写日报" not in text for text in docs.values())
    switched = docs["SKILL.md"].split("## 不做的事")[0].split("`check_only`")[1]
    assert all(word in switched for word in ("飞书", "快照", "查采集的漏"))
    scheduling = docs["scheduling.md"]
    assert "--capture-check" in scheduling and "不写日报" not in scheduling and "由组件沿原进度" not in scheduling
    # 写快照要先读所选目标：定时运行没人点批准，四个来源读取工具都要事先放行
    grants = [line for line in scheduling.splitlines() if "已切换到本机采集的人" in line and "放行" in line]
    assert len(grants) == 2 and all("`world_app_sources_targets`" in line for line in grants)
    assert "`world_app_sources_targets`" in _switched_route().split("\n\n")[1]


def test_the_plugin_skill_needs_no_local_mcp_config_and_restarts_on_a_contract_mismatch():
    """插件连接按 scope 自己认契约版本（tkos_world_mcp/remote.py 选面），没有 TKOS_WORLD_CONTRACT_VERSION 可配；
    版本对不上时照旧停下、不重试，改为请本人重启。本机 MCP、agent.token 启动、tkos-world update 都不再出现。"""
    docs = _plugin_docs()
    line, = [line for line in docs["SKILL.md"].splitlines() if "PROTOCOL_WRITE_DISABLED" in line]
    assert all(code in line for code in ("PROTOCOL_BINDING_CONFLICT", "PROTOCOL_NOT_SUPPORTED"))
    assert "不要重试" in line and "重启" in line and "scheduling.md" in line and "`auto`" not in line
    assert "## 契约版本与插件更新" in docs["scheduling.md"]
    for name, text in docs.items():
        for stale in ("TKOS_WORLD_CONTRACT_VERSION", "tkos-world update", "tkos-world-mcp", "claude mcp add -s user",
                      "TKOS_WORLD_AGENT_TOKEN"):
            assert stale not in text, (name, stale)
    for name in docs.keys() - {"payloads.md"}:  # payloads.md 的样例正文里讲的是 10 月的旧事，不算
        assert "tkos-world MCP" not in docs[name] and "接入说明" not in docs[name], name


def test_the_plugin_skill_writes_under_the_person_logged_into_the_plugin():
    docs = _plugin_docs()
    skill = docs["SKILL.md"]
    intro = skill.split("## 不做的事")[0]
    assert "插件 world 连接" in intro and "登录的本人名下" in intro
    assert all("还没换成人凭证的" not in text for text in docs.values())
    credentials, = [line for line in skill.splitlines() if line.startswith("- 不碰凭证")]
    assert "插件连接的登录" in credentials


def test_the_prompts_the_plugin_docs_give_are_runs_the_collector_skips():
    """scheduling.md 与插件 README 让人敲的每个调起写法，收集脚本都认得出是日进展自己的运行，不会把它当成当天的工作再列一遍。"""
    scheduling = _plugin_docs()["scheduling.md"]
    readme = (PLUGIN_SKILL.parents[1] / "README.md").read_text(encoding="utf-8")
    prompts = set(re.findall(r"`([$/][\w:-]+(?: 定时运行)?)`", scheduling))
    assert {"$world-daily 定时运行", "/world:world-daily 定时运行", "$world-daily", "/world:world-daily"} <= prompts
    assert not any("tkos-world-daily" in prompt for prompt in prompts)
    prompts |= {prompt for prompt in re.findall(r"`([$/][\w:-]+(?: 定时运行)?)`", readme) if "daily" in prompt}
    module = _collector(PLUGIN_SKILL)
    assert all(module._calls_daily(prompt) for prompt in prompts)


DAILY_CALLS = json.loads((ROOT / "packages" / "world-capture" / "tests" / "daily-calls.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(("text", "daily"), [(text, True) for text in DAILY_CALLS["daily"]]
                         + [(text, False) for text in DAILY_CALLS["not_daily"]])
def test_the_collector_tells_daily_runs_by_the_same_cases_as_the_capture_library(text, daily):
    assert _collector(PLUGIN_SKILL)._calls_daily(text) is daily


@pytest.mark.parametrize("text", [
    "<command-name>/world:world-daily</command-name>",
    "/world:world-daily 定时运行",
    "Base directory for this skill: /h/.claude/plugins/cache/m/world/0.12.0/skills/world-daily\n\n# 每日进展写进本体",
    "Base directory for this skill: C:\\Users\\h\\.claude\\plugins\\cache\\m\\world\\0.12.0\\skills\\world-daily",
])
def test_the_plugin_collector_skips_a_run_called_by_the_plugin_names(tmp_path, text):
    path = tmp_path / "s.jsonl"
    _write(path, [
        _claude("2026-10-09T02:00:00.000Z", "user", "这个 Mission 谁负责"),
        _claude("2026-10-09T02:00:30.000Z", "assistant", [{"type": "text", "text": "负责人是张三"}]),
        _claude("2026-10-09T02:01:00.000Z", "user", [{"type": "text", "text": text}], isMeta=text.startswith("Base")),
        _claude("2026-10-09T02:02:00.000Z", "assistant", [{"type": "text", "text": "已写入事件 e1"}]),
    ], datetime(2026, 10, 9, 12, tzinfo=TZ))
    plugin = _collector(PLUGIN_SKILL)
    start, end = plugin.day_window(DAY, TZ)
    session = plugin.claude_session(path, start, end)
    assert [answer for _, answer in session.answers] == ["负责人是张三"] and session.daily_runs == 1


def test_the_tools_the_plugin_skill_names_are_on_the_plugin_connection():
    pytest.importorskip("mcp")
    from tkos_world_mcp import application
    from tkos_world_mcp.tools_v03 import FACE

    named = set().union(*(re.findall(r"`(world_\w+)`", text) for text in _plugin_docs().values()))
    assert {"world_record_event", "world_refresh_state", "world_app_sources_list"} <= named
    assert named <= set(application.face(FACE).tools)
