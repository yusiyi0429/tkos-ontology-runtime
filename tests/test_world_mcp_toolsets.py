"""MCP 工具分组（#25）：登记表穷举所有面上的工具，选组的写法解析一次、写错就拒绝，all 与不给都是完整清单。

经 HTTP 的选组、默认组放进 Codex 预算在 test_world_mcp_remote.py，本机入口的环境变量在 test_world_mcp.py。
"""
from __future__ import annotations

import pytest

pytest.importorskip("mcp")
from world_mcp import toolsets  # noqa: E402
from world_mcp.application import face as application_face  # noqa: E402
from world_mcp.server import CONTRACT_VERSIONS, face_for  # noqa: E402

FACES = {**{version: face_for(version) for version in CONTRACT_VERSIONS},
         "application": application_face(face_for("world/0.3"))}


def test_every_tool_on_every_face_belongs_to_exactly_one_toolset_and_every_listed_tool_is_on_some_face() -> None:
    listed = [tool for tools in toolsets.TOOLSETS.values() for tool in tools]
    assert len(listed) == len(set(listed)), "一个工具只能在一个组里"
    offered = {tool for face in FACES.values() for tool in face.tools}
    assert offered == set(toolsets.GROUP_OF)
    assert set(toolsets.DEFAULT) <= set(toolsets.TOOLSETS)


@pytest.mark.parametrize("raw", [None, "", " , ", "all", " all ", "core,all"])
def test_no_selection_and_all_keep_every_tool(raw) -> None:
    assert toolsets.parse(raw) is None
    for face in FACES.values():
        assert toolsets.selected(face, toolsets.parse(raw)) is face


def test_default_expands_and_names_add_up() -> None:
    assert toolsets.parse("default") == frozenset(toolsets.DEFAULT)
    assert toolsets.parse(" core ,tasks") == {"core", "tasks"}
    assert toolsets.parse("default,notifications") == {*toolsets.DEFAULT, "notifications"}
    application = FACES["application"]
    kept = toolsets.selected(application, toolsets.parse("default"))
    assert set(kept.tools) == set(application.tools) - set(toolsets.TOOLSETS["notifications"])
    assert kept.reads == application.reads and kept.posts == application.posts


@pytest.mark.parametrize("raw, unknown", [("core,nope", "nope"), ("Core", "Core"), ("default,all,x", "x")])
def test_an_unknown_toolset_is_refused_by_name(raw, unknown) -> None:
    with pytest.raises(toolsets.InvalidToolsets) as refused:
        toolsets.parse(raw)
    assert f"unknown toolsets {unknown}" in str(refused.value) and "default or all" in str(refused.value)
