"""skills/tkos-world：在对话框里输入 /tkos-world 加一句话、经 MCP 用本体回答与记一件事的 skill。

不连数据库：钉住 skill 的名字与触发说明、写引用时版本取修订序号，以及 SKILL.md 里给 Agent 照抄的外部事件模板（记一件事与更正）
逐段过 MCP 工具的参数 schema、0.2 的写入模型与写入声明，skill 与契约不会悄悄走样。
"""
from __future__ import annotations

import json
from pathlib import Path
import re

import jsonschema
import pytest

from memory_service_runtime.governed.world_v02_models import Declaration, WorldV02RecordEventParams

SKILL = Path(__file__).resolve().parents[1] / "skills" / "tkos-world" / "SKILL.md"
_TEMPLATE = re.compile(r"<!-- validate: (\w+) -->\s*```json\n(.*?)\n```", re.S)


def test_skill_frontmatter_names_the_skill():
    head = SKILL.read_text(encoding="utf-8").split("---")[1]
    assert re.search(r"^name: tkos-world$", head, re.M)
    assert re.search(r"^description: \S.{40,}$", head, re.M) and "/tkos-world" in head


def test_record_event_templates_are_valid_agent_writes():
    pytest.importorskip("mcp")
    from tkos_world_mcp.tools_v02 import TOOLS

    templates = [(kind, json.loads(body)) for kind, body in _TEMPLATE.findall(SKILL.read_text(encoding="utf-8"))]
    assert [kind for kind, _ in templates] == ["record_event", "record_event"]
    categories = []
    for _, arguments in templates:
        assert "idempotency_key" not in arguments  # 由工具生成，只在重放时才给
        jsonschema.validate(arguments, TOOLS["world_record_event"][1])
        params = WorldV02RecordEventParams.model_validate(arguments)
        declaration = Declaration.model_validate(arguments["declaration"])
        assert declaration.human_acceptance.required is False and declaration.scene in arguments["subject_refs"]
        categories.append((params.category, params.supersedes_event_id is not None))
    assert categories == [("meeting", False), ("correction", True)]


def test_ref_sentence_takes_the_revision_number():
    """引用的版本取 business.version（修订序号），不取并发版本 object_version；两者为什么会不等、读投影怎样给，
    见 test_world_daily_skill.py 的 test_refs_take_the_revision_number_not_the_concurrency_version。"""
    text = SKILL.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if "引用写成" in line]
    assert lines and all("@<version>" in line for line in lines)
    assert "@<object_version>" not in text
