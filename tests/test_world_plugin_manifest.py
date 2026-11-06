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


def test_skills_and_readme_point_only_at_packaged_skills():
    """技能之间互相指路（「交给 `world-personal`」），指到的都随包带着。"""
    packaged = {path.name for path in (PLUGIN / "skills").iterdir() if path.is_dir()}
    assert {"world-ask", "world-daily"} <= packaged
    for path in (PLUGIN / "README.md", *sorted((PLUGIN / "skills").glob("*/**/*.md"))):
        named = set(re.findall(r"`(world-[a-z-]+)`", path.read_text(encoding="utf-8")))
        assert named <= packaged, (path.relative_to(PLUGIN), named - packaged)


def _hook_commands(path: Path) -> list[str]:
    hooks = json.loads(path.read_text(encoding="utf-8"))["hooks"]
    return [hook["command"] for groups in hooks.values() for group in groups for hook in group["hooks"]]


def test_codex_manifest_loads_its_own_hook_file_and_calls_the_shared_script_as_codex():
    manifest = json.loads((PLUGIN / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
    assert manifest["hooks"] == "./hooks/codex.json"
    assert not (PLUGIN / "hooks/hooks.json").exists()
    commands = _hook_commands(PLUGIN / "hooks/codex.json")
    assert len(commands) == 3
    for event, command in zip(("SessionStart", "Stop", "SessionEnd"), commands):
        assert command == f'sh "${{PLUGIN_ROOT}}/hooks/auto-extract.sh" codex {event}'
    assert (PLUGIN / "hooks/auto-extract.sh").is_file()


def test_claude_manifest_loads_its_own_hook_file_and_calls_the_shared_script_as_claude():
    manifest = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    assert manifest["hooks"] == "./hooks/claude.json"
    hooks = json.loads((PLUGIN / "hooks/claude.json").read_text(encoding="utf-8"))["hooks"]
    assert list(hooks) == ["SessionStart", "Stop", "SessionEnd"]
    assert hooks["SessionStart"][0]["matcher"] == "startup|resume"
    for event, groups in hooks.items():
        [hook] = groups[0]["hooks"]
        assert hook["command"] == f'sh "${{CLAUDE_PLUGIN_ROOT}}/hooks/auto-extract.sh" claude {event}'
        assert hook["timeout"] == 10


def test_hooks_directory_holds_only_the_two_named_hook_files_never_a_default_hooks_json():
    assert sorted(path.name for path in (PLUGIN / "hooks").glob("*.json")) == ["claude.json", "codex.json"]
