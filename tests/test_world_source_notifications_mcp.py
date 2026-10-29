"""MCP forwarding reaches actual FastAPI/app-role PG; only official Feishu is fake."""
import json
from uuid import uuid4

import anyio
import httpx
import pytest

pytest.importorskip("mcp")
import httpx2  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402
from mcp.server import Server  # noqa: E402

from tests.test_task_writeback_db import world, seeded_world  # noqa: E402,F401
from tests.test_world_source_notifications_db import provider, _bind  # noqa: E402,F401
from tests.test_world_app_sources_db import _select  # noqa: E402
from tkos_world_mcp import application, source_notifications  # noqa: E402
from tkos_world_mcp.tools_v03 import FACE  # noqa: E402


pytestmark=[pytest.mark.db,pytest.mark.owner]


def test_personal_mcp_forwards_notification_paths_and_current_models_without_logging_oauth_material(world,provider,tmp_path):
    from memory_service_app.main import app as runtime

    api=world.w.clients["ic"]
    _bind(api)
    selected=_select(api,world.made["T_prog"])
    identifier=selected["selection_id"]
    logged=tmp_path/"private-runlogs"

    async def exchange():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(runtime),base_url="http://isolated-runtime.test",headers={"Authorization":api.headers["authorization"]}) as backend:
            face=application.face(FACE)
            tools=application.ApplicationTools(backend,application.ApplicationRunLog(logged,face),face)
            server=Server("source-notification-integration",on_list_tools=tools.list_tools,on_call_tool=tools.call_tool)
            app=server.streamable_http_app(json_response=True)
            async with app.router.lifespan_context(app):
                async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app),base_url="http://127.0.0.1:8000") as client:
                    async with streamable_http_client("http://127.0.0.1:8000/mcp",http_client=client) as (read,write):
                        async with ClientSession(read,write) as session:
                            await session.initialize()
                            names={tool.name for tool in (await session.list_tools()).tools}
                            assert set(source_notifications.TOOLS)<=names
                            connected=await session.call_tool("world_get_connection",{})
                            assert not connected.is_error
                            notification_status=json.loads(connected.content[0].text)["capabilities"].get("source_notifications",{}).get("status")
                            status=await session.call_tool("world_app_sources_notification_connection",{})
                            assert not status.is_error
                            started=await session.call_tool("world_app_sources_prepare_notification_binding",{})
                            assert not started.is_error
                            proof=json.loads(started.content[0].text)
                            assert proof["status"]=="provider_login_required"
                            enabled=await session.call_tool("world_app_sources_enable_notifications",{"selection_id":identifier,"selection_version":"1"})
                            assert not enabled.is_error
                            row=json.loads(enabled.content[0].text)["watch"]
                            readback=await session.call_tool("world_app_sources_notification_watch",{"selection_id":identifier})
                            assert not readback.is_error
                            assert json.loads(readback.content[0].text)["watch"]["watch_id"]==row["watch_id"]
                            disabled=await session.call_tool("world_app_sources_disable_notifications",{"selection_id":identifier,"expected_version":str(row["version"])})
                            assert not disabled.is_error and json.loads(disabled.content[0].text)["watch"]["state"]["enabled"] is False
                            return proof["authorization_url"],notification_status
    url,notification_status=anyio.run(exchange)
    assert notification_status=="identity_verified"
    logs="".join(path.read_text() for path in logged.rglob("*.jsonl"))
    for value in (url,"synthetic-app-secret-not-real","synthetic-user-token-not-real","authorization_url","ou_synthetic_person"):
        if value in logs:
            pytest.fail("The Source MCP log retained private OAuth/identity material.",pytrace=False)
    assert provider.posts==0


def test_connection_capability_tracks_actual_configuration_binding_and_read_only_identity(world,provider,monkeypatch,tmp_path):
    from memory_service_app.main import app as runtime
    from memory_service_runtime.governed import control
    from tests.test_world_v03_lifecycle_db import _run

    api=world.w.clients["ic"]
    current=api.get("/v1/world-app/source-notifications/connection").json()["binding"]
    if current and current["status"]=="active":
        assert api.post("/v1/world-app/source-notifications/bindings/revoke",json={"expected_version":current["version"]}).status_code==200

    async def state(authorization):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(runtime),base_url="http://isolated-runtime.test",headers={"Authorization":authorization}) as backend:
            face=application.face(FACE)
            tools=application.ApplicationTools(backend,application.ApplicationRunLog(tmp_path/"matrix-logs",face),face)
            http=await backend.get("/v1/world-app/source-notifications/connection")
            capability=await tools.read("world_get_connection",{})
            return http.status_code,http.json()["status"],capability.json()["capabilities"]["source_notifications"]["status"],capability.json()["access_level"]

    monkeypatch.setenv("TKOS_SOURCE_FEISHU_SCOPE_ID",str(uuid4()))
    assert anyio.run(state,api.headers["authorization"])[:3]==(200,"not_configured","not_configured")
    monkeypatch.setenv("TKOS_SOURCE_FEISHU_SCOPE_ID",world.ids["scope_id"])
    assert anyio.run(state,api.headers["authorization"])[:3]==(200,"unverified","unverified")
    _bind(api)
    assert anyio.run(state,api.headers["authorization"])[:3]==(200,"identity_verified","identity_verified")
    token_file=tmp_path/"synthetic-notification-read-only.token"
    _run(control.issue_credential,scope_id=world.ids["scope_id"],principal_id=world.pid["ic"],label="synthetic-notification-reader",
        expires_in_days=1,token_file=str(token_file),read_only=True)
    authorization="Bearer "+token_file.read_text().strip()
    token_file.unlink()
    assert anyio.run(state,authorization)==(200,"identity_verified","identity_verified","read")
    assert provider.posts==0
