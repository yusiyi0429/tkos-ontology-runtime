"""仓库里每份 env 样例（*.env.example、.env.example）的 *_IMAGE 行，要么是生产镜像引用的写法，要么在 EXEMPT 里写明为什么不是。

生产镜像引用的写法只在换版套件的 image_refs.py 定（reference_problem）。样例照手填的人抄，漏改一份，h1、h6 就判「不是新命名」：
写法改过五次，其中一次就是漏了生产 env 样例。新加的样例默认按生产写法核，不是生产写法的要进 EXEMPT。不连数据库。
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "env_example_image_refs", ROOT / "deploy" / "world-02" / "external-swap" / "image_refs.py")
image_refs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(image_refs)

# 样例里留给人填的占位 -> 核对时填的示例值
PLACEHOLDERS = {"__VERSION__": "1.2.3", "__RUNTIME_IMAGE_ID__": "a" * 64, "__WORKER_IMAGE_ID__": "b" * 64}
# 不按生产写法核的样例：相对路径 -> 原因
EXEMPT = {
    "deploy/offline-release/.env.example":
        "自带库时期的离线样例，不进离线包、不经 env_template，留给旧实例和验收用",
    "deploy/offline-release/external.env.example":
        "离线包样例：build_bundle.py 的 env_template 把 __RELEASE__、__ARCH__ 换成发布号与架构，按标签引用 docker load "
        "进来的镜像、不带 digest，并核渲染后的镜像正好是包里的标签",
    "deploy/world-02/world-02.env.example":
        "自带库时期（11/11 外接以前）的样例，旧名 tkos/ontology-*:world-02-<发布号>-amd64，只作那时的记录与回滚",
    "deploy/world-lab/world-lab.env.example": "world-lab 联调实例，跑 v0.5.0 离线包的旧名标签",
    "deploy/remote-production/.env.example": "Clark 用的生产实例（旧名 tkos/ontology-*），不走 world 的换版套件",
}
SKIP_DIRS = {".git", ".venv", "node_modules", "artifacts", ".runtime-acceptance", ".claude"}
ROLE_OF_KEY = {key: role for role, key in image_refs.ENV_KEYS.items()}


def env_examples() -> list[str]:
    found = []
    for directory, subdirs, files in os.walk(ROOT):
        subdirs[:] = [name for name in subdirs if name not in SKIP_DIRS and not name.startswith("draft_")]
        found += [Path(directory, name).relative_to(ROOT).as_posix() for name in files if name.endswith(".env.example")]
    return sorted(found)


def image_lines(relative: str) -> list[tuple[int, str, str]]:
    lines = (ROOT / relative).read_text(encoding="utf-8").splitlines()
    return [(number, key, value) for number, line in enumerate(lines, 1) if not line.lstrip().startswith("#")
            for key, sep, value in [line.partition("=")] if sep and key.strip().endswith("_IMAGE")]


def test_every_image_line_of_the_env_examples_is_a_production_reference_or_exempt():
    problems, checked = [], 0
    for relative in env_examples():
        if relative in EXEMPT:
            continue
        for number, key, value in image_lines(relative):
            checked += 1
            role = ROLE_OF_KEY.get(key.strip())
            if role is None:
                problems.append(f"{relative}:{number} {key} 不是 image_refs.ENV_KEYS 里的镜像")
                continue
            for placeholder, example in PLACEHOLDERS.items():
                value = value.replace(placeholder, example)
            problem = image_refs.reference_problem(value.strip(), image_refs.NEW[role])
            if problem:
                problems.append(f"{relative}:{number} {key} {problem}")
    assert not problems, (
        "env 样例的镜像引用要写成 image_refs.reference_for 的那一种：<仓库>:v__VERSION__-amd64@sha256:__<角色>_IMAGE_ID__"
        "（占位见 PLACEHOLDERS）；确实不是生产写法的整份样例，写进 EXEMPT 并说明原因：\n" + "\n".join(problems))
    assert checked, "一行生产镜像引用都没核到：生产 env 样例改名或挪走了？"


def test_every_exempt_env_example_still_has_image_lines():
    stale = [relative for relative in EXEMPT if not (ROOT / relative).is_file() or not image_lines(relative)]
    assert not stale, f"这些豁免的样例已经没有或不再有 *_IMAGE 行，从 EXEMPT 删掉：{stale}"
