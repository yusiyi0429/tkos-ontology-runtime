"""Managed desktop host -> real Source HTTP and isolated app-role PostgreSQL.

Only a synthetic credential and explicit test extractor enter the Node process's
stdin. No installed client credential, OS secret store or real material is used.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_capture_sources_db import capture_runtime, _selected_capture, _imports  # noqa: F401


pytestmark = [pytest.mark.db, pytest.mark.owner]
ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "packages/world-capture-host/tests/runtime-driver.mjs"


def _host(runtime, api, source, item, directory, **changes):
    node = shutil.which("node")
    if node is None:
        pytest.fail("Node 22.13+ is required for the managed host integration.", pytrace=False)
    body = {"origin": runtime.url, "token": api.headers["authorization"].removeprefix("Bearer "),
            "root": source["root"], "selection_id": source["selection_id"], "item": item,
            "directory": str(directory), **changes}
    environment = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG") if key in os.environ}
    result = subprocess.run([node, "--stack-trace-limit=2", str(DRIVER)], input=json.dumps(body),
                            text=True, capture_output=True, timeout=45, cwd=ROOT, env=environment)
    if result.returncode not in {0, 74}:
        pytest.fail("The isolated host failed; source contents and credentials are not printed.", pytrace=False)
    return result.returncode, json.loads(result.stdout) if result.stdout else None


def test_host_recovers_a_real_committed_import_after_process_exit_without_duplicate_business_effects(world, capture_runtime, tmp_path):
    api, task, source, item, path = _selected_capture(world, tmp_path)
    directory = tmp_path / "component-private"
    code, _ = _host(capture_runtime, api, source, item, directory, fault="exit_after_source_commit")
    assert code == 74
    first = _imports(api, source)
    assert len(first) == 1 and first[0]["status"] == "completed"
    code, recovered = _host(capture_runtime, api, source, item, directory, resume=True)
    assert code == 0 and recovered["status"] == "accepted" and recovered["observed_at"]
    replay = _imports(api, source)
    assert len(replay) == 1 and replay[0]["import_id"] == first[0]["import_id"]
    assert replay[0]["result"]["receipt"]["receipt_id"] == first[0]["result"]["receipt"]["receipt_id"]
    proof = api.get(f"/v1/world-app/sources/imports/{first[0]['import_id']}/result").json()
    assert proof["task_verification"]["readback"] == "verified"
    assert proof["task_verification"]["recorded"] is True
    for file in directory.iterdir():
        text = file.read_text()
        assert api.headers["authorization"].removeprefix("Bearer ") not in text
        assert "RAW_SYNTHETIC_TOOL_OUTPUT_KEEP_LOCAL" not in text
    assert path.exists()


def test_host_requires_the_semantic_connection_and_current_source_authorization_before_capture(world, capture_runtime, tmp_path):
    api, task, source, item, _ = _selected_capture(world, tmp_path)
    directory = tmp_path / "component-private"
    code, disconnected = _host(capture_runtime, api, source, item, directory, semantic=False)
    assert code == 0 and disconnected["status"] == "semantic_not_connected" and disconnected["enabled"] is False
    assert _imports(api, source) == []
    assert sorted(file.name for file in directory.iterdir()) == ["settings.json"]
    revoked = api.post(f"/v1/world-app/sources/{source['selection_id']}/revoke", json={"expected_version": 1})
    assert revoked.status_code == 200
    code, stopped = _host(capture_runtime, api, source, item, directory, resume=True)
    assert code == 0 and stopped["status"] == "permission_denied" and stopped["enabled"] is False
    assert _imports(api, source) == []
    assert sorted(file.name for file in directory.iterdir()) == ["settings.json"]
