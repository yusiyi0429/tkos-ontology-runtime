"""world-mcp（票 #26）：WORLD_CONTRACT_VERSION 显式选 world/0.1 时（默认是 auto，见 test_world_mcp_v03.py），
用 mcp 客户端经 stdio 拉起 server 子进程，让它打一个假的 HTTP 面。

断言工具清单、参数校验、对 HTTP 面的透传（路径、查询、请求体、凭证、prepare 再 commit）、取上下文只交出
包 id、Markdown、覆盖与预算摘要（#32 D）、运行日志，以及启动自检（#161：人的凭证不启动、只读凭证只给读工具）。不连数据库，也不启动真 API；真 API 上的四读三写在
acceptance/_retired/world_v01 里跑过。启动时还比一次客户端版本（#233）：服务端清单的版本和本机不同，启动日志与第一次调用的
结果里各附一句提示；相同、没提供客户端或清单不成形都不提示。
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import metadata
import json
from pathlib import Path
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlsplit

import anyio
import httpx
import pytest

pytest.importorskip("mcp")
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

from memory_service_runtime.governed.errors import GovernedError  # noqa: E402
from world_cli import update  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "fake-agent-token-for-tests-only"
OBJ = "0b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e06"
REV = "1b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e06"
EVENT = "2b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e06"
DECLARATION = {"scene": f"{OBJ}@1", "trigger": "会后整理", "human_acceptance": {"required": True, "acceptor": REV}}
REFUSAL = {"error": {"code": "INVALID_REQUEST", "message": "An Agent write must declare its scene, trigger and human acceptance."}}
BROKEN = "9b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e06"
# 0.2、0.3 面取上下文说明里的一句（研究报告 2026-10-15 第 1.6 节），test_world_mcp_v02 / _v03 也钉它。
LAYERED_WHY = ("回答「为什么」时按 Markdown「为什么」一节的层逐层作答，Mission 到公司每层一条、各引该层的定义类块或组件，"
               "不要只引最近几层。")
# 形状照真读投影的对象：带内容的块、块内钉定的引用、关系、referenced_by、supersedes、状态快照与事件视图。
ACTIVITY = "3b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e06"
SNAPSHOT = "4b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e06"
OTHER = "5b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e06"
LIFECYCLE_EVENT = "6b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e06"


def pinned(object_id: str, version: int, block: str | None = None) -> dict:
    return {"object_id": object_id, "object_version": version, "block": block,
            "ref": f"{object_id}@{version}" + (f"#{block}" if block else "")}


def block(object_id: str, version: int, name: str, text: str | None, refs: list | None = None) -> dict:
    return {"id": name, "display_name": name, "kind": "definition", "empty": text is None,
            "value": text and {"text": text, "refs": refs or [], "artifacts": []},
            "text": text or f"当前没有{name}", "ref": f"{object_id}@{version}#{name}"}


EVENT_VIEW = {"event_id": EVENT, "kind": "external", "category": "meeting", "occurred_at": "2026-09-23T02:23:00Z",
              "recorded_at": "2026-09-24T00:00:00Z", "subject_refs": [pinned(ACTIVITY, 2)],
              "content": {"text": "会上定了改法", "refs": [pinned(OTHER, 1, "definition")]}}
SNAPSHOT_VIEW = {"object_id": SNAPSHOT, "object_type": "StateSnapshot", "version": 1, "revision_id": REV,
                 "title": "9/23 进展", "attributes": {"subject_ref": pinned(ACTIVITY, 2)},
                 "blocks": [block(SNAPSHOT, 1, "progress", "改了一半")], "relations": [], "referenced_by": [],
                 "supersedes": None}
ACTIVITY_VIEW = {"object_id": ACTIVITY, "object_type": "Activity", "version": 2, "revision_id": REV, "object_version": 4,
                 "title": "改建模材料", "attributes": {"responsible": None},
                 "blocks": [block(ACTIVITY, 2, "instruction", "按 9/23 会议改", [pinned(OBJ, 3, "acceptance")]),
                            block(ACTIVITY, 2, "constraint", None)],
                 "relations": [{"field": "parent_ref", "relation": "contains", "value": pinned(OBJ, 3)}],
                 "referenced_by": [{**pinned(OTHER, 1), "field": "depends_on"}], "supersedes": pinned(ACTIVITY, 1),
                 "formal": {"lifecycle_status": "draft", "effective_revision_id": None}, "state": SNAPSHOT_VIEW}
ACTIVITY_PACK = {"question": "为什么？", "markdown": "…", "layers": [{
    "level": 0,
    "object": {"object_id": ACTIVITY, "version": 2, "title": "改建模材料", "ref": f"{ACTIVITY}@2",
               "pinned": pinned(ACTIVITY, 2), "lifecycle": {"status": "assigned", "event_id": LIFECYCLE_EVENT},
               "responsible": []},
    "blocks": [{**block(ACTIVITY, 2, "instruction", "按 9/23 会议改", [pinned(OBJ, 3, "acceptance")]),
                "pinned": pinned(ACTIVITY, 2, "instruction")}],
    "relations": [{"field": "depends_on", "relation": "depends_on", "refs": [pinned(OTHER, 1)]}],
    "referenced_by": [],
    "state": {"ref": f"{SNAPSHOT}@1", "pinned": pinned(SNAPSHOT, 1), "as_of": "2026-09-23T10:00:00Z", "unconfirmed": True,
              "blocks": [{**block(SNAPSHOT, 1, "progress", "改了一半"), "pinned": pinned(SNAPSHOT, 1, "progress")}]},
    "events": [EVENT_VIEW]}]}
ACTIVITY_COVERAGE = {"what": {"question": "做什么", "answered": True, "evidence": [{"ref": f"{ACTIVITY}@2#instruction"}],
                              "gap": None}}
ACTIVITY_TRIMMED = [{"kind": "event", "level": 0, "key": f"event:{LIFECYCLE_EVENT}", "reason": "over_level_cap"},
                    {"kind": "block", "level": 1, "key": f"block:{OBJ}@3#definition", "reason": "over_budget"},
                    {"kind": "block", "level": 1, "key": f"block:{OBJ}@3#constraint", "reason": "over_budget"}]
REASON = "Agent write through world-mcp"
TOOLS = {"world_get_object", "world_get_context", "world_get_events", "world_get_state",
         "world_revise_object", "world_refresh_state", "world_record_event"}
READS = {"world_get_object", "world_get_context", "world_get_events", "world_get_state"}
# GET /v1/whoami 的答复（#161 启动自检）：默认是完整权限的 Agent，用例按需换成人或只读凭证。
IDENTITY = {"principal": {"principal_id": REV, "display_name": "测试的 Codex", "principal_type": "agent"},
            "credential": {"access_level": "full", "expires_at": None},
            "scope": {"scope_id": OBJ, "tenant_id": "tenant", "company_id": "company"},
            "assignments": [{"domain_id": EVENT, "domain_name": "测试域", "role": "AGENT", "valid_to": None}]}


class FakeApi:
    """记下收到的每个请求，按路径回固定的响应；没带声明的写入按 HTTP 面的规则回 422。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.user_agents: list[str | None] = []
        # 启动自检单独记（带的凭证头），不进 requests：各用例只核对工具调用发出去的请求。
        self.whoami: list[str | None] = []
        self.identity: tuple[int, dict | str] = (200, IDENTITY)
        # 启动时取客户端清单比版本（#233）同样单独记；默认是不提供客户端的服务端（404）。
        self.client_checks: list[str | None] = []
        self.client_manifest: tuple[int, dict | str] = (404, {"error": {"code": "NOT_FOUND"}})
        self.unreachable = False  # 自检之后 HTTP 面断开：不回任何答复就关连接
        self.busy: set[str] = set()  # 这些路径回 503 SERVICE_BUSY（真错误处理器给出的形状）
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # 不往测试输出里打请求日志
                pass

            def handle_one(self, method: str) -> None:
                api.user_agents.append(self.headers.get("User-Agent"))
                url = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                body = json.loads(raw) if length else None
                if url.path == "/v1/whoami":
                    api.whoami.append(self.headers.get("Authorization"))
                    status, reply = api.identity
                elif url.path == "/v1/world/client":
                    api.client_checks.append(self.headers.get("Authorization"))
                    status, reply = api.client_manifest
                elif api.unreachable:
                    self.close_connection = True
                    return
                else:
                    # raw：方法、请求行里的目标与请求体，原样（逐字比对两次调用发出去的请求用）
                    api.requests.append({"method": method, "path": url.path, "query": parse_qs(url.query),
                                         "body": body, "authorization": self.headers.get("Authorization"),
                                         "raw": f"{method} {self.path}\n".encode() + raw})
                    status, reply = api.reply(method, url.path, body)
                raw = (reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self.handle_one("GET")

            def do_POST(self):
                self.handle_one("POST")

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"

    def reply(self, method: str, path: str, body: dict | None) -> tuple[int, dict | str]:
        base = f"/v1/world/objects/{OBJ}"
        if path in self.busy:
            return 503, GovernedError("SERVICE_BUSY", retry_after=2).body()
        if path == f"/v1/world/objects/{BROKEN}":
            return 502, "<html>bad gateway</html>"
        if path == f"/v1/world/objects/{BROKEN}/state":
            return 401, {"error": "Unauthorized"}
        if path == base:
            return 200, {"object_id": OBJ, "version": 3, "revision_id": REV, "object_version": 5,
                         "blocks": [{"id": "instruction", "ref": f"{OBJ}@3#instruction", "text": "补齐播种脚本。"}]}
        if path == base + "/context":
            return 200, {"context_pack_id": EVENT, "context_pack": {"markdown": f"### 执行指令 `{OBJ}@3#instruction`"},
                         "plan": {"walked": [{"pinned": f"{OBJ}@1"}], "trimmed": [
                             {"kind": "block", "level": 1, "key": f"block:{OBJ}@3#constraint", "reason": "over_budget"}]},
                         "budget": {"used_chars": 29},
                         "coverage": {"what": {"answered": True, "evidence": [{"ref": f"{OBJ}@3#instruction"}]}}}
        if path == base + "/events":
            return 200, {"object_id": OBJ, "events": [{"event_id": EVENT, "subject_refs": [{"ref": f"{OBJ}@3"}]}]}
        if path == base + "/state":
            return 200, {"object_id": OBJ, "snapshot": None}
        activity = f"/v1/world/objects/{ACTIVITY}"
        if path == activity:
            return 200, ACTIVITY_VIEW
        if path == activity + "/state":
            return 200, {"object_id": ACTIVITY, "as_of": None, "snapshot": SNAPSHOT_VIEW}
        if path == activity + "/events":
            return 200, {"object_id": ACTIVITY, "events": [EVENT_VIEW]}
        if path == activity + "/context":
            return 200, {"context_pack_id": REV, "created_at": "2026-09-24T12:00:00Z", "object_id": ACTIVITY,
                         "question": "为什么？", "context_pack": ACTIVITY_PACK, "coverage": ACTIVITY_COVERAGE,
                         "budget": {"max_chars": 12000, "used_chars": 1, "over_budget": False},
                         "plan": {"walked": [{"pinned": f"{OBJ}@3"}], "trimmed": ACTIVITY_TRIMMED}}
        if path in {"/v1/actions/prepare", "/v1/actions"}:
            if not body["params"].get("declaration"):
                return 422, REFUSAL
            if (body["params"].get("payload") or {}).get("title") == "prepare without versions" and path.endswith("prepare"):
                return 200, {"ok": True}
            if path.endswith("prepare"):
                return 200, {"expected_versions": [{"object_id": OBJ, "expected_version": 5}]}
            return 200, {"receipt_id": EVENT, "status": "committed", "result": {"ref": f"{OBJ}@4", "event_id": EVENT}}
        return 404, {"error": {"code": "NOT_FOUND"}}

    def close(self) -> None:
        self.http.shutdown()


@pytest.fixture
def api():
    fake = FakeApi()
    yield fake
    fake.close()


def run_session(api: FakeApi, log_dir: Path, calls: list[tuple[str, dict]], url: str | None = None,
                token_var: str = "WORLD_AGENT_TOKEN", **env: str) -> tuple[dict, list]:
    """经命令入口拉起 server 子进程，列工具、依次调用，返回工具（按名）与每次调用的结果。env 另加环境变量。"""
    params = StdioServerParameters(command=sys.executable, args=["-m", "world_mcp.cli"], cwd=str(ROOT),
                                   env={"PYTHONPATH": str(ROOT / "src"), "WORLD_API_URL": url or api.url,
                                        token_var: TOKEN, "WORLD_MCP_LOG_DIR": str(log_dir),
                                        "WORLD_CONTRACT_VERSION": "world/0.1", **env})

    async def main():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            results = [await session.call_tool(name, arguments) for name, arguments in calls]
            return tools, results
    return anyio.run(main)


def text(result) -> str:
    return result.content[0].text


def test_the_server_offers_exactly_four_reads_and_three_writes(api, tmp_path):
    names, _ = run_session(api, tmp_path, [])
    assert set(names) == TOOLS and len(names) == len(TOOLS)
    assert not [name for name in names if any(word in name for word in ("commit", "confirm", "assign", "relate", "mark"))]


def test_reads_forward_to_the_http_endpoints_with_the_agent_token(api, tmp_path):
    budget = {"max_chars": 2000}
    _, results = run_session(api, tmp_path, [
        ("world_get_object", {"object_id": OBJ}),
        ("world_get_object", {"object_id": OBJ, "version": 2}),
        ("world_get_context", {"object_id": OBJ, "question": "为什么做？", "budget": budget, "recent_days": 7}),
        ("world_get_events", {"object_id": OBJ, "since": "2026-09-23T08:00:00+08:00"}),
        ("world_get_state", {"object_id": OBJ, "as_of": "2026-09-24T00:00:00Z"}),
    ])
    base = f"/v1/world/objects/{OBJ}"
    assert [(r["method"], r["path"], r["query"], r["body"]) for r in api.requests] == [
        ("GET", base, {}, None), ("GET", base, {"version": ["2"]}, None),
        ("POST", base + "/context", {}, {"question": "为什么做？", "budget": budget, "recent_days": 7}),
        ("GET", base + "/events", {"since": ["2026-09-23T08:00:00+08:00"]}, None),
        ("GET", base + "/state", {"as_of": ["2026-09-24T00:00:00Z"]}, None)]
    assert {r["authorization"] for r in api.requests} == {f"Bearer {TOKEN}"}
    from world_cli import user_agent
    assert set(api.user_agents) == {user_agent("world-mcp")}  # 启动自检与后续工具请求都能识别客户端
    assert not any(result.is_error for result in results)
    assert results[0].structured_content == api.reply("GET", base, None)[1]
    assert json.loads(text(results[3])) == api.reply("GET", base + "/events", None)[1]


def test_a_write_prepares_then_commits_the_same_command(api, tmp_path):
    target = {"object_id": OBJ, "revision_id": REV, "expected_version": 5}
    payload = {"blocks": {"instruction": {"text": "改用新脚本。"}}}
    _, results = run_session(api, tmp_path, [
        ("world_revise_object", {"target": target, "payload": payload, "declaration": DECLARATION,
                                 "idempotency_key": "mcp-test-revise-0001"}),
        ("world_refresh_state", {"payload": {"title": "x", "subject_ref": f"{OBJ}@3", "as_of": "2026-09-24T00:00:00Z"},
                                 "declaration": DECLARATION}),
    ])
    prepare, commit, prepare2, commit2 = api.requests
    assert [(r["method"], r["path"]) for r in api.requests] == [
        ("POST", "/v1/actions/prepare"), ("POST", "/v1/actions")] * 2
    assert prepare["body"] == {"action_type": "world_revise_object", "contract_version": "world/0.1",
                               "target": target, "expected_versions": [], "idempotency_key": "mcp-test-revise-0001",
                               "reason": REASON, "params": {"payload": payload, "declaration": DECLARATION}}
    assert commit["body"] == {**prepare["body"], "expected_versions": [{"object_id": OBJ, "expected_version": 5}]}
    assert prepare2["body"]["target"] is None and prepare2["body"]["action_type"] == "world_refresh_state"
    assert len(prepare2["body"]["idempotency_key"]) >= 16
    assert commit2["body"]["idempotency_key"] == prepare2["body"]["idempotency_key"]
    assert results[0].structured_content["result"]["ref"] == f"{OBJ}@4" and not results[0].is_error


def test_an_http_refusal_is_returned_verbatim_and_nothing_is_committed(api, tmp_path):
    event = {"category": "meeting", "subject_refs": [f"{OBJ}@3"], "occurred_at": "2026-09-24T00:00:00Z",
             "content": {"text": "会议纪要。"}}
    _, results = run_session(api, tmp_path, [("world_record_event", event)])
    assert results[0].is_error and json.loads(text(results[0])) == REFUSAL
    assert [r["path"] for r in api.requests] == ["/v1/actions/prepare"]
    assert api.requests[0]["body"]["params"] == event


@pytest.mark.parametrize("name, arguments", [
    ("world_get_object", {}),
    ("world_get_object", {"object_id": "not-a-uuid"}),
    ("world_get_object", {"object_id": OBJ + "\n"}),
    ("world_get_object", {"object_id": OBJ, "revision": 2}),
    ("world_get_context", {"object_id": OBJ}),
    ("world_revise_object", {"payload": {}, "declaration": DECLARATION}),
    ("world_revise_object", {"target": {"object_id": OBJ}, "payload": {}}),
    ("world_record_event", {"category": "meeting", "subject_refs": [f"{OBJ}@3"], "occurred_at": "x",
                            "content": {"text": "x"}, "action_type": "world_confirm_mission"}),
    ("world_confirm_mission", {"object_id": OBJ}),
])
def test_arguments_outside_a_tools_shape_are_refused_before_any_http_call(api, tmp_path, name, arguments):
    _, results = run_session(api, tmp_path, [(name, arguments)])
    assert results[0].is_error and api.requests == []


def test_every_call_is_logged_with_its_arguments_references_and_status(api, tmp_path):
    calls = [("world_get_object", {"object_id": OBJ}),
             ("world_get_events", {"object_id": OBJ}),
             ("world_record_event", {"category": "meeting", "subject_refs": [f"{OBJ}@3"],
                                     "occurred_at": "2026-09-24T00:00:00Z", "content": {"text": "x"}}),
             ("world_get_object", {})]
    _, results = run_session(api, tmp_path, calls)
    files = list(tmp_path.iterdir())
    assert len(files) == 1 and TOKEN not in files[0].read_text()
    lines = [json.loads(line) for line in files[0].read_text().splitlines()]
    assert "idempotency_key" in lines[2] and len(lines[2]["idempotency_key"]) >= 16 and "idempotency_key" not in lines[0]
    assert [(line["seq"], line["tool"], line["arguments"], line["status"], line["error_code"]) for line in lines] == [
        (1, "world_get_object", calls[0][1], 200, None), (2, "world_get_events", calls[1][1], 200, None),
        (3, "world_record_event", calls[2][1], 422, "INVALID_REQUEST"), (4, "world_get_object", {}, None, "INVALID_ARGUMENTS")]
    assert lines[0]["refs"] == [f"{OBJ}@3#instruction"] and lines[0]["event_ids"] == []
    assert lines[1]["refs"] == [f"{OBJ}@3"] and lines[1]["event_ids"] == [EVENT]
    assert all(line["chars"] == len(text(result)) for line, result in zip(lines, results))
    assert len({line["session"] for line in lines}) == 1 and all(line["at"].endswith("Z") for line in lines)


def test_a_null_declaration_and_upper_case_ids_reach_the_http_face(api, tmp_path):
    _, results = run_session(api, tmp_path, [
        ("world_refresh_state", {"payload": {"title": "x"}, "declaration": None}),
        ("world_get_object", {"object_id": OBJ.upper()}),
    ])
    assert results[0].is_error and json.loads(text(results[0])) == REFUSAL
    assert [r["path"] for r in api.requests] == [
        "/v1/actions/prepare", f"/v1/world/objects/{OBJ.upper()}"]


def test_non_json_and_unexpected_http_answers_come_back_as_errors_and_are_logged(api, tmp_path):
    _, results = run_session(api, tmp_path, [
        ("world_get_object", {"object_id": BROKEN}),
        ("world_get_state", {"object_id": BROKEN}),
        ("world_refresh_state", {"payload": {"title": "prepare without versions"}, "declaration": DECLARATION}),
    ])
    assert [result.is_error for result in results] == [True, True, True]
    assert text(results[0]) == "<html>bad gateway</html>" and json.loads(text(results[1])) == {"error": "Unauthorized"}
    assert json.loads(text(results[2]))["error"]["code"] == "HTTP_UNEXPECTED"
    assert [r["path"] for r in api.requests][-1] == "/v1/actions/prepare"
    lines = [json.loads(line) for line in next(tmp_path.iterdir()).read_text().splitlines()]
    assert [(line["status"], line["error_code"]) for line in lines] == [(502, None), (401, None), (200, "HTTP_UNEXPECTED")]


def test_a_write_whose_http_call_breaks_returns_the_generated_key_so_it_can_be_replayed(api, tmp_path):
    api.unreachable = True
    _, results = run_session(api, tmp_path, [("world_refresh_state", {"payload": {"title": "x"}, "declaration": DECLARATION})])
    error = json.loads(text(results[0]))["error"]
    assert results[0].is_error and error["code"] == "HTTP_UNAVAILABLE" and len(error["idempotency_key"]) >= 16


def test_a_busy_answer_to_a_write_returns_the_generated_key_and_replaying_it_sends_the_same_key(api, tmp_path):
    api.busy = {"/v1/actions"}
    call = ("world_refresh_state", {"payload": {"title": "x"}, "declaration": DECLARATION})
    _, results = run_session(api, tmp_path, [call])
    error = json.loads(text(results[0]))["error"]
    assert results[0].is_error and error["code"] == "SERVICE_BUSY" and error["retry_after_seconds"] == 2
    assert error["retryable"] is True and set(error["retry"]) == {"read", "write"}
    key = error["idempotency_key"]
    assert len(key) >= 16 and api.requests[-1]["body"]["idempotency_key"] == key

    api.busy, api.requests[:] = set(), []
    _, results = run_session(api, tmp_path, [(call[0], {**call[1], "idempotency_key": key})])
    assert not results[0].is_error
    assert [r["body"]["idempotency_key"] for r in api.requests] == [key, key]


def test_a_busy_answer_to_a_read_is_relayed_as_it_came_without_a_key(api, tmp_path):
    api.busy = {f"/v1/world/objects/{OBJ}"}
    _, results = run_session(api, tmp_path, [("world_get_object", {"object_id": OBJ})])
    assert results[0].is_error and json.loads(text(results[0])) == GovernedError("SERVICE_BUSY", retry_after=2).body()


def test_the_instructions_tell_an_agent_what_to_do_when_the_service_is_busy(api, tmp_path):
    params = StdioServerParameters(command=sys.executable, args=["-m", "world_mcp.cli"], cwd=str(ROOT),
                                   env={"PYTHONPATH": str(ROOT / "src"), "WORLD_API_URL": api.url,
                                        "WORLD_AGENT_TOKEN": TOKEN, "WORLD_MCP_LOG_DIR": str(tmp_path),
                                        "WORLD_CONTRACT_VERSION": "world/0.1"})

    async def main():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            return (await session.initialize()).instructions
    instructions = anyio.run(main)
    assert all(word in instructions for word in ("SERVICE_BUSY", "retry_after_seconds", "idempotency_key", "EVIDENCE_UNAVAILABLE"))


def test_a_log_that_cannot_be_written_does_not_turn_a_committed_write_into_an_error(api, tmp_path):
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("x")
    _, results = run_session(api, blocked / "runs", [
        ("world_refresh_state", {"payload": {"title": "x"}, "declaration": DECLARATION})])
    assert not results[0].is_error and [r["path"] for r in api.requests] == ["/v1/actions/prepare", "/v1/actions"]


def test_the_context_log_counts_only_what_the_pack_holds_and_its_markdown_length(api, tmp_path):
    run_session(api, tmp_path, [("world_get_context", {"object_id": OBJ, "question": "为什么？"})])
    line = json.loads(next(tmp_path.iterdir()).read_text())
    assert line["refs"] == [f"{OBJ}@3#instruction"] and line["used_chars"] == 29 and line["context_pack_id"] == EVENT


def test_the_log_tells_what_came_back_with_its_content_from_what_was_only_cited(api, tmp_path):
    run_session(api, tmp_path, [(name, {"object_id": ACTIVITY}) for name in
                                ("world_get_object", "world_get_state", "world_get_events")]
                + [("world_get_context", {"object_id": ACTIVITY, "question": "为什么？"})])
    lines = [json.loads(line) for line in next(tmp_path.iterdir()).read_text().splitlines()]
    # 取对象：它自己这一版和它的块（空块也读到了——读到的是标准句），连同顺带返回的最新快照；
    # 块内引用、父级、反向引用、上一版只是引用。
    assert lines[0]["read_refs"] == sorted([f"{ACTIVITY}@2", f"{ACTIVITY}@2#instruction", f"{ACTIVITY}@2#constraint",
                                            f"{SNAPSHOT}@1", f"{SNAPSHOT}@1#progress"])
    assert {f"{OBJ}@3#acceptance", f"{OBJ}@3", f"{OTHER}@1", f"{ACTIVITY}@1"} <= set(lines[0]["refs"])
    assert lines[0]["read_event_ids"] == []
    # 取状态：读到的是快照和它的块，不是它的主体。
    assert lines[1]["read_refs"] == sorted([f"{SNAPSHOT}@1", f"{SNAPSHOT}@1#progress"])
    # 取事件：列出的事件读到了；事件内容里引用的块没读到。
    assert (lines[2]["read_refs"], lines[2]["read_event_ids"]) == ([], [EVENT])
    # 取上下文：一层的对象、留下的块、状态与事件；生命周期里钉的事件、跨链关系只是引用。
    assert lines[3]["read_refs"] == sorted([f"{ACTIVITY}@2", f"{ACTIVITY}@2#instruction",
                                            f"{SNAPSHOT}@1", f"{SNAPSHOT}@1#progress"])
    assert lines[3]["read_event_ids"] == [EVENT] and LIFECYCLE_EVENT in lines[3]["event_ids"]


def test_get_context_hands_the_model_only_the_pack_id_markdown_coverage_and_a_budget_summary(api, tmp_path):
    _, results = run_session(api, tmp_path, [("world_get_context", {"object_id": ACTIVITY, "question": "为什么？"})])
    shown = json.loads(text(results[0]))
    # 分层 JSON、检索计划与钉定信息只留在 HTTP 面与上下文包表里；裁剪只给按原因、按类的条数。
    assert shown == {"context_pack_id": REV, "markdown": ACTIVITY_PACK["markdown"], "coverage": ACTIVITY_COVERAGE,
                     "budget": {"max_chars": 12000, "used_chars": 1, "over_budget": False,
                                "trimmed": {"over_level_cap": {"event": 1}, "over_budget": {"block": 2}}}}
    assert results[0].structured_content == shown and not results[0].is_error
    # 日志照旧按 HTTP 面返回的整包记引用、事件、读到的内容、包 id 与 Markdown 字符数；chars 是真正交给调用方的字符数。
    line = json.loads(next(tmp_path.iterdir()).read_text())
    full = json.dumps(api.reply("POST", f"/v1/world/objects/{ACTIVITY}/context", None)[1], ensure_ascii=False)
    assert line["chars"] == len(text(results[0])) < len(full)
    assert line["read_refs"] == sorted([f"{ACTIVITY}@2", f"{ACTIVITY}@2#instruction", f"{SNAPSHOT}@1",
                                        f"{SNAPSHOT}@1#progress"]) and line["read_event_ids"] == [EVENT]
    assert {f"{OBJ}@3#acceptance", f"{OTHER}@1"} <= set(line["refs"]) and LIFECYCLE_EVENT in line["event_ids"]
    assert (line["context_pack_id"], line["used_chars"]) == (REV, 1)


def test_a_refused_context_request_comes_back_verbatim(api, tmp_path):
    _, results = run_session(api, tmp_path, [("world_get_context", {"object_id": BROKEN, "question": "为什么？"})])
    assert results[0].is_error and json.loads(text(results[0])) == {"error": {"code": "NOT_FOUND"}}


def test_the_context_tool_says_its_question_is_only_recorded_and_one_call_per_question_is_enough(api, tmp_path):
    tools, _ = run_session(api, tmp_path, [])
    tool = tools["world_get_context"]
    assert "只做记录" in tool.description and "同一问题取一次即可" in tool.description
    assert "只做记录" in tool.input_schema["properties"]["question"]["description"]


def test_only_the_0_2_and_0_3_faces_ask_for_why_answers_layer_by_layer():
    """「为什么」按主干逐层引到公司，写在 0.2 与 0.3 面的取上下文说明与服务说明里（研究报告 2026-10-15 第 1.6 节：模型默认
    只用最近两三层解释，按层点名才每层都引到）；0.1 面不动。"""
    from world_mcp import server
    for version in ("world/0.2", "world/0.3"):
        face = server.face_for(version)
        assert LAYERED_WHY in face.tools["world_get_context"][0] and "回答「为什么」按主干逐层引到公司" in face.instructions
    assert "逐层" not in server.FACE.tools["world_get_context"][0] and "逐层" not in server.FACE.instructions


# -- 启动自检（#161 R3）------------------------------------------------------------

def _start(api_url: str, tmp_path: Path, **env: str) -> subprocess.CompletedProcess:
    """直接起命令入口：该拒绝启动的情形应当很快以退出码 2 结束，不进入 stdio 会话。env 另加环境变量。"""
    return subprocess.run([sys.executable, "-m", "world_mcp.cli"], cwd=ROOT, capture_output=True, text=True,
                          timeout=60, stdin=subprocess.DEVNULL,
                          env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin", "WORLD_API_URL": api_url,
                               "WORLD_AGENT_TOKEN": TOKEN, "WORLD_MCP_LOG_DIR": str(tmp_path),
                               "WORLD_CONTRACT_VERSION": "world/0.2", **env})


