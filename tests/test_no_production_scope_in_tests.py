"""测试与验收数据落在随机 tenant/organization scope，不碰生产默认 scope local/local-org。

按语法树找字符串字面量 "local-org"，注释和文档串里的说明不算。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 前者测的正是「生产 scope 一律拒绝」，后者是本检查自己。
ALLOWED = {"tests/test_p0a_switch.py", "tests/test_no_production_scope_in_tests.py"}


def _docstrings(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def test_tests_and_acceptance_never_name_the_production_scope():
    hits = []
    for top in ("tests", "acceptance", "experiments"):
        for path in sorted((ROOT / top).rglob("*.py")):
            rel = str(path.relative_to(ROOT))
            if rel in ALLOWED or "/_retired/" in rel:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            docs = _docstrings(tree)
            hits += [f"{rel}:{node.lineno}" for node in ast.walk(tree)
                     if isinstance(node, ast.Constant) and isinstance(node.value, str)
                     and "local-org" in node.value and id(node) not in docs]
    assert not hits, f"{hits} 写了生产 scope local-org。测试数据用 conftest 的随机 scope 夹具，业务记录经治理路径播种。"
