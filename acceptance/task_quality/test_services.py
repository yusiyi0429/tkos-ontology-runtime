"""Isolated real Runtime, Chat, Tianshu and personal CLI/plugin transports."""
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit, urlunsplit

import httpx
import pytest

from memory_service_runtime.governed import control
from tests.test_task_writeback_db import world, seeded_world, _run  # noqa: F401

pytestmark = [pytest.mark.db, pytest.mark.owner]


@pytest.fixture(scope="session", autouse=True)
def require_isolated_stack():
    root = Path(os.environ.get("TASK_QUALITY_STACK_ROOT", Path(__file__).resolve().parents[2])).resolve()
    spec = importlib.util.spec_from_file_location("quality_acceptance_infra", root / "acceptance/runtime/infra.py")
    infra = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(infra)
    configured = infra.load_environment()
    admin = infra.test_admin_url()
    expected = {"DATABASE_URL": configured["MIGRATION_DATABASE_URL"], "APP_DATABASE_URL": configured["APP_DATABASE_URL"],
                "TEST_ADMIN_DATABASE_URL": admin}
    for name, value in expected.items():
        actual, allowed = urlsplit(os.environ.get(name, "")), urlsplit(value)
        role = "tkos_acceptance_" + {"DATABASE_URL": "owner", "APP_DATABASE_URL": "app", "TEST_ADMIN_DATABASE_URL": "admin"}[name]
        if (actual != allowed or actual.hostname not in {"localhost", "127.0.0.1"} or actual.port in {None, 54350, 54351}
                or actual.path != "/tkos_runtime_acceptance" or actual.username != role):
            pytest.fail("Task quality acceptance requires this configured isolated Runtime stack and distinct roles.", pytrace=False)
    return configured, admin


@contextmanager
def service(environment, *, application=False):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        env = {**environment}
        if application:
            env["TKOS_WORLD_PUBLIC_URL"] = base
            code = ("import os,sys,uvicorn;from pathlib import Path;from tkos_world_mcp.remote import create_app;"
                    "uvicorn.run(create_app(os.environ['TKOS_WORLD_API_URL'],os.environ['TKOS_WORLD_PUBLIC_URL'],"
                    "Path(os.environ['TKOS_WORLD_MCP_LOG_DIR']),'tkos.world/0.3'),fd=int(sys.argv[1]),log_level='error')")
            args = [sys.executable, "-c", code, str(listener.fileno())]
        else:
            args = [sys.executable, "-m", "uvicorn", "memory_service_app.main:app", "--fd", str(listener.fileno()), "--log-level", "error"]
        with subprocess.Popen(args, env=env, pass_fds=(listener.fileno(),), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
            try:
                for _ in range(100):
                    if process.poll() is not None:
                        pytest.fail("Synthetic service stopped before readiness.", pytrace=False)
                    try:
                        status = httpx.get(base + ("/app/mcp" if application else "/v1/whoami"), timeout=0.3).status_code
                        if status == 401:
                            break
                    except httpx.RequestError:
                        pass
                    time.sleep(0.05)
                else:
                    pytest.fail("Synthetic service did not become ready.", pytrace=False)
                yield base
            finally:
                process.terminate()
                process.wait(timeout=10)


@pytest.mark.parametrize("client", ["cli", "plugin_direct", "plugin_source"])
def test_three_services_and_personal_client(world, tmp_path, require_isolated_stack, client):
    configured, admin_url = require_isolated_stack
    chat = Path(os.environ["TASK_QUALITY_CHAT_CHECKOUT"]).resolve()
    tianshu = Path(os.environ["TASK_QUALITY_TIANSHU_CHECKOUT"]).resolve()
    w = world.w
    task = w.create("owner", "Task", "eo", {"title": "Synthetic quality integration Task", "parent_ref": w.ref(world.made["M_prog"]),
        "blocks": {"definition": {"components": [{"id": "retained-criterion", "type": "acceptance_criterion",
            "text": "Keep the original acceptance statement.", "artifacts": ["https://example.invalid/retained-criterion"]}]},
            "plan": {"components": [{"id": "retained-activity", "type": "plan_item", "text": "Keep the activity.",
                                     "attributes": {"start_date": "2026-10-01", "finish_date": "2026-10-31"}}]}}})["object_id"]
    w.act("owner", "world_assign", task, {"principal_id": world.pid["ic"]})
    w.act("ic", "world_confirm_task_plan", task)
    event = w.act("ic", "world_record_event", params={"category": "other", "subject_refs": [w.ref(task)],
        "occurred_at": "2026-10-01T01:00:00Z", "content": {"text": "Synthetic retained evidence."}})["event_id"]
    w.act("ic", "world_refresh_state", params={"payload": {"subject_ref": w.ref(task), "as_of": "2026-10-01T01:00:00Z",
        "title": "Synthetic retained state", "payload_type": "execution_state", "source_event_refs": [f"event:{event}"],
        "blocks": {"blockers": {"text": "Keep the known blocker."}, "materials": {"artifacts": ["https://example.invalid/retained-material"]}}}})
    token_file = tmp_path / "reader.token"
    _run(control.issue_credential, scope_id=world.ids["scope_id"], principal_id=world.pid["owner"],
         label="Synthetic independent Chat reader", expires_in_days=1, token_file=str(token_file), read_only=True)
    env = {key: value for key, value in os.environ.items() if key in {"PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "SHELL", "PYTHONPATH"}}
    env.update({key: str(value) for key, value in configured.items() if key not in {"MIGRATION_DATABASE_URL"}})
    env.update(DATABASE_URL=configured["APP_DATABASE_URL"], LANGSMITH_TRACING="false")
    env["TEST_PG_URL"] = urlunsplit(urlsplit(admin_url)._replace(path="/postgres"))
    env["TKOS_WORLD_MCP_LOG_DIR"] = str(tmp_path / "mcp-logs")
    with service(env) as base:
        env["TKOS_WORLD_API_URL"] = base
        with service(env, application=True) as mcp:
            config = tmp_path / "integration.json"
            config.write_text(json.dumps({"worldUrl": base, "worldMcpUrl": mcp + "/app/mcp", "readerToken": token_file.read_text().strip(),
                "humanToken": w.clients["ic"].headers["Authorization"].removeprefix("Bearer "),
                "taskId": task, "scopeId": world.ids["scope_id"], "python": sys.executable, "chatCheckout": str(chat),
                "isolatedPort": str(urlsplit(admin_url).port), "mode": client}))
            config.chmod(0o600)
            runner = "task-quality.ts" if client == "cli" else "world-plugin.ts"
            result = subprocess.run(["pnpm", "--filter", "@warmap/api", "exec", "tsx", "acceptance/" + runner, str(config)],
                cwd=tianshu, env=env, text=True, capture_output=True, timeout=120)
            if result.returncode:
                locations = re.findall(r"acceptance/(?:world-plugin|task-quality)\.ts:(\d+):\d+", result.stderr)
                pytest.fail("Synthetic integration failed at client lines " + ",".join(locations)
                            + "; captured client output is private.", pytrace=False)
            assert ("TASK_QUALITY_INTEGRATION_OK" if client == "cli" else "WORLD_PLUGIN_ENGINEERING_OK") in result.stdout
