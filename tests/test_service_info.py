"""whoami 报的服务版本与内部构建号（A18）：版本取包元数据（与 openapi 的 info.version 同一个来源），
构建号取镜像构建时写进的 TKOS_WORLD_BUILD；取不到的为 None，不报错。不需要数据库。"""
from __future__ import annotations

from importlib.metadata import version

import pytest

from memory_service_runtime.service_info import service_info


def test_the_version_is_the_package_version_and_the_build_is_null_outside_a_world_image(monkeypatch):
    monkeypatch.delenv("TKOS_WORLD_BUILD", raising=False)
    assert service_info() == {"version": version("tkos-memory-service"), "build": None}


@pytest.mark.parametrize(("value", "build"), [
    ("20261113.1", "20261113.1"),
    (" 20261113.1\n", "20261113.1"),
    ("", None),  # 离线包的镜像：prepare_images.py 不传 WORLD_BUILD，ENV 是空的
    ("   ", None),
])
def test_the_build_comes_from_the_image_env(monkeypatch, value, build):
    monkeypatch.setenv("TKOS_WORLD_BUILD", value)
    assert service_info()["build"] == build
