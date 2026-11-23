"""world image tags carry a release number (build date + same-day sequence), never a commit id or world-02.

2026-11-12 起（本人定）仓库名是 tkos/world-ontology-runtime、tkos/world-ontology-worker，包名带 world-ontology；
旧名 tkos/ontology-*:world-02-* 只作主机上的回滚引用，新构建不许再产出。
2026-11-16 起（本人定：docker ps 要看得出名字和版本号）镜像标签是 v<版本>-<架构>，不带发布号；发布号留在包名、
输出目录、清单和镜像的 TKOS_WORLD_BUILD 里。清单的 images.*.reference 是 <仓库>:v<版本>-<架构>@<镜像 id>，
换版套件的 image_refs.py 认它。
2026-11-17 起（本人 11/16 定：不重出镜像、不拆镜像）runtime 镜像再打一个 tkos/world-ontology-mcp:v<版本>-<架构>，
world-mcp 容器用它，docker ps 分得出 runtime-api 和 world-mcp；清单多一项 images.mcp，id 与 images.runtime 相同。
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_release_without_vendor_images import fake_docker, prepared_image_set

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("world_02_build_images", ROOT / "deploy/world-02/build_images.py")
build_images = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_images)
_offline = importlib.util.spec_from_file_location("offline_prepare_images", ROOT / "deploy/offline-release/prepare_images.py")
prepare_images = importlib.util.module_from_spec(_offline)
_offline.loader.exec_module(prepare_images)

_refs = importlib.util.spec_from_file_location("world_swap_image_refs_for_build", ROOT / "deploy/world-02/external-swap/image_refs.py")
image_refs = importlib.util.module_from_spec(_refs)
_refs.loader.exec_module(image_refs)

COMMIT = "2195811db8b6db728ec42349f7892f2ec8969fa0"
IMAGE_ID = "sha256:" + "a" * 64


def test_release_tag_uses_date_and_sequence():
    assert build_images.release_tag("20261110.1", "amd64") == "20261110.1-amd64"
    assert build_images.release_tag("20261231.12", "arm64") == "20261231.12-arm64"


@pytest.mark.parametrize("release", ["2195811", "20261110", "20261110.0", "20261110.01", "20261310.1",
                                     "20261110.1-2195811", "2195811.1", "v0.10.0"])
def test_release_tag_rejects_anything_else(release):
    with pytest.raises(ValueError):
        build_images.release_tag(release, "amd64")


def test_release_tag_rejects_non_ascii_digits():
    with pytest.raises(ValueError):
        build_images.release_tag("20261110.1٣", "amd64")


def test_repositories_and_package_names_follow_the_new_naming():
    assert build_images.REPOSITORIES == {"runtime": "tkos/world-ontology-runtime", "worker": "tkos/world-ontology-worker"}
    assert build_images.package_names("20261112.1", "amd64") == {
        "directory": "world-ontology-20261112.1-amd64",
        "source": "world-ontology-20261112.1-src.tar.gz",
        "images": "world-ontology-20261112.1-amd64-images.tar.gz",
    }
    for name in build_images.package_names("20261112.1", "amd64").values():
        assert "world-02" not in name


def test_the_image_tag_is_the_version_and_architecture():
    assert build_images.image_tag("0.13.0", "amd64") == "v0.13.0-amd64"
    assert build_images.image_tag("1.2.30", "arm64") == "v1.2.30-arm64"


@pytest.mark.parametrize("version", ["0.13", "v0.13.0", "0.13.0rc1", "0.13.0-rc1", "0.13.0 ", "", "0.13.0.1"])
def test_the_image_tag_refuses_anything_but_x_y_z(version):
    with pytest.raises(ValueError, match="VERSION_FORMAT"):
        build_images.image_tag(version, "amd64")


def test_the_version_is_read_from_the_commit_pyproject():
    head = subprocess.run(["git", "-C", str(ROOT), "show", "HEAD:pyproject.toml"], capture_output=True, text=True,
                          check=True).stdout
    assert build_images.read_version(head) == build_images.read_version((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert build_images.VERSION.fullmatch(build_images.read_version(head))
    with pytest.raises(ValueError, match="VERSION_MISSING"):
        build_images.read_version('[project]\nname = "x"\n')


def test_the_new_names_pass_the_check():
    for repository in [*build_images.REPOSITORIES.values(), "tkos/world-ontology-mcp"]:
        build_images.check_image_name(f"{repository}:v0.13.0-amd64", "0.13.0", "amd64", COMMIT)


@pytest.mark.parametrize(("image", "problem"), [
    ("tkos/ontology-runtime:v0.13.0-amd64", "LEGACY_REPOSITORY:tkos/ontology-runtime"),
    ("tkos/ontology-worker:world-02-20261112.1-amd64", "LEGACY_REPOSITORY:tkos/ontology-worker"),
    ("tkos/world-ontology-runtime:world-02-v0.13.0-amd64", "WORLD_02_IN_NAME"),
    ("tkos/world-ontology-runtime:v0.13.0-2195811-amd64", "SHORT_SHA_IN_TAG:2195811"),
    ("tkos/world-ontology-runtime:2195811db8-amd64", "SHORT_SHA_IN_TAG:2195811"),
    ("tkos/world-ontology-runtime:20261112.1-amd64", "TAG:20261112.1-amd64"),     # 11/12–11/16 的发布号标签
    ("tkos/world-ontology-runtime:v0.12.0-amd64", "TAG:v0.12.0-amd64"),
    ("tkos/world-ontology-runtime:v0.13.0-arm64", "TAG:v0.13.0-arm64"),
    ("tkos/world-02-runtime:v0.13.0-amd64", "REPOSITORY:tkos/world-02-runtime"),
    ("tkos/world-ontology-mcp:20261112.1-amd64", "TAG:20261112.1-amd64"),
    ("tkos/world-ontology-mcp:v0.13.0-2195811-amd64", "SHORT_SHA_IN_TAG:2195811"),
    ("tkos/world-ontology-world-mcp:v0.13.0-amd64", "REPOSITORY:tkos/world-ontology-world-mcp"),
])
def test_the_check_refuses_old_names_world_02_short_shas_and_other_tags(image, problem):
    with pytest.raises(ValueError, match="IMAGE_NAME") as refused:
        build_images.check_image_name(image, "0.13.0", "amd64", COMMIT)
    assert problem in str(refused.value)


def test_the_check_needs_the_full_commit():
    with pytest.raises(ValueError, match="COMMIT_NOT_FULL"):
        build_images.check_image_name("tkos/world-ontology-runtime:v0.13.0-amd64", "0.13.0", "amd64", "2195811")


def test_the_manifest_entry_pins_the_version_tag_by_digest():
    entry = build_images.image_entry("tkos/world-ontology-runtime", IMAGE_ID, "amd64", "0.13.0", COMMIT)
    assert entry == {"tag": "tkos/world-ontology-runtime:v0.13.0-amd64", "id": IMAGE_ID,
                     "reference": f"tkos/world-ontology-runtime:v0.13.0-amd64@{IMAGE_ID}", "architecture": "amd64",
                     "version": "0.13.0", "revision": COMMIT}


@pytest.mark.parametrize("image_id", ["sha256:" + "a" * 63, "a" * 64, "sha256:" + "A" * 64, ""])
def test_the_manifest_entry_refuses_a_reference_the_swap_kit_would_not_accept(image_id):
    # 清单的 reference 出包前就按换版套件核 .env 的同一个函数核：主机上会被拒的引用，构建这一步就停
    with pytest.raises(ValueError, match="REFERENCE_FORMAT"):
        build_images.image_entry("tkos/world-ontology-runtime", image_id, "amd64", "0.13.0", COMMIT)


def test_the_build_takes_its_names_from_the_swap_kit():
    assert build_images.NAMES == build_images.image_refs.NEW
    assert build_images.LEGACY_REPOSITORIES == set(build_images.image_refs.LEGACY.values())
    assert build_images.VERSION is build_images.image_refs.VERSION


def built_images() -> dict:
    """两个镜像各构建一次之后的清单项（runtime 的 id 全是 a、worker 的全是 b）。"""
    return {role: build_images.image_entry(repository, "sha256:" + digit * 64, "amd64", "0.13.0", COMMIT)
            for (role, repository), digit in zip(build_images.REPOSITORIES.items(), "ab")}


def test_world_mcp_is_a_second_name_for_the_runtime_image():
    built = built_images()
    images = build_images.with_aliases(built, "amd64", "0.13.0", COMMIT)
    assert set(images) == {"runtime", "worker", "mcp"}
    assert {role: images[role] for role in built} == built
    runtime_id = "sha256:" + "a" * 64
    assert images["mcp"] == {"tag": "tkos/world-ontology-mcp:v0.13.0-amd64", "id": runtime_id,
                             "reference": f"tkos/world-ontology-mcp:v0.13.0-amd64@{runtime_id}",
                             "architecture": "amd64", "version": "0.13.0", "revision": COMMIT}


def test_the_swap_kit_accepts_what_the_build_writes(tmp_path):
    # 构建清单写出来的样子，换版套件的 image_refs.py new 直接给出同一个引用（h6 写进 .env 的就是它）
    images = build_images.with_aliases(built_images(), "amd64", "0.13.0", COMMIT)
    manifest = tmp_path / "build-manifest.json"
    manifest.write_text(json.dumps({"schema_version": "tkos.world-ontology-build/3", "release": "20261120.1",
                                    "commit": COMMIT, "tag": build_images.release_tag("20261120.1", "amd64"),
                                    "architecture": "amd64", "version": "0.13.0", "images": images}), encoding="utf-8")
    for role in ("runtime", "worker", "mcp"):
        assert image_refs.reference(str(manifest), "20261120.1", role, allow_legacy=False) == images[role]["reference"]
        assert image_refs.reference(str(manifest), "20261120.1", role, allow_legacy=True) == images[role]["reference"]


@pytest.mark.parametrize("taken", ["runtime", "worker", "mcp"])
def test_the_build_refuses_a_name_already_on_this_machine_before_building(tmp_path, taken):
    # 标签不重新指向：三个名字（含 world-mcp 那个）本机已有任何一个，都在构建之前就停
    head = subprocess.run(["git", "-C", str(ROOT), "show", "HEAD:pyproject.toml"], capture_output=True, text=True,
                          check=True).stdout
    image = f"tkos/world-ontology-{taken}:v{build_images.read_version(head)}-amd64"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text('#!/bin/sh\n[ "$1 $2 $3" = "image inspect $TAKEN" ] && exit 0\n'
                                    'echo "$*" >> "$CALLS"\nexit 1\n', encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    calls = tmp_path / "docker-calls"
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "TAKEN": image, "CALLS": str(calls)}
    done = subprocess.run([sys.executable, str(ROOT / "deploy/world-02/build_images.py"), "--commit", "HEAD",
                           "--release", "20261120.1", "--arch", "amd64", "--output-dir", str(tmp_path / "out")],
                          capture_output=True, text=True, check=False, env=env)
    assert done.returncode != 0 and f"TAG_ALREADY_EXISTS:{image}" in done.stderr, done.stderr[-2000:]
    assert not (tmp_path / "out").exists()
    assert "build" not in (calls.read_text(encoding="utf-8") if calls.exists() else "")


def test_the_offline_bundle_builds_the_same_repositories():
    assert {repository for _, repository in prepare_images.RUNTIME_COMPONENTS.values()} == \
        set(build_images.REPOSITORIES.values())
    env = (ROOT / "deploy/offline-release/.env.example").read_text(encoding="utf-8")
    assert "RUNTIME_API_IMAGE=tkos/world-ontology-runtime:__RELEASE__-__ARCH__\n" in env
    assert "RUNTIME_WORKER_IMAGE=tkos/world-ontology-worker:__RELEASE__-__ARCH__\n" in env


# ---- 内部构建号（A18）：build_images.py 把发布号写进两个镜像的 TKOS_WORLD_BUILD，whoami 报出；离线包不写 ----------------

def test_the_dockerfile_writes_the_world_build_arg_into_both_images():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    base = dockerfile.split(" AS runtime-base\n", 1)[1].split("\nFROM ", 1)[0]  # worker 与 runtime 都从这一段来
    assert "ARG WORLD_BUILD=\nENV TKOS_WORLD_BUILD=${WORLD_BUILD}\n" in base


def test_the_build_writes_the_release_into_both_images_as_the_world_build(tmp_path, monkeypatch):
    # 假 docker 照上面那两行 Dockerfile 造镜像；第三方 wheel 要联网下载，这里不备 wheelhouse
    state = fake_docker(tmp_path, monkeypatch, "amd64")
    monkeypatch.setattr(build_images, "wheelhouse", lambda *args: None)
    monkeypatch.setattr(sys, "argv", ["build_images.py", "--commit", "HEAD", "--release", "20261120.1", "--arch", "amd64",
                                      "--output-dir", str(tmp_path / "out")])
    build_images.main()
    manifest = json.loads(next((tmp_path / "out").glob("*/build-manifest.json")).read_text(encoding="utf-8"))
    env = json.loads(state.read_text(encoding="utf-8"))["env"]
    assert {role: env[image["id"]] for role, image in manifest["images"].items()} == {
        role: ["TKOS_WORLD_BUILD=20261120.1"] for role in ("runtime", "worker", "mcp")}


def test_the_offline_images_carry_no_world_build(tmp_path, monkeypatch):
    # 离线包（vX.Y.Z）没有内部构建号：镜像里是空的，whoami 报 null
    path, _ = prepared_image_set(tmp_path, monkeypatch, "amd64")
    images = json.loads(path.read_text(encoding="utf-8"))["images"]
    env = json.loads(Path(os.environ["FAKE_STATE"]).read_text(encoding="utf-8"))["env"]
    assert {component: env[image["id"]] for component, image in images.items()} == {
        component: ["TKOS_WORLD_BUILD="] for component in ("runtime_api", "runtime_worker")}


@pytest.mark.parametrize(("env", "build"), [
    (["PATH=/usr/bin", "TKOS_WORLD_BUILD=20261113.1"], "20261113.1"),
    (["TKOS_WORLD_BUILD="], ""),
    (["PATH=/usr/bin", "TKOS_WORLD_BUILD_X=1"], None),
    (None, None),
])
def test_the_build_check_reads_the_env_of_the_built_image(env, build):
    assert build_images.world_build({"Config": {"Env": env}}) == build
