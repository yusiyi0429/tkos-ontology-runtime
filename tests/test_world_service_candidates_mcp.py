"""The current personal application discovers shared candidates without sharing approvals."""
import json
from uuid import uuid4

import httpx
import pytest

pytest.importorskip("mcp")
from tests.test_world_source_logging_mcp import call  # noqa: E402


@pytest.mark.parametrize("prepare", [False, True])
def test_service_candidate_tools_use_the_personal_routes_and_keep_material_out_of_logs(tmp_path, prepare):
    event = str(uuid4())
    private = "Synthetic meeting excerpt and proposed criterion kept out of tool logs."
    name = "world_app_sources_prepare_service_candidate" if prepare else "world_app_sources_service_candidates"
    args = {"event_id": event} if prepare else {"limit": 20, "cursor": "synthetic-cursor"}
    payload = {"quote": private, "event_id": event, "work_item": {"status": "prepared"}}
    result, requests, line = call(tmp_path, name, args, httpx.Response(200, json=payload))
    assert not result.is_error and result.structured_content == payload
    assert len(requests) == 1
    request = requests[0]
    assert request.method == ("POST" if prepare else "GET")
    assert request.url.path == (f"/v1/world-app/service-candidates/{event}/prepare" if prepare else "/v1/world-app/service-candidates")
    if prepare:
        assert json.loads(request.content) == {}
    else:
        assert dict(request.url.params) == {"limit": "20", "cursor": "synthetic-cursor"}
    assert private not in json.dumps(line)
    assert line["refs"] == line["event_ids"] == []
