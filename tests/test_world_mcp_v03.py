"""tkos-world-mcp 的 0.3 Agent 面（票 #175）：TKOS_WORLD_CONTRACT_VERSION 选 tkos.world/0.3 或 auto 时，用 mcp 客户端
经 stdio 拉起 server 子进程，让它打一个假的 HTTP 面。

断言工具清单等于契约 0.3 第 9.3 节的 Agent 面（登记 agent_face，与 0.2 相同的五读八写）另加锁版契约之外的读：事件
检索 world_find_events（#201，ADR-0012）、等我记的门 world_pending_gates（#204，ADR-0013）与连接状态（#277），登记不改；确认完成、新门、
重开、取消与 0.2 才有的验收通过、退回这些面外的工具与代记在发请求之前就拒绝；名字与参数同 0.2，说明按 0.3（交付即关闭、
没有「待验收」，取对象与列对象说明 upgraded_from）；每个写工具 prepare 再 commit、声明 0.3。事件检索把筛选原样作查询
参数，等我记的门要带 principal；这些读工具只读凭证也有。auto（契约 0.3 第 1.6 节：切换
后这个 scope 的写入一律带 0.3）在自检之后列一个对象，按它绑定的版本选 0.2 或 0.3 的面；认不出（没有对象、0.1 对象、
列对象被拒、答复不成形）就启动即退出；钉死的版本不多发这一次请求；不设或空白就是 auto。不连数据库，也不启动真 API；真 API 上的 0.3
Agent 面见 test_world_agent_face_v03_db.py，事件检索见 test_world_event_search_db.py。
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

pytest.importorskip("mcp")
from tests.test_world_mcp import IDENTITY, LAYERED_WHY  # noqa: E402
from tests.test_world_mcp_v02 import (AGENT, DECLARATION, EVENT, EVENT_VIEW, HEADER, MISSION, READS, REV,  # noqa: E402
                                      SNAPSHOT, START, TARGET, TASK, TASK_VIEW, TOKEN, FakeApi as FakeApiV02, log_lines,
                                      run_session, text)
from tkos_world_mcp import tools_v02, tools_v03  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = json.loads((ROOT / "docs/contracts/world-registry-0.3.json").read_text())
REGISTRY_V02 = json.loads((ROOT / "docs/contracts/world-registry-0.2.json").read_text())
V01, V02, V03, AUTO = "tkos.world/0.1", "tkos.world/0.2", "tkos.world/0.3", "auto"
DELIVERED = "dc5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e06"
# 升级时停在已交付、此后还没有 0.3 的事件：生命周期按对照表是进行中，带 upgraded_from（契约 0.3 第 1.3 节）。
UPGRADED = {"status": "in_progress", "display_name": "进行中", "event_id": DELIVERED,
            "upgraded_from": {"contract_version": V02, "status": "delivered", "display_name": "已交付",
                              "event_id": DELIVERED}}
TASK_VIEW_03 = {**TASK_VIEW, "records": {**TASK_VIEW["records"], "lifecycle": UPGRADED},
                "protocol": {"contract_version": V03, "interpretation_status": "world_v0_3"}}
LISTED_03 = {"items": [{**HEADER, "lifecycle": UPGRADED, "contract_version": V03}], "next_cursor": None}
RECORD = {"category": "meeting", "subject_refs": [f"{TASK}@3"], "occurred_at": "2026-10-14T01:00:00Z",
          "content": {"text": "周会"}, "declaration": DECLARATION}
# 0.3 里不在 Agent 面上的动作（登记 agent_face 为否），加上 0.2 才有、0.3 去掉了的验收通过与退回。
OUTSIDE = {item["action"] for item in REGISTRY["actions"] if not item["agent_face"]} | {"world_accept", "world_reject"}
# 契约之外的非业务写入工具（ADR-0012），只在 0.3 的面上。
BEYOND = {"world_find_events", "world_pending_gates", "world_get_connection", "world_prepare_record", "world_get_action_receipt",
          "world_get_company_context", "world_get_roster"}
COMPANY_CONTEXT = {"interface_version": "tkos.world-company-context/0.1", "scope": {"scope_id": AGENT},
                   "observed_at": "2026-11-02T01:00:00Z",
                   "context_pack": {"markdown": "跨人进展正文；普通快照未经确认。", "chars": 19, "max_chars": 60000,
                                    "materials": [{"ref": f"{TASK}@3", "title": "真实读到的 Task", "blocks": [
                                        {"ref": f"{TASK}@3#definition", "empty": False, "text": "实际正文"}], "events": [EVENT_VIEW]}]},
                   "retrieval": {"inventory_complete": False, "page_materials_complete": False, "next_cursor": "company-page-2"},
                   "gaps": [{"reason": "character_budget", "omitted_refs": [f"{MISSION}@2"]}]}
# 事件检索的一页（world_event_search）：每条同取事件。
FOUND = {"items": [{**EVENT_VIEW, "content": {**EVENT_VIEW["content"], "text": "灯塔周会：定了 ModelHub 的接口"}}],
         "next_cursor": "cursor-3"}
PERSON = "5b1c7e2c-7d4f-4c1e-9a55-3a4f1c2d9e07"
PENDING = {"contract_version": V03,
           "principal": {"principal_id": PERSON, "principal_type": "human", "display_name": "某同事本人"},
           "gates": [{"object": {**HEADER, "object_type": "PeriodGoal", "lifecycle": {"status": "draft",
                                                                                      "display_name": "草稿"},
                                 "contract_version": V03},
                      "gate": {"action": "world_commit_period_goal", "display_name": "承诺周期目标", "event_kind": "commit",
                               "recorded_by": "RU DRI"},
                      "recordable": False,
                      "outcomes": [{"outcome": None, "recordable": False, "blocked_by": [{
                          "guard": "formation_anchors", "description": "goal_ref 指向的长期目标当前处于已确认",
                          "waiting_on": [{"object": {"object_id": MISSION, "object_type": "LongTermGoal", "version": 2,
                                                     "title": "单元长期目标",
                                                     "lifecycle": {"status": "draft", "display_name": "草稿"}},
                                          "gate": {"action": "world_confirm_long_term_goal",
                                                   "display_name": "确认长期目标", "recorded_by": "CEO"}}]}]}],
                      "candidate_source": {"pins": f"{TASK}@3", "event_id": None, "snapshot": None},
                      "waiting_since": {"event_id": EVENT, "recorded_at": "2026-10-09T02:11:00Z"}}],
           "optional": []}


class FakeApi(FakeApiV02):
    """回 0.3 的取对象（生命周期带 upgraded_from）；列对象回 listed（auto 按首项的 contract_version 选版本，默认这个
    scope 在 0.3）；事件检索回 FOUND；回执的结果带请求声明的版本。"""

    def __init__(self) -> None:
        super().__init__()
        self.listed: tuple[int, dict | str] = (200, LISTED_03)

    def reply(self, method: str, path: str, body: dict | None) -> tuple[int, dict | str]:
        if path == f"/v1/world/objects/{TASK}":
            return 200, TASK_VIEW_03
        if path == "/v1/world/objects":
            return self.listed
        if path == "/v1/world/events":
            return 200, FOUND
        if path == "/v1/world/gates/pending":
            return 200, PENDING
        if path == "/v1/world/company-context":
            return 200, COMPANY_CONTEXT
        if path == "/v1/world/roster":
            return 200, {"interface_version": "tkos.world-roster/0.1", "domains": [], "principals": [], "assignments": []}
        if path == f"/v1/action-receipts/{EVENT}":
            return 200, {"receipt": {"receipt_id": EVENT, "action_type": "world_record_event", "status": "committed",
                                     "actor_id": AGENT, "result": {"event_id": EVENT}}, "effects": []}
        status, reply = super().reply(method, path, body)
        if path == "/v1/actions/prepare" and status == 200 and body["action_type"] == "world_record_event":
            return 200, {"expected_versions": []}  # 0.3 外部事件只钉不可变引用。
        if path == "/v1/actions" and status == 200:
            reply = {**reply, "result": {**reply["result"], "contract_version": body["contract_version"]}}
        return status, reply


@pytest.fixture
def api():
    fake = FakeApi()
    yield fake
    fake.close()


def _start(url: str, tmp_path: Path, version: str) -> subprocess.CompletedProcess:
    """直接起命令入口：该拒绝启动的情形应当很快以退出码 2 结束，不进入 stdio 会话。"""
    return subprocess.run([sys.executable, "-m", "tkos_world_mcp.cli"], cwd=ROOT, capture_output=True, text=True,
                          timeout=60, stdin=subprocess.DEVNULL,
                          env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin", "TKOS_WORLD_API_URL": url,
                               "TKOS_WORLD_AGENT_TOKEN": TOKEN, "TKOS_WORLD_MCP_LOG_DIR": str(tmp_path),
                               "TKOS_WORLD_CONTRACT_VERSION": version})


# ------------------------------------------------------------------ 0.3 的面
def test_the_0_3_server_offers_exactly_the_contract_agent_face(api, tmp_path):
    tools, _ = run_session(api, tmp_path, [], version=V03)
    face = REGISTRY["agent_face"]
    assert face == REGISTRY_V02["agent_face"]  # 0.3 的 Agent 面与 0.2 相同（契约 0.3 第 9.3 节）
    contract = {f"world_{name}" for name in face["reads"]} | set(face["writes"])
    assert set(tools) == contract | BEYOND and len(contract) == 13 and not BEYOND & contract
    assert not OUTSIDE & set(tools) and {
        "world_confirm_completion", "world_confirm_task_plan", "world_reconfirm_mission", "world_confirm_checkpoint_change",
        "world_confirm_task_change", "world_reopen", "world_cancel"} <= OUTSIDE
    # Agent 面上的名字与参数逐个同 0.2；代记只走 HTTP，写工具的参数里没有 on_behalf_of（事件检索的 on_behalf_of 是筛选）。
    assert {name: tool.input_schema for name, tool in tools.items() if name in contract} == {
        name: schema for name, (_, schema) in tools_v02.TOOLS.items()}
    assert tools["world_find_events"].input_schema == tools_v03.TOOLS["world_find_events"][1]
    assert set(tools_v03.READS) == set(tools_v02.READS) | BEYOND
    assert not any("on_behalf_of" in tool.input_schema["properties"] for name, tool in tools.items()
                   if name not in tools_v03.READS)
    # 说明按 0.3：交付即关闭，哪个工具都不说「待验收」；改了说明的就是 DESCRIPTIONS 里那几个，其余与 0.2 逐字相同。
    said = {name: tool.description for name, tool in tools.items()}
    assert not any("待验收" in description for description in said.values())
    assert "已关闭" in said["world_deliver"] and "Task 的责任人验收" not in said["world_deliver"]
    assert "upgraded_from" in said["world_get_object"] and "upgraded_from" in said["world_list_objects"]
    assert "DRI 维护块" in said["world_revise_object"] and "Mission DRI 的 Agent" in said["world_start"]
    # 修订按凭证的主体判权，声明不给权限（10/21 天枢实测被拒后改正，各格见 test_world_v03_tianshu_permissions_db）。
    assert "谁能改按凭证的主体判" in said["world_revise_object"] and "可以修订无门对象" not in said["world_revise_object"]
    assert {name for name in contract if said[name] != tools_v02.TOOLS[name][0]} == set(tools_v03.DESCRIPTIONS)
    assert "锁版契约之外" in said["world_find_events"] and "world_find_events" in tools_v03.FACE.instructions
    assert "锁版契约之外" in said["world_pending_gates"] and "world_pending_gates" in tools_v03.FACE.instructions
    assert "锁版契约之外" in said["world_get_roster"] and "world_get_roster" in tools_v03.FACE.instructions
    assert "交付即关闭" in tools_v03.FACE.instructions and tools_v03.FACE.contract_version == V03
    # 回答「为什么」按主干逐层引到公司（研究报告 2026-10-15 第 1.6 节）：取上下文的说明与服务说明都带这句，0.2 同。
    assert LAYERED_WHY in said["world_get_context"] and "回答「为什么」按主干逐层引到公司" in tools_v03.FACE.instructions


def test_tools_outside_the_0_3_agent_face_and_on_behalf_writes_are_refused_before_any_http_call(api, tmp_path):
    on_behalf = {"principal_id": AGENT, "external_record_id": "x", "external_confirmed_at": "2026-10-14T00:00:00Z"}
    calls = [(name, {"target": TARGET, "content": {"text": "x"}}) for name in sorted(OUTSIDE | {"world_get_children"})]
    calls += [("world_deliver", {"target": TARGET, "declaration": DECLARATION, "on_behalf_of": on_behalf}),
              ("world_start", {"target": TARGET, "on_behalf_of": on_behalf}),
              ("world_record_event", {**RECORD, "action_type": "world_confirm_completion"})]
    _, results = run_session(api, tmp_path, calls, version=V03)
    assert all(result.is_error for result in results) and api.requests == []
    assert [(line["tool"], line["status"], line["error_code"]) for line in log_lines(tmp_path)] == [
        (name, None, "INVALID_ARGUMENTS") for name, _ in calls]
    assert "unknown tool world_confirm_completion" in text(results[[name for name, _ in calls].index(
        "world_confirm_completion")])


@pytest.mark.parametrize("prepared", [None, {}, {"expected_versions": [{"object_id": TASK, "expected_version": 4}]}])
def test_record_preparation_refuses_an_unexpected_baseline_without_returning_a_command(api, tmp_path, monkeypatch, prepared):
    original = api.reply

    def reply(method, path, body):
        return (200, prepared) if path == "/v1/actions/prepare" else original(method, path, body)

    monkeypatch.setattr(api, "reply", reply)
    _, results = run_session(api, tmp_path, [("world_prepare_record", RECORD)], version=V03)
    assert results[0].is_error and json.loads(text(results[0]))["error"]["code"] == "HTTP_UNEXPECTED"
    assert [request["path"] for request in api.requests] == ["/v1/actions/prepare"]


def test_each_0_3_write_prepares_then_commits_the_same_command_under_contract_0_3(api, tmp_path):
    issue_ref = f"{SNAPSHOT}@1#issues/iss-1"
    snapshot = {"title": "进展", "subject_ref": f"{TASK}@3", "as_of": "2026-10-14T02:00:00Z",
                "payload_type": "execution_state", "source_event_refs": [f"event:{EVENT}"],
                "blocks": {"progress": {"text": "改了一半"}}}
    calls = [
        ("world_record_event", {**RECORD, "idempotency_key": "mcp-v03-record-0001"}),
        ("world_refresh_state", {"payload": snapshot, "declaration": DECLARATION}),
        ("world_revise_object", {"target": TARGET, "payload": {"blocks": {"plan": {"components": [
            {"id": "p-1", "type": "plan_item", "text": "先写测试"}]}}}, "declaration": DECLARATION}),
        ("world_start", {"target": TARGET, "declaration": DECLARATION}),
        ("world_deliver", {"target": TARGET, "content": {"text": "交付说明", "artifacts": ["https://example.test/d"]},
                           "declaration": DECLARATION}),
        ("world_deliver", {"target": TARGET, "outcome": "withdrawn", "supersedes_event_id": START,
                           "declaration": DECLARATION}),
        ("world_raise_issue", {"issue_ref": issue_ref, "content": {"text": "排期冲突要人判断"}, "declaration": DECLARATION}),
        ("world_route_issue", {"issue_ref": issue_ref, "to_principal_id": AGENT, "declaration": DECLARATION}),
        ("world_return_issue", {"issue_ref": issue_ref, "content": {"text": "退回补齐"}, "declaration": DECLARATION}),
    ]
    _, results = run_session(api, tmp_path, calls, version=V03)
    assert not any(result.is_error for result in results)
    assert [(r["method"], r["path"]) for r in api.requests] == [
        ("POST", "/v1/actions/prepare"), ("POST", "/v1/actions")] * len(calls)
    for (name, arguments), prepare, commit in zip(calls, api.requests[::2], api.requests[1::2]):
        key = prepare["body"]["idempotency_key"]
        assert prepare["body"] == {
            "action_type": name, "contract_version": V03, "target": arguments.get("target"), "expected_versions": [],
            "idempotency_key": arguments.get("idempotency_key", key), "reason": "Agent write through tkos-world-mcp",
            "params": {k: v for k, v in arguments.items() if k not in {"target", "idempotency_key"}}}
        assert len(key) >= 16 and commit["body"] == {
            **prepare["body"], "expected_versions": [] if name == "world_record_event" else [
                {"object_id": TASK, "expected_version": 4}]}
    assert {result.structured_content["result"]["contract_version"] for result in results} == {V03}


def test_0_3_reads_forward_to_the_same_endpoints_and_the_log_cites_the_pre_upgrade_event(api, tmp_path):
    base = f"/v1/world/objects/{TASK}"
    _, results = run_session(api, tmp_path, [
        ("world_get_object", {"object_id": TASK}),
        ("world_list_objects", {"type": "Task", "limit": 1}),
        ("world_get_events", {"object_id": TASK, "since": "2026-10-14T08:00:00+08:00"}),
        ("world_get_state", {"object_id": TASK}),
        ("world_get_context", {"object_id": TASK, "question": "进展到哪了？"}),
    ], version=V03)
    assert [(r["method"], r["path"], r["query"]) for r in api.requests] == [
        ("GET", base, {}), ("GET", "/v1/world/objects", {"type": ["Task"], "limit": ["1"]}),
        ("GET", base + "/events", {"since": ["2026-10-14T08:00:00+08:00"]}), ("GET", base + "/state", {}),
        ("POST", base + "/context", {})]
    assert not any(result.is_error for result in results)
    assert results[0].structured_content == TASK_VIEW_03 and results[1].structured_content == LISTED_03
    got, listed = log_lines(tmp_path)[:2]
    # 升级前推出状态的事件只以引用形式出现（生命周期与 upgraded_from 里钉的事件），不算读到内容。
    assert DELIVERED in got["event_ids"] and DELIVERED not in got["read_event_ids"]
    assert f"{TASK}@3#acceptance/ac-1" in got["read_refs"] and f"{MISSION}@2" in got["refs"]
    assert listed["read_refs"] == [] and listed["event_ids"] == [DELIVERED]


def test_find_events_passes_each_filter_as_the_query_parameter_of_the_same_name(api, tmp_path):
    """事件检索（#201）：给了的筛选与分页原样作 GET /v1/world/events 的查询参数（中文关键词照原样编码），不给就不带；
    返回原样交出，运行日志把检到的事件记为读到。"""
    given = {"category": "meeting", "occurred_from": "2026-10-20T08:00:00+08:00", "occurred_to": "2026-10-20T18:00:00Z",
             "subject": TASK, "principal": AGENT, "on_behalf_of": REV, "cites": f"event:{EVENT}", "q": "灯塔 周会",
             "limit": 20, "cursor": "cursor-2"}  # cites 写成引用形式 event:<id> 也收，原样转发
    _, results = run_session(api, tmp_path, [("world_find_events", given), ("world_find_events", {})], version=V03)
    assert not any(result.is_error for result in results)
    assert [(r["method"], r["path"], r["query"]) for r in api.requests] == [
        ("GET", "/v1/world/events", {key: [str(value)] for key, value in given.items()}),
        ("GET", "/v1/world/events", {})]
    assert [result.structured_content for result in results] == [FOUND, FOUND]
    first = log_lines(tmp_path)[0]
    assert first["arguments"] == given and first["read_event_ids"] == [EVENT]


def test_pending_gates_reads_the_named_persons_list_and_needs_the_principal(api, tmp_path):
    """等我记的门（#204）：Agent 的凭证不是人，要看谁就带谁的主体 id；没给或不是 id 在发请求之前就拒绝。返回原样交出，
    对象头与上游简头不带内容，不算读到。"""
    _, results = run_session(api, tmp_path, [
        ("world_pending_gates", {"principal": PERSON}), ("world_pending_gates", {}),
        ("world_pending_gates", {"principal": "CEO"})], version=V03)
    assert [(r["method"], r["path"], r["query"], r["authorization"]) for r in api.requests] == [
        ("GET", "/v1/world/gates/pending", {"principal": [PERSON]}, f"Bearer {TOKEN}")]
    assert not results[0].is_error and results[0].structured_content == PENDING
    assert [result.is_error for result in results[1:]] == [True, True]
    lines = log_lines(tmp_path)
    assert [(line["tool"], line["status"], line["error_code"]) for line in lines] == [
        ("world_pending_gates", 200, None), ("world_pending_gates", None, "INVALID_ARGUMENTS"),
        ("world_pending_gates", None, "INVALID_ARGUMENTS")]
    assert lines[0]["read_refs"] == [] and f"{TASK}@3" in lines[0]["refs"] and EVENT in lines[0]["event_ids"]


def test_company_context_is_a_read_only_post_with_model_materials_and_honest_read_log(api, tmp_path):
    api.identity = (200, {**IDENTITY, "credential": {"access_level": "read", "expires_at": None}})
    given = {"question": "谁的接口阻塞了谁？", "max_chars": 9000, "object_limit": 20,
             "recent_days": 10, "max_events_per_object": 3, "cursor": "company-page-1"}
    tools, results = run_session(api, tmp_path, [
        ("world_get_company_context", given), ("world_get_company_context", {**given, "scope_id": AGENT})], version=V03)
    assert "world_get_company_context" in tools and not results[0].is_error and results[1].is_error
    assert len(api.requests) == 1 and api.requests[0]["path"] == "/v1/world/company-context"
    assert api.requests[0]["method"] == "POST" and api.requests[0]["body"] == given
    visible = json.loads(text(results[0]))
    assert visible["markdown"] == COMPANY_CONTEXT["context_pack"]["markdown"]
    assert visible["retrieval"]["next_cursor"] == "company-page-2"
    assert visible["gaps"] == COMPANY_CONTEXT["gaps"] and "materials" not in visible
    logged = log_lines(tmp_path)[0]
    assert logged["read_refs"] == sorted([f"{TASK}@3", f"{TASK}@3#definition"])
    assert logged["read_event_ids"] == [EVENT] and f"{MISSION}@2" not in logged["refs"]


# ------------------------------------------------------------------ auto：跟随 scope
def test_auto_lists_one_object_after_the_self_check_and_declares_the_version_it_is_bound_to(api, tmp_path):
    tools, results = run_session(api, tmp_path, [("world_record_event", RECORD)], version=AUTO)
    assert api.whoami == [f"Bearer {TOKEN}"]
    probe, prepare, commit = api.requests
    assert (probe["method"], probe["path"], probe["query"], probe["authorization"]) == (
        "GET", "/v1/world/objects", {"limit": ["1"]}, f"Bearer {TOKEN}")
    assert prepare["body"]["contract_version"] == commit["body"]["contract_version"] == V03
    assert not results[0].is_error and results[0].structured_content["result"]["contract_version"] == V03
    assert {name: tool.description for name, tool in tools.items()} == {
        name: description for name, (description, _) in tools_v03.TOOLS.items()}
    assert [line["tool"] for line in log_lines(tmp_path)] == ["world_record_event"]  # 探测不是工具调用，不进运行日志


def test_auto_in_a_scope_not_yet_upgraded_offers_the_0_2_face(api, tmp_path):
    api.listed = (200, {"items": [{**HEADER, "contract_version": V02}], "next_cursor": None})
    tools, _ = run_session(api, tmp_path, [("world_record_event", RECORD)], version=AUTO)
    assert [r["body"]["contract_version"] for r in api.requests[1:]] == [V02, V02]
    assert {name: tool.description for name, tool in tools.items()} == {
        name: description for name, (description, _) in tools_v02.TOOLS.items()}


@pytest.mark.parametrize("version", [None, "", " "])
def test_an_unset_or_empty_contract_version_follows_the_scope_like_auto(api, tmp_path, version):
    """不设或设成空白时就是 auto，同远程 MCP：自检之后列一个对象，按它绑定的版本选面。0.1 的写入退役（#245）之后，
    不设版本的本机用户不再默认拿到 0.1 的面、撞 409。"""
    api.listed = (200, {"items": [{**HEADER, "contract_version": V02}], "next_cursor": None})
    tools, results = run_session(api, tmp_path, [("world_record_event", RECORD)], version=version)
    assert [r["path"] for r in api.requests] == ["/v1/world/objects", "/v1/actions/prepare", "/v1/actions"]
    assert [r["body"]["contract_version"] for r in api.requests[1:]] == [V02, V02] and not results[0].is_error
    assert {name: tool.description for name, tool in tools.items()} == {
        name: description for name, (description, _) in tools_v02.TOOLS.items()}


def test_auto_narrows_the_face_it_picked_for_a_read_only_credential(api, tmp_path):
    api.identity = (200, {**IDENTITY, "credential": {"access_level": "read", "expires_at": None}})
    tools, results = run_session(api, tmp_path, [("world_record_event", RECORD)], version=AUTO)
    assert set(tools) == READS | BEYOND and results[0].is_error  # 两个契约之外的读都是读工具，只读凭证也有
    assert [r["path"] for r in api.requests] == ["/v1/world/objects"]
    assert tools["world_get_object"].description == tools_v03.TOOLS["world_get_object"][0]


def test_auto_checks_the_credential_before_it_asks_for_the_scope_version(api, tmp_path):
    api.identity = (200, {**IDENTITY, "principal": {"principal_id": REV, "display_name": "某个服务",
                                                    "principal_type": "service"}})
    run = _start(api.url, tmp_path, AUTO)
    assert run.returncode == 2 and "neither a person nor an Agent" in run.stderr, run.stderr[-500:]
    assert api.requests == []


@pytest.mark.parametrize("listed, said", [
    ((200, {"items": [], "next_cursor": None}), "no object bound to tkos.world/0.2 or tkos.world/0.3"),
    ((200, {"items": [{**HEADER, "contract_version": V01}], "next_cursor": None}), "no object bound to"),
    ((200, "not json"), "no object bound to"),
    ((404, {"detail": "Not Found"}), "answered HTTP 404"),
    ((403, {"error": {"code": "FORBIDDEN"}}), "answered HTTP 403"),
])
def test_auto_that_cannot_tell_the_scope_version_stops_the_server_at_start(api, tmp_path, listed, said):
    api.listed = listed
    run = _start(api.url, tmp_path, AUTO)
    assert run.returncode == 2 and said in run.stderr and "TKOS_WORLD_CONTRACT_VERSION" in run.stderr, run.stderr[-500:]
    assert "Traceback" not in run.stderr and TOKEN not in run.stderr
    assert [r["path"] for r in api.requests] == ["/v1/world/objects"]


def test_auto_stops_at_start_when_the_http_face_goes_away_after_the_self_check(api, tmp_path):
    api.unreachable = True  # whoami 还答，之后的请求不答就断开
    run = _start(api.url, tmp_path, AUTO)
    assert run.returncode == 2 and "cannot reach TKOS_WORLD_API_URL" in run.stderr, run.stderr[-500:]
    assert "Traceback" not in run.stderr


@pytest.mark.parametrize("version, count", [(V02, 13), (V03, 20)])  # 0.3 另有契约之外的七个非业务写入工具。
def test_a_pinned_version_does_not_ask_for_the_scope_version(api, tmp_path, version, count):
    tools, _ = run_session(api, tmp_path, [], version=version)
    assert len(tools) == count and api.requests == []


@pytest.mark.parametrize("version", ["tkos.world/0.4", "AUTO", "Auto", "0.3", "tkos.world/auto"])
def test_an_unknown_contract_version_stops_the_server_at_start(version, tmp_path):
    run = _start("http://127.0.0.1:9", tmp_path, version)
    assert run.returncode == 2, run.stderr[-500:]
    assert "TKOS_WORLD_CONTRACT_VERSION" in run.stderr and V03 in run.stderr and AUTO in run.stderr
    assert "Traceback" not in run.stderr and TOKEN not in run.stderr and list(tmp_path.iterdir()) == []
