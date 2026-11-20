"""核对一次改动只删改了 `src/` 的注释，没改行为。从不改文件。

用法（仓库根目录）：
    uv run python scripts/check_comment_only.py --base origin/main

两步：
1. `src/` 下相对基准改过的每个 `.py`（迁移除外）去掉 docstring 后，AST 与基准相同；删 docstring 后补的 `pass`
   或 `...` 不算改动。新增、删除文件，或改了迁移、非 `.py` 文件，都算越界。
2. 用跑本脚本的同一个 Python，分别在基准（`git archive` 解到临时目录）与工作树上导出成员看得到的运行时输出：
   OpenAPI、各 MCP 工具面（名字、说明、入参 schema）、`tkos-governed-control --help`、workbench 类型目录，
   以及 `src/` 下全部 Pydantic 模型的 JSON schema（模型 docstring 会成为 schema 的 description）。
   要求逐字节一致。argparse 帮助的换行随 Python 版本与终端宽度变，所以两边同一个解释器、固定 COLUMNS。

退出码：0 只改了注释；1 有越界或运行时输出不同，逐条列出。
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import importlib
import io
import json
import os
import pkgutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

PACKAGES = ("adapter", "memory_service", "memory_service_app", "memory_service_runtime",
            "tkos_world_cli", "tkos_world_gate", "tkos_world_mcp")


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def _without_docstrings(source: str) -> str:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = node.body
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                and isinstance(body[0].value.value, str):
            body = body[1:]
        node.body = [s for s in body if not isinstance(s, ast.Pass)
                     and not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis)
                     ] or [ast.Pass()]
    return ast.dump(tree)


def code_changes(base: str) -> list[str]:
    problems = []
    for line in _git("diff", "--name-status", "--no-renames", base, "--", "src").splitlines():
        status, path = line.split("\t", 1)
        if status != "M" or not path.endswith(".py") or "/migrations/" in path:
            problems.append(f"越界：{status} {path}")
            continue
        if _without_docstrings(_git("show", f"{base}:{path}")) != _without_docstrings(Path(path).read_text()):
            problems.append(f"代码变了（去掉 docstring 后 AST 不同）：{path}")
    problems += [f"越界：新文件 {p}" for p in _git("ls-files", "--others", "--exclude-standard", "src").splitlines()]
    return problems


def _modules():
    for package in PACKAGES:
        root = importlib.import_module(package)
        yield root
        for info in pkgutil.walk_packages(root.__path__, f"{package}."):
            if not info.name.endswith("__main__") and ".migrations" not in info.name:
                yield importlib.import_module(info.name)


def export(out: Path) -> None:
    from pydantic import BaseModel

    from memory_service_app import main as app_module
    from memory_service_runtime.governed import control, workbench
    from tkos_world_mcp import application, server, tools_v02, tools_v03

    source = Path(os.environ["PYTHONPATH"]).resolve()
    if not Path(app_module.__file__).resolve().is_relative_to(source):
        sys.exit(f"导入的不是 {source} 下的源码：{app_module.__file__}")
    app = app_module.app

    def dump(name: str, value) -> None:
        (out / name).write_text(json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True, default=str))

    dump("openapi.json", app.openapi())
    faces = {"v01": server.FACE, "v02": tools_v02.FACE, "v03": tools_v03.FACE,
             "app_v02": application.face(tools_v02.FACE), "app_v03": application.face(tools_v03.FACE)}
    dump("mcp_tools.json", {key: {"instructions": face.instructions,
                                  "tools": {name: {"description": d, "inputSchema": s} for name, (d, s) in face.tools.items()}}
                            for key, face in faces.items()})
    dump("workbench_catalog.json", workbench.catalog_items())
    dump("pydantic_schemas.json", {f"{value.__module__}.{value.__qualname__}": value.model_json_schema()
                                   for module in _modules() for value in vars(module).values()
                                   if isinstance(value, type) and issubclass(value, BaseModel)
                                   and value.__module__ == module.__name__})
    help_text = io.StringIO()
    sys.argv = ["tkos-governed-control", "--help"]
    with contextlib.redirect_stdout(help_text), contextlib.suppress(SystemExit):
        control.main()
    (out / "control_help.txt").write_text(help_text.getvalue())


def _export_from(src: Path, out: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k != "TKOS_WORLD_PUBLIC_URL"}
    env.update(PYTHONPATH=str(src), COLUMNS="100")
    subprocess.run([sys.executable, "-P", __file__, "--export", str(out)], env=env, check=True)


def surface_changes(base: str) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        archive = subprocess.run(["git", "archive", base, "src"], capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(tmp_path / "base", filter="data")
        (tmp_path / "before").mkdir()
        (tmp_path / "after").mkdir()
        _export_from(tmp_path / "base" / "src", tmp_path / "before")
        _export_from(Path("src").resolve(), tmp_path / "after")
        names = sorted(p.name for p in (tmp_path / "before").iterdir())
        return [f"运行时输出不同：{name}" for name in names
                if (tmp_path / "before" / name).read_bytes() != (tmp_path / "after" / name).read_bytes()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default="origin/main", help="基准 ref，默认 origin/main")
    parser.add_argument("--export", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.export:
        export(args.export)
        return 0
    os.chdir(_git("rev-parse", "--show-toplevel").strip())
    changed = [l for l in _git("diff", "--name-only", args.base, "--", "src").splitlines() if l]
    problems = code_changes(args.base) + surface_changes(args.base)
    if problems:
        print("\n".join(problems))
        return 1
    print(f"OK：src/ 下 {len(changed)} 个文件只改了注释；OpenAPI、MCP 工具面、控制面帮助、workbench 目录、"
          f"Pydantic schema 与 {args.base} 逐字节一致（{sys.executable}，Python {sys.version.split()[0]}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
