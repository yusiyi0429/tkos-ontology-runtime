"""tkos-world update：从所连的 HTTP 面取它正在跑的 tkos-world 客户端（一个 wheel：命令行、MCP 与两个 skill），
本机版本不同就装进当前的 Python 环境，再把 wheel 里的 skill 换进本机 Claude Code 与 Codex 的 skill 目录。

- 不降级（#233）：服务端发的版本比本机低（服务端还没换到本机这一版，或回滚了），只取清单，什么都不换（skill 也不换：
  wheel 里的比本机的旧），退出码 2；带 --allow-downgrade 才装。版本按整数段比（发版统一用 X.Y.Z）。
  MCP 启动时也用这里的 server_version 与 version_note 比一次版本，不同就提示（见 tkos_world_mcp.server）。

- 凭证依次取 TKOS_WORLD_TOKEN、TKOS_WORLD_AGENT_TOKEN、~/.tkos-world/agent.token，只用来认证这两次读，不打印。
  碰到 401 换下一枚（例如 shell 里的 TKOS_WORLD_TOKEN 还是吊销了的旧凭证），并说出哪一处被拒：命令行与 tkos-gate
  还会读到它，得照接入说明第三节改掉。
- skill 从下载的 wheel 里取，不从已装的包里取：pip 装完之后，本进程里跑的还是旧代码。包没装成就不换 skill，
  免得 skill 和包对不上。
- skill 目录：有 ~/.claude 就装进 ~/.claude/skills；有 ~/.codex 或 ~/.agents 就装进 ~/.agents/skills（接入说明
  第八节）。只换 wheel 里有的 skill，别的不动；是链接的（例如链到仓库检出）跳过，不替人改成副本。
- 本机的 skill 目录和上次装的不一样（有人改过）时，换之前先整个拷到 ~/.tkos-world/skill-backups/ 并提示，不悄悄冲掉。
  「上次装的」取已装的包随带的那份（pip 换版本之前读）；读不到（例如可编辑安装）就和这次要装的比。
- Windows：正在运行的 exe 换不掉（pip 自己在 Windows 上也要 `python -m pip` 才能升级），pip 换到一半失败会在
  site-packages 留下「~」开头的旧目录、包也导入不了。所以要换版本时先查这个包在 Scripts 目录里的 .exe 有没有正在运行的：
  有就什么都不装，退出码 2，给出不经 tkos-world.exe 的命令（`python -m tkos_world_cli.cli update`），或请人先关掉
  占着 tkos-world-mcp 的 Codex 与 Claude Code。

退出码：0 成功；1 HTTP 面拒绝或不可达、wheel 与清单对不上、pip 没装成；2 缺地址、凭证，或要换版本时缺 pip
（uv 建的环境不带 pip；版本相同只同步 skill，用不到它），以及服务端的版本比本机低、没带 --allow-downgrade。
"""
from __future__ import annotations

import hashlib
from importlib import metadata, util
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

import httpx

from . import user_agent

DISTRIBUTION = "tkos-memory-service"
SKILLS = "tkos_world_cli/skills/"
IGNORED = {".DS_Store", "__pycache__"}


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


def skill_files(wheel: Path) -> dict[str, dict[str, bytes]]:
    """wheel 里的 skill：名字 -> {skill 目录里的相对路径: 内容}。"""
    skills: dict[str, dict[str, bytes]] = {}
    with zipfile.ZipFile(wheel) as archive:
        for name in archive.namelist():
            if not name.startswith(SKILLS) or name.endswith("/"):
                continue
            parts = PurePosixPath(name[len(SKILLS):]).parts
            if len(parts) < 2 or any(part in ("", ".", "..") or "\\" in part for part in parts):
                raise ValueError(f"unexpected path in the wheel: {name}")
            skills.setdefault(parts[0], {})["/".join(parts[1:])] = archive.read(name)
    return skills


def skill_dirs(home: Path) -> list[Path]:
    dirs = []
    if (home / ".claude").is_dir():
        dirs.append(home / ".claude" / "skills")
    if (home / ".codex").is_dir() or (home / ".agents").is_dir():
        dirs.append(home / ".agents" / "skills")
    return dirs


def tree_files(root: Path) -> dict[str, bytes]:
    """目录里的文件：相对路径（/ 分隔）-> 内容；.DS_Store 与 __pycache__ 不算。"""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*"))
            if path.is_file() and not IGNORED & set(path.relative_to(root).parts)}


def bundled_skills() -> dict[str, dict[str, bytes]]:
    """已装的这个包随带的 skill，要在 pip 换版本之前读；可编辑安装里没有这个目录，返回空。"""
    root = Path(__file__).resolve().parent / "skills"
    if not root.is_dir():
        return {}
    return {entry.name: tree_files(entry) for entry in sorted(root.iterdir()) if entry.is_dir()}


