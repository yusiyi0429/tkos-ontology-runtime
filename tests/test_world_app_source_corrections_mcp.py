"""The real remote application face exposes correction tools and keeps the legacy face frozen."""
import json

import anyio
import pytest

pytest.importorskip("mcp")
import httpx2  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402

from tests.test_world_mcp_remote import world, FULL, READ, RECEIPT, _session  # noqa: E402,F401
from tests.test_world_source_logging_mcp import call  # noqa: E402


def test_native_application_calls_reach_both_correction_routes_and_read_only_has_only_impact(world):
    api, public, _logs = world

    async def exchange(token):
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
            async with streamable_http_client(f"{public}/app/mcp", http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    names = {tool.name for tool in (await session.list_tools()).tools}
                    assert "world_app_sources_impact" in names
                    connection = await session.call_tool("world_get_connection", {})
                    capability = json.loads(connection.content[0].text)["capabilities"]["source_corrections"]
                    impact = await session.call_tool("world_app_sources_impact", {"import_id": RECEIPT})
                    assert not impact.is_error
                    result = await session.call_tool("world_app_sources_reconcile", {
                        "import_id": RECEIPT, "expected_version": "7", "change_digest": "a" * 64})
                    if token == FULL:
                        assert "world_app_sources_reconcile" in names and not result.is_error
                        assert capability["status"] == "available"
                    else:
                        assert "world_app_sources_reconcile" not in names and result.is_error
                        assert capability["status"] == "read_only"

    anyio.run(exchange, FULL)
    anyio.run(exchange, READ)
    assert api.source_requests == [
        ("GET", f"/v1/world-app/sources/imports/{RECEIPT}/impact", {}, None),
        ("POST", f"/v1/world-app/sources/imports/{RECEIPT}/reconcile", {}, {"expected_version": 7, "change_digest": "a" * 64}),
        ("GET", f"/v1/world-app/sources/imports/{RECEIPT}/impact", {}, None),
    ]
    legacy, _ = anyio.run(_session, public, FULL)
    assert not any(name.startswith("world_app_sources_") for name in legacy)


def test_correction_tool_errors_keep_caller_output_but_never_log_rejected_material(tmp_path):
    import httpx

    private = "PRIVATE MATERIAL THAT DOES NOT BELONG IN A CORRECTION METADATA CALL"
    result, received, line = call(tmp_path, "world_app_sources_reconcile", {
        "import_id": RECEIPT, "expected_version": 3, "change_digest": "a" * 64, "source_body": private}, httpx.Response(500))
    assert result.is_error and received == []
    assert json.loads(result.content[0].text)["error"]["code"] == "INVALID_ARGUMENTS"
    assert line["arguments"] == {"import_id": RECEIPT, "expected_version": 3}
    assert line["refs"] == line["event_ids"] == [] and private not in json.dumps(line)
    assert line["chars"] == len(result.content[0].text)