def test_the_server_asks_who_the_credential_belongs_to_before_offering_tools(api, tmp_path):
    tools, _ = run_session(api, tmp_path, [])
    assert set(tools) == TOOLS and api.whoami == [f"Bearer {TOKEN}"] and api.requests == []


def test_a_read_only_credential_gets_only_the_read_tools_and_writes_never_reach_http(api, tmp_path):
    api.identity = (200, {**IDENTITY, "credential": {"access_level": "read", "expires_at": "2026-10-31T09:34:00Z"}})
    tools, results = run_session(api, tmp_path, [
        ("world_get_object", {"object_id": OBJ}),
        ("world_refresh_state", {"payload": {"title": "x"}, "declaration": DECLARATION})])
    assert set(tools) == READS
    assert not results[0].is_error and results[1].is_error
    assert json.loads(text(results[1]))["error"]["code"] == "INVALID_ARGUMENTS"
    assert [r["path"] for r in api.requests] == [f"/v1/world/objects/{OBJ}"]


def test_world_mcp_toolsets_keeps_only_the_selected_groups_and_refuses_the_rest_before_http(api, tmp_path):
    """#25：WORLD_MCP_TOOLSETS 选组，按凭证收窄之后再过滤；面外的工具不发请求就答 INVALID_ARGUMENTS。"""
    tools, results = run_session(api, tmp_path, [
        ("world_get_object", {"object_id": OBJ}),
        ("world_revise_object", {"target": {"object_id": OBJ, "revision_id": REV, "expected_version": 1},
                                 "payload": {}, "declaration": DECLARATION})], WORLD_MCP_TOOLSETS="core")
    assert set(tools) == TOOLS - {"world_revise_object"}
    assert not results[0].is_error and json.loads(text(results[1]))["error"]["code"] == "INVALID_ARGUMENTS"
    assert [r["path"] for r in api.requests] == [f"/v1/world/objects/{OBJ}"]


