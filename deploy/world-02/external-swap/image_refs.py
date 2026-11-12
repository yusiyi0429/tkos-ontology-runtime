#!/usr/bin/env python3
"""换版套件的镜像引用：从某一版的 build-manifest.json 算出 .env 该写的两个应用镜像，并核 .env。

2026-11-12 起（本人定）新版只能是新命名：仓库 tkos/world-ontology-runtime、tkos/world-ontology-worker，
标签 <发布号>-amd64，.env 按 digest 引用（<仓库>@sha256:<镜像 id>，即构建清单的 images.*.reference）。
换前那一版是回滚用的，旧命名 tkos/ontology-*:world-02-<发布号>-amd64 也认（线上 20261111.2 就是旧名），
这时 .env 和容器用的是那个标签。

  python3 image_refs.py new  <build-manifest.json> <发布号> runtime|worker   新版的引用；不是新命名就退出 1
  python3 image_refs.py prev <build-manifest.json> <发布号> runtime|worker   换前那一版的引用（新旧命名都认）
  python3 image_refs.py env  <.env> <api 引用> <worker 引用>                 .env 的两个应用镜像恰好是这两个、且按 digest 引用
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
ARCH = "amd64"


class Refused(Exception):
    pass


def reference(manifest_path: str, release: str, role: str, *, allow_legacy: bool) -> str:
    try:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"读不了构建清单 {manifest_path}：{type(exc).__name__}") from exc
    if manifest.get("release") != release or manifest.get("architecture") != ARCH:
        raise Refused(f"构建清单不是 {release} / {ARCH}：{manifest.get('release')} / {manifest.get('architecture')}")
    entry = (manifest.get("images") or {}).get(role) or {}
    repository, _, tag = str(entry.get("tag", "")).rpartition(":")
    image_id = str(entry.get("id", ""))
    if repository == NEW[role]:
        if tag != f"{release}-{ARCH}" or not IMAGE_ID.fullmatch(image_id):
            raise Refused(f"{role} 的标签或镜像 id 不对：{entry.get('tag')} {image_id[:19]}")
        ref = f"{repository}@{image_id}"
        if entry.get("reference") != ref:
            raise Refused(f"{role} 的 reference 不是 {ref}")
        return ref
    if allow_legacy and repository == LEGACY[role] and tag == f"world-02-{release}-{ARCH}":
        return f"{repository}:{tag}"
    if repository == LEGACY[role]:
        raise Refused(f"新版的 {role} 镜像还是旧名 {entry.get('tag')}：要 {NEW[role]}:{release}-{ARCH}（用 11/12 以后的 build_images.py 重新构建）")
    raise Refused(f"{role} 的镜像不认识：{entry.get('tag')}")


def env_problems(env_path: str, runtime_ref: str, worker_ref: str) -> list[str]:
    values: dict[str, list[str]] = {}
    for line in Path(env_path).read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key in ENV_KEYS.values():
            values.setdefault(key, []).append(value)
    problems = []
    for role, want in (("runtime", runtime_ref), ("worker", worker_ref)):
        key = ENV_KEYS[role]
        got = values.get(key, [])
        if len(got) != 1:
            problems.append(f"{key} 有 {len(got)} 行")
            continue
        repository, at, image_id = got[0].partition("@")
        if not at or repository != NEW[role] or not IMAGE_ID.fullmatch(image_id):
            problems.append(f"{key} 不是按 digest 引用的 {NEW[role]}：{got[0]}")
        elif got[0] != want:
            problems.append(f"{key} 不是这一版：{got[0]}，要 {want}")
    return problems


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 4 and argv[0] in ("new", "prev") and argv[3] in NEW:
            print(reference(argv[1], argv[2], argv[3], allow_legacy=argv[0] == "prev"))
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
