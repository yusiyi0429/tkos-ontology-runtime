"""plugins/world 的 world-connect「本人这几天的进展」：让 Agent 认的格式串、日报开头和事件种类是系统真会写的，
用到的工具和参数在插件连接（/app/mcp）上真有。采集格式、日报模板或应用入口改了，这里先失败，读法不会悄悄对不上。"""
import json
from pathlib import Path
import re

import pytest

from memory_service_runtime.governed.world_app_sources_engine import _source_content
from memory_service_runtime.governed.world_app_sources_models import SourceItem

ROOT = Path(__file__).resolve().parents[1]
SECTION = (ROOT / "plugins/world/skills/world-connect/SKILL.md").read_text(encoding="utf-8").split(
    "## 本人这几天的进展")[1]


def test_the_progress_reading_matches_what_capture_and_the_daily_skill_write():
    item = SourceItem.model_validate({"item_id": "one", "item_version": "v1", "classification": "fact",
                                      "field_key": "record/progress", "value": "A bounded source fact.",
                                      "quote": "Original words.", "occurred_at": "2026-11-02T00:00:00Z"})
    content = _source_content({"adapter": "a", "source_id": "s", "locator": "local-capture:s"}, item)
    assert f"`{content['format']}`" in SECTION

    payloads = (ROOT / "plugins/world/skills/world-daily/references/payloads.md").read_text(encoding="utf-8")
    template = json.loads(re.search(r"<!-- validate: record_event -->\s*```json\n(.*?)\n```", payloads, re.S).group(1))
    assert f"`{re.match(r'【[^】]+】', template['content']['text']).group(0)}`" in SECTION

    registry = json.loads((ROOT / "docs/contracts/world-registry-0.3.json").read_text(encoding="utf-8"))
    assert "`state.refreshed`" in SECTION and "state.refreshed" in {kind["kind"] for kind in registry["event_kinds"]}


def test_the_tools_and_parameters_it_names_are_on_the_plugin_connection():
    pytest.importorskip("mcp")
    from tkos_world_mcp import application
    from tkos_world_mcp.tools_v03 import FACE

    tools = application.face(FACE).tools
    named = set(re.findall(r"`(world_\w+)`", SECTION))
    assert {"world_get_events", "world_find_events"} <= named and named <= set(tools)
    assert "since" in tools["world_get_events"][1]["properties"]
    assert {"principal", "on_behalf_of", "subject", "occurred_from", "occurred_to", "limit", "cursor"} <= set(
        tools["world_find_events"][1]["properties"])


def test_every_world_connect_section_world_ask_points_at_exists():
    """A21：world-ask 把「核不到身份」「本人这几天的进展」交给 world-connect 的节；节改名时这里先失败。"""
    ask = (ROOT / "plugins/world/skills/world-ask/SKILL.md").read_text(encoding="utf-8")
    connect = (ROOT / "plugins/world/skills/world-connect/SKILL.md").read_text(encoding="utf-8")
    headings = set(re.findall(r"^## (.+)$", connect, re.M))
    pointed = set(re.findall(r"`world-connect` 的「([^」]+)」", ask))
    assert {"没核到身份时", "本人这几天的进展"} <= pointed <= headings


def test_the_identity_check_reports_the_company_name_the_connection_returns():
    """A27：核身份时报公司名（world_get_connection 的 scope.company_name），没有公司名才报 tenant_id。"""
    text = (ROOT / "plugins/world/skills/world-connect/SKILL.md").read_text(encoding="utf-8").split("## 接入与核对")[1]
    assert "`scope.company_name`" in text and "null 时才报 `scope.tenant_id`" in text
