"""MCP 运行日志的保留期（遗忘第一期）：按 UTC 日一个文件，几个进程追加同一天的文件不交错；最后写入早于保留天数的删掉。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tkos_world_mcp import server

# 子进程把时钟钉在给定时刻，各写 count 行；参数够长（超过文本流的 8 KiB 缓冲），一行若被拆成几次 write 就会和别的进程交错。
CHILD = """
import sys
from pathlib import Path
from tkos_world_mcp import server
server._utc_now = lambda: sys.argv[2]
log = server.RunLog(Path(sys.argv[1]))
for i in range(int(sys.argv[3])):
    log.write("world_synthetic_tool", {"i": i, "note": "x" * 20000}, 200, None, "", None, None, client=None, coerced=[])
"""


def _write_from_processes(directory: Path, at: str, processes: int, count: int) -> None:
    children = [subprocess.Popen([sys.executable, "-c", CHILD, str(directory), at, str(count)])
                for _ in range(processes)]
    assert [child.wait(timeout=60) for child in children] == [0] * processes


def test_lines_from_two_processes_on_the_same_day_land_in_one_file(tmp_path: Path) -> None:
    _write_from_processes(tmp_path, "2026-11-28T03:04:05.000000Z", processes=2, count=200)
    assert [path.name for path in tmp_path.iterdir()] == ["2026-11-28.jsonl"]
    lines = [json.loads(line) for line in (tmp_path / "2026-11-28.jsonl").read_text(encoding="utf-8").splitlines()]
    sessions = {line["session"] for line in lines}
    assert len(lines) == 400 and len(sessions) == 2
    for session in sessions:
        assert sorted(line["seq"] for line in lines if line["session"] == session) == list(range(1, 201))
    assert {line["tool"] for line in lines} == {"world_synthetic_tool"} and len(lines[0]["arguments"]["note"]) == 20000


def test_the_next_utc_day_starts_a_new_file(tmp_path: Path) -> None:
    _write_from_processes(tmp_path, "2026-11-28T23:59:59.999999Z", processes=1, count=1)
    _write_from_processes(tmp_path, "2026-11-29T00:00:00.000000Z", processes=1, count=1)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["2026-11-28.jsonl", "2026-11-29.jsonl"]


def test_run_logs_last_written_more_than_the_retention_ago_are_removed(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    ages = {"2026-10-01.jsonl": 31, "2026-10-29T101500-0a1b2c3d.jsonl": 30.01, "2026-10-30.jsonl": 29.99,
            "2026-11-28.jsonl": 0, "notes.txt": 400}
    for name, days in ages.items():
        (tmp_path / name).write_text("{}\n", encoding="utf-8")
        os.utime(tmp_path / name, (now - days * 86400, now - days * 86400))
    server.prune_run_logs(tmp_path, 30, now)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["2026-10-30.jsonl", "2026-11-28.jsonl", "notes.txt"]
    server.prune_run_logs(tmp_path, 1, now)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["2026-11-28.jsonl", "notes.txt"]


@pytest.mark.parametrize(("raw", "days"), [(None, 30), ("", 30), (" 7 ", 7), ("9999", 9999)])
def test_the_retention_comes_from_the_environment(monkeypatch, raw, days) -> None:
    if raw is None:
        monkeypatch.delenv("TKOS_WORLD_MCP_LOG_RETENTION_DAYS", raising=False)
    else:
        monkeypatch.setenv("TKOS_WORLD_MCP_LOG_RETENTION_DAYS", raw)
    assert server.log_retention_days() == days


@pytest.mark.parametrize("raw", ["0", "-1", "30d", "1.5", "10000", "²"])
def test_a_retention_that_is_not_a_day_count_stops_startup(monkeypatch, capsys, raw) -> None:
    monkeypatch.setenv("TKOS_WORLD_MCP_LOG_RETENTION_DAYS", raw)
    with pytest.raises(SystemExit) as stopped:
        server.log_retention_days()
    assert stopped.value.code == 2 and "TKOS_WORLD_MCP_LOG_RETENTION_DAYS" in capsys.readouterr().err