def test_an_unknown_toolset_stops_the_server_before_the_self_check(api, tmp_path):
    run = _start(api.url, tmp_path, WORLD_MCP_TOOLSETS="core,nope")
    assert run.returncode == 2 and "WORLD_MCP_TOOLSETS: unknown toolsets nope" in run.stderr, run.stderr[-500:]
    assert api.whoami == [] and "Traceback" not in run.stderr


def test_a_persons_own_credential_gets_the_full_face(api, tmp_path):
    """ADR-0016：一人一枚人凭证，Agent 工具用本人的凭证；自检收人的完整凭证，工具齐全。"""
    api.identity = (200, {**IDENTITY, "principal": {"principal_id": REV, "display_name": "某同事本人",
                                                    "principal_type": "human"}})
    tools, _ = run_session(api, tmp_path, [])
    assert set(tools) == TOOLS and api.whoami == [f"Bearer {TOKEN}"] and api.requests == []


def test_the_credential_may_also_come_from_world_token(api, tmp_path):
    """先读 WORLD_AGENT_TOKEN，没有就读 WORLD_TOKEN（和 world 命令行同一个变量）。"""
    tools, _ = run_session(api, tmp_path, [], token_var="WORLD_TOKEN")
    assert set(tools) == TOOLS and api.whoami == [f"Bearer {TOKEN}"]


