"""Public MCP forwarding and host argument compatibility; HTTP owns model validation."""
import json

import anyio
import httpx
import pytest

pytest.importorskip("mcp")
import httpx2  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402
from mcp.server import Server  # noqa: E402

from tkos_world_mcp.work_items import POSTS, READS, TOOLS  # noqa: E402
from tkos_world_mcp.server import Face, RunLog, WorldTools  # noqa: E402
from tkos_world_mcp.tools_v03 import FACE  # noqa: E402


ITEM = "10000000-0000-4000-8000-000000000001"
PERSON = "10000000-0000-4000-8000-000000000002"


def test_work_items_forward_exact_bodies_and_separate_path_arguments_from_serialized_host_values(tmp_path):
    received = []
    request = {"interface_version": "tkos.world-app/0.1", "binding": {"principal_id": PERSON}, "digest": "exact-request"}
    confirmation = {"mode": "current_dialogue", "decision": "confirm", "approved_digest": "a" * 64,
                    "text": "Confirm this exact operation.", "confirmed_at": "2026-10-28T12:00:00Z"}
    pending = {"summary": "Locate the source.", "reason": "target_unknown"}
    record = {"action_type": "world_record_event", "reason": "Original ordinary record reason", "idempotency_key": "original-record-key-0001"}

    def backend(call):
        body = json.loads(call.content) if call.content else None
        received.append((call.method, call.url.path, dict(call.url.params), body))
        return httpx.Response(200, json={"received": body})

    async def exchange():
        async with httpx.AsyncClient(base_url="http://isolated-world.test", transport=httpx.MockTransport(backend)) as http:
            face = Face(FACE.contract_version, TOOLS, READS, FACE.ref, FACE.component, "Isolated work items.", posts=POSTS)
            tools = WorldTools(http, RunLog(tmp_path, face), face)
            server = Server("work-item-application-test", on_list_tools=tools.list_tools, on_call_tool=tools.call_tool)
            app = server.streamable_http_app(json_response=True)
            async with app.router.lifespan_context(app):
                async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app), base_url="http://127.0.0.1:8000") as client:
                    async with streamable_http_client("http://127.0.0.1:8000/mcp", http_client=client) as (read, write):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            assert {tool.name for tool in (await session.list_tools()).tools} == set(TOOLS)
                            calls = [
                                ("world_app_list_work_items", {"limit": "2", "cursor": "next-page"}),
                                ("world_app_get_work_item", {"item_id": ITEM, "version": "3"}),
                                ("world_app_save_work_item", {"idempotency_key": "work-item-save-0001", "title": "Locate source",
                                                              "pending": json.dumps(pending), "request": None}),
                                ("world_app_attach_work_request", {"item_id": ITEM, "expected_version": "3", "request": json.dumps(request)}),
                                ("world_app_confirm_work_item", {"item_id": ITEM, "expected_version": "4", "confirmation": json.dumps(confirmation)}),
                                ("world_app_submit_work_item", {"item_id": ITEM, "expected_version": "5", "confirmation": confirmation}),
                                ("world_app_get_work_result", {"item_id": ITEM}),
                                ("world_app_recover_work_item", {"item_id": ITEM, "expected_version": "6"}),
                                ("world_app_retry_work_item", {"item_id": ITEM, "expected_version": "7"}),
                                ("world_app_reject_work_item", {"item_id": ITEM, "expected_version": "8", "reason": "Stop this workflow."}),
                                ("world_app_save_work_item", {"idempotency_key": "save-ordinary-record-0001", "title": "Ordinary fact",
                                                              "record_command": json.dumps(record)}),
                                ("world_app_submit_work_item", {"item_id": ITEM, "expected_version": "9"}),
                            ]
                            for name, arguments in calls:
                                answer = await session.call_tool(name, arguments)
                                assert not answer.is_error, answer
                            refused = await session.call_tool("world_app_attach_work_request", {
                                "item_id": ITEM, "expected_version": "3", "request": "{"})
                            assert refused.is_error
                            assert json.loads(refused.content[0].text)["error"]["code"] == "INVALID_ARGUMENTS"

    anyio.run(exchange)
    assert received == [
        ("GET", "/v1/world-app/work-items", {"limit": "2", "cursor": "next-page"}, None),
        ("GET", f"/v1/world-app/work-items/{ITEM}", {"version": "3"}, None),
        ("POST", "/v1/world-app/work-items", {}, {"idempotency_key": "work-item-save-0001", "title": "Locate source",
                                                   "pending": pending, "request": None}),
        ("POST", f"/v1/world-app/work-items/{ITEM}/request", {}, {"expected_version": 3, "request": request}),
        ("POST", f"/v1/world-app/work-items/{ITEM}/confirm", {}, {"expected_version": 4, "confirmation": confirmation}),
        ("POST", f"/v1/world-app/work-items/{ITEM}/submit", {}, {"expected_version": 5, "confirmation": confirmation}),
        ("GET", f"/v1/world-app/work-items/{ITEM}/result", {}, None),
        ("POST", f"/v1/world-app/work-items/{ITEM}/recover", {}, {"expected_version": 6}),
        ("POST", f"/v1/world-app/work-items/{ITEM}/retry", {}, {"expected_version": 7}),
        ("POST", f"/v1/world-app/work-items/{ITEM}/reject", {}, {"expected_version": 8, "reason": "Stop this workflow."}),
        ("POST", "/v1/world-app/work-items", {}, {"idempotency_key": "save-ordinary-record-0001", "title": "Ordinary fact",
                                                  "record_command": record}),
        ("POST", f"/v1/world-app/work-items/{ITEM}/submit", {}, {"expected_version": 9}),
    ]
