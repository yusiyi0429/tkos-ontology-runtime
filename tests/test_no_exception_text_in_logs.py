"""日志行不带异常原文与 traceback（#359、#360、#489）。

扫 src、plugins、deploy、scripts 下每个 Python 文件里对 logger 的调用：``.exception(``、``exc_info=``、
``stack_info=`` 不许；``except ... as exc`` 里把 ``exc`` 交给日志（含消息里的 f-string、``str(exc)``）也不许，
只许 ``type(exc).__name__``。管不到的：先把异常赋给别的名字再记、``traceback.format_exc()``、``print``。不连数据库。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TREES = ("src", "plugins", "deploy", "scripts")
METHODS = {"exception", "error", "warning", "warn", "info", "debug", "critical", "log"}
FIX = "改成 LOGGER.error(..., type(exc).__name__)：只记异常类名，不记原文、不带 traceback"


def _logger_method(node: ast.AST) -> str | None:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in METHODS):
        return None
    receiver = node.func.value
    if isinstance(receiver, ast.Call):
        receiver = receiver.func
    name = receiver.id if isinstance(receiver, ast.Name) else getattr(receiver, "attr", "")
    return node.func.attr if "log" in name.lower() else None


def _exception_names(node: ast.AST, bound: frozenset[str]) -> list[str]:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "type":
        return []
    if isinstance(node, ast.Name):
        return [node.id] if node.id in bound else []
    return [name for child in ast.iter_child_nodes(node) for name in _exception_names(child, bound)]


def findings(source: str) -> list[str]:
    found: list[str] = []

    def visit(node: ast.AST, bound: frozenset[str]) -> None:
        if isinstance(node, ast.ExceptHandler) and node.name:
            bound = bound | {node.name}
        method = _logger_method(node)
        if method is not None and isinstance(node, ast.Call):
            if method == "exception":
                found.append(f"{node.lineno}: .exception(")
            found.extend(f"{node.lineno}: {kw.arg}=" for kw in node.keywords if kw.arg in {"exc_info", "stack_info"})
            arguments = node.args[1:] if method == "log" else node.args
            for argument in [*arguments, *(kw.value for kw in node.keywords)]:
                found.extend(f"{node.lineno}: 交给日志的 {name}" for name in _exception_names(argument, bound))
        for child in ast.iter_child_nodes(node):
            visit(child, bound)

    visit(ast.parse(source), frozenset())
    return found


def test_logs_carry_no_exception_text_or_traceback() -> None:
    found = {}
    for tree in TREES:
        for path in sorted((ROOT / tree).rglob("*.py")):
            if hits := findings(path.read_text(encoding="utf-8")):
                found[path.relative_to(ROOT).as_posix()] = hits
    assert found == {}, f"{FIX}：{found}"


def test_the_check_catches_each_way_of_leaking() -> None:
    caught = "try:\n    pass\nexcept Exception as exc:\n    {}"
    leaks = (
        "LOGGER.exception('x')",
        "logging.getLogger(__name__).exception('x')",
        "LOGGER.error('x', exc_info=True)",
        caught.format("LOGGER.warning('x %s', exc)"),
        caught.format("LOGGER.warning(f'x {exc}')"),
        caught.format("LOGGER.error(str(exc))"),
        caught.format("logging.getLogger('a').error('x %s', exc)"),
        caught.format("logger.log(logging.ERROR, 'x %s', repr(exc))"),
        caught.format("logger.info('x', extra={'e': str(exc)})"),
    )
    assert [leak for leak in leaks if not findings(leak)] == []
    assert findings(caught.format("LOGGER.error('x %s', type(exc).__name__)")) == []
