"""把应用的完整 OpenAPI（`memory_service_app.main:app` 的 `app.openapi()`）导出成 contracts/world-service-openapi.json。

用法（仓库根目录）：
    uv run python scripts/export_openapi.py           # 重写契约文件
    uv run python scripts/export_openapi.py --check   # 只核对，不一致返回 1

导出配置固定为「开关全开」，在导入应用之前设好，不看调用方的环境：
- WORLD_PUBLIC_URL 设成占位地址 https://world.invalid：挂远程 MCP 的登录路由（ADR-0017），要 dev 组里的 mcp 库；
- WORLD_NARRATIVE_ENABLED=1：叙述兼容（/v1/context-graph/narrative）。
今天两个开关开或关，导出逐字节相同（登录路由是不进 schema 的 Starlette 路由，叙述路由一直挂着）；
固定下来是为了以后有开关改挂哪些路由时，导出仍然确定，并且是能挂上的全集。

格式：键排序、两格缩进、不转义非 ASCII、末尾一个换行。info.version 取包版本，发版改版本号后要重新导出。
contracts/openapi.json 是 v0.2.1 的旧快照，本脚本不动它。
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "contracts" / "world-service-openapi.json"
EXPORT_ENV = {"WORLD_PUBLIC_URL": "https://world.invalid", "WORLD_NARRATIVE_ENABLED": "1"}
COMMAND = "uv run python scripts/export_openapi.py"


def render() -> str:
    os.environ.update(EXPORT_ENV)  # 应用在导入时读开关，所以要先设
    from memory_service_app.main import app

    return json.dumps(app.openapi(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="只核对入库的契约文件与导出是否逐字节一致")
    args = parser.parse_args()
    text = render()
    name = TARGET.relative_to(ROOT)
    if args.check:
        if not TARGET.exists() or TARGET.read_text(encoding="utf-8") != text:
            print(f"{name} 与应用导出的不一致：路由或模型改了要同步契约，跑 `{COMMAND}` 重新导出并提交")
            return 1
        print(f"{name} 与应用导出的一致")
        return 0
    TARGET.write_text(text, encoding="utf-8")
    print(f"已写 {name}：{len(json.loads(text)['paths'])} 条路径")
    return 0


if __name__ == "__main__":
    sys.exit(main())