@pytest.mark.parametrize("identity, said", [
    ((401, {"error": {"code": "UNAUTHENTICATED"}}), "invalid, expired or revoked"),
    ((403, {"error": {"code": "FORBIDDEN"}}), "no current role assignment"),
    ((502, "<html>bad gateway</html>"), "HTTP 502"),
    ((200, "not json"), "HTTP 200"),
])
def test_a_refused_or_garbled_self_check_stops_the_server_at_start(api, tmp_path, identity, said):
    api.identity = identity
    run = _start(api.url, tmp_path)
    assert run.returncode == 2 and said in run.stderr and "Traceback" not in run.stderr, run.stderr[-500:]


def test_an_unreachable_http_face_stops_the_server_at_start(tmp_path):
    run = _start("http://127.0.0.1:9", tmp_path)
    assert run.returncode == 2 and "cannot reach WORLD_API_URL" in run.stderr, run.stderr[-500:]
    assert "Traceback" not in run.stderr and TOKEN not in run.stderr


def test_a_server_older_than_whoami_keeps_the_full_face(api, tmp_path):
    api.identity = (404, {"detail": "Not Found"})
    tools, _ = run_session(api, tmp_path, [])
    assert set(tools) == TOOLS


def _checked(reply) -> tuple:
    from world_mcp import server
    with httpx.Client(base_url="http://world.test", transport=httpx.MockTransport(reply)) as http:
        return server.self_check(http, server.FACE), server.FACE


