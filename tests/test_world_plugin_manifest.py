"""world 插件包：整棵公开树通过发布检查，每个技能目录都有同名 SKILL.md。"""
import importlib.util
import json
import re
import shutil
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/world"

spec = importlib.util.spec_from_file_location("publish_world_marketplace", ROOT / "scripts/publish_world_marketplace.py")
publish = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(publish)


def test_the_plugins_directory_passes_the_publish_checks_for_the_version_in_plugin_json(tmp_path):
    """三份清单、两份市场清单、根目录条目、README 版本句与私有标记，都由发布脚本的同一份规则检查。
    检查的是 plugins/ 的副本，去掉本机杂物 .DS_Store 和 __pycache__（git 忽略它们，不会进提交）。"""
    version = json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))["version"]
    shutil.copytree(ROOT / "plugins", tmp_path / "tree", ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
    release = publish.check_public_tree(tmp_path / "tree")
    assert (release.plugin, release.version) == ("world", publish.Version.parse(version))
    source = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert release.service <= publish.Version.parse(source), "插件不声明需要比本源码更新的服务"
    assert version not in (ROOT / "plugins/README.md").read_text(encoding="utf-8"), "公开 README 不写版本号"


def test_the_zip_command_in_the_connection_doc_names_the_plugin_version():
    version = json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))["version"]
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


def _servers(path: Path) -> dict[str, dict]:
    return json.loads(path.read_text(encoding="utf-8"))["mcpServers"]


def test_one_mcp_server_key_world_in_every_config_and_all_point_at_one_url():
    """Claude Code 把连接叫 plugin:<插件>:<键>，桌面端的连接器列表显示的就是这个键。
    键改名就是换一个连接，所有成员都要重新登录一次。Claude Code 只读插件根的 .mcp.json，
    Codex 读自己清单指向的文件，两份清单指向同一份。"""
    claude = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    codex = json.loads((PLUGIN / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
    assert claude["mcpServers"] == "./.mcp.json"
    assert codex["mcpServers"] == "./.mcp.json"
    configs = {name: _servers(PLUGIN / name) for name in (".mcp.json", "mcp.json")}
    for name, servers in configs.items():
        assert list(servers) == ["world"], f"{name} 的服务键必须是 'world'：改键会让所有成员重新登录一次，要改先通知成员"
    assert {servers["world"]["url"] for servers in configs.values()} == {"https://world.example.com/app/mcp"}
