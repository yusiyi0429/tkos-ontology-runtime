"""交付候选（acceptance/delivery_candidate/）的纯逻辑：不连库、不起容器。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


install = load(ROOT / "acceptance/delivery_candidate/install_protocols.py", "delivery_candidate_install_protocols")
provision = load(ROOT / "deploy/world-02/provision.py", "world_02_provision")


def test_world_0_2_activation_is_the_documented_manual_install(monkeypatch) -> None:
    """交付候选装 world 0.2 的激活策略与 deploy/world-02/provision.py 的手工安装逐动作相同。"""
    monkeypatch.setattr(install, "DOCS", str(ROOT / "docs"))
    registry, support = (json.loads((ROOT / "docs" / name).read_text(encoding="utf-8"))
                         for name in ("contracts/world-registry-0.2.json", "runtime-world-support-0.2.json"))
    manual = provision.activation_policy(registry, support, "")["action_roles"]
    assert install.activation_roles("world-0.2", install.PROTOCOLS["world-0.2"]) == manual
