"""插件 world-daily：已切换到本机采集的人，日终查本机采集的漏（scripts/capture_check.py，经 collect_sessions.py --capture-check 调起）。

查的是 world-capture 插件写的本机状态目录：后台轮的失败（rounds/）、Codex 的采集钩子有没有在跑（transcripts/ 与当天的
Codex 会话文件）、这台机器为什么不采集（unsupported.json）、迁移时找不到原文的条目（import.json）、组件在采集时插件
暂停送出（paused.json），以及每种 Agent 要在 world 里核的那项选择（config.json 的 agents，没有时退回 daily.json 的
capture_switch）。数据都是合成的，放在临时目录里；不读本人的 ~/.tkos-world、~/.codex。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "plugins" / "world" / "skills" / "world-daily" / "scripts"
TZ = timezone(timedelta(hours=8))
DAY = date(2026, 11, 17)
NOW = datetime(2026, 11, 17, 20, 30, tzinfo=TZ)
CLAUDE = "claude-session-jsonl/1"
CODEX = "codex-rollout-jsonl/1"
SELECTION = {"claude": "8bcc1024-f20a-4baf-a55b-a017f3564606", "codex": "3a0c3cc1-6c55-4f43-9d0f-6f5a2e1f0b11"}
SWITCH = {"confirmed_at": "2026-11-06T10:00:00+08:00", "selection_id": "4b1e5a0c-8d3f-4a62-9c17-2f6d0a9b7e11"}


def _run_path(name: str) -> dict:
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # 插件目录整个打进包，不能留下 __pycache__
    try:
        return runpy.run_path(str(SCRIPTS / name))
    finally:
        sys.dont_write_bytecode = previous


@pytest.fixture(scope="module")
def checker() -> dict:
    return _run_path("capture_check.py")


@pytest.fixture(scope="module")
def collector() -> dict:
    return _run_path("collect_sessions.py")


def _put(path: Path, value) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


def _utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _at(hhmm: str, day: date = DAY) -> datetime:
    hour, minute = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)


class Machine:
    """一台合成的本机：采集状态目录 home，Codex 的 sessions 文件夹。"""

    def __init__(self, root: Path):
        self.root = root
        self.home = root / "capture"
        self.sessions = root / "codex" / "sessions"
        self.projects = root / "claude" / "projects"
        self.home.mkdir(parents=True)

    def config(self, agents=("claude", "codex"), **override) -> None:
        folders = {"claude": str(self.projects), "codex": str(self.sessions)}
        entries = {agent: {"selection_id": SELECTION[agent], "selection_version": 1,
                           "source_id": f"local-capture-{agent}-syn-device",
                           "format": {"claude": CLAUDE, "codex": CODEX}[agent],
                           "history_from": "2026-11-17T00:00:00+08:00", "confirmed_at": "2026-11-17T00:00:30+08:00",
                           "folder": folders[agent]} for agent in agents}
        for agent, changes in override.items():
            entries[agent] = changes if changes is None or not isinstance(changes, dict) else {**entries[agent], **changes}
        _put(self.home / "config.json", {"device_id": "syn-device", "agents": entries})

    def round(self, agent: str, at: datetime, failure=None, mismatches=(), failed_batches=(), calls=(), next_round_at=None) -> None:
        """一份后台轮记录；calls 给这一轮各次调用的 kind；next_round_at 是启动程序写的下一轮最早时刻，不给就不写这个键（旧记录）。"""
        stamp = at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        round_id = f"{stamp}-{hashlib.sha256((agent + stamp).encode()).hexdigest()[:8]}"
        _put(self.home / "rounds" / f"{round_id}.json", {
            "round_id": round_id, "agent": agent, "format": {"claude": CLAUDE, "codex": CODEX}[agent], "trigger": "waited",
            "started_at": _utc(at), "finished_at": _utc(at + timedelta(minutes=3)), "taken": 0, "accepted": 0, "nulls": 0,
            "rejected": 0, "calls": [{"kind": kind} for kind in calls], "mismatches": list(mismatches), "failed_batches": list(failed_batches), "imports": [], "usage": None,
            "exit_code": 1 if failure else 0,
            "failure": failure, "report": None, "backlog": None,
            **({"next_round_at": _utc(next_round_at)} if next_round_at else {})})

    def delivered(self, agent: str, rows: list[dict]) -> None:
        fmt = {"claude": CLAUDE, "codex": CODEX}[agent]
        path = self.home / "delivered" / f"{fmt}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as out:
            for row in rows:
                out.write(json.dumps(row, ensure_ascii=False) + "\n")

    def audit(self, agent: str, finished: datetime, screened=(0, 0, 0, 0, 0), null=(0, 0, 0, 0, 0), disagreements=(),
              partial=False) -> Path:
        """一份每周复核：audits/<格式>/<UTC 日期>.json。两类各给 (pool, sampled, unreadable, unanswered, failed[, invalid])，
        分歧给每条的 kind。"""
        fmt = {"claude": CLAUDE, "codex": CODEX}[agent]
        names = ("pool", "sampled", "unreadable", "unanswered", "failed", "invalid")
        stamp = finished.astimezone(timezone.utc)
        return _put(self.home / "audits" / fmt / f"{stamp:%Y-%m-%d}.json", {
            "audit_id": f"{stamp:%Y%m%dT%H%M%SZ}-0000abcd", "round_id": "r", "agent": agent, "format": fmt,
            "started_at": _utc(finished - timedelta(minutes=2)), "finished_at": _utc(finished), "partial": partial,
            "window": {"from": _utc(finished - timedelta(days=7)), "to": _utc(finished)},
            "screened": dict(zip(names, screened)), "null": dict(zip(names, null)),
            "disagreements": [{"kind": kind, "item_id": f"entry-{n}", "item_version": "v", "session": "0" * 64, "line": n + 1,
                               "result": {"classification": "fact"}} for n, kind in enumerate(disagreements)],
            "usage": {"input_tokens": 1000, "cached_input_tokens": 0, "output_tokens": 50}})

    def queue(self, agent: str, count: int, first_seen: datetime) -> None:
        fmt = {"claude": CLAUDE, "codex": CODEX}[agent]
        for index in range(count):
            item = "entry-" + hashlib.sha256(f"{fmt}:{agent}-{index}".encode()).hexdigest()
            version = hashlib.sha256(f"v{index}".encode()).hexdigest()
            _put(self.home / "queue" / fmt / f"{item}@{version}.json", {
                "item_id": item, "item_version": version, "locator": f"local-capture:s/{item}@{version}", "role": "user",
                "reported_at": _utc(first_seen), "text": "合成", "first_seen_at": _utc(first_seen + timedelta(minutes=index))})

    def position(self, fmt: str, updated: datetime) -> None:
        path = str(self.sessions / f"{fmt}-{updated.timestamp()}.jsonl")
        _put(self.home / "transcripts" / f"{hashlib.sha256(path.encode()).hexdigest()}.json", {
            "path": path, "format": fmt, "offset": 10, "size": 10, "mtime": int(updated.timestamp()), "head_bytes": 10,
            "head_sha256": "0" * 64, "lines": 1, "state": {}, "issues": {}, "updated_at": _utc(updated)})

    def codex_session(self, name: str, at: datetime, text: str = "把接入说明发给王五", **meta) -> Path:
        day = at.date()
        path = self.sessions / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}" / f"rollout-{name}.jsonl"
        lines = [
            {"timestamp": _utc(at), "type": "session_meta",
             "payload": {"id": "11111111-1111-4111-8111-111111111111", "cwd": "/work/alpha", "source": "vscode",
                         "thread_source": "user", **meta}},
            {"timestamp": _utc(at), "type": "event_msg", "payload": {"type": "item_completed", "item": {
                "type": "UserMessage", "content": [{"type": "text", "text": text}]}}},
            {"timestamp": _utc(at + timedelta(minutes=2)), "type": "event_msg", "payload": {"type": "item_completed", "item": {
                "type": "AgentMessage", "phase": "final_answer", "content": [{"type": "Text", "text": "已发"}]}}},
        ]
        _put(path, "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines))
        os.utime(path, (at.timestamp() + 120, at.timestamp() + 120))
        return path

    def claude_session(self, name: str, at: datetime, text: str = "改一下 README") -> Path:
        path = self.projects / "-work-beta" / f"{name}.jsonl"
        lines = [{"timestamp": _utc(at + timedelta(minutes=step)), "type": kind, "sessionId": "22222222-2222-4222-8222-222222222222",
                  "cwd": "/work/beta", "isSidechain": False, "message": {"role": kind, "content": content}}
                 for step, kind, content in ((0, "user", text), (1, "assistant", [{"type": "text", "text": "改好了"}]))]
        _put(path, "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines))
        os.utime(path, (at.timestamp() + 60, at.timestamp() + 60))
        return path

    def listing(self) -> dict[str, bytes]:
        return {str(path.relative_to(self.home)): path.read_bytes() for path in sorted(self.home.rglob("*")) if path.is_file()}


@pytest.fixture
def machine(tmp_path) -> Machine:
    return Machine(tmp_path)


def _check(checker, collector, machine: Machine, switch=None, day=DAY, now=NOW) -> dict:
    return checker["check"](machine.home, day, TZ, now, switch, collector["session_has_work"])


def _codes(result: dict) -> list[tuple[str, str | None]]:
    return [(item["code"], item.get("agent")) for item in result["findings"]]


def _finding(result: dict, code: str, agent: str | None = None) -> dict:
    found = [item for item in result["findings"] if item["code"] == code and item.get("agent") == agent]
    assert len(found) == 1, result["findings"]
    return found[0]


# ------------------------------------------------------------------------------------------- 后台轮的失败


def test_unrecovered_round_failures_report_the_class_period_streak_and_backlog(checker, collector, machine):
    machine.config()
    machine.round("claude", _at("08:00", DAY - timedelta(days=1)))
    machine.round("claude", _at("09:00"), {"class": "login_invalid", "detail": "api 401"})
    machine.round("claude", _at("10:00"), {"class": "login_invalid", "detail": "api 401"})
    machine.round("claude", _at("11:30"), {"class": "network", "detail": "model"})
    machine.queue("claude", 3, _at("08:30"))
    result = _check(checker, collector, machine)

    failing = _finding(result, "round_failing", "claude")
    assert failing["failing"] == 3
    assert failing["since"] == "2026-11-17T01:00:00Z" and failing["last"] == "2026-11-17T03:30:00Z"
    assert {(item["class"], item["count"]) for item in failing["classes"]} == {("login_invalid", 2), ("network", 1)}
    assert failing["queued"] == 3
    for words in ("Claude Code", "连续失败 3 轮", "11-17 09:00", "11-17 11:30", "登录失效", "积压 3 条", "重新登录"):
        assert words in failing["text"], words
    assert result["rounds"]["claude"] == {"rounds": 3, "ok": 0, "failed": 3, "queued": 3}


def test_a_failing_streak_reports_when_the_next_round_starts_at_the_earliest(checker, collector, machine):
    machine.config()
    machine.round("claude", _at("09:00"), {"class": "network", "detail": "model"}, next_round_at=_at("10:00"))
    machine.round("claude", _at("10:00"), {"class": "login_invalid", "detail": "api 401"}, next_round_at=_at("10:30"))
    machine.round("codex", _at("09:00"), {"class": "network", "detail": "model"}, next_round_at=_at("10:00"))
    machine.round("codex", _at("10:00"), {"class": "other", "detail": "timeout"}, next_round_at=_at("12:00"))
    result = _check(checker, collector, machine)

    claude = _finding(result, "round_failing", "claude")
    assert claude["next_round_at"] == "2026-11-17T02:30:00Z"
    assert "下一轮最早 11-17 10:30" in claude["text"]
    assert "登录好以后半小时内自动恢复" in claude["text"], "最近一轮是登录类的"
    codex = _finding(result, "round_failing", "codex")
    assert codex["next_round_at"] == "2026-11-17T04:00:00Z" and "下一轮最早 11-17 12:00" in codex["text"]
    assert "半小时内自动恢复" not in codex["text"], "最近一轮不是登录类的，间隔照旧翻倍"


def test_world_unavailable_last_also_says_it_recovers_within_half_an_hour(checker, collector, machine):
    machine.config()
    machine.round("codex", _at("09:00"), {"class": "world_unavailable", "detail": "mcp_not_ready"}, next_round_at=_at("09:30"))
    text = _finding(_check(checker, collector, machine), "round_failing", "codex")["text"]
    assert "下一轮最早 11-17 09:30" in text and "登录好以后半小时内自动恢复" in text


def test_with_mixed_classes_the_login_note_stands_as_its_own_sentence(checker, collector, machine):
    machine.config()
    machine.round("claude", _at("09:00"), {"class": "login_invalid", "detail": "api 401"}, next_round_at=_at("09:30"))
    machine.round("claude", _at("09:30"), {"class": "network", "detail": "model"}, next_round_at=_at("10:30"))
    machine.round("claude", _at("10:30"), {"class": "login_invalid", "detail": "api 401"}, next_round_at=_at("11:00"))
    text = _finding(_check(checker, collector, machine), "round_failing", "claude")["text"]
    assert "网络恢复后下一轮自动重试。登录好以后半小时内自动恢复。下一轮最早 11-17 11:00。" in text


def test_model_service_failures_are_named_as_such_not_as_other(checker, collector, machine):
    machine.config()
    machine.round("codex", _at("09:00"), {"class": "model_unavailable", "detail": "busy"}, next_round_at=_at("10:00"))
    machine.round("codex", _at("10:00"), {"class": "model_unavailable", "detail": "api 529"}, next_round_at=_at("12:00"))
    failing = _finding(_check(checker, collector, machine), "round_failing", "codex")
    assert {(item["class"], item["count"]) for item in failing["classes"]} == {("model_unavailable", 2)}
    assert "Codex 的模型服务限流、过载或额度用完 2 轮" in failing["text"]
    assert "服务恢复或额度重置后下一轮自动重试" in failing["text"]
    assert "其他" not in failing["text"] and "半小时内自动恢复" not in failing["text"], "不是登录类，间隔照旧翻倍"


def test_round_records_without_a_next_round_time_leave_it_out(checker, collector, machine):
    machine.config()
    machine.round("claude", _at("09:00"), {"class": "login_invalid", "detail": "api 401"})
    failing = _finding(_check(checker, collector, machine), "round_failing", "claude")
    assert failing["next_round_at"] is None and "下一轮最早" not in failing["text"]


def test_failures_followed_by_a_good_round_are_reported_as_recovered_not_as_failing(checker, collector, machine):
    machine.config()
    machine.round("codex", _at("09:00"), {"class": "world_unavailable", "detail": "mcp_not_ready"})
    machine.round("codex", _at("10:00"))
    result = _check(checker, collector, machine)
    assert ("round_failing", "codex") not in _codes(result)
    recovered = _finding(result, "round_recovered", "codex")
    assert recovered["failed"] == 1 and "Codex" in recovered["text"] and "已恢复" in recovered["text"]
    assert result["rounds"]["codex"] == {"rounds": 2, "ok": 1, "failed": 1, "queued": 0}


def test_a_streak_that_started_on_an_earlier_day_is_still_failing_and_counted_from_its_start(checker, collector, machine):
    machine.config()
    machine.round("claude", _at("21:00", DAY - timedelta(days=1)), {"class": "program_missing", "detail": "exit 127"})
    machine.round("claude", _at("09:00"), {"class": "program_missing", "detail": "exit 127"})
    failing = _finding(_check(checker, collector, machine), "round_failing", "claude")
    assert failing["failing"] == 2 and failing["since"] == "2026-11-16T13:00:00Z"
    assert "找不到" in failing["text"]


def test_rounds_that_all_succeeded_report_nothing(checker, collector, machine):
    machine.config()
    machine.round("claude", _at("09:00"))
    machine.round("claude", _at("12:00"))
    result = _check(checker, collector, machine)
    assert not [code for code, _ in _codes(result) if code.startswith("round_")]
    assert result["rounds"]["claude"] == {"rounds": 2, "ok": 2, "failed": 0, "queued": 0}


def test_a_queue_entry_waiting_more_than_a_day_is_reported_even_when_rounds_succeed(checker, collector, machine):
    machine.config()
    machine.round("codex", _at("19:00"))
    machine.queue("codex", 2, NOW - timedelta(hours=30))
    stale = _finding(_check(checker, collector, machine), "backlog_stale", "codex")
    assert stale["queued"] == 2 and "超过 24 小时" in stale["text"] and "Codex" in stale["text"]


def test_a_fresh_queue_is_not_a_finding(checker, collector, machine):
    machine.config()
    machine.queue("codex", 2, NOW - timedelta(hours=2))
    result = _check(checker, collector, machine)
    assert ("backlog_stale", "codex") not in _codes(result)
    assert result["rounds"]["codex"]["queued"] == 2


# ------------------------------------------------------------------------------- Codex 的采集钩子没在跑


def test_codex_sessions_today_with_no_codex_position_updated_mean_the_hook_is_not_running(checker, collector, machine):
    machine.config()
    machine.codex_session("a", _at("10:00"))
    machine.codex_session("b", _at("15:00"))
    machine.position(CLAUDE, _at("16:00"))  # Claude Code 的钩子在跑，不算 Codex 的
    machine.position(CODEX, _at("21:00", DAY - timedelta(days=1)))  # 昨天读过，今天没读
    finding = _finding(_check(checker, collector, machine), "hook_not_running", "codex")
    assert finding["sessions"] == 2
    assert "没信任" in finding["text"] and "/hooks" in finding["text"] and "world-capture" in finding["text"]


def test_one_codex_position_updated_today_means_the_hook_runs(checker, collector, machine):
    machine.config()
    machine.codex_session("a", _at("10:00"))
    machine.position(CODEX, _at("10:05"))
    assert ("hook_not_running", "codex") not in _codes(_check(checker, collector, machine))


@pytest.mark.parametrize("kind", ["daily_only", "before_capture_started", "subagent", "yesterday_only"])
def test_codex_sessions_the_hook_need_not_have_read_do_not_count(checker, collector, machine, kind):
    """日进展自己的运行、开始采集之前的、子 Agent 的、只在昨天的，都不拿来判钩子没在跑。"""
    if kind == "before_capture_started":
        machine.config(codex={"history_from": "2026-11-17T18:00:00+08:00"})
    else:
        machine.config()
    if kind == "daily_only":
        machine.codex_session("daily", _at("20:30"), text="$world-daily 定时运行")
    elif kind == "before_capture_started":
        machine.codex_session("early", _at("10:00"))
    elif kind == "subagent":
        machine.codex_session("sub", _at("10:00"), thread_source="subagent")
    else:
        machine.codex_session("old", _at("10:00", DAY - timedelta(days=1)))
    assert ("hook_not_running", "codex") not in _codes(_check(checker, collector, machine))


def test_codex_without_a_capture_entry_is_not_a_hook_problem(checker, collector, machine):
    machine.config(agents=("claude",))
    machine.codex_session("a", _at("10:00"))
    result = _check(checker, collector, machine)
    assert ("hook_not_running", "codex") not in _codes(result)
    assert [item["agent"] for item in result["selections"]] == ["claude"]


def test_claude_sessions_today_with_no_claude_position_updated_mean_its_hook_is_not_running(checker, collector, machine):
    """和 Codex 对称：开始采集以后当天有 Claude Code 会话，却没有一个 Claude Code 的位置文件被更新过。"""
    machine.config()
    machine.claude_session("a", _at("10:00"))
    machine.position(CODEX, _at("16:00"))
    finding = _finding(_check(checker, collector, machine), "hook_not_running", "claude")
    assert finding["sessions"] == 1
    for words in ("Claude Code 的采集钩子没在跑", "信任", "world-capture"):
        assert words in finding["text"], words
    machine.position(CLAUDE, _at("10:05"))
    assert ("hook_not_running", "claude") not in _codes(_check(checker, collector, machine))


def test_a_claude_session_that_is_only_the_daily_run_does_not_count(checker, collector, machine):
    machine.config()
    machine.claude_session("daily", _at("20:30"), text="/world:world-daily 定时运行")
    assert ("hook_not_running", "claude") not in _codes(_check(checker, collector, machine))


def test_a_session_file_that_vanishes_or_is_a_broken_link_is_skipped_and_counted(checker, collector, machine):
    """失效的符号链接、正被压缩挪走的文件读不了状态：跳过这一个，计数报出来，其余照常判。"""
    machine.config()
    machine.codex_session("a", _at("10:00"))
    folder = machine.sessions / "2026" / "11" / "17"
    (folder / "rollout-gone.jsonl").symlink_to(folder / "missing.jsonl")
    result = _check(checker, collector, machine)
    skipped = _finding(result, "session_files_skipped", "codex")
    assert skipped["skipped"] == 1 and "1 个" in skipped["text"]
    assert _finding(result, "hook_not_running", "codex")["sessions"] == 1


def test_state_files_written_with_a_bom_are_read(checker, collector, machine):
    """PowerShell 写的 JSON 可能带 UTF-8 BOM：照样读，不误报 config_unreadable。"""
    machine.config()
    machine.round("claude", _at("09:00"), {"class": "network", "detail": "model"})
    _put(machine.home / "unsupported.json", {"reason": "powershell_core", "system": "Windows", "os_version": "10.0"})
    for path in [machine.home / "config.json", machine.home / "unsupported.json", *(machine.home / "rounds").glob("*.json")]:
        path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8-sig")
    result = _check(checker, collector, machine)
    codes = _codes(result)
    assert ("config_unreadable", None) not in codes and ("unsupported", None) in codes and ("round_failing", "claude") in codes
    assert [item["agent"] for item in result["selections"]] == ["claude", "codex"]


# ------------------------------------------------------------------------- 本机对不上 world 的导入


def test_imports_that_do_not_match_this_machine_are_reported(checker, collector, machine):
    """「跑稳」第三项：送出时模型交的和骨架不一致、world 照收了（copy_mismatch），或送了这批里没有的条目（unknown_import）。
    判断那一步的对不上（not_in_batch 等）条目留在队列重判，不算；昨天的不算。"""
    machine.config()
    machine.round("claude", _at("09:00"), mismatches=[
        {"items": ["entry-a@v", "entry-b@v"], "reason": "copy_mismatch", "call": "send"},
        {"item_id": "entry-c", "item_version": "v", "reason": "not_in_batch"}])
    machine.round("claude", _at("11:00"), mismatches=[{"items": ["entry-d@v"], "reason": "unknown_import", "call": "send"}])
    machine.round("claude", _at("11:00", DAY - timedelta(days=1)),
                  mismatches=[{"items": ["entry-e@v"], "reason": "copy_mismatch", "call": "send"}])
    finding = _finding(_check(checker, collector, machine), "import_mismatch", "claude")
    assert (finding["copy_mismatch"], finding["unknown_import"], finding["items"]) == (1, 1, 3)
    assert "对不上" in finding["text"] and "3 条" in finding["text"]


def test_judge_side_mismatches_alone_are_not_an_import_problem(checker, collector, machine):
    machine.config()
    machine.round("codex", _at("09:00"), mismatches=[{"name": "entry-a@v", "reason": "unanswered", "call": "judge"}])
    assert ("import_mismatch", "codex") not in _codes(_check(checker, collector, machine))


# ------------------------------------------------------------------------- 判断的回复读不出的批


def test_batches_whose_answer_could_not_be_read_are_reported(checker, collector, machine):
    """一轮里有几批判断的回复读不出（rounds/ 的 failed_batches）：那几批的判断没落盘，条目留在队列再判，
    这一轮的 failure 仍是 null，所以不算后台轮失败，另报一项。同一条重判又答坏只算一条；昨天的不算。"""
    machine.config()
    machine.round("claude", _at("09:00"), failed_batches=[
        {"batch": 1, "detail": "answer_unreadable", "items": ["entry-a@v", "entry-b@v"]}])
    machine.round("claude", _at("11:00"), failed_batches=[
        {"batch": 1, "detail": "answer_unreadable", "items": ["entry-a@v", "entry-c@v"]},
        {"batch": 3, "detail": "answer_unreadable", "items": ["entry-d@v"]}])
    machine.round("claude", _at("13:00"))
    machine.round("claude", _at("11:00", DAY - timedelta(days=1)), failed_batches=[
        {"batch": 1, "detail": "answer_unreadable", "items": ["entry-e@v"]}])
    result = _check(checker, collector, machine)
    finding = _finding(result, "batch_failed", "claude")
    assert (finding["rounds"], finding["batches"], finding["items"]) == (2, 3, 4)
    assert "读不出" in finding["text"] and "4 条" in finding["text"] and "failed_batches" in finding["text"]
    assert ("round_failing", "claude") not in _codes(result) and ("round_recovered", "claude") not in _codes(result)
    assert result["rounds"]["claude"]["failed"] == 0


def test_candidates_dropped_after_failing_alone_are_reported(checker, collector, machine):
    """单独判满 3 次仍没判成的候选按 null 落盘（delivered 里 status dropped、code judge_failed），没经过判断就出了队列：
    今天落盘的报条数；昨天的、别的 dropped（比如 occurred_at_missing）不算。"""
    machine.config()
    today, yesterday = _utc(_at("10:00")), _utc(_at("10:00", DAY - timedelta(days=1)))
    machine.delivered("claude", [
        {"item_id": "entry-a", "item_version": "v", "status": "dropped", "code": "judge_failed", "round_id": "r1", "at": today},
        {"item_id": "entry-b", "item_version": "v", "status": "dropped", "code": "judge_failed", "round_id": "r1", "at": today},
        {"item_id": "entry-c", "item_version": "v", "status": "dropped", "code": "judge_failed", "round_id": "r0", "at": yesterday},
        {"item_id": "entry-d", "item_version": "v", "status": "dropped", "code": "occurred_at_missing", "round_id": "r1", "at": today},
        {"item_id": "entry-e", "item_version": "v", "status": "screened", "by": "rule:user", "round_id": "r1", "at": today}])
    machine.round("claude", _at("10:00"))
    finding = _finding(_check(checker, collector, machine), "judge_failed", "claude")
    assert finding["items"] == 2
    assert "2 条" in finding["text"] and "judge_failed" in finding["text"]


def test_rounds_with_no_failed_batches_report_nothing_about_batches(checker, collector, machine):
    machine.config()
    machine.round("codex", _at("09:00"))
    assert ("batch_failed", "codex") not in _codes(_check(checker, collector, machine))


# ------------------------------------------------------------------------------------------ 每周复核


def test_a_weekly_audit_finished_that_day_reports_its_counts_and_file(checker, collector, machine):
    """这一天做完的每周复核：复核了几条（分挡下的、判成 null 的两类）、分歧几条、读不到几条、没判成几批、交回不合格几条、文件在哪。"""
    machine.config()
    path = machine.audit("claude", _at("10:00"), screened=(41, 30, 0, 0, 0), null=(37, 28, 2, 1, 1, 3),
                         disagreements=("screened", "null", "null"))
    machine.audit("claude", _at("10:00", DAY - timedelta(days=7)), null=(5, 5, 0, 0, 0))
    finding = _finding(_check(checker, collector, machine), "audit", "claude")
    assert finding["sampled"] == {"screened": 30, "null": 28}
    assert finding["disagreements"] == {"screened": 1, "null": 2}
    assert (finding["unreadable"], finding["unanswered"], finding["failed"], finding["invalid"]) == (2, 1, 1, 3)
    assert (finding["file"], finding["earlier"], finding["partial"]) == (str(path), False, False)
    for words in ("Claude Code", "复核了 58 条", "挡下的 30 条", "判成 null 的 28 条", "分歧 3 条", "读不到", "2 条", "1 批",
                  "不合格的 3 条", str(path), "不会自动写进 world"):
        assert words in finding["text"], words
    assert "此前已报" not in finding["text"] and "没判完" not in finding["text"]


def test_the_latest_audit_in_the_last_eight_days_is_reported_and_one_from_before_that_day_says_so(checker, collector, machine):
    """日进展在固定时刻跑：晚于那个时刻做完的复核、电脑睡过点那天做完的，要在之后几天报出来。报最近 8 天里最新的那一份，
    查漏那天之前做完的注明此前已报；8 天以前的不报。"""
    machine.config()
    machine.audit("claude", _at("10:00", DAY - timedelta(days=6)), null=(9, 9, 0, 0, 0))
    machine.audit("claude", _at("22:00", DAY - timedelta(days=1)), null=(3, 3, 0, 0, 0))
    machine.audit("codex", NOW - timedelta(days=8, minutes=5), null=(3, 3, 0, 0, 0))
    result = _check(checker, collector, machine)
    finding = _finding(result, "audit", "claude")
    assert (finding["finished_at"], finding["sampled"], finding["earlier"]) == (_utc(_at("22:00", DAY - timedelta(days=1))),
                                                                             {"screened": 0, "null": 3}, True)
    assert "此前已报" in finding["text"] and "11-16 22:00" in finding["text"]
    assert [code for code in _codes(result) if code[0] == "audit"] == [("audit", "claude")]


def test_an_audit_cut_short_for_time_is_reported_as_incomplete(checker, collector, machine):
    machine.config()
    machine.audit("claude", _at("10:00"), screened=(30, 23, 0, 0, 3), partial=True)
    finding = _finding(_check(checker, collector, machine), "audit", "claude")
    assert finding["partial"] is True
    assert "时间不够" in finding["text"] and "没判完" in finding["text"]


def test_no_audit_in_the_last_eight_days_for_a_capturing_agent_is_reported(checker, collector, machine):
    """开始采集满 8 天、最近 8 天里有带准备调用的轮的 Agent，一份做完的复核都没有：报 audit_missing。没在采集的 Agent 不报。"""
    machine.config(agents=("claude",), claude={"history_from": "2026-11-01T00:00:00+08:00", "confirmed_at": "2026-11-01T00:00:30+08:00"})
    machine.audit("claude", NOW - timedelta(days=8, minutes=5), null=(3, 3, 0, 0, 0))
    machine.round("claude", NOW - timedelta(days=1), calls=("prepare", "judge", "report"))
    result = _check(checker, collector, machine)
    missing = _finding(result, "audit_missing", "claude")
    assert "8 天" in missing["text"] and "Claude Code" in missing["text"] and "rounds/" in missing["text"]
    assert ("audit_missing", "codex") not in _codes(result)
    machine.audit("claude", NOW - timedelta(days=7, hours=23), null=(3, 3, 0, 0, 0))
    assert ("audit_missing", "claude") not in _codes(_check(checker, collector, machine))


def test_prepared_rounds_before_the_last_audit_was_due_again_do_not_count(checker, collector, machine):
    """上一份复核在 9 天前做完，之后只在离它不满 7 天时有过带准备调用的轮：那几轮本来就不该复核，不报 audit_missing；
    满 7 天以后又有带准备调用的轮还没复核，才报。"""
    machine.config(agents=("claude",), claude={"history_from": "2026-11-01T00:00:00+08:00", "confirmed_at": "2026-11-01T00:00:30+08:00"})
    machine.audit("claude", NOW - timedelta(days=9), null=(3, 3, 0, 0, 0))
    machine.round("claude", NOW - timedelta(days=7, hours=22), calls=("prepare", "judge", "report"))
    assert ("audit_missing", "claude") not in _codes(_check(checker, collector, machine))
    machine.round("claude", NOW - timedelta(hours=3), calls=("prepare", "judge", "report"))
    assert ("audit_missing", "claude") in _codes(_check(checker, collector, machine))


def test_an_agent_with_no_prepared_round_in_the_last_eight_days_is_not_reported_as_missing_an_audit(checker, collector, machine):
    """最近 8 天里一次带准备调用的轮都没有：这种 Agent 没有要判的候选，复核挂在准备成功的轮末尾，起不了，不算漏。"""
    machine.config(claude={"history_from": "2026-11-01T00:00:00+08:00", "confirmed_at": "2026-11-01T00:00:30+08:00"},
                   codex={"history_from": "2026-11-01T00:00:00+08:00", "confirmed_at": "2026-11-01T00:00:30+08:00"})
    machine.round("claude", NOW - timedelta(hours=2), calls=("report",))
    machine.round("codex", NOW - timedelta(days=8, minutes=5), calls=("prepare", "judge", "report"))
    codes = _codes(_check(checker, collector, machine))
    assert ("audit_missing", "claude") not in codes and ("audit_missing", "codex") not in codes
    machine.round("codex", NOW - timedelta(days=7, hours=23), failure={"class": "network", "detail": "x"}, calls=("prepare",))
    assert ("audit_missing", "codex") in _codes(_check(checker, collector, machine)), "准备失败的轮也算：复核确实没跑"


def test_an_agent_capturing_for_less_than_eight_days_is_not_reported_as_missing_an_audit(checker, collector, machine):
    """开始采集不满 8 天的不报 audit_missing：开始的时刻看 config 那一项的 confirmed_at（本人在对话里确认、开始采集的那一刻），
    history_from 可以往前补历史，早于开始采集。confirmed_at 读不出时退回 history_from。"""
    started = (NOW - timedelta(days=7, hours=23)).isoformat()
    machine.config(claude={"history_from": "2026-10-01T00:00:00+08:00", "confirmed_at": started},
                   codex={"history_from": started, "confirmed_at": "不是时刻"})
    for agent in ("claude", "codex"):
        machine.round(agent, NOW - timedelta(hours=3), calls=("prepare", "judge", "report"))
    codes = _codes(_check(checker, collector, machine))
    assert ("audit_missing", "claude") not in codes and ("audit_missing", "codex") not in codes
    earlier = (NOW - timedelta(days=8, minutes=5)).isoformat()
    machine.config(claude={"history_from": "2026-10-01T00:00:00+08:00", "confirmed_at": earlier},
                   codex={"history_from": earlier, "confirmed_at": "不是时刻"})
    codes = _codes(_check(checker, collector, machine))
    assert ("audit_missing", "claude") in codes and ("audit_missing", "codex") in codes


# ------------------------------------------------------------------- 之前的日子报过的，注明此前已报


def test_a_streak_that_began_before_this_day_says_it_was_reported_before(checker, collector, machine):
    machine.config()
    machine.round("claude", _at("21:00", DAY - timedelta(days=1)), {"class": "login_invalid", "detail": "api 401"})
    machine.round("claude", _at("09:00"), {"class": "login_invalid", "detail": "api 401"})
    machine.round("codex", _at("09:00"), {"class": "network", "detail": "model"})
    result = _check(checker, collector, machine)
    assert "此前已报" in _finding(result, "round_failing", "claude")["text"]
    assert "此前已报" not in _finding(result, "round_failing", "codex")["text"]


@pytest.mark.parametrize("imported_at,earlier", [("2026-11-16T03:00:00Z", True), ("2026-11-17T03:00:00Z", False)])
def test_a_migration_gap_reported_on_an_earlier_day_says_so(checker, collector, machine, imported_at, earlier):
    machine.config()
    _put(machine.home / "import.json", {"format": "world-capture-import/0.1", "agent": "claude", "imported_at": imported_at,
                                        "missing": 4, "missing_items": []})
    assert ("此前已报" in _finding(_check(checker, collector, machine), "import_missing", "claude")["text"]) is earlier


# ----------------------------------------------------------------------------- 这台机器为什么不采集等


@pytest.mark.parametrize("reason,system,version,words", [
    ("macos_too_old", "Darwin", "14.6", "macOS 低于 15"),
    ("jq_missing", "Darwin", "15.1", "/usr/bin/jq"),
    ("powershell_core", "Windows", "10.0.19045.0", "Windows PowerShell 5.1"),
    ("something_new", "Darwin", "16.0", "something_new"),
])
def test_an_unsupported_machine_says_why_it_does_not_capture(checker, collector, machine, reason, system, version, words):
    _put(machine.home / "unsupported.json", {"reason": reason, "system": system, "os_version": version,
                                             "first_seen_at": "2026-11-10T01:00:00Z", "last_seen_at": "2026-11-17T09:00:00Z"})
    result = _check(checker, collector, machine)
    finding = _finding(result, "unsupported")
    assert finding["reason"] == reason
    assert words in finding["text"] and "不采集" in finding["text"] and version in finding["text"]
    assert "not_capturing" not in [code for code, _ in _codes(result)]  # 不采集的原因已经说了


def test_migration_items_without_their_text_are_reported_as_a_lasting_gap(checker, collector, machine):
    machine.config()
    _put(machine.home / "import.json", {
        "format": "world-capture-import/0.1", "agent": "claude", "selection_id": SELECTION["claude"],
        "imported_at": "2026-11-17T03:00:00Z", "delivered": 1125, "queued": 1700, "results": 3, "missing": 2,
        "missing_items": [{"item_id": "entry-a", "item_version": "v"}, {"item_id": "entry-b", "item_version": "v"}],
        "files": 251, "skipped_files": 0, "component_plan_pending": False, "open_at_login": False})
    finding = _finding(_check(checker, collector, machine), "import_missing", "claude")
    assert finding["missing"] == 2 and "不会进 world" in finding["text"] and "2 条" in finding["text"]


def test_a_migration_with_nothing_missing_is_not_a_finding(checker, collector, machine):
    machine.config()
    _put(machine.home / "import.json", {"format": "world-capture-import/0.1", "agent": "claude",
                                        "imported_at": "2026-11-17T03:00:00Z", "missing": 0, "missing_items": []})
    assert "import_missing" not in [code for code, _ in _codes(_check(checker, collector, machine))]


def test_the_component_capturing_pauses_sending_and_is_reported(checker, collector, machine):
    machine.config()
    _put(machine.home / "paused.json", {"reason": "component_capturing", "first_seen_at": "2026-11-17T01:00:00Z",
                                        "last_seen_at": "2026-11-17T09:00:00Z"})
    finding = _finding(_check(checker, collector, machine), "paused")
    assert finding["reason"] == "component_capturing"
    assert "组件" in finding["text"] and "暂停送出" in finding["text"]


# ------------------------------------------------------------------------------------- 要核的选择


def test_each_agent_capturing_on_this_machine_has_its_selection_checked(checker, collector, machine):
    machine.config()
    result = _check(checker, collector, machine, switch=SWITCH["selection_id"])
    assert result["selections"] == [
        {"agent": "claude", "selection_id": SELECTION["claude"], "selection_version": 1, "from": "config"},
        {"agent": "codex", "selection_id": SELECTION["codex"], "selection_version": 1, "from": "config"},
    ]


@pytest.mark.parametrize("state", ["no_home", "no_config", "no_agents"])
def test_without_a_local_capture_entry_the_switch_selection_is_checked_as_before(checker, collector, tmp_path, state):
    """切换在组件那时就写好的 daily.json（只有一个 selection_id）照样能用：本机还没有插件采集的配置时，核的就是它。"""
    machine = Machine(tmp_path)
    if state == "no_home":
        machine.home.rmdir()
    elif state == "no_agents":
        _put(machine.home / "config.json", {"device_id": "syn-device", "agents": {}})
    result = _check(checker, collector, machine, switch=SWITCH["selection_id"])
    assert result["selections"] == [
        {"agent": None, "selection_id": SWITCH["selection_id"], "selection_version": None, "from": "capture_switch"}]
    assert _codes(result) == [("not_capturing", None)]
    assert "开始采集 world 进展" in result["findings"][0]["text"]


@pytest.mark.parametrize("broken", [
    {"format": "claude-session-jsonl/1"},
    {"selection_id": "not-a-uuid"},
    {"selection_version": 0},
    {"history_from": "2026-11-17T00:00:00"},
    {"folder": "relative/sessions"},
    "not an object",
])
def test_an_entry_the_hook_would_ignore_is_reported_and_not_checked(checker, collector, machine, broken):
    machine.config(codex=broken)
    result = _check(checker, collector, machine)
    finding = _finding(result, "entry_invalid", "codex")
    assert "Codex" in finding["text"] and "开始采集 world 进展" in finding["text"]
    assert [item["agent"] for item in result["selections"]] == ["claude"]


def test_an_unreadable_config_is_reported_and_falls_back_to_the_switch_selection(checker, collector, machine):
    _put(machine.home / "config.json", "{not json")
    result = _check(checker, collector, machine, switch=SWITCH["selection_id"])
    assert _codes(result) == [("config_unreadable", None)]
    assert [item["from"] for item in result["selections"]] == ["capture_switch"]


def test_a_healthy_machine_has_no_findings(checker, collector, machine):
    machine.config()
    machine.round("claude", _at("09:00"))
    machine.codex_session("a", _at("10:00"))
    machine.position(CODEX, _at("10:05"))
    assert _check(checker, collector, machine)["findings"] == []


def test_the_check_only_reads_the_capture_state(checker, collector, machine):
    machine.config()
    machine.round("claude", _at("09:00"), {"class": "other", "detail": "timeout"})
    machine.queue("claude", 1, _at("08:00"))
    machine.codex_session("a", _at("10:00"))
    _put(machine.home / "paused.json", {"reason": "component_capturing", "first_seen_at": "2026-11-17T01:00:00Z",
                                        "last_seen_at": "2026-11-17T09:00:00Z"})
    before = machine.listing()
    _check(checker, collector, machine)
    assert machine.listing() == before


# ------------------------------------------------------------------------- 已装好的命令入口


def _entry(machine: Machine, daily: Path, *extra: str) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if key not in {"TKOS_CAPTURE_HOME", "HOME", "USERPROFILE"}}
    env.update(TKOS_CAPTURE_HOME=str(machine.home), HOME=str(machine.root), USERPROFILE=str(machine.root),
               PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, str(SCRIPTS / "collect_sessions.py"), "--capture-check", "--date", "2026-11-17",
                           "--tz", "+08:00", "--config", str(daily), *extra], capture_output=True, env=env)


def test_the_installed_command_entry_runs_the_capture_check_with_an_old_daily_json(machine, tmp_path):
    """已装好的定时任务放行的是收集脚本这条命令：查本机采集也从它进。本人 daily.json 里切换时写的旧形状照样能用。"""
    daily = _put(tmp_path / "daily.json", {"work_calendar": "weekdays", "capture_switch": SWITCH})
    machine.config(agents=("codex",))
    machine.codex_session("a", _at("10:00"))
    run = _entry(machine, daily)
    assert run.returncode == 0, run.stderr.decode("utf-8", "replace")
    result = json.loads(run.stdout.decode("utf-8"))
    assert result["date"] == "2026-11-17"
    assert [item["agent"] for item in result["selections"]] == ["codex"]
    assert {"code": "hook_not_running", "agent": "codex"}.items() <= result["findings"][0].items()


def test_the_command_entry_writes_utf8_to_the_out_file_for_windows_consoles(machine, tmp_path):
    daily = _put(tmp_path / "daily.json", {"capture_switch": SWITCH})
    out = tmp_path / "capture.json"
    run = _entry(machine, daily, "--out", str(out))
    assert run.returncode == 0 and run.stdout == b""
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["selections"][0]["selection_id"] == SWITCH["selection_id"]
    assert "开始采集 world 进展" in result["findings"][0]["text"]
