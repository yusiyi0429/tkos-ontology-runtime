"""仓库里每一处 pg_isready 都要带 -h（走 TCP）。

postgres 镜像首次启动时，入口脚本先起一个只听 Unix socket 的临时服务做 initdb，再停掉它、起正式服务。不带 -h 的
pg_isready 走 socket，会在临时服务上报就绪，紧接着经 TCP 连进来的就撞上「the database system is starting up」。
CI 和四份 compose 各修过一次，这条用例按源码文本扫，不连数据库。历史记录（artifacts/、docs/releases/）不扫。
"""
from __future__ import annotations

import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", ".venv", "node_modules", "artifacts", ".runtime-acceptance", ".claude", "__pycache__",
             ".pytest_cache", ".ruff_cache", "dist"}
SKIP_PATHS = {"docs/releases", "tests/test_pg_isready_over_tcp.py"}
# 一条命令到这里为止：引号、分号、管道、&&、||、右括号、注释或行尾
COMMAND_END = re.compile(r"[\"'`;|&)#]")
# -h 后面要是主机：以 / 开头的是 socket 目录，照样走 Unix socket
HOST_FLAG = re.compile(r"(?:^|\s)(?:-h\s*|--host[=\s]\s*)(?![/\s])\S")


def files():
    for directory, subdirs, names in os.walk(ROOT):
        relative = Path(directory).relative_to(ROOT).as_posix()
        subdirs[:] = [name for name in sorted(subdirs) if name not in SKIP_DIRS and not name.startswith("draft_")
                      and f"{relative}/{name}".removeprefix("./") not in SKIP_PATHS]
        for name in sorted(names):
            path = Path(directory, name)
            if path.relative_to(ROOT).as_posix() not in SKIP_PATHS:
                yield path


def commands_without_host(text: str):
    lines = text.splitlines()
    for number, line in enumerate(lines, 1):
        for match in re.finditer(r"\bpg_isready\b", line):
            rest, following = line[match.end():], number
            while rest.rstrip().endswith("\\") and following < len(lines):  # 反斜杠续行
                rest, following = rest.rstrip()[:-1] + " " + lines[following], following + 1
            end = COMMAND_END.search(rest)
            if not HOST_FLAG.search(rest[:end.start()] if end else rest):
                yield number, line.strip()


def test_every_pg_isready_goes_over_tcp():
    problems, seen = [], 0
    for path in files():
        data = path.read_bytes()
        if b"pg_isready" not in data:
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        seen += 1
        problems += [f"{path.relative_to(ROOT).as_posix()}:{number}: {line}" for number, line in commands_without_host(text)]
    assert not problems, (
        "pg_isready 不带 -h 走 Unix socket，首次 initdb 的临时服务也会报就绪。改成 pg_isready -h 127.0.0.1 -p 5432 ...，"
        "只有正式服务听 TCP 并接受连接才通过：\n" + "\n".join(problems))
    assert seen, "一处 pg_isready 都没扫到：CI 与 compose 的探活挪走了，还是 SKIP_DIRS、SKIP_PATHS 跳过头了？"


def test_a_socket_directory_or_a_commented_flag_is_not_tcp():
    assert [n for n, _ in commands_without_host("pg_isready -h /var/run/postgresql -U x")] == [1]
    assert [n for n, _ in commands_without_host("pg_isready -U x  # TODO -h 127.0.0.1")] == [1]
    assert list(commands_without_host("pg_isready -h 127.0.0.1 -p 5432 -U x")) == []
    assert list(commands_without_host("pg_isready --host=db -U x")) == []