def back_up_changes(folder: Path, name: str, installed_copy: dict[str, bytes] | None,
                    files: dict[str, bytes]) -> tuple[Path, list[str]] | None:
    """本机这份 skill 有人改过，就整个拷到 ~/.tkos-world/skill-backups/，返回备份目录与改过的文件；没改过返回 None。
    跟上次装的那份比；读不到上次装的，就跟这次要装的比。和这次要装的已经一样，也不用备份。"""
    current = folder / name
    if not current.is_dir():
        return None
    local = tree_files(current)
    reference = files if installed_copy is None else installed_copy
    if local in (reference, files):
        return None
    changed = sorted(path for path in set(local) | set(reference) if local.get(path) != reference.get(path))
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
    target = Path.home() / ".tkos-world" / "skill-backups" / f"{folder.parent.name.lstrip('.')}-{name}-{stamp}"
    shutil.copytree(current, target)
    return target, changed


def replace(folder: Path, name: str, files: dict[str, bytes]) -> None:
    """先写进同目录的隐藏临时目录，再换下旧的：中途失败时旧的还在。"""
    folder.mkdir(parents=True, exist_ok=True)
    fresh = folder / f".{name}.new-{uuid.uuid4().hex[:8]}"
    for relative, content in files.items():
        target = fresh / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    current, old = folder / name, folder / f".{name}.old-{uuid.uuid4().hex[:8]}"
    if current.exists():
        current.rename(old)
    fresh.rename(current)
    shutil.rmtree(old, ignore_errors=True)


def run(url: str, candidates: list[tuple[str, str]], allow_downgrade: bool = False) -> int:
    for stream in (sys.stdout, sys.stderr):  # 输出编码认不出的字（例如英文 Windows 的 cp1252）换成「?」，不在装到一半时报错
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    installed_copies = bundled_skills()  # pip 换版本之前读，换完就是新版的了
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
                      "照接入说明第三节存好，开新终端再跑。", file=sys.stderr)
                return 1
            if rejected:
                print(f"tkos-world update：{'、'.join(rejected)} 里的凭证被拒（HTTP 401），这次改用 {source} 里的。"
                      "失效的那枚别的命令还会读到（命令行与 tkos-gate 先读 TKOS_WORLD_TOKEN，MCP 先读 "
                      "TKOS_WORLD_AGENT_TOKEN），照接入说明第三节改掉，开新终端。", file=sys.stderr)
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
                print(f"tkos-world update：服务端的客户端是 {after}，比本机的 {before} 旧，不降级，什么都没换（skill 也没换）。"
                      f"等服务端换到新版再跑；确实要装回旧版，用 {update_command('--allow-downgrade')}", file=sys.stderr)
                return 2
            response = http.get("/v1/world/client/wheel")
            if response.status_code != 200 or hashlib.sha256(response.content).hexdigest() != manifest["sha256"]:
                print(f"tkos-world update：下载的 wheel 与清单对不上（HTTP {response.status_code}），什么都没装。",
                      file=sys.stderr)
                return 1
            wheel = Path(temporary) / name
            wheel.write_bytes(response.content)
            skills = skill_files(wheel)
            if after != before:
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
                    print("tkos-world update：pip 没装成，skill 也没换。Windows 上先关掉 Codex 与 Claude Code 再跑一次。",
                          file=sys.stderr)
                    return 1
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        print(f"tkos-world update：HTTP 面不可达（{exc.__class__.__name__}）。", file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        print(f"tkos-world update：清单或 wheel 不成形（{exc.__class__.__name__}），什么都没装。", file=sys.stderr)
        return 1
    print(f"tkos-world：{before} → {after}" if after != before else f"tkos-world：已是 {after}")
    folders = skill_dirs(Path.home())
    if not folders:
        print("没找到 Claude Code（~/.claude）或 Codex（~/.codex、~/.agents），skill 没装。")
    for folder in folders:
        for name, files in sorted(skills.items()):
            if (folder / name).is_symlink():
                print(f"跳过 {folder / name}：是链接，不替你改成副本。")
                continue
            saved = back_up_changes(folder, name, installed_copies.get(name), files)
            if saved:
                backup, changed = saved
                shown = "、".join(changed[:5]) + (f" 等 {len(changed)} 个" if len(changed) > 5 else "")
                print(f"{folder / name} 有本机改动（{shown}），已整个备份到 {backup}。新版照装；要留的改动请对照备份重新加，"
                      "能写成配置的（例如日进展的 session_dirs）写进配置，就不会再被冲掉。")
            replace(folder, name, files)
            print(f"已更新 {folder / name}")
    print("重启 Codex / Claude Code 后生效。")
    return 0
