from __future__ import annotations

import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import tarfile

import pytest


RELEASE = Path(__file__).resolve().parent


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, RELEASE / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_release_plan_has_only_the_release_number() -> None:
    # 2026-11-12 起离线包不带 PostgreSQL、MinIO、mc 镜像，images.json 只剩发布号（PG 客户端的固定 digest 在 Dockerfile）
    plan = json.loads((RELEASE / "images.json").read_text())
    assert set(plan) == {"schema_version", "release"}
    assert re.fullmatch(r"v\d+\.\d+\.\d+", plan["release"])


def test_dependency_lock_is_exported_from_the_frozen_project_lock() -> None:
    lock = (RELEASE.parents[1] / "requirements.lock").read_text()
    assert "--hash=sha256:" in lock
    assert not any(line.startswith("tkos-memory-service==") for line in lock.splitlines())


def test_database_privilege_classes_keep_control_plane_read_only() -> None:
    admin = load("db_admin")
    assert admin.expected_privileges("gov_method_agent_bindings") == {"SELECT"}
    assert admin.expected_privileges("gov_method_state") == {"SELECT", "INSERT", "UPDATE"}
    assert admin.expected_privileges("gov_method_reviews") == {"SELECT", "INSERT"}
    assert admin.expected_privileges("runtime_tasks") == {"SELECT", "INSERT", "UPDATE"}
    assert admin.expected_privileges("entities") == {"SELECT", "INSERT", "UPDATE", "DELETE"}


def test_bundle_rejects_parent_and_link_members() -> None:
    verifier = load("verify_bundle")
    with pytest.raises(RuntimeError, match="UNSAFE_ARCHIVE_MEMBER"):
        verifier.validate_member(tarfile.TarInfo("../outside"))
    link = tarfile.TarInfo("safe/link")
    link.type = tarfile.SYMTYPE
    with pytest.raises(RuntimeError, match="UNSAFE_ARCHIVE_MEMBER"):
        verifier.validate_member(link)


def test_self_hosted_compose_still_uses_its_five_images() -> None:
    # 自带库的 compose.yaml 不再进离线包，留给旧实例和验收；它自己的五个镜像变量不变
    compose = (RELEASE / "compose.yaml").read_text()
    env = (RELEASE / ".env.example").read_text()
    keys = {
        "RUNTIME_API_IMAGE", "RUNTIME_WORKER_IMAGE", "POSTGRES_IMAGE",
        "MINIO_IMAGE", "MINIO_MC_IMAGE",
    }
    assert {line.split("=", 1)[0] for line in env.splitlines() if line and not line.startswith("#")} >= keys
    assert all(f"${{{key}}}" in compose for key in keys)
    assert "clark" not in compose.lower()


def test_snapshot_bucket_initialization_sets_default_retention() -> None:
    import yaml
    compose = yaml.safe_load((RELEASE / "compose.yaml").read_text())
    init = compose["services"]["minio-init"]
    assert init["environment"]["MINIO_RETENTION_DAYS"] == "${MINIO_RETENTION_DAYS:-30}"
    command = init["command"][0]
    assert 'mc retention set --default GOVERNANCE "$${MINIO_RETENTION_DAYS}d" "local/$$MINIO_SNAPSHOT_BUCKET"' in command
    assert command.index("--with-lock") < command.index("mc retention set")
    assert "MINIO_RETENTION_DAYS=30" in (RELEASE / ".env.example").read_text()


def test_remote_mcp_runs_from_the_api_image_only_when_a_public_url_is_given() -> None:
    import yaml

    compose = yaml.safe_load((RELEASE / "compose.yaml").read_text())
    service = compose["services"]["world-mcp"]
    assert service["image"] == "${WORLD_MCP_IMAGE:-${RUNTIME_API_IMAGE}}" and service["profiles"] == ["remote-mcp"]
    assert service["command"] == ["tkos-world-mcp-remote"]
    assert not any("DATABASE" in key or "OBJECT_STORE" in key for key in service["environment"])  # 不连库、不碰证据
    assert service["networks"] == ["egress"] and service["read_only"] is True
    assert compose["services"]["runtime-api"]["environment"]["TKOS_WORLD_PUBLIC_URL"] == "${TKOS_WORLD_PUBLIC_URL:-}"
    start = (RELEASE / "start-offline.sh").read_text()
    assert 'if [[ -n "${public_url}" ]]; then\n  "${compose[@]}" up -d --no-build --pull never --wait world-mcp' in start
    assert "TKOS_WORLD_PUBLIC_URL=\n" in (RELEASE / ".env.example").read_text()
    assert '"tkos-memory-service[s3,mcp,tracing]==$VERSION"' in (RELEASE.parents[1] / "Dockerfile").read_text()


