#!/usr/bin/env python3
"""换版套件的镜像引用：从某一版的 build-manifest.json 算出 .env 该写的三个镜像引用，并核 .env。

2026-11-12 起（本人定）新版只能是新命名：仓库 tkos/world-ontology-runtime、tkos/world-ontology-worker。
2026-11-16 起（本人定）.env 写成 <仓库>:v<版本>-<架构>@sha256:<镜像 id>：内容仍按 digest 锁定，docker ps 显示
<仓库>:v<版本>-<架构>（只要主机上同仓库还有指向这个镜像的标签；h6 加载后另打上 v<版本> 标签，docker images 也看得到版本）。
版本取构建清单的 version，架构取 architecture；标签不带内部构建号、不带日期。
2026-11-17 起（本人 11/16 定）world-mcp 用 API 镜像的另一个名字 tkos/world-ontology-mcp（清单的 images.mcp，镜像 id 与
images.runtime 相同），.env 是 WORLD_MCP_IMAGE 这一行；没有这一行时 compose 用 RUNTIME_API_IMAGE。
构建清单有两种，都认：
  11/12–11/16 的 build_images.py：images.*.tag 是 <仓库>:<发布号>-amd64，reference 是 <仓库>@<镜像 id>；
  以后的：images.*.tag 是 <仓库>:v<版本>-amd64，reference 是 <仓库>:v<版本>-amd64@<镜像 id>。
换前那一版是回滚用的，主机 .env 上现在是哪种写法就认哪种：<仓库>@<镜像 id>（11/12–11/16 换上的）、
<仓库>:v<版本>-amd64@<镜像 id>（11/16 以后换上的）、旧命名 tkos/ontology-*:world-02-<发布号>-amd64（标签）。
换前那一版的 mcp 是 world-mcp 现在跑的那个：清单没有 images.mcp（20261116.2 及以前）或 .env 没有 WORLD_MCP_IMAGE，
就是 runtime 那一个。

  python3 image_refs.py new  <build-manifest.json> <发布号> runtime|worker|mcp           新版要写进 .env 的引用；
      不是新命名、清单没有合法的 version、或没有 images.mcp 就退出 1
  python3 image_refs.py prev <build-manifest.json> <发布号> runtime|worker|mcp [<.env>]  换前那一版的引用：给了 .env、
      且那一行是这一版的某种合法写法，就照它；否则给清单原样的 reference（之后和 .env、容器比对时对不上、报停）
  python3 image_refs.py env  <.env> <api 引用> <worker 引用> <mcp 引用>                  .env 的三个镜像恰好是这三个，
      各有恰好一行，且都是 <新仓库>:v<版本>-amd64@sha256:<镜像 id>
出错只往标准错误打一行原因，不打 .env 里的其他值。
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

NEW = {"runtime": "tkos/world-ontology-runtime", "worker": "tkos/world-ontology-worker", "mcp": "tkos/world-ontology-mcp"}
LEGACY = {"runtime": "tkos/ontology-runtime", "worker": "tkos/ontology-worker"}
ENV_KEYS = {"runtime": "RUNTIME_API_IMAGE", "worker": "RUNTIME_WORKER_IMAGE", "mcp": "WORLD_MCP_IMAGE"}
# 别名 → 它就是哪个角色的镜像；.env 没有别名那一行时，compose 用那个角色的一行
ALIAS_OF = {"mcp": "runtime"}
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
ARCH = "amd64"


class Refused(Exception):
    pass


def shown_tag(version: str, arch: str = ARCH) -> str:
    """docker ps 上看到的标签：v<版本>-<架构>。"""
    return f"v{version}-{arch}"


def reference_for(repository: str, version: str, image_id: str, arch: str = ARCH) -> str:
    """生产镜像引用只有这一种写法：<仓库>:v<版本>-<架构>@sha256:<镜像 id>。只在这里拼，build_images.py 写清单也调它。"""
    return f"{repository}:{shown_tag(version, arch)}@{image_id}"


def reference_problem(value: str, repository: str, arch: str = ARCH) -> str | None:
    """value 是不是 repository 在 arch 上的生产镜像引用（reference_for 那一种写法）：是给 None，不是给一句原因。
    build_images.py 出清单前、这里核 .env 时用的是同一个，写法改了只改这两个函数。"""
    shape = rf"{re.escape(repository)}:v{VERSION.pattern}-{re.escape(arch)}@{IMAGE_ID.pattern}"
    if re.fullmatch(shape, value) is None:
        return f"不是 {repository}:v<版本>-{arch}@sha256:<镜像 id>：{value}"
    return None


def load(manifest_path: str, release: str) -> dict:
    try:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"读不了构建清单 {manifest_path}：{type(exc).__name__}") from exc
    if manifest.get("release") != release or manifest.get("architecture") != ARCH:
        raise Refused(f"构建清单不是 {release} / {ARCH}：{manifest.get('release')} / {manifest.get('architecture')}")
    return manifest


def accepted(manifest: dict, release: str, role: str, *, allow_legacy: bool) -> list[str]:
    """这一版在 .env 上的合法写法。第一个是新版要写的 <仓库>:v<版本>-amd64@<镜像 id>，最后一个是清单原样的 reference。"""
    images = manifest.get("images") or {}
    entry = images.get(role) or {}
    if role in ALIAS_OF:
        if not entry:
            raise Refused(f"构建清单没有 images.{role}（{NEW[role]}）：用带它的 build_images.py 重新构建")
        if entry.get("id") != (images.get(ALIAS_OF[role]) or {}).get("id"):
            raise Refused(f"{role} 的镜像 id 不是 {ALIAS_OF[role]} 的：{str(entry.get('id'))[:19]}")
    repository, _, tag = str(entry.get("tag", "")).rpartition(":")
    image_id = str(entry.get("id", ""))
    version = manifest.get("version")
    version = version if isinstance(version, str) and VERSION.fullmatch(version) else None
    if repository == NEW[role]:
        if not IMAGE_ID.fullmatch(image_id):
            raise Refused(f"{role} 的镜像 id 不对：{image_id[:19]}")
        if tag == f"{release}-{ARCH}":                      # 11/12–11/16 的 build_images.py
            listed = f"{repository}@{image_id}"
        elif version is not None and tag == shown_tag(version):
            listed = reference_for(repository, version, image_id)
        else:
            raise Refused(f"{role} 的标签不对：{entry.get('tag')}")
        if entry.get("reference") != listed:
            raise Refused(f"{role} 的 reference 不是 {listed}")
        if version is None:
            if not allow_legacy:
                raise Refused(f"构建清单没有合法的 version：{manifest.get('version')!r}（.env 的标签要 v<版本>-{ARCH}）")
            return [listed]
        shown = reference_for(repository, version, image_id)
        return [shown] if shown == listed else [shown, listed]
    if allow_legacy and repository == LEGACY.get(role) and tag == f"world-02-{release}-{ARCH}":
        return [f"{repository}:{tag}"]
    if repository == LEGACY.get(role):
        raise Refused(f"新版的 {role} 镜像还是旧名 {entry.get('tag')}：要 {NEW[role]}（用 11/12 以后的 build_images.py 重新构建）")
    raise Refused(f"{role} 的镜像不认识：{entry.get('tag')}")


def env_values(env_path: str) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    for line in Path(env_path).read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key in ENV_KEYS.values():
            values.setdefault(key, []).append(value)
    return values


def reference(manifest_path: str, release: str, role: str, *, allow_legacy: bool, env_path: str | None = None) -> str:
    """new（allow_legacy=False）：新版要写的引用。prev：.env 上现有的那种写法；没给 .env 或对不上，给清单原样的。"""
    manifest = load(manifest_path, release)
    if not allow_legacy:
        return accepted(manifest, release, role, allow_legacy=False)[0]
    got = None
    if env_path:
        try:
            got = env_values(env_path).get(ENV_KEYS[role], [])
        except (OSError, ValueError):       # 读不了、或不是 UTF-8：当没对上
            got = []
    if role in ALIAS_OF and (role not in (manifest.get("images") or {}) or (got is not None and not any(got))):
        # 同 compose 的 ${WORLD_MCP_IMAGE:-${RUNTIME_API_IMAGE}}：没有（或空着）这一行，跑的就是 runtime 那一行
        return reference(manifest_path, release, ALIAS_OF[role], allow_legacy=True, env_path=env_path)
    refs = accepted(manifest, release, role, allow_legacy=True)
    if got is not None and len(got) == 1 and got[0] in refs:
        return got[0]
    return refs[-1]


def env_problems(env_path: str, wanted: dict[str, str]) -> list[str]:
    """wanted：角色 → 新版的引用。每个角色的那一行恰好一行、是新命名的 <仓库>:v<版本>-amd64@<镜像 id>、就是 wanted 的。"""
    values = env_values(env_path)
    problems = []
    for role, want in wanted.items():
        key = ENV_KEYS[role]
        got = values.get(key, [])
        if len(got) != 1:
            problems.append(f"{key} 有 {len(got)} 行")
            continue
        problem = reference_problem(got[0], NEW[role])
        if problem:
            problems.append(f"{key} {problem}")
        elif got[0] != want:
            problems.append(f"{key} 不是这一版：{got[0]}，要 {want}")
    return problems


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 4 and argv[0] == "new" and argv[3] in NEW:
            print(reference(argv[1], argv[2], argv[3], allow_legacy=False))
            return 0
        if len(argv) in (4, 5) and argv[0] == "prev" and argv[3] in NEW:
            print(reference(argv[1], argv[2], argv[3], allow_legacy=True, env_path=argv[4] if len(argv) == 5 else None))
            return 0
        if len(argv) == 2 + len(NEW) and argv[0] == "env":
            problems = env_problems(argv[1], dict(zip(NEW, argv[2:])))
            for problem in problems:
                print(problem, file=sys.stderr)
            return 1 if problems else 0
    except Refused as exc:
        print(f"image_refs：{exc}", file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
