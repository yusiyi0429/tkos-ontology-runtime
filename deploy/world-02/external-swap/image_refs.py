#!/usr/bin/env python3
"""换版套件的镜像引用：从某一版的 build-manifest.json 算出 .env 该写的两个应用镜像，并核 .env。

2026-11-12 起（本人定）新版只能是新命名：仓库 tkos/world-ontology-runtime、tkos/world-ontology-worker。
2026-11-16 起（本人定）.env 写成 <仓库>:v<版本>-<架构>@sha256:<镜像 id>：内容仍按 digest 锁定，docker ps 显示
<仓库>:v<版本>-<架构>（只要主机上同仓库还有指向这个镜像的标签；h6 加载后另打上 v<版本> 标签，docker images 也看得到版本）。
版本取构建清单的 version，架构取 architecture；标签不带内部构建号、不带日期。
构建清单有两种，都认：
  11/12–11/16 的 build_images.py：images.*.tag 是 <仓库>:<发布号>-amd64，reference 是 <仓库>@<镜像 id>；
  以后的：images.*.tag 是 <仓库>:v<版本>-amd64，reference 是 <仓库>:v<版本>-amd64@<镜像 id>。
换前那一版是回滚用的，主机 .env 上现在是哪种写法就认哪种：<仓库>@<镜像 id>（11/12–11/16 换上的）、
<仓库>:v<版本>-amd64@<镜像 id>（11/16 以后换上的）、旧命名 tkos/ontology-*:world-02-<发布号>-amd64（标签）。

  python3 image_refs.py new  <build-manifest.json> <发布号> runtime|worker           新版要写进 .env 的引用；
      不是新命名、或清单没有合法的 version 就退出 1
  python3 image_refs.py prev <build-manifest.json> <发布号> runtime|worker [<.env>]  换前那一版的引用：给了 .env、
      且那一行是这一版的某种合法写法，就照它；否则给清单原样的 reference（之后和 .env、容器比对时对不上、报停）
  python3 image_refs.py env  <.env> <api 引用> <worker 引用>                         .env 的两个应用镜像恰好是这两个，
      且都是 <新仓库>:v<版本>-amd64@sha256:<镜像 id>
出错只往标准错误打一行原因，不打 .env 里的其他值。
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

NEW = {"runtime": "tkos/world-ontology-runtime", "worker": "tkos/world-ontology-worker"}
LEGACY = {"runtime": "tkos/ontology-runtime", "worker": "tkos/ontology-worker"}
ENV_KEYS = {"runtime": "RUNTIME_API_IMAGE", "worker": "RUNTIME_WORKER_IMAGE"}
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
ARCH = "amd64"
SHOWN_TAG = re.compile(rf"v{VERSION.pattern}-{ARCH}")


class Refused(Exception):
    pass


def shown_tag(version: str) -> str:
    """docker ps 上看到的标签：v<版本>-<架构>。"""
    return f"v{version}-{ARCH}"


def accepted(manifest_path: str, release: str, role: str, *, allow_legacy: bool) -> list[str]:
    """这一版在 .env 上的合法写法。第一个是新版要写的 <仓库>:v<版本>-amd64@<镜像 id>，最后一个是清单原样的 reference。"""
    try:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"读不了构建清单 {manifest_path}：{type(exc).__name__}") from exc
    if manifest.get("release") != release or manifest.get("architecture") != ARCH:
        raise Refused(f"构建清单不是 {release} / {ARCH}：{manifest.get('release')} / {manifest.get('architecture')}")
    entry = (manifest.get("images") or {}).get(role) or {}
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
            listed = f"{repository}:{tag}@{image_id}"
        else:
            raise Refused(f"{role} 的标签不对：{entry.get('tag')}")
        if entry.get("reference") != listed:
            raise Refused(f"{role} 的 reference 不是 {listed}")
        if version is None:
            if not allow_legacy:
                raise Refused(f"构建清单没有合法的 version：{manifest.get('version')!r}（.env 的标签要 v<版本>-{ARCH}）")
            return [listed]
        shown = f"{repository}:{shown_tag(version)}@{image_id}"
        return [shown] if shown == listed else [shown, listed]
    if allow_legacy and repository == LEGACY[role] and tag == f"world-02-{release}-{ARCH}":
        return [f"{repository}:{tag}"]
    if repository == LEGACY[role]:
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
    refs = accepted(manifest_path, release, role, allow_legacy=allow_legacy)
    if not allow_legacy:
        return refs[0]
    if env_path:
        try:
            got = env_values(env_path).get(ENV_KEYS[role], [])
        except (OSError, ValueError):       # 读不了、或不是 UTF-8：当没对上
            got = []
        if len(got) == 1 and got[0] in refs:
            return got[0]
    return refs[-1]


def env_problems(env_path: str, runtime_ref: str, worker_ref: str) -> list[str]:
    values = env_values(env_path)
    problems = []
    for role, want in (("runtime", runtime_ref), ("worker", worker_ref)):
        key = ENV_KEYS[role]
        got = values.get(key, [])
        if len(got) != 1:
            problems.append(f"{key} 有 {len(got)} 行")
            continue
        name, at, image_id = got[0].partition("@")
        repository, _, tag = name.rpartition(":")
        if not at or repository != NEW[role] or not SHOWN_TAG.fullmatch(tag) or not IMAGE_ID.fullmatch(image_id):
            problems.append(f"{key} 不是 {NEW[role]}:v<版本>-{ARCH}@sha256:<镜像 id>：{got[0]}")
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
        if len(argv) == 4 and argv[0] == "env":
            problems = env_problems(argv[1], argv[2], argv[3])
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
