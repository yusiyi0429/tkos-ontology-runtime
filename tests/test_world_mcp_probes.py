"""world-mcp 的本机探活打的地址必须是远程 MCP 进程还挂着、答 200 的路由。

远程 /mcp 下线（A13）以后它的受保护资源元数据不再挂：探活还打它，容器就一直 unhealthy，`--wait` 起服务卡住、
h6 第 9 步停机后 die。所以地址从各文件里取，拿 create_app 起的应用真请求一次，不在这里另写一份路径。
"""
from __future__ import annotations

from pathlib import Path
import re

import pytest
import yaml

pytest.importorskip("mcp")
from starlette.testclient import TestClient  # noqa: E402

from tkos_world_mcp.remote import create_app  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "deploy" / "offline-release"
SWAP = ROOT / "deploy" / "world-02" / "external-swap"


def _healthcheck(compose: str) -> list[str]:
    [command] = yaml.safe_load((RELEASE / compose).read_text(encoding="utf-8"))["services"]["world-mcp"]["healthcheck"]["test"][3:]
    return re.findall(r"urlopen\('(http://[^']+)'", command)


def _start_script(script: str) -> list[str]:
    text = (RELEASE / script).read_text(encoding="utf-8")
    return [f"http://127.0.0.1:8031{path}" for path in re.findall(r'"http://127\.0\.0\.1:\$\{mcp_port:-8031\}(/[^"]+)"', text)]


def _h6() -> list[str]:
    text = (SWAP / "h6-swap.sh").read_text(encoding="utf-8")
    [paths] = re.findall(r'for p in ([^;\n]+); do\n\s*curl -fsS -o /dev/null "http://127\.0\.0\.1:\$MCP_PORT\$p"', text)
    return [f"http://127.0.0.1:8051{path}" for path in paths.split()]


PROBES = {"compose.external.yaml": _healthcheck("compose.external.yaml"), "compose.yaml": _healthcheck("compose.yaml"),
          "start-external.sh": _start_script("start-external.sh"), "start-offline.sh": _start_script("start-offline.sh"),
          "h6-swap.sh": _h6()}


@pytest.mark.parametrize("where", sorted(PROBES))
def test_every_local_world_mcp_probe_gets_200_from_the_remote_app(tmp_path, where) -> None:
    assert PROBES[where], f"{where} 里没认出探活地址"
    client = TestClient(create_app("http://127.0.0.1:9", "https://world.example", tmp_path))
    assert {url: client.get(url).status_code for url in PROBES[where]} == dict.fromkeys(PROBES[where], 200)