def test_self_check_narrows_a_read_only_face_and_leaves_a_full_one_alone(capsys):
    full, face = _checked(lambda request: httpx.Response(200, json=IDENTITY))
    assert full is face
    read = {**IDENTITY, "credential": {"access_level": "read", "expires_at": None}}
    narrowed, _ = _checked(lambda request: httpx.Response(200, json=read))
    assert set(narrowed.tools) == READS == set(narrowed.reads) and "只读凭证" in narrowed.instructions
    odd = {**IDENTITY, "credential": {"access_level": "admin", "expires_at": None}}
    assert set(_checked(lambda request: httpx.Response(200, json=odd))[0].tools) == READS
    kept, face = _checked(lambda request: httpx.Response(404, json={"detail": "Not Found"}))
    assert kept is face and "skipping the startup self-check" in capsys.readouterr().err


def test_self_check_takes_people_and_agents_and_refuses_the_rest(capsys):
    person = {**IDENTITY, "principal": {"principal_id": REV, "display_name": "某同事本人", "principal_type": "human"}}
    kept, face = _checked(lambda request: httpx.Response(200, json=person))
    assert kept is face

    def broken(request):
        raise httpx.ConnectError("refused", request=request)
    for reply in (lambda request: httpx.Response(200, json={**IDENTITY, "principal": {"principal_type": "service"}}),
                  lambda request: httpx.Response(200, json={**IDENTITY, "principal": {}}),
                  lambda request: httpx.Response(200, json=[]),
                  broken):
        with pytest.raises(SystemExit) as stopped:
            _checked(reply)
        assert stopped.value.code == 2
    assert capsys.readouterr().err.count("world-mcp:") == 4


