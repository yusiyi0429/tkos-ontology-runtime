"""tkos-world update：从所连的 HTTP 面取它正在跑的 tkos-world 客户端（一个 wheel：命令行与本机 MCP），
本机版本不同就装进当前的 Python 环境。

- 两个 skill（tkos-world、tkos-world-daily）已并入 world 插件（A13）：wheel 里还带着它们，但不再装进 ~/.claude/skills
  与 ~/.agents/skills，已装的也不动、不删（不代改成员的配置）。运行成功后打一句提示，请改装插件；老入口（远程 /mcp、
  本机 MCP、这两个 skill）2026-11-20 18:00（UTC+8）下线，wheel 本身在那之前照常更新。
- 不降级（#233）：服务端发的版本比本机低（服务端还没换到本机这一版，或回滚了），只取清单，什么都不换，退出码 2；
  带 --allow-downgrade 才装。版本按整数段比（发版统一用 X.Y.Z）。
  MCP 启动时也用这里的 server_version 与 version_note 比一次版本，不同就提示（见 tkos_world_mcp.server）。
- 版本相同不下载 wheel，也不调 pip。

- 凭证依次取 TKOS_WORLD_TOKEN、TKOS_WORLD_AGENT_TOKEN、~/.tkos-world/agent.token，只用来认证这两次读，不打印。
  碰到 401 换下一枚（例如 shell 里的 TKOS_WORLD_TOKEN 还是吊销了的旧凭证），并说出哪一处被拒：命令行与 tkos-gate
  还会读到它，得把被拒的那一处改掉。
- Windows：正在运行的 exe 换不掉（pip 自己在 Windows 上也要 `python -m pip` 才能升级），pip 换到一半失败会在
  site-packages 留下「~」开头的旧目录、包也导入不了。所以要换版本时先查这个包在 Scripts 目录里的 .exe 有没有正在运行的：
  有就什么都不装，退出码 2，给出不经 tkos-world.exe 的命令（`python -m tkos_world_cli.cli update`），或请人先关掉
  占着 tkos-world-mcp 的 Codex 与 Claude Code。

退出码：0 成功；1 HTTP 面拒绝或不可达、wheel 与清单对不上、pip 没装成；2 缺地址、凭证，或要换版本时缺 pip
（uv 建的环境不带 pip；版本相同用不到它），以及服务端的版本比本机低、没带 --allow-downgrade。
"""
from __future__ import annotations

import hashlib
from importlib import metadata, util
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import httpx

from . import user_agent

DISTRIBUTION = "tkos-memory-service"


def credentials() -> list[tuple[str, str]]:
    """(来处, 凭证)：三处里不空的，按顺序；同一枚只留最先的来处。"""
    found = [(name, os.environ.get(name, "").strip()) for name in ("TKOS_WORLD_TOKEN", "TKOS_WORLD_AGENT_TOKEN")]
    try:
        found.append(("~/.tkos-world/agent.token",
                      (Path.home() / ".tkos-world" / "agent.token").read_text(encoding="utf-8").strip()))
    except OSError:
        pass
    unique: list[tuple[str, str]] = []
    for source, value in found:
        if value and value not in (kept for _, kept in unique):
            unique.append((source, value))
    return unique


def installed() -> str:
    return metadata.version(DISTRIBUTION)


def release(version: str) -> tuple[int, ...]:
    """按整数段比大小（发版统一用 X.Y.Z）；有不是数字的段就抛 ValueError。"""
    return tuple(int(part) for part in version.split("."))


def update_command(*flags: str) -> str:
    """给人照抄的升级命令：Windows 上不经 tkos-world.exe，一律 python -m（#186）。"""
    command = f'& "{sys.executable}" -m tkos_world_cli.cli update' if sys.platform == "win32" else "tkos-world update"
    return " ".join((command, *flags))


def version_note(local: str, server: str) -> str | None:
    """本机的客户端和服务端发的那一版不同时给人看的一句（#233），相同为 None。本机较新时不叫人升级：update 会拒绝降级。"""
    if local == server:
        return None
    try:
        newer = release(local) > release(server)
    except ValueError:
        newer = False
    if newer:
        return f"tkos-world 客户端 {local}，服务端 {server}：本机较新，服务端还没换到这一版，不用处理。"
    return f"tkos-world 客户端 {local}，服务端 {server}：请跑 {update_command()}，再重启 Codex / Claude Code。"


def server_version(http: httpx.Client) -> str | None:
    """服务端发的客户端版本（GET /v1/world/client 的清单）。没提供客户端、拒绝、不可达或清单不成形都是 None；
    MCP 启动时用，只等 5 秒。"""
    try:
        response = http.get("/v1/world/client", timeout=5)
        version = response.json().get("version") if response.status_code == 200 else None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, AttributeError):
        return None
    return version[:40] if isinstance(version, str) else None


def has_pip() -> bool:
    return util.find_spec("pip") is not None


def in_use(path: Path) -> bool:
    """正在运行的 exe 打不开来写（共享冲突）。打开即关，不写任何内容。"""
    try:
        with open(path, "ab"):
            return False
    except OSError:
        return True


