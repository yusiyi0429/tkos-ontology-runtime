"""外接换版套件的镜像引用（2026-11-12 起的新命名）：新版只认 tkos/world-ontology-* 且 .env 按 digest 引用，
换前那一版（回滚用）旧名 tkos/ontology-*:world-02-* 也认。不需要数据库，也不起容器（docker 用假的）。"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "deploy" / "world-02" / "external-swap"
_spec = importlib.util.spec_from_file_location("world_swap_image_refs", KIT / "image_refs.py")
refs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(refs)

RUNTIME_ID = "sha256:" + "a" * 64
WORKER_ID = "sha256:" + "b" * 64


def new_manifest(path: Path, release: str = "20261112.1") -> Path:
    images = {}
    for role, repository, image_id in (("runtime", "tkos/world-ontology-runtime", RUNTIME_ID),
                                       ("worker", "tkos/world-ontology-worker", WORKER_ID)):
        images[role] = {"tag": f"{repository}:{release}-amd64", "id": image_id,
                        "reference": f"{repository}@{image_id}", "architecture": "amd64"}
    path.write_text(json.dumps({"schema_version": "tkos.world-ontology-build/3", "release": release,
                                "tag": f"{release}-amd64", "architecture": "amd64", "images": images}), encoding="utf-8")
    return path


def legacy_manifest(path: Path, release: str = "20261111.2") -> Path:
    """11/11 那版 build_images.py 写的清单（tkos.world-02-build/2），线上现在跑的就是它。"""
    images = {role: {"tag": f"tkos/ontology-{role}:world-02-{release}-amd64", "id": image_id, "architecture": "amd64"}
              for role, image_id in (("runtime", RUNTIME_ID), ("worker", WORKER_ID))}
    path.write_text(json.dumps({"schema_version": "tkos.world-02-build/2", "release": release,
                                "tag": f"world-02-{release}-amd64", "architecture": "amd64", "images": images}),
                    encoding="utf-8")
    return path


def test_the_new_release_is_referenced_by_digest(tmp_path):
    manifest = str(new_manifest(tmp_path / "m.json"))
    assert refs.reference(manifest, "20261112.1", "runtime", allow_legacy=False) == f"tkos/world-ontology-runtime@{RUNTIME_ID}"
    assert refs.reference(manifest, "20261112.1", "worker", allow_legacy=False) == f"tkos/world-ontology-worker@{WORKER_ID}"


def test_a_new_release_under_the_old_name_is_refused(tmp_path):
    manifest = str(legacy_manifest(tmp_path / "m.json", "20261112.1"))
    with pytest.raises(refs.Refused, match="旧名"):
        refs.reference(manifest, "20261112.1", "runtime", allow_legacy=False)


def test_the_previous_release_may_still_carry_the_old_name(tmp_path):
    legacy = str(legacy_manifest(tmp_path / "old.json"))
    assert refs.reference(legacy, "20261111.2", "runtime", allow_legacy=True) == \
        "tkos/ontology-runtime:world-02-20261111.2-amd64"
    assert refs.reference(legacy, "20261111.2", "worker", allow_legacy=True) == \
        "tkos/ontology-worker:world-02-20261111.2-amd64"
    current = str(new_manifest(tmp_path / "new.json"))
    assert refs.reference(current, "20261112.1", "runtime", allow_legacy=True) == f"tkos/world-ontology-runtime@{RUNTIME_ID}"


@pytest.mark.parametrize("change", [
    lambda m: m.update(release="20261112.2"),
    lambda m: m.update(architecture="arm64"),
    lambda m: m["images"]["runtime"].update(tag="tkos/world-ontology-runtime:world-02-20261112.1-amd64"),
    lambda m: m["images"]["runtime"].update(tag="tkos/world-ontology-runtime:20261112.1-2195811-amd64"),
    lambda m: m["images"]["runtime"].update(id="sha256:abc"),
    lambda m: m["images"]["runtime"].update(reference="tkos/world-ontology-runtime:20261112.1-amd64"),
    lambda m: m["images"]["runtime"].update(tag="tkos/ontology-runtime-x:20261112.1-amd64"),
    lambda m: m["images"].pop("runtime"),
])
def test_a_manifest_that_does_not_match_is_refused(tmp_path, change):
    path = new_manifest(tmp_path / "m.json")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    change(manifest)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(refs.Refused):
        refs.reference(str(path), "20261112.1", "runtime", allow_legacy=True)


def test_a_missing_manifest_is_refused(tmp_path):
    with pytest.raises(refs.Refused, match="读不了"):
        refs.reference(str(tmp_path / "none.json"), "20261112.1", "runtime", allow_legacy=True)


def env_file(path: Path, api: str, worker: str) -> Path:
    path.write_text(f"COMPOSE_PROJECT_NAME=tkos-prod-world-ontology\n# RUNTIME_API_IMAGE=注释不算\n"
                    f"RUNTIME_API_IMAGE={api}\nRUNTIME_WORKER_IMAGE={worker}\n", encoding="utf-8")
    return path


def test_the_env_must_reference_the_new_release_by_digest(tmp_path):
    api, worker = f"tkos/world-ontology-runtime@{RUNTIME_ID}", f"tkos/world-ontology-worker@{WORKER_ID}"
    assert refs.env_problems(str(env_file(tmp_path / ".env", api, worker)), api, worker) == []
    by_tag = env_file(tmp_path / "tag.env", "tkos/world-ontology-runtime:20261112.1-amd64", worker)
    assert refs.env_problems(str(by_tag), api, worker) == [
        "RUNTIME_API_IMAGE 不是按 digest 引用的 tkos/world-ontology-runtime：tkos/world-ontology-runtime:20261112.1-amd64"]
    old_name = env_file(tmp_path / "old.env", f"tkos/ontology-runtime@{RUNTIME_ID}", worker)
    assert len(refs.env_problems(str(old_name), api, worker)) == 1
    other = env_file(tmp_path / "other.env", api, f"tkos/world-ontology-worker@sha256:{'c' * 64}")
    assert refs.env_problems(str(other), api, worker)[0].startswith("RUNTIME_WORKER_IMAGE 不是这一版")
    twice = tmp_path / "twice.env"
    twice.write_text(env_file(tmp_path / "x.env", api, worker).read_text() + f"RUNTIME_API_IMAGE={api}\n", encoding="utf-8")
    assert refs.env_problems(str(twice), api, worker) == ["RUNTIME_API_IMAGE 有 2 行"]


def test_the_cli_prints_only_the_reference_and_fails_with_a_reason(tmp_path):
    manifest = str(new_manifest(tmp_path / "m.json"))
    ok = subprocess.run(["python3", str(KIT / "image_refs.py"), "new", manifest, "20261112.1", "worker"],
                        capture_output=True, text=True, check=False)
    assert (ok.returncode, ok.stdout, ok.stderr) == (0, f"tkos/world-ontology-worker@{WORKER_ID}\n", "")
    legacy = str(legacy_manifest(tmp_path / "old.json", "20261112.1"))
    refused = subprocess.run(["python3", str(KIT / "image_refs.py"), "new", legacy, "20261112.1", "runtime"],
                             capture_output=True, text=True, check=False)
    assert refused.returncode == 1 and refused.stdout == "" and "旧名" in refused.stderr


# ---- lib.sh 怎么接：swap 的新版、换前那版各从哪份清单取，cutover 照旧；按 digest 找镜像的探测 -------------------

def kit(tmp_path: Path, mode: str = "swap") -> Path:
    host = tmp_path / "host"
    host.mkdir()
    for name in ("lib.sh", "image_refs.py"):
        shutil.copy2(KIT / name, host / name)
    app = tmp_path / "app"
    for release, writer in (("20261112.1", new_manifest), ("world-02-20261111.2", lambda p: legacy_manifest(p))):
        (app / "releases" / release / "build").mkdir(parents=True)
        writer(app / "releases" / release / "build" / "build-manifest.json")
    (app / ".env").write_text("RUNTIME_HTTP_PORT=8050\nWORLD_MCP_HTTP_PORT=8051\n", encoding="utf-8")
    values = {"MODE": mode, "APP": str(app), "PROJECT": "tkos-prod-world-ontology", "RELEASE": "20261112.1",
              "COMMIT": "0" * 40, "ROWS_BEFORE": "1", "HEAD_BEFORE": "x", "ROWS_AFTER": "1", "HEAD_AFTER": "x",
              "TABLES_AFTER": "1", "FORCED_AFTER": "1", "OPENAPI_VERSION": "0.10.0", "BASELINE_FINGERPRINT": "f"}
    if mode == "swap":
        values |= {"PREV_RELEASE": "20261111.2", "PREV_BUILD": "$APP/releases/world-02-20261111.2/build",
                   "BUILD": "$APP/releases/$RELEASE/build"}
    (host / "kit.env").write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    return host


def source_lib(host: Path, script: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", f'set -euo pipefail; . "{host}/lib.sh"; {script}'],
                          capture_output=True, text=True, check=False, env=env)


def test_lib_takes_the_new_reference_from_build_and_the_rollback_one_from_prev_build(tmp_path):
    done = source_lib(kit(tmp_path), 'printf "%s\\n" "$RUNTIME_NEW" "$WORKER_NEW" "$RUNTIME_OLD" "$WORKER_OLD"')
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines() == [
        f"tkos/world-ontology-runtime@{RUNTIME_ID}", f"tkos/world-ontology-worker@{WORKER_ID}",
        "tkos/ontology-runtime:world-02-20261111.2-amd64", "tkos/ontology-worker:world-02-20261111.2-amd64"]


def test_lib_leaves_the_new_reference_empty_when_the_new_build_has_the_old_name(tmp_path):
    host = kit(tmp_path)
    legacy_manifest(tmp_path / "app" / "releases" / "20261112.1" / "build" / "build-manifest.json", "20261112.1")
    done = source_lib(host, 'printf "[%s][%s]\\n" "$RUNTIME_NEW" "$RUNTIME_OLD"')
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout == "[][tkos/ontology-runtime:world-02-20261111.2-amd64]\n"
    assert "旧名" in done.stderr


def test_lib_stops_a_swap_without_prev_build(tmp_path):
    host = kit(tmp_path)
    text = (host / "kit.env").read_text(encoding="utf-8")
    (host / "kit.env").write_text("".join(line + "\n" for line in text.splitlines() if not line.startswith("PREV_BUILD=")),
                                  encoding="utf-8")
    done = source_lib(host, "echo unreachable")
    assert done.returncode == 2 and "swap 要填 PREV_BUILD" in done.stdout


def test_lib_keeps_the_cutover_names(tmp_path):
    done = source_lib(kit(tmp_path, "cutover"), 'printf "%s|%s|%s\\n" "$RUNTIME_NEW" "$WORKER_NEW" "$RUNTIME_OLD"')
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout == "tkos/ontology-runtime:world-02-20261112.1-amd64|tkos/ontology-worker:world-02-20261112.1-amd64|\n"


FAKE_DOCKER = """#!/bin/sh
# 只认 docker image inspect <引用> --format {{.Id}}：按 KNOWN 里「引用 id」逐行查
[ "$1 $2" = "image inspect" ] || exit 9
while read -r ref id; do [ "$ref" = "$3" ] && { echo "$id"; exit 0; }; done < "$KNOWN"
echo "Error response from daemon: No such image: $3" >&2; exit 1
"""


@pytest.mark.parametrize(("known", "probe", "ok"), [
    # containerd 镜像库：标签和 <仓库>@<镜像 id> 都找得到（11/12 本机实测的行为）
    ([("tkos/ontology-runtime:world-02-20261111.2-amd64", RUNTIME_ID), (f"tkos/ontology-runtime@{RUNTIME_ID}", RUNTIME_ID)],
     "tkos/ontology-runtime:world-02-20261111.2-amd64", True),
    ([(f"tkos/world-ontology-runtime@{RUNTIME_ID}", RUNTIME_ID)], f"tkos/world-ontology-runtime@{RUNTIME_ID}", True),
    # graphdriver 镜像库：docker load 之后只有标签，按 digest 找不到
    ([("tkos/ontology-runtime:world-02-20261111.2-amd64", RUNTIME_ID)], "tkos/ontology-runtime:world-02-20261111.2-amd64", False),
    ([], "tkos/ontology-runtime:world-02-20261111.2-amd64", False),
])
def test_digest_lookup_probe(tmp_path, known, probe, ok):
    host = kit(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    (tmp_path / "known").write_text("".join(f"{ref} {image_id}\n" for ref, image_id in known), encoding="utf-8")
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "KNOWN": str(tmp_path / "known")}
    done = source_lib(host, f'if digest_lookup_ok "{probe}"; then echo yes; else echo no; fi', env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout == ("yes\n" if ok else "no\n")


def test_the_kit_ships_image_refs_and_h6_requires_it():
    assert "image_refs.py" in (KIT / "prepare-kit.sh").read_text(encoding="utf-8")
    assert "image_refs.py fingerprint-tables.sql" in (KIT / "h6-swap.sh").read_text(encoding="utf-8")


@pytest.mark.parametrize("script", ["lib.sh", "h1-readonly.sh", "h2-backup.sh", "h6-swap.sh", "h7-verify.sh", "prepare-kit.sh"])
def test_kit_scripts_parse(script):
    done = subprocess.run(["bash", "-n", str(KIT / script)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
