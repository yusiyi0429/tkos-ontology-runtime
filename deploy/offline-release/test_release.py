from __future__ import annotations

import importlib.util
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


def test_vendor_plan_has_every_component_and_platform() -> None:
    plan = json.loads((RELEASE / "images.json").read_text())
    assert set(plan["components"]) == {"postgres_pgvector", "minio_server", "minio_client"}
    for component in plan["components"].values():
        assert set(component["platforms"]) == {"amd64", "arm64"}
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", component["index_digest"])
        assert all(re.fullmatch(r"sha256:[0-9a-f]{64}", value)
                   for value in component["platforms"].values())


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


def test_compose_uses_exactly_the_five_release_images() -> None:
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
    assert service["image"] == "${RUNTIME_API_IMAGE}" and service["profiles"] == ["remote-mcp"]
    assert service["command"] == ["tkos-world-mcp-remote"]
    assert not any("DATABASE" in key or "OBJECT_STORE" in key for key in service["environment"])  # 不连库、不碰证据
    assert service["networks"] == ["egress"] and service["read_only"] is True
    assert compose["services"]["runtime-api"]["environment"]["TKOS_WORLD_PUBLIC_URL"] == "${TKOS_WORLD_PUBLIC_URL:-}"
    start = (RELEASE / "start-offline.sh").read_text()
    assert 'if [[ -n "${public_url}" ]]; then\n  "${compose[@]}" up -d --no-build --pull never --wait world-mcp' in start
    assert "TKOS_WORLD_PUBLIC_URL=\n" in (RELEASE / ".env.example").read_text()
    assert '"tkos-memory-service[s3,mcp,tracing]==$VERSION"' in (RELEASE.parents[1] / "Dockerfile").read_text()
