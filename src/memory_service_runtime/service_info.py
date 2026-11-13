"""本服务的版本与内部构建号（A18）：GET /v1/whoami 报给调用方，world-mcp 的 world_get_connection 原样交给 Agent。"""
from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version as package_version
import os

try:
    _VERSION: str | None = package_version("tkos-memory-service")  # 与 openapi 的 info.version 同一个来源
except PackageNotFoundError:
    _VERSION = None


def service_info() -> dict[str, str | None]:
    """version 是包版本；build 是镜像构建时写进的 TKOS_WORLD_BUILD（deploy/world-02/build_images.py 传入的发布号，
    例如 20261113.1）。离线包（prepare_images.py）和源码运行没有它，取不到的都是 None，不报错。"""
    return {"version": _VERSION, "build": os.environ.get("TKOS_WORLD_BUILD", "").strip() or None}
