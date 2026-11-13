"""world image tags carry a release number (build date + same-day sequence), never a commit id or world-02.

2026-11-12 起（本人定）仓库名是 tkos/world-ontology-runtime、tkos/world-ontology-worker，标签 <发布号>-<架构>，
包名带 world-ontology；旧名 tkos/ontology-*:world-02-* 只作主机上的回滚引用，新构建不许再产出。
"""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("world_02_build_images", ROOT / "deploy/world-02/build_images.py")
build_images = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_images)
_offline = importlib.util.spec_from_file_location("offline_prepare_images", ROOT / "deploy/offline-release/prepare_images.py")
prepare_images = importlib.util.module_from_spec(_offline)
_offline.loader.exec_module(prepare_images)

COMMIT = "2195811db8b6db728ec42349f7892f2ec8969fa0"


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


def test_the_new_names_pass_the_check():
    for repository in build_images.REPOSITORIES.values():
        build_images.check_image_name(f"{repository}:20261112.1-amd64", "20261112.1", "amd64", COMMIT)


@pytest.mark.parametrize(("image", "problem"), [
    ("tkos/ontology-runtime:20261112.1-amd64", "LEGACY_REPOSITORY:tkos/ontology-runtime"),
    ("tkos/ontology-worker:world-02-20261112.1-amd64", "LEGACY_REPOSITORY:tkos/ontology-worker"),
    ("tkos/world-ontology-runtime:world-02-20261112.1-amd64", "WORLD_02_IN_NAME"),
    ("tkos/world-ontology-runtime:20261112.1-2195811-amd64", "SHORT_SHA_IN_TAG:2195811"),
    ("tkos/world-ontology-runtime:2195811db8-amd64", "SHORT_SHA_IN_TAG:2195811"),
    ("tkos/world-ontology-runtime:20261112.2-amd64", "TAG:20261112.2-amd64"),
    ("tkos/world-02-runtime:20261112.1-amd64", "REPOSITORY:tkos/world-02-runtime"),
])
def test_the_check_refuses_old_names_world_02_and_short_shas(image, problem):
    with pytest.raises(ValueError, match="IMAGE_NAME") as refused:
        build_images.check_image_name(image, "20261112.1", "amd64", COMMIT)
    assert problem in str(refused.value)


def test_the_check_needs_the_full_commit():
    with pytest.raises(ValueError, match="COMMIT_NOT_FULL"):
        build_images.check_image_name("tkos/world-ontology-runtime:20261112.1-amd64", "20261112.1", "amd64", "2195811")


def test_the_offline_bundle_builds_the_same_repositories():
    assert {repository for _, repository in prepare_images.RUNTIME_COMPONENTS.values()} == \
        set(build_images.REPOSITORIES.values())
    env = (ROOT / "deploy/offline-release/.env.example").read_text(encoding="utf-8")
    assert "RUNTIME_API_IMAGE=tkos/world-ontology-runtime:__RELEASE__-__ARCH__\n" in env
    assert "RUNTIME_WORKER_IMAGE=tkos/world-ontology-worker:__RELEASE__-__ARCH__\n" in env


# ---- 内部构建号（A18）：build_images.py 把发布号写进两个镜像的 TKOS_WORLD_BUILD，whoami 报出；离线包不写 ----------------

def test_the_release_goes_into_both_images_as_the_world_build():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    base = dockerfile.split(" AS runtime-base\n", 1)[1].split("\nFROM ", 1)[0]  # worker 与 runtime 都从这一段来
    assert "ARG WORLD_BUILD=\nENV TKOS_WORLD_BUILD=${WORLD_BUILD}\n" in base
    assert '"--build-arg", f"WORLD_BUILD={args.release}"' in (ROOT / "deploy/world-02/build_images.py").read_text(encoding="utf-8")
    # 离线包（vX.Y.Z）没有内部构建号：不传，镜像里是空的，whoami 报 null
    assert "WORLD_BUILD" not in (ROOT / "deploy/offline-release/prepare_images.py").read_text(encoding="utf-8")


@pytest.mark.parametrize(("env", "build"), [
    (["PATH=/usr/bin", "TKOS_WORLD_BUILD=20261113.1"], "20261113.1"),
    (["TKOS_WORLD_BUILD="], ""),
    (["PATH=/usr/bin", "TKOS_WORLD_BUILD_X=1"], None),
    (None, None),
])
def test_the_build_check_reads_the_env_of_the_built_image(env, build):
    assert build_images.world_build({"Config": {"Env": env}}) == build
