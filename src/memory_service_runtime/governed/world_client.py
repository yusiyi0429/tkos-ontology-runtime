"""tkos-world 客户端的分发：服务端镜像留着自己装的那个 wheel（命令行、MCP 与随包的两个 skill），经
GET /v1/world/client 与 /v1/world/client/wheel 发给持凭证的人与 Agent，tkos-world update 据此升级。

wheel 放在 TKOS_WORLD_CLIENT_DIR 指的目录里（镜像里是 /opt/tkos-world-client），只认与本进程同版本的那一个，
客户端拿到的就是服务端正在跑的版本。没放（本地开发、不带 wheel 的部署）时两条路由都是 404。
"""
from __future__ import annotations

import hashlib
from importlib import metadata
import os
from pathlib import Path
from typing import Any

from .errors import GovernedError

DISTRIBUTION = "tkos-memory-service"


def wheel_path() -> Path:
    """本进程同版本的 wheel；没有就 404。"""
    folder = os.environ.get("TKOS_WORLD_CLIENT_DIR", "").strip()
    path = Path(folder) / f"tkos_memory_service-{metadata.version(DISTRIBUTION)}-py3-none-any.whl"
    if not folder or not path.is_file():
        raise GovernedError("NOT_FOUND", "This deployment offers no tkos-world client.", status=404)
    return path


def manifest(path: Path) -> dict[str, Any]:
    """客户端先取这一份，再下载 wheel、按 sha256 核对。"""
    content = path.read_bytes()
    return {"version": metadata.version(DISTRIBUTION), "wheel": path.name,
            "sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