# -- 启动时比客户端版本（#233）------------------------------------------------------

RUNNING = metadata.version("world-ontology")
MANIFEST = {"version": "9.9.9", "wheel": "world_ontology-9.9.9-py3-none-any.whl", "sha256": "0" * 64, "size": 1}


def test_a_different_server_version_is_noted_at_start_and_on_the_first_call_only(api, tmp_path):
    api.client_manifest = (200, MANIFEST)
    note = update.version_note(RUNNING, "9.9.9")
    run = _start(api.url, tmp_path)  # 标准输入是空的：自检、比完版本就进 stdio 会话，读到结尾即退出
    assert f"world-mcp: {note}" in run.stderr, run.stderr[-500:]
    _, (first, second) = run_session(api, tmp_path, [("world_get_object", {"object_id": OBJ})] * 2)
    assert [item.text for item in first.content[1:]] == [note] and len(second.content) == 1
    assert json.loads(text(first)) == json.loads(text(second))  # 原来的答复照旧是第一条
    assert api.client_checks == [f"Bearer {TOKEN}"] * 2 and "/v1/world/client" not in {r["path"] for r in api.requests}


@pytest.mark.parametrize("manifest", [(200, {**MANIFEST, "version": RUNNING}), (404, {"error": {"code": "NOT_FOUND"}}),
                                      (403, {"error": {"code": "FORBIDDEN"}}), (200, "not json"), (200, {"version": 9})])
def test_the_same_version_or_no_usable_manifest_adds_no_note(api, tmp_path, manifest):
    api.client_manifest = manifest
    run = _start(api.url, tmp_path)
    assert "客户端" not in run.stderr and "Traceback" not in run.stderr, run.stderr[-500:]
    _, [result] = run_session(api, tmp_path, [("world_get_object", {"object_id": OBJ})])
    assert len(result.content) == 1 and not result.is_error