def busy_programs() -> list[Path]:
    """Windows 上这个包的命令行程序（与本解释器同一个 Scripts 目录里的 .exe）哪些正在运行；不是 Windows 返回空表。"""
    if sys.platform != "win32":
        return []
    scripts = Path(sys.executable).parent
    names = sorted({entry.name for entry in metadata.distribution(DISTRIBUTION).entry_points
                    if entry.group in ("console_scripts", "gui_scripts")})
    return [path for path in (scripts / f"{name}.exe" for name in names) if path.is_file() and in_use(path)]


def pip_install(argv: list[str]) -> int:
    """pip 的输出直接给人看。"""
    return subprocess.run(argv).returncode


def run(url: str, candidates: list[tuple[str, str]], allow_downgrade: bool = False) -> int:
    for stream in (sys.stdout, sys.stderr):  # 输出编码认不出的字（例如英文 Windows 的 cp1252）换成「?」，不在装到一半时报错
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        with httpx.Client(base_url=url.rstrip("/"),
                          headers={"User-Agent": user_agent("tkos-world-update")},
                          timeout=120) as http, tempfile.TemporaryDirectory(prefix="tkos-world-update-") as temporary:
            rejected = []
            for source, credential in candidates:  # 下载 wheel 沿用最后设上的这一枚
                http.headers["Authorization"] = f"Bearer {credential}"
                response = http.get("/v1/world/client")
                if response.status_code != 401:
                    break
                rejected.append(source)
            if response.status_code == 401:
                print(f"tkos-world update：HTTP 401，{'、'.join(rejected)} 里的凭证都被拒。换成维护方新发的那一枚，"
                      "存进 ~/.tkos-world/agent.token，开新终端再跑。", file=sys.stderr)
                return 1
            if rejected:
                print(f"tkos-world update：{'、'.join(rejected)} 里的凭证被拒（HTTP 401），这次改用 {source} 里的。"
                      "失效的那枚别的命令还会读到（命令行与 tkos-gate 先读 TKOS_WORLD_TOKEN，MCP 先读 "
                      "TKOS_WORLD_AGENT_TOKEN），请改掉被拒的那一处，开新终端。", file=sys.stderr)
            if response.status_code != 200:
                reason = "这个服务还没提供客户端更新" if response.status_code == 404 else response.text[:300]
                print(f"tkos-world update：HTTP {response.status_code}，{reason}", file=sys.stderr)
                return 1
            manifest = response.json()
            name = str(manifest["wheel"])
            if Path(name).name != name or not name.endswith(".whl"):
                print(f"tkos-world update：清单里的文件名不对：{name[:80]!r}", file=sys.stderr)
                return 1
            before, after = installed(), str(manifest["version"])
            if after != before and release(after) < release(before) and not allow_downgrade:
                print(f"tkos-world update：服务端的客户端是 {after}，比本机的 {before} 旧，不降级，什么都没换。"
                      f"等服务端换到新版再跑；确实要装回旧版，用 {update_command('--allow-downgrade')}", file=sys.stderr)
                return 2
            if after != before:
                response = http.get("/v1/world/client/wheel")
                if response.status_code != 200 or hashlib.sha256(response.content).hexdigest() != manifest["sha256"]:
                    print(f"tkos-world update：下载的 wheel 与清单对不上（HTTP {response.status_code}），什么都没装。",
                          file=sys.stderr)
                    return 1
                wheel = Path(temporary) / name
                wheel.write_bytes(response.content)
                if not has_pip():
                    print("tkos-world update：这个 Python 环境里没有 pip，装不了新版本，什么都没换。", file=sys.stderr)
                    return 2
                busy = busy_programs()
                if busy:
                    print(f"tkos-world update：{'、'.join(path.name for path in busy)} 正在运行，pip 换不掉它，什么都没装。",
                          file=sys.stderr)
                    if any(path.stem == "tkos-world" for path in busy):
                        print("关掉 Codex 与 Claude Code 后，在 PowerShell 里改用这一行（不经 tkos-world.exe）：\n"
                              f'& "{sys.executable}" -m tkos_world_cli.cli update', file=sys.stderr)
                    else:
                        print("先关掉 Codex 与 Claude Code（它们开着的 tkos-world-mcp 占着它），再跑一次。", file=sys.stderr)
                    return 2
                extras = "[mcp]" if util.find_spec("mcp") else ""
                if pip_install([sys.executable, "-m", "pip", "install", "--upgrade", f"{wheel}{extras}"]) != 0:
                    print("tkos-world update：pip 没装成。Windows 上先关掉 Codex 与 Claude Code 再跑一次。",
                          file=sys.stderr)
                    return 1
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        print(f"tkos-world update：HTTP 面不可达（{exc.__class__.__name__}）。", file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError) as exc:
        print(f"tkos-world update：清单或 wheel 不成形（{exc.__class__.__name__}），什么都没装。", file=sys.stderr)
        return 1
    print(f"tkos-world：{before} → {after}" if after != before else f"tkos-world：已是 {after}")
    print("重启 Codex / Claude Code 后生效。")
    print("两个 skill 已并入 world 插件，update 不再装它们，已装的没动；请改装插件，"
          "老入口（远程 /mcp、本机 MCP、两个 skill）2026-11-20 18:00（UTC+8）下线。")
    return 0
