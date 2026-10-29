"""world 插件包：三份清单、README 与维护命令的版本一致，每个技能目录都有同名 SKILL.md。"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/world"


def test_world_plugin_manifests_readme_and_build_command_share_one_version():
    versions = {path: json.loads((PLUGIN / path).read_text(encoding="utf-8"))["version"]
                for path in ("plugin.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json")}
    version = versions["plugin.json"]
    assert set(versions.values()) == {version}
    assert f"工程包版本：{version}。" in (PLUGIN / "README.md").read_text(encoding="utf-8")
    assert re.findall(r"world-(\d+\.\d+\.\d+)\.zip", (ROOT / "docs/world-plugin-connection.md").read_text(encoding="utf-8")) == [version]


def test_every_packaged_world_skill_names_its_directory():
    skills = sorted(path for path in (PLUGIN / "skills").iterdir() if path.is_dir())
    assert "world-source-extract" in [path.name for path in skills]
    for path in skills:
        front = (path / "SKILL.md").read_text(encoding="utf-8").split("---")[1]
        assert re.search(rf"^name: {re.escape(path.name)}$", front, re.M)
        assert re.search(r"^description: \S", front, re.M)
