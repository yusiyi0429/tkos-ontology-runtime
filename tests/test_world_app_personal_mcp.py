"""Public MCP calls through the new definitions; the external HTTP face is isolated."""
import json

import anyio
import httpx
import pytest

pytest.importorskip("mcp")
import httpx2  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402
from mcp.server import Server  # noqa: E402

from tkos_world_mcp.personal import POSTS, READS, TOOLS  # noqa: E402
from tkos_world_mcp.server import Face, RunLog, WorldTools  # noqa: E402
from tkos_world_mcp.tools_v03 import FACE  # noqa: E402


OBJ = "10000000-0000-4000-8000-000000000001"
REV = "10000000-0000-4000-8000-000000000002"
PERSON = "10000000-0000-4000-8000-000000000003"


def test_personal_tools_forward_exact_requests_and_coerce_host_serialized_objects(tmp_path):
    received = []

    def backend(request):
        body = json.loads(request.content) if request.content else None
        received.append((request.method, request.url.path, body))
        return httpx.Response(200, json={"received": body})

    async def exchange():
        async with httpx.AsyncClient(base_url="http://isolated-world.test", transport=httpx.MockTransport(backend)) as http:
            face = Face(FACE.contract_version, TOOLS, READS, FACE.ref, FACE.component, "Isolated personal application.", posts=POSTS)
            tools = WorldTools(http, RunLog(tmp_path, face), face)
            server = Server("personal-application-test", on_list_tools=tools.list_tools, on_call_tool=tools.call_tool)
            app = server.streamable_http_app(json_response=True)
            async with app.router.lifespan_context(app):
                async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app), base_url="http://127.0.0.1:8000") as client:
                    async with streamable_http_client("http://127.0.0.1:8000/mcp", http_client=client) as (read, write):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            assert {item.name for item in (await session.list_tools()).tools} == {
                                "world_app_list_personal_actions", "world_app_prepare_personal_action",
                                "world_app_submit_personal_action", "world_app_verify_personal_action"}
                            request = {"binding": {"principal_id": PERSON}, "digest": "exact-prepared-request"}
                            confirmation = {"decision": "confirm", "text": "This exact operation."}
                            submission = {"request": request, "confirmation": confirmation}
                            calls = [
                                ("world_app_list_personal_actions", {}),
                                ("world_app_prepare_personal_action", {"action_type": "world_assign",
                                    "target": json.dumps({"object_id": OBJ, "revision_id": REV, "expected_version": "7"}),
                                    "params": json.dumps({"principal_id": PERSON})}),
                                ("world_app_prepare_personal_action", {"action_type": "world_grant_delegation",
                                    "params": json.dumps({"delegate_principal_id": PERSON, "families": ["gate"],
                                                          "domain_ids": [OBJ], "valid_until": "2026-12-28T23:59:59+08:00"})}),
                                ("world_app_prepare_personal_action", {"action_type": "world_revoke_delegation",
                                    "params": json.dumps({"delegation_event_id": REV})}),
                                ("world_app_submit_personal_action", {"request": json.dumps(request), "confirmation": confirmation}),
                                ("world_app_verify_personal_action", {"submission": json.dumps(submission), "receipt_id": None}),
                            ]
                            for name, arguments in calls:
                                answer = await session.call_tool(name, arguments)
                                assert not answer.is_error, answer
                            refused = await session.call_tool("world_app_submit_personal_action", {"request": "{", "confirmation": confirmation})
                            assert refused.is_error
                            assert json.loads(refused.content[0].text)["error"]["code"] == "INVALID_ARGUMENTS"

    anyio.run(exchange)
    request = {"binding": {"principal_id": PERSON}, "digest": "exact-prepared-request"}
    confirmation = {"decision": "confirm", "text": "This exact operation."}
    assert received == [
        ("GET", "/v1/world-app/personal-actions", None),
        ("POST", "/v1/world-app/personal-actions/prepare", {"action_type": "world_assign",
         "target": {"object_id": OBJ, "revision_id": REV, "expected_version": 7}, "params": {"principal_id": PERSON}}),
        ("POST", "/v1/world-app/personal-actions/prepare", {"action_type": "world_grant_delegation", "params": {
            "delegate_principal_id": PERSON, "families": ["gate"], "domain_ids": [OBJ],
            "valid_until": "2026-12-28T23:59:59+08:00"}}),
        ("POST", "/v1/world-app/personal-actions/prepare", {"action_type": "world_revoke_delegation",
         "params": {"delegation_event_id": REV}}),
        ("POST", "/v1/world-app/personal-actions/actions", {"request": request, "confirmation": confirmation}),
        ("POST", "/v1/world-app/personal-actions/verify", {"submission": {"request": request, "confirmation": confirmation}, "receipt_id": None}),
    ]
