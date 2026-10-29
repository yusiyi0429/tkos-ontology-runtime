"""Managed desktop host -> the Runtime's real OAuth (register, /authorize, login page, /token) and /v1/whoami.

The Node driver registers its own public client, logs in on the actual login page with a synthetic account and keeps
the issued token in process memory (a test store, not the OS store). Only statuses and identifiers cross stdout.
"""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")
import uvicorn  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.routing import Mount  # noqa: E402

from memory_service_runtime.governed import control  # noqa: E402
from memory_service_runtime.governed.oauth_routes import routes  # noqa: E402
from tests.test_login_accounts import PASSWORD, _api, _oauth, _register, _run, _setup_and_log_in, seeded  # noqa: E402,F401

pytestmark = [pytest.mark.db, pytest.mark.owner]
ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "packages/world-capture-host/tests/login-driver.mjs"


@pytest.fixture
def login_runtime(seeded):
    from memory_service_app.main import app

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    public = f"http://127.0.0.1:{listener.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(Starlette(routes=[*routes(public), Mount("/", app=app)]), lifespan="off",
                                           access_log=False, log_config=None, log_level="critical", loop="asyncio", http="h11"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    try:
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started, "The isolated Runtime HTTP server did not start."
        yield SimpleNamespace(url=public)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()


def _component_credentials(seeded, device_id):
    rows = _run(control.list_credentials, scope_id=seeded["scope_id"], principal_id=None)["credentials"]
    return [row for row in rows if row["issued_to"] == f"world-local-capture/{device_id}"]


def test_component_login_issues_its_own_credential_and_stops_after_admin_revocation(seeded, login_runtime, tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.fail("Node 22.13+ is required for the managed host login.", pytrace=False)
    # The person sets a password through another client first; that client's credential must survive the component login.
    other = _oauth()
    _, issued = _setup_and_log_in(seeded, tmp_path, other, _register(other))
    assert issued.status_code == 200
    other_token = issued.json()["access_token"]
    environment = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG") if key in os.environ}
    driver = subprocess.Popen([node, "--stack-trace-limit=2", str(DRIVER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, cwd=ROOT, env=environment)
    try:
        driver.stdin.write(json.dumps({"origin": login_runtime.url, "email": seeded["email"], "password": PASSWORD,
                                       "directory": str(tmp_path / "component-private")}) + "\n")
        driver.stdin.flush()
        first = json.loads(driver.stdout.readline())
        assert first["account"] == "connected", first
        assert first["host"] == "source_required"
        assert first["principal_id"] == seeded["actors"]["ceo"]["principal_id"]
        assert first["scope_id"] == seeded["scope_id"]
        assert first["stored"] == 1
        mine = _component_credentials(seeded, first["device_id"])
        assert len(mine) == 1 and mine[0]["label"] == "remote-mcp" and mine[0]["revoked_at"] is None
        assert first["issued_to"] == f"world-local-capture/{first['device_id']}"
        api = _api()
        assert api.get("/v1/whoami", headers={"Authorization": f"Bearer {other_token}"}).status_code == 200

        _run(control.revoke_credential, scope_id=seeded["scope_id"], credential_id=mine[0]["credential_id"])
        driver.stdin.write("check\n")
        driver.stdin.flush()
        second = json.loads(driver.stdout.readline())
        assert second == {"account": "login_required", "host": "login_required", "stored": 0}
        assert api.get("/v1/whoami", headers={"Authorization": f"Bearer {other_token}"}).status_code == 200
        driver.stdin.close()
        assert driver.wait(timeout=30) == 0
    finally:
        if driver.poll() is None:
            driver.kill()
    for file in (tmp_path / "component-private").iterdir():
        assert other_token not in file.read_text()
