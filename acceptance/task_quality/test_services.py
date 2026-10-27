"""Explicit, isolated integration of Runtime, Chat, Tianshu and the personal CLI."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit, urlunsplit

import httpx
import pytest

from memory_service_runtime.governed import control
from tests.test_task_writeback_db import world, seeded_world, _run

pytestmark = [pytest.mark.db, pytest.mark.owner]


@pytest.fixture(scope="session", autouse=True)
def require_isolated_stack():
    for variable in ("DATABASE_URL", "APP_DATABASE_URL", "TEST_ADMIN_DATABASE_URL"):
        parsed = urlsplit(os.environ.get(variable, ""))
        if (parsed.hostname not in {"localhost", "127.0.0.1"} or parsed.port != 55212
                or parsed.path != "/tkos_runtime_acceptance" or not (parsed.username or "").startswith("tkos_acceptance_")):
            pytest.fail("Task quality acceptance requires the isolated Runtime stack on port 55212 before provisioning.", pytrace=False)


def test_three_services_and_personal_client(world, tmp_path):
    chat = Path(os.environ["TASK_QUALITY_CHAT_CHECKOUT"]).resolve()
    tianshu = Path(os.environ["TASK_QUALITY_TIANSHU_CHECKOUT"]).resolve()
    admin = urlsplit(os.environ["TEST_ADMIN_DATABASE_URL"])
    assert admin.hostname in {"localhost", "127.0.0.1"} and admin.port == 55212
    w = world.w
    task = w.act("owner", "world_create_object", params={
        "domain_id": world.ids["domains"]["eo"], "object_type": "Task",
        "payload": {"title": "Synthetic quality integration Task", "parent_ref": w.ref(world.made["M_prog"]), "blocks": {}},
    })["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    token_file = tmp_path / "reader.token"
    _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["ic"],
         label="Synthetic Chat reader", expires_in_days=1, token_file=str(token_file), read_only=True)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        env = {key: value for key, value in os.environ.items() if key not in {"MIGRATION_DATABASE_URL", "TEST_ADMIN_DATABASE_URL"}}
        env["DATABASE_URL"] = os.environ["APP_DATABASE_URL"]
        with subprocess.Popen([sys.executable, "-m", "uvicorn", "memory_service_app.main:app", "--fd", str(listener.fileno()),
                               "--log-level", "error"], env=env, pass_fds=(listener.fileno(),),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
            try:
                human = w.clients["ic"].headers["Authorization"].removeprefix("Bearer ")
                with httpx.Client(base_url=base, headers={"Authorization": f"Bearer {human}"}, timeout=0.3) as http:
                    for _ in range(60):
                        try:
                            if http.get("/v1/whoami").status_code == 200:
                                break
                        except httpx.RequestError:
                            pass
                        time.sleep(0.05)
                    else:
                        pytest.fail("Synthetic Runtime did not become ready")
                config = tmp_path / "integration.json"
                config.write_text(json.dumps({"worldUrl": base, "readerToken": token_file.read_text().strip(),
                                             "humanToken": human, "taskId": task, "scopeId": world.ids["scope_id"], "python": sys.executable,
                                             "chatCheckout": str(chat)}))
                config.chmod(0o600)
                env["TEST_PG_URL"] = urlunsplit(admin._replace(path="/postgres"))
                env["LANGSMITH_TRACING"] = "false"
                result = subprocess.run(["pnpm", "--filter", "@warmap/api", "exec", "tsx", "acceptance/task-quality.ts", str(config)],
                                        cwd=tianshu, env=env, text=True, capture_output=True, timeout=120)
                assert result.returncode == 0, result.stdout + result.stderr
                assert "TASK_QUALITY_INTEGRATION_OK" in result.stdout
            finally:
                process.terminate()
                process.wait(timeout=10)
