"""governed 分层契约的路由层只放路由模块，路由模块也都在路由层。

import-linter 只查「下层不引上层」，不查谁被写进了最上层：一个 import 了路由模块的引擎，只要也写进路由层，
`lint-imports` 照样通过。这里按名字拦：路由模块是 `routes` 与 `*_routes`。
"""
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GOVERNED = ROOT / "src/memory_service_runtime/governed"


def _is_route_module(name: str) -> bool:
    return name == "routes" or name.endswith("_routes")


def _routes_layer() -> set[str]:
    contracts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["importlinter"]["contracts"]
    layers = next(contract["layers"] for contract in contracts if contract["id"] == "governed-layers")
    return next(names for names in ({name.strip() for name in layer.split(":")} for layer in layers) if "routes" in names)


def test_the_routes_layer_holds_only_route_modules():
    strangers = sorted(name for name in _routes_layer() if not _is_route_module(name))
    assert not strangers, (
        f"{strangers} 不是路由模块，却写在 governed-layers 的路由层。它多半 import 了某个路由模块："
        "把借用的请求模型挪到 *_models、函数挪到不是路由的模块"
        "（例：task_writeback_models、task_writeback_engine、world_app_tasks），再把它放回该在的层。")


def test_every_route_module_sits_in_the_routes_layer():
    misplaced = sorted({path.stem for path in GOVERNED.glob("*.py") if _is_route_module(path.stem)} - _routes_layer())
    assert not misplaced, f"{misplaced} 是路由模块，要写在 governed-layers 的路由层；放在下面，别的模块 import 它不会被拦下。"
