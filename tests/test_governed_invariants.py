"""治理内核里几条以前只写在 CLAUDE.md 里的约定，改由这里拦。

每条测试失败时的提示说明为什么不能这样写、该怎么改；确有理由开例外的，改这里的名单并在 PR 里写原因。
"""
from __future__ import annotations

import ast
import importlib
import inspect
import re
import tomllib
from pathlib import Path

from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
GOVERNED = SRC / "memory_service_runtime/governed"


def _calls_named(path: Path, attribute: str) -> set[str]:
    """path 里调用 `<任意对象>.<attribute>()` 的函数名（模块顶层记作 <module>）。"""
    found: set[str] = set()

    def visit(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else owner
            if (isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute)
                    and child.func.attr == attribute and not child.args and not child.keywords):
                found.add(owner)
            visit(child, name)

    visit(ast.parse(path.read_text(encoding="utf-8")), "<module>")
    return found


def test_governed_code_commits_only_where_a_transaction_ends():
    """一次治理动作一个事务、一个连接：认证时拿的 scope 栅栏和 AuthContext 只在这个事务里有效。"""
    sites = {f"{path.stem}.{owner}" for path in sorted(GOVERNED.glob("*.py")) for owner in _calls_named(path, "commit")}
    assert sites == {
        "db._reset",                  # 连接还回池前清会话 GUC，不在任何治理事务里
        "control._commit_then_write",  # 控制面（owner 身份）先提交凭证再写令牌文件
    }, (
        f"governed 里 .commit() 的位置变了：{sorted(sites)}。治理代码不得中途提交或换连接，"
        "否则栅栏和 AuthContext 会被带到下一个事务；事务由 db.transaction 统一结束。")


def _protocol_models():
    names = ["models", *sorted(path.stem for path in GOVERNED.glob("world_v0*_models.py"))]
    for name in names:
        module = importlib.import_module(f"memory_service_runtime.governed.{name}")
        for model in vars(module).values():
            if inspect.isclass(model) and issubclass(model, BaseModel) and model.__module__ == module.__name__:
                yield f"{name}.{model.__name__}", model


def test_protocol_models_reject_unknown_fields_and_non_finite_numbers():
    loose = sorted(name for name, model in _protocol_models()
                   if model.model_config.get("extra") != "forbid" or model.model_config.get("allow_inf_nan") is not False)
    assert not loose, (
        f"{loose} 没有 extra='forbid' 与 allow_inf_nan=False。协议动作的入参要严格："
        "继承 strict_types.StrictModel 或 models.StrictModel，标量用 Strict*/NEStr/CanonicalUUID。")


def test_only_the_structure_core_names_the_structure_change_guc():
    """迁移 0063 的触发器凭 app.structure_change_id 放行结构写入；只有 world_structure.commit 能声明它。"""
    holders = sorted(str(path.relative_to(SRC)) for path in SRC.rglob("*.py")
                     if "app.structure_change_id" in path.read_text(encoding="utf-8"))
    assert holders == [
        "memory_service_runtime/governed/db.py",               # 连接还回池前清掉它
        "memory_service_runtime/governed/world_structure.py",  # 唯一的写入方
    ], f"{holders} 提到了 app.structure_change_id。结构写入一律经 world_structure.commit，不要自己设这个 GUC。"


def test_world_v01_modules_stay_read_only():
    """world/0.1 的写入已退役（#245），这两个模块只为解读读历史保留。"""
    write = re.compile(r"\b(INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b", re.IGNORECASE)
    offenders = [name for name in ("world_v01_lifecycle", "world_v01_readers")
                 if write.search((GOVERNED / f"{name}.py").read_text(encoding="utf-8"))
                 or {"enqueue_task", "execute_action"} & {node.id for node in ast.walk(ast.parse(
                     (GOVERNED / f"{name}.py").read_text(encoding="utf-8"))) if isinstance(node, ast.Name)}]
    assert not offenders, f"{offenders} 出现了写路径；world/0.1 只读，写入门按 RETIRED_PROTOCOL_CONTRACTS 拒。"


def test_import_linter_exceptions_only_shrink():
    """[tool.importlinter] 的 ignore_imports 只减不加。删了例外就把这里的上限一起改小。"""
    contracts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["importlinter"]["contracts"]
    counts = {contract["id"]: len(contract.get("ignore_imports", [])) for contract in contracts}
    ceiling = {"world-v02-direct": 5, "world-v03-direct": 9}
    grown = {cid: n for cid, n in counts.items() if n > ceiling.get(cid, 0)}
    assert not grown, f"{grown} 的 import 例外比上限多。把要共用的东西挪到基础件层（strict_types、list_query），不要加例外。"
