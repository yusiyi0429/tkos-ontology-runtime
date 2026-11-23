"""生产的两个 HTTP 进程都不开 uvicorn 访问日志。

访问日志记原始路径（带对象 id）和查询串，不经运行记录的路由模板与投影；按路径查 404 看 nginx 的访问日志。
runtime-api 由镜像的 CMD 起，world-mcp 由 tkos-world-mcp-remote 在代码里起；compose 里另写的 uvicorn 命令也要关。不连数据库。
"""
from __future__ import annotations

import json
from pathlib import Path

import uvicorn
import yaml

from tkos_world_mcp import remote

ROOT = Path(__file__).resolve().parents[1]
FIX = "加 --no-access-log（代码里起的给 access_log=False）：访问日志会记带对象 id 的原始路径和查询串"


def test_the_runtime_api_image_starts_uvicorn_without_an_access_log():
    commands = [json.loads(line[len("CMD "):]) for line in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
                if line.startswith("CMD ") and "uvicorn" in line]
    assert commands and all("--no-access-log" in command for command in commands), f"{FIX}：{commands}"


def _commands(service: dict) -> str:
    parts = [service.get(key) for key in ("entrypoint", "command")]
    return " ".join(" ".join(map(str, part)) if isinstance(part, list) else str(part) for part in parts if part)


def test_no_compose_service_starts_uvicorn_with_an_access_log():
    composes = sorted({*ROOT.glob("deploy/**/*compose*.y*ml"), *ROOT.glob("acceptance/**/compose*.y*ml")})
    found = [f"{path.relative_to(ROOT)} {name}: {command}" for path in composes
             for name, service in (yaml.safe_load(path.read_text(encoding="utf-8")).get("services") or {}).items()
             if "uvicorn" in (command := _commands(service)) and "--no-access-log" not in command]
    assert composes and not found, f"{FIX}：{found}"


def test_the_remote_world_mcp_starts_uvicorn_without_an_access_log(monkeypatch, tmp_path):
    started = {}
    monkeypatch.setenv("TKOS_WORLD_API_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("TKOS_WORLD_PUBLIC_URL", "https://world.example.test")
    monkeypatch.setenv("TKOS_WORLD_MCP_LOG_DIR", str(tmp_path))
    for name in ("TKOS_WORLD_CONTRACT_VERSION", "TKOS_WORLD_MCP_PORT", "TKOS_WORLD_MCP_HOST", "TKOS_WORLD_MCP_TRACING",
                 "TKOS_LANGFUSE_BASE_URL", "TKOS_LANGFUSE_PUBLIC_KEY", "TKOS_LANGFUSE_SECRET_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: started.update(options))
    remote.main()
    assert started.get("access_log") is False, f"{FIX}：{started}"
