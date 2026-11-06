"""tkos-world update 与 GET /v1/world/client：服务端镜像留着自己装的 wheel（命令行、MCP，wheel 里还带两个老 skill）
发给客户端，客户端一条命令装到本机。不连数据库，也不启动真 API。

- 服务端：只认与本进程同版本的那个 wheel，没放就 404；路由挂在假事务上，核对鉴权（无凭证 401、无生效指派 403）、
  多余查询参数 422、清单与下载的内容；镜像的 runtime 段留着 wheel，打包把 skills/ 放进 wheel。
- 客户端：打一个假的 HTTP 面。版本不同才下载并调 pip（没有 pip 就什么都不换），带上已装的 [mcp]；wheel 与清单
  对不上、pip 没装成、服务端没提供客户端时什么都不换；凭证依次取 TKOS_WORLD_TOKEN、TKOS_WORLD_AGENT_TOKEN、
  ~/.tkos-world/agent.token，碰到 401 换下一枚并说出哪一处被拒（同一枚只试一次），都被拒就什么都不换；凭证本身不打印。
- 两个 skill 已并入 world 插件（A13）：不再装进 ~/.claude/skills 与 ~/.agents/skills，本机已装的不动不删，
  运行成功后提示改装插件、老入口 2026-11-20 18:00 下线。
- Windows（假装的）：要换版本而这个包的 exe 正在运行时什么都不装、退出码 2，是 tkos-world.exe 自己就给出
  `python -m tkos_world_cli.cli update`，是 tkos-world-mcp 就请人关掉 Codex 与 Claude Code；版本相同用不到 pip，照常成功。
- 不降级（#233）：服务端的版本比本机低时只取清单、什么都不换，退出码 2，给出带 --allow-downgrade 的命令（Windows 是
  python -m）；带上开关才装。版本按整数段比；给 MCP 用的提示按方向说两种话。
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import metadata, util
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import tomllib
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from memory_service_runtime.governed import world_client
from memory_service_runtime.governed.errors import GovernedError
from tkos_world_cli import update
from tkos_world_cli.cli import main

ROOT = Path(__file__).resolve().parents[1]
RUNNING = metadata.version("tkos-memory-service")


# ---------------------------------------------------------------------------------------- 服务端
@pytest.fixture
def client_dir(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "client"
    folder.mkdir()
    (folder / f"tkos_memory_service-{RUNNING}-py3-none-any.whl").write_bytes(b"the running wheel")
    (folder / "tkos_memory_service-0.0.1-py3-none-any.whl").write_bytes(b"some other version")
    monkeypatch.setenv("TKOS_WORLD_CLIENT_DIR", str(folder))
    return folder


def test_the_server_offers_only_the_wheel_of_the_version_it_runs(client_dir, monkeypatch):
    path = world_client.wheel_path()
    assert path == client_dir / f"tkos_memory_service-{RUNNING}-py3-none-any.whl"
    assert world_client.manifest(path) == {"version": RUNNING, "wheel": path.name, "size": 17,
                                           "sha256": hashlib.sha256(b"the running wheel").hexdigest()}
    path.unlink()
    with pytest.raises(GovernedError) as missing:
        world_client.wheel_path()
    monkeypatch.delenv("TKOS_WORLD_CLIENT_DIR")
    with pytest.raises(GovernedError) as unset:
        world_client.wheel_path()
    assert missing.value.status == unset.value.status == 404


@pytest.fixture
def api(monkeypatch, client_dir):
    """路由挂在假事务上；allowed 为假时，取生效指派按没有指派拒绝。"""
    from memory_service_runtime.governed import db, routes
    state = SimpleNamespace(allowed=True, transactions=0)

    @contextmanager
    def transaction(token):
        state.transactions += 1
        yield "conn", SimpleNamespace(scope_id="scope", principal_id="principal")

    def assignments(conn, ctx):
        if not state.allowed:
            raise GovernedError("FORBIDDEN")
        return [{"role": "AGENT"}]

    monkeypatch.setattr(db, "transaction", transaction)
    monkeypatch.setattr(db, "_assignments", assignments)
    app = FastAPI()
    app.include_router(routes.router)
    routes.install_errors(app)
    return TestClient(app), state


def test_the_routes_give_the_manifest_and_the_wheel_to_anyone_with_an_active_assignment(api):
    client, _ = api
    bearer = {"Authorization": "Bearer synthetic"}
    manifest = client.get("/v1/world/client", headers=bearer)
    assert manifest.status_code == 200 and manifest.headers["cache-control"] == "no-store"
    assert manifest.json()["version"] == RUNNING
    wheel = client.get("/v1/world/client/wheel", headers=bearer)
    assert wheel.status_code == 200 and wheel.content == b"the running wheel"
    assert wheel.headers["cache-control"] == "no-store"
    assert f'filename="{manifest.json()["wheel"]}"' in wheel.headers["content-disposition"]
    assert hashlib.sha256(wheel.content).hexdigest() == manifest.json()["sha256"]


def test_the_routes_refuse_before_touching_the_wheel(api, monkeypatch):
    client, state = api
    bearer = {"Authorization": "Bearer synthetic"}
    for path in ("/v1/world/client", "/v1/world/client/wheel"):
        assert client.get(path).status_code == 401
        assert client.get(path, params={"version": "1"}, headers=bearer).status_code == 422
    assert state.transactions == 0  # 无凭证、多余参数在进入事务之前就拒绝
    state.allowed = False
    assert {client.get(path, headers=bearer).status_code for path in ("/v1/world/client",
                                                                      "/v1/world/client/wheel")} == {403}
    state.allowed = True
    monkeypatch.delenv("TKOS_WORLD_CLIENT_DIR")
    answer = client.get("/v1/world/client", headers=bearer)
    assert answer.status_code == 404 and answer.json()["error"]["code"] == "NOT_FOUND"


def test_the_api_image_keeps_its_own_wheel_and_the_wheel_carries_the_skills():
    runtime = (ROOT / "Dockerfile").read_text(encoding="utf-8").split("AS runtime\n", 1)[1]
    assert "ARG VERSION" in runtime  # ARG 不随 FROM 带进 runtime 段
    assert "COPY --from=wheelhouse /tkos_memory_service-${VERSION}-py3-none-any.whl /opt/tkos-world-client/" in runtime
    assert "ENV TKOS_WORLD_CLIENT_DIR=/opt/tkos-world-client" in runtime
    targets = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"]["targets"]
    assert targets["wheel"]["force-include"] == {"skills": "tkos_world_cli/skills"}
    assert "skills" in targets["sdist"]["include"]
    assert {path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md")} == {"tkos-world", "tkos-world-daily"}


# ---------------------------------------------------------------------------------------- 客户端
NEW = "9.9.9"
WHEEL = f"tkos_memory_service-{NEW}-py3-none-any.whl"
FILES = {
    "tkos_world_cli/skills/tkos-world/SKILL.md": "---\nname: tkos-world\n---\n新版\n",
    "tkos_world_cli/skills/tkos-world-daily/SKILL.md": "---\nname: tkos-world-daily\n---\n新版\n",
    "tkos_world_cli/skills/tkos-world-daily/references/payloads.md": "新模板\n",
    "tkos_world_cli/update.py": "# 包里的代码，不是 skill\n",
}


def wheel_bytes(tmp_path: Path, files: dict[str, str]) -> bytes:
    path = tmp_path / "built.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return path.read_bytes()


class FakeApi:
    """GET /v1/world/client 回清单，/v1/world/client/wheel 回字节；记下每次请求带的凭证，rejected 里的凭证回 401。"""

    def __init__(self, wheel: bytes) -> None:
        self.wheel, self.authorizations, self.rejected = wheel, [], set()
        self.manifest = {"version": NEW, "wheel": WHEEL, "sha256": hashlib.sha256(wheel).hexdigest(),
                         "size": len(wheel)}
        self.manifest_status = 200
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                api.authorizations.append(self.headers.get("Authorization"))
                if self.headers.get("Authorization", "").removeprefix("Bearer ") in api.rejected:
                    status, raw = 401, b'{"error": {"code": "UNAUTHENTICATED"}}'
                elif self.path == "/v1/world/client":
                    status, raw = api.manifest_status, json.dumps(api.manifest).encode()
                elif self.path == "/v1/world/client/wheel":
                    status, raw = 200, api.wheel
                else:
                    status, raw = 404, b"{}"
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"

    def close(self) -> None:
        self.http.shutdown()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """一个装了 Claude Code 与 Codex、凭证只在 agent.token 里的家目录，本机是 0.6.2；pip 只记下命令。"""
    home = tmp_path / "home"
    for folder in (".claude", ".codex", ".tkos-world"):
        (home / folder).mkdir(parents=True)
    (home / ".tkos-world" / "agent.token").write_text("agent-token-for-tests-only\n", encoding="utf-8")
    api = FakeApi(wheel_bytes(tmp_path, FILES))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TKOS_WORLD_API_URL", api.url)
    for name in ("TKOS_WORLD_TOKEN", "TKOS_WORLD_AGENT_TOKEN", "TKOS_WORLD_CONTRACT_VERSION"):
        monkeypatch.delenv(name, raising=False)
    state = SimpleNamespace(home=home, api=api, installed="0.6.2", pip=[], pip_status=0, has_pip=True)
    monkeypatch.setattr(update, "installed", lambda: state.installed)
    monkeypatch.setattr(update, "has_pip", lambda: state.has_pip)  # 测试环境由 uv 建，本身不带 pip

    def pip_install(argv):
        state.pip.append(argv)
        return state.pip_status
    monkeypatch.setattr(update, "pip_install", pip_install)
    yield state
    api.close()


def skill_folders(home: Path) -> tuple[Path, Path]:
    return home / ".claude" / "skills", home / ".agents" / "skills"


def test_update_installs_the_running_version_and_leaves_the_installed_skills_alone(world, capsys):
    claude, codex = skill_folders(world.home)
    (claude / "tkos-world-daily").mkdir(parents=True)
    (claude / "tkos-world-daily" / "SKILL.md").write_text("本机装过的旧版", encoding="utf-8")
    assert main(["update"]) == 0
    extras = "[mcp]" if util.find_spec("mcp") else ""
    [argv] = world.pip
    assert argv[:5] == [sys.executable, "-m", "pip", "install", "--upgrade"] and argv[5].endswith(f"{WHEEL}{extras}")
    assert [path.name for path in claude.iterdir()] == ["tkos-world-daily"] and not codex.exists()  # 不装新的
    assert (claude / "tkos-world-daily" / "SKILL.md").read_text(encoding="utf-8") == "本机装过的旧版"  # 已装的不换不删
    assert world.api.authorizations == ["Bearer agent-token-for-tests-only"] * 2  # 凭证去掉了文件末尾的换行
    out = capsys.readouterr().out
    assert f"0.6.2 → {NEW}" in out and "重启 Codex / Claude Code 后生效" in out
    assert out.rstrip().endswith("2026-11-20 18:00（UTC+8）下线。") and "已并入 world 插件" in out and "请改装插件" in out


def test_update_at_the_same_version_skips_the_wheel_and_pip_and_still_points_to_the_plugin(world, capsys):
    world.installed = NEW
    assert main(["update"]) == 0
    out = capsys.readouterr().out
    assert world.pip == [] and f"已是 {NEW}" in out and "已并入 world 插件" in out
    assert world.api.authorizations == ["Bearer agent-token-for-tests-only"]  # 只取了清单，没下载 wheel
    assert not any(folder.exists() for folder in skill_folders(world.home))


def test_update_takes_the_token_from_the_environment_before_the_file(world, monkeypatch):
    monkeypatch.setenv("TKOS_WORLD_AGENT_TOKEN", "agent-env-token")
    monkeypatch.setenv("TKOS_WORLD_TOKEN", "person-env-token")
    assert main(["update"]) == 0
    assert set(world.api.authorizations) == {"Bearer person-env-token"}


def test_update_tries_the_next_token_on_401_and_says_which_was_rejected(world, monkeypatch, capsys):
    monkeypatch.setenv("TKOS_WORLD_TOKEN", "revoked-person-token")  # 例如 shell 里还读着吊销了的旧凭证
    monkeypatch.setenv("TKOS_WORLD_AGENT_TOKEN", "agent-env-token")
    world.api.rejected.add("revoked-person-token")
    assert main(["update"]) == 0
    assert world.api.authorizations == ["Bearer revoked-person-token"] + ["Bearer agent-env-token"] * 2
    assert len(world.pip) == 1
    out, err = capsys.readouterr()
    assert "TKOS_WORLD_TOKEN 里的凭证被拒（HTTP 401），这次改用 TKOS_WORLD_AGENT_TOKEN 里的" in err
    assert "请改掉被拒的那一处" in err
    assert "revoked-person-token" not in out + err and "agent-env-token" not in out + err


def test_when_every_token_is_rejected_update_names_them_and_changes_nothing(world, monkeypatch, capsys):
    monkeypatch.setenv("TKOS_WORLD_TOKEN", "revoked-token")
    monkeypatch.setenv("TKOS_WORLD_AGENT_TOKEN", "revoked-token")  # 同一枚只试一次
    world.api.rejected.update({"revoked-token", "agent-token-for-tests-only"})
    assert main(["update"]) == 1
    assert world.api.authorizations == ["Bearer revoked-token", "Bearer agent-token-for-tests-only"]
    assert world.pip == []
    err = capsys.readouterr().err
    assert "HTTP 401，TKOS_WORLD_TOKEN、~/.tkos-world/agent.token 里的凭证都被拒" in err
    assert "存进 ~/.tkos-world/agent.token" in err
    assert "revoked-token" not in err and "agent-token-for-tests-only" not in err


@pytest.mark.parametrize("trouble", ["hash", "pip", "no client"])
def test_update_changes_nothing_when_something_is_wrong(world, trouble, capsys):
    if trouble == "hash":
        world.api.manifest["sha256"] = "0" * 64
    elif trouble == "pip":
        world.pip_status = 1
    else:
        world.api.manifest_status = 404
    assert main(["update"]) == 1
    assert len(world.pip) == (1 if trouble == "pip" else 0)  # wheel 先核对 sha256，再装包
    out, err = capsys.readouterr()
    assert {"hash": "对不上", "pip": "pip 没装成", "no client": "还没提供客户端更新"}[trouble] in err
    assert "world 插件" not in out  # 没成功就不提示改装插件


def test_without_pip_update_changes_nothing_unless_the_version_is_the_same(world):
    world.has_pip = False
    assert main(["update"]) == 2  # 要换版本却没有 pip：什么都不换
    assert world.pip == []
    world.installed = NEW
    assert main(["update"]) == 0  # 版本相同用不到 pip
    assert world.pip == []


def test_update_needs_an_address_and_a_token(world, monkeypatch):
    monkeypatch.delenv("TKOS_WORLD_API_URL")
    assert main(["update"]) == 2
    monkeypatch.setenv("TKOS_WORLD_API_URL", world.api.url)
    (world.home / ".tkos-world" / "agent.token").unlink()
    assert main(["update"]) == 2
    assert world.api.authorizations == [] and world.pip == []


# ---------------------------------------------------------------------------------------- 不降级（#233）
def test_update_refuses_to_downgrade_and_changes_nothing(world, capsys):
    """服务端还没换到本机这一版（服务端回滚，或本机比服务端先装了新版）：不降级。"""
    world.installed = "10.0.0"
    assert main(["update"]) == 2
    assert world.pip == []
    assert world.api.authorizations == ["Bearer agent-token-for-tests-only"]  # 只取了清单，没下载 wheel
    err = capsys.readouterr().err
    assert f"服务端的客户端是 {NEW}，比本机的 10.0.0 旧" in err and "tkos-world update --allow-downgrade" in err


def test_update_downgrades_only_when_told_to(world, capsys):
    world.installed = "10.0.0"
    assert main(["update", "--allow-downgrade"]) == 0
    [argv] = world.pip
    assert argv[5].endswith(WHEEL + ("[mcp]" if util.find_spec("mcp") else ""))
    assert f"10.0.0 → {NEW}" in capsys.readouterr().out


def test_versions_compare_segment_by_segment_as_numbers():
    assert update.release("0.8.10") > update.release("0.8.9") > update.release("0.8.3") > update.release("0.7.12")
    with pytest.raises(ValueError):
        update.release("0.8.3rc1")


def test_the_note_tells_an_older_client_to_update_and_a_newer_one_that_it_need_not():
    assert update.version_note("0.8.3", "0.8.3") is None
    older = update.version_note("0.8.1", "0.8.10")
    assert older.startswith("tkos-world 客户端 0.8.1，服务端 0.8.10") and "请跑 tkos-world update" in older
    newer = update.version_note("0.8.4", "0.8.3")
    assert newer.startswith("tkos-world 客户端 0.8.4，服务端 0.8.3") and "本机较新" in newer and "update" not in newer


# ---------------------------------------------------------------------------------------- Windows
@pytest.fixture
def windows(world, tmp_path, monkeypatch):
    """假装在 Windows 上：解释器在一个 venv 的 Scripts 里，那里有这个包的两个 exe；哪些正在运行由各用例指定。"""
    scripts = tmp_path / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    for name in ("tkos-world", "tkos-world-mcp"):
        (scripts / f"{name}.exe").write_bytes(b"launcher")
    running: set[str] = set()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "executable", str(scripts / "python.exe"))
    monkeypatch.setattr(update, "in_use", lambda path: path.name in running)
    return SimpleNamespace(scripts=scripts, running=running)


@pytest.mark.parametrize("running", [{"tkos-world.exe"}, {"tkos-world.exe", "tkos-world-mcp.exe"}, {"tkos-world-mcp.exe"}])
def test_on_windows_update_installs_nothing_while_its_programs_run(world, windows, running, capsys):
    windows.running.update(running)
    assert main(["update"]) == 2
    assert world.pip == []
    err = capsys.readouterr().err
    assert "正在运行" in err and "什么都没装" in err
    if "tkos-world.exe" in running:  # 就是这次运行用的 tkos-world.exe：给出不经它的命令
        assert f'& "{windows.scripts / "python.exe"}" -m tkos_world_cli.cli update' in err
    else:
        assert "关掉 Codex 与 Claude Code" in err and "-m tkos_world_cli.cli" not in err


def test_on_windows_update_goes_ahead_when_none_of_its_programs_run(world, windows):
    assert main(["update"]) == 0
    [argv] = world.pip
    assert argv[0] == str(windows.scripts / "python.exe")


def test_on_windows_the_same_version_succeeds_even_while_tkos_world_exe_runs(world, windows):
    windows.running.add("tkos-world.exe")
    world.installed = NEW
    assert main(["update"]) == 0  # 不换版本用不到 pip，exe 正在运行也没关系
    assert world.pip == []


def test_on_windows_the_refusal_and_the_note_give_the_python_m_command(world, windows, capsys):
    world.installed = "10.0.0"
    assert main(["update"]) == 2
    command = f'& "{windows.scripts / "python.exe"}" -m tkos_world_cli.cli update'
    assert f"{command} --allow-downgrade" in capsys.readouterr().err
    assert f"请跑 {command}，" in update.version_note("0.8.1", "0.8.2")


def test_in_use_opens_and_closes_a_free_file_without_writing(tmp_path):
    path = tmp_path / "tkos-world.exe"
    path.write_bytes(b"launcher")
    assert update.in_use(path) is False and path.read_bytes() == b"launcher"
    assert update.busy_programs() == []  # 不是 Windows：不查
