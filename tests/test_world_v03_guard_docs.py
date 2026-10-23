"""#244：守卫表跟登记逐项对号，文档里的 HTTP 测试指向真实用例。"""
import ast
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
DOC = (ROOT / "docs/contracts/world-0.3-guards.md").read_text(encoding="utf-8")


def test_every_registered_guard_has_exactly_one_section():
    registry = json.loads((ROOT / "docs/contracts/world-registry-0.3.json").read_text(encoding="utf-8"))
    guards = [guard["id"] for guard in registry["guards"]]
    sections = re.findall(r"^## `([a-z_]+)`$", DOC, re.MULTILINE)
    assert len(sections) == len(set(sections)) == len(guards) == 14
    assert set(sections) == set(guards)


def test_the_guard_table_links_to_existing_http_test_functions():
    references = set(re.findall(r"`(tests/[a-z0-9_/]+_db\.py)::(test_[a-z0-9_]+)`", DOC))
    assert references
    for path, name in references:
        module = ast.parse((ROOT / path).read_text(encoding="utf-8"))
        assert name in {node.name for node in module.body if isinstance(node, ast.FunctionDef)}, (path, name)
