"""The native application MCP exposes read-only observations and keeps source logs metadata-only."""
import json

import anyio
import httpx
import pytest

pytest.importorskip("mcp")
import httpx2  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402

from tests.test_world_mcp_remote import world, FULL, READ, RECEIPT, _session  # noqa: E402,F401
from tests.test_world_source_logging_mcp import call, PRIVATE, REPLY  # noqa: E402


def test_observation_tools_are_current_person_reads_on_only_the_application_face(world):
    api, public, _logs = world
    names = {"world_app_sources_observability", "world_app_sources_timing"}

    async def exchange(token):
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
            async with streamable_http_client(f"{public}/app/mcp", http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    assert names <= {tool.name for tool in (await session.list_tools()).tools}
                    connection = await session.call_tool("world_get_connection", {})
                    assert json.loads(connection.content[0].text)["capabilities"]["source_observability"]["status"] == "available"
                    overview = await session.call_tool("world_app_sources_observability", {"limit": "2"})
                    timing = await session.call_tool("world_app_sources_timing", {"import_id": RECEIPT, "limit": "1"})
                    assert not overview.is_error and not timing.is_error

    anyio.run(exchange, FULL)
    anyio.run(exchange, READ)
    assert api.source_requests == [
        ("GET", "/v1/world-app/source-observations", {"limit": "2"}, None),
        ("GET", "/v1/world-app/source-observations/imports", {"import_id": RECEIPT, "limit": "1"}, None),
    ] * 2
    legacy, _ = anyio.run(_session, public, FULL)
    assert not names & legacy


@pytest.mark.parametrize("tool", ["world_app_sources_observability", "world_app_sources_timing"])
def test_observation_results_and_rejected_material_never_enter_run_logs(tmp_path, tool):
    result, requests, line = call(tmp_path, tool, {}, httpx.Response(200, json=REPLY))
    assert not result.is_error and requests
    assert result.structured_content == REPLY
    assert PRIVATE not in json.dumps(line) and line["refs"] == line["event_ids"] == []
    rejected, requests, line = call(tmp_path / "invalid", tool, {"raw_transcript": PRIVATE}, httpx.Response(500))
    assert rejected.is_error and requests == []
    assert PRIVATE not in json.dumps(line) and line["arguments"] == {}