# ---- verify_bundle：world-mcp 的名字是 API 镜像的别名，包里恰好有组件的标签加别名（docker 29 的 docker save 把同一个
# 镜像的两个名字放在 manifest.json 的同一项 RepoTags 里，本机实测） ----------------------------------------------------

RUNTIME_TAG = "tkos/world-ontology-runtime:v0.12.2-arm64"
WORKER_TAG = "tkos/world-ontology-worker:v0.12.2-arm64"
MCP_TAG = "tkos/world-ontology-mcp:v0.12.2-arm64"


def tar_gz(path: Path, files: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))


def synthetic_bundle(root: Path, aliases: list[str], archive_tags: list[list[str]]) -> Path:
    """只有校验要读的文件：部署文件一份、源码包、docker save 的样子（manifest.json 与 config）、包清单与 SHA256SUMS。"""
    (root / "deploy" / "offline-release").mkdir(parents=True)
    (root / "deploy" / "offline-release" / "external.env.example").write_text("TARGET_ARCH=arm64\n", encoding="utf-8")
    tar_gz(root / "runtime-source.tar.gz", {"README.md": b"synthetic\n"})
    config = json.dumps({"os": "linux", "architecture": "arm64"}).encode()
    tar_gz(root / "images.tar.gz", {
        "manifest.json": json.dumps([{"Config": f"blobs/c{i}", "RepoTags": tags, "Layers": []}
                                     for i, tags in enumerate(archive_tags)]).encode(),
        **{f"blobs/c{i}": config for i in range(len(archive_tags))}})
    components = {"runtime_api": {"tag": RUNTIME_TAG, "aliases": aliases, "id": "sha256:" + "a" * 64},
                  "runtime_worker": {"tag": WORKER_TAG, "aliases": [], "id": "sha256:" + "b" * 64}}
    payload = sorted(p for p in root.rglob("*") if p.is_file())
    manifest = {"schema_version": "tkos.offline-bundle/2", "release": "v0.12.2", "source_ref": "1" * 40,
                "os": "linux", "architecture": "arm64", "component_count": 2, "components": components,
                "files": {str(p.relative_to(root)): {"bytes": p.stat().st_size,
                                                     "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                          for p in payload},
                "contains_clark": False, "contains_secrets": False, "contains_database_dump": False}
    (root / "bundle-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    summed = sorted(p for p in root.rglob("*") if p.is_file())
    (root / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(root)}\n"
                                             for p in summed), encoding="utf-8")
    return root


def test_the_bundle_verifier_accepts_the_world_mcp_name_on_the_api_image(tmp_path) -> None:
    verifier = load("verify_bundle")
    root = synthetic_bundle(tmp_path / "b", [MCP_TAG], [[RUNTIME_TAG, MCP_TAG], [WORKER_TAG]])
    result = verifier.verify(root, load=False)
    assert result["ok"] is True and result["components"] == ["runtime_api", "runtime_worker"]


@pytest.mark.parametrize(("aliases", "archive_tags"), [
    ([], [[RUNTIME_TAG, MCP_TAG], [WORKER_TAG]]),         # 包里多一个清单没记的名字
    ([MCP_TAG], [[RUNTIME_TAG], [WORKER_TAG]]),           # 清单记了、包里没有
], ids=["unlisted-name", "missing-name"])
def test_the_bundle_verifier_refuses_names_that_do_not_match(tmp_path, aliases, archive_tags) -> None:
    verifier = load("verify_bundle")
    root = synthetic_bundle(tmp_path / "b", aliases, archive_tags)
    with pytest.raises(RuntimeError, match="DOCKER_ARCHIVE_IMAGE_SET_MISMATCH"):
        verifier.verify(root, load=False)


def test_the_bundle_verifier_refuses_components_without_their_aliases(tmp_path) -> None:
    verifier = load("verify_bundle")
    root = synthetic_bundle(tmp_path / "b", [MCP_TAG], [[RUNTIME_TAG, MCP_TAG], [WORKER_TAG]])
    manifest = json.loads((root / "bundle-manifest.json").read_text(encoding="utf-8"))
    del manifest["components"]["runtime_worker"]["aliases"]
    (root / "bundle-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(RuntimeError, match="BUNDLE_COMPONENTS_MISMATCH"):
        verifier.verify(root, load=False)
