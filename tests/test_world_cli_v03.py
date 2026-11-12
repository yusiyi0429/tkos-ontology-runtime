"""tkos-world 的 0.3 Agent 面（票 #175）：TKOS_WORLD_CONTRACT_VERSION 选 tkos.world/0.3 或 auto 时打一个假的 HTTP 面。

断言子命令与 act 的动作清单等于契约 0.3 第 9.3 节的 Agent 面（登记 agent_face，与 0.2 相同），另有两个锁版契约
之外的读：事件检索 find-events（#201，ADR-0012，筛选原样作查询参数）与等我记的门 gates（#204，ADR-0013）；确认完成、
新门、重开、取消与 0.2 才有的验收通过、退回这些面外的动作与代记在发请求之前就以用法错误拒绝；每个写 prepare 再
commit、声明 0.3。
auto（契约 0.3 第 1.6 节）只在 act 之前列一个对象、按它绑定的版本声明，读不多发这一次请求；认不出（没有对象、0.1 对象）
退出码 2、列对象被拒退出码 1，都什么都不写。不设或空白就是 auto。显式选 0.1 与选 0.2 的行为由 test_world_cli.py、
test_world_cli_v02.py 原样覆盖。不连数据库，也不启动真 API。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_world_cli import FakeApi, RECEIPT, TOKEN, VERSIONS
from tests.test_world_cli_v02 import ACTIONS, COMMANDS, DECLARATION, EVENT, ISSUE_REF, OBJ, REV, TARGET, choices
from tkos_world_cli.cli import main

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = json.loads((ROOT / "docs/contracts/world-registry-0.3.json").read_text())
V01, V02, V03, AUTO = "tkos.world/0.1", "tkos.world/0.2", "tkos.world/0.3", "auto"
OUTSIDE = {item["action"] for item in REGISTRY["actions"] if not item["agent_face"]} | {"world_accept", "world_reject"}
RECORD = {"category": "meeting", "subject_refs": [f"{OBJ}@3"], "occurred_at": "2026-10-14T01:00:00Z",
          "content": {"text": "周会"}, "declaration": DECLARATION}
# 0.3 与 auto 的子命令：契约 Agent 面上的同 0.2，另有事件检索与等我记的门（都在契约之外）。
COMMANDS_03 = [*COMMANDS[:COMMANDS.index("list") + 1], "find-events", "gates",
               *COMMANDS[COMMANDS.index("list") + 1:]]
FOUND = {"items": [{"event_id": EVENT, "kind": "event.recorded", "category": "meeting"}], "next_cursor": None}
PENDING = {"contract_version": V03, "principal": {"principal_id": REV}, "gates": [], "optional": []}


def listed(version: str | None) -> tuple[int, dict]:
    """列对象的一页：首项绑定在 version 上（None 为空 scope）。"""
    items = [] if version is None else [{"object_id": OBJ, "object_type": "Mission", "version": 3,
                                          "contract_version": version}]
    return 200, {"items": items, "next_cursor": None}


class ScopeApi(FakeApi):
    """另回列对象：GET /v1/world/objects 回 scope 里的对象头，默认这个 scope 在 0.3；等我记的门回一张空清单。"""

    def __init__(self) -> None:
        super().__init__()
        self.listed: tuple[int, dict | str] = listed(V03)

    def reply(self, path, body):
        if path == "/v1/world/objects":
            return self.listed
        if path == "/v1/world/events":
            return 200, FOUND
        if path == "/v1/world/gates/pending":
            return 200, PENDING
        return super().reply(path, body)


@pytest.fixture
def api(monkeypatch):
    fake = ScopeApi()
    monkeypatch.setenv("TKOS_WORLD_API_URL", fake.url)
    monkeypatch.setenv("TKOS_WORLD_TOKEN", TOKEN)
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", V03)
    yield fake
    fake.close()


def act(action: str, params: dict, target: dict | None = None, *extra: str) -> list[str]:
    return (["act", action, "--params", json.dumps(params, ensure_ascii=False), "--reason", "Agent 面 0.3"]
            + (["--target", json.dumps(target)] if target else []) + list(extra))


# ------------------------------------------------------------------ 0.3 的面
@pytest.mark.parametrize("version", [V03, AUTO])
def test_the_0_3_cli_offers_exactly_the_contract_agent_face(api, capsys, monkeypatch, version):
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", version)
    with pytest.raises(SystemExit) as exit_:
        main(["children", OBJ])
    assert exit_.value.code == 2 and choices(capsys.readouterr().err) == COMMANDS_03
    with pytest.raises(SystemExit) as exit_:
        main(["act", "world_confirm_completion", "--params", "{}", "--reason", "不在 Agent 面上"])
    assert exit_.value.code == 2 and choices(capsys.readouterr().err) == ACTIONS
    assert api.requests == []
    face = REGISTRY["agent_face"]
    assert set(face["writes"]) == set(ACTIONS)
    assert set(face["reads"]) == {"get_object", "get_context", "get_events", "get_state", "list_objects"}


@pytest.mark.parametrize("action, target, params", [
    ("world_record_event", None, {**RECORD, "category": "correction", "supersedes_event_id": EVENT}),
    ("world_refresh_state", None, {"payload": {"title": "进展", "subject_ref": f"{OBJ}@3", "as_of": "2026-10-14T02:00:00Z",
                                               "payload_type": "execution_state", "source_event_refs": [f"event:{EVENT}"],
                                               "blocks": {"progress": {"text": "改了一半"}}}, "declaration": DECLARATION}),
    ("world_revise_object", TARGET, {"payload": {"blocks": {"plan": {"text": "先写测试"}}}, "declaration": DECLARATION}),
    ("world_start", TARGET, {"declaration": DECLARATION}),
    ("world_deliver", TARGET, {"content": {"text": "交付说明"}, "declaration": DECLARATION}),
    ("world_deliver", TARGET, {"outcome": "withdrawn", "supersedes_event_id": EVENT, "declaration": DECLARATION}),
    ("world_raise_issue", None, {"issue_ref": ISSUE_REF, "content": {"text": "排期冲突"}, "declaration": DECLARATION}),
    ("world_route_issue", None, {"issue_ref": ISSUE_REF, "to_principal_id": REV, "declaration": DECLARATION}),
    ("world_return_issue", None, {"issue_ref": ISSUE_REF, "content": {"text": "退回补齐"}, "declaration": DECLARATION}),
])
def test_each_0_3_action_prepares_then_commits_the_same_command_under_contract_0_3(api, capsys, action, target, params):
    assert main(act(action, params, target)) == 0
    assert json.loads(capsys.readouterr().out) == {"receipt_id": RECEIPT, "status": "committed"}
    prepare, commit = api.requests
    assert (prepare["path"], commit["path"]) == ("/v1/actions/prepare", "/v1/actions")
    key = prepare["body"]["idempotency_key"]
    assert prepare["body"] == {"action_type": action, "contract_version": V03, "target": target,
                               "expected_versions": [], "idempotency_key": key, "reason": "Agent 面 0.3", "params": params}
    assert len(key) >= 16 and commit["body"] == {**prepare["body"], "expected_versions": VERSIONS}


@pytest.mark.parametrize("action", sorted(OUTSIDE))
def test_actions_outside_the_0_3_agent_face_are_refused_before_any_http_call(api, capsys, action):
    with pytest.raises(SystemExit) as exit_:
        main(act(action, {"content": {"text": "x"}}, TARGET))
    assert exit_.value.code == 2 and choices(capsys.readouterr().err) == ACTIONS
    assert api.requests == []


@pytest.mark.parametrize("version", [V03, AUTO])
@pytest.mark.parametrize("action", ["world_start", "world_deliver", "world_return_issue"])
def test_on_behalf_recording_is_refused_before_any_http_call(api, capsys, monkeypatch, version, action):
    """代记只走 HTTP、不属于 Agent 面（契约 0.3 第 9.3、14 节）：auto 也在列对象之前就拒绝。"""
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", version)
    on_behalf = {"principal_id": REV, "external_record_id": "tianshu-1", "external_confirmed_at": "2026-10-14T00:00:00Z"}
    with pytest.raises(SystemExit) as exit_:
        main(act(action, {"on_behalf_of": on_behalf}, TARGET))
    assert exit_.value.code == 2 and "on_behalf_of" in capsys.readouterr().err
    assert api.requests == []


@pytest.mark.parametrize("version", [V03, AUTO])
def test_gates_reads_the_pending_gates_of_the_named_person_or_of_the_credential(api, capsys, monkeypatch, version):
    """等我记的门（#204）：--principal 原样作查询参数（命令行参数本来就是字符串）；不给就不带，由 HTTP 面按凭证本人算。
    读不问 scope 的版本；0.2 没有这个子命令。"""
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", version)
    assert main(["gates", "--principal", REV]) == 0
    assert json.loads(capsys.readouterr().out) == PENDING
    assert main(["gates"]) == 0
    assert [(r["method"], r["path"], r["query"], r["authorization"]) for r in api.requests] == [
        ("GET", "/v1/world/gates/pending", {"principal": [REV]}, f"Bearer {TOKEN}"),
        ("GET", "/v1/world/gates/pending", {}, f"Bearer {TOKEN}")]
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", V02)
    with pytest.raises(SystemExit) as exit_:
        main(["gates", "--principal", REV])
    assert exit_.value.code == 2 and choices(capsys.readouterr().err) == COMMANDS
    assert len(api.requests) == 2


# ------------------------------------------------------------------ auto：跟随 scope
@pytest.mark.parametrize("scope", [V03, V02])
def test_auto_lists_one_object_before_an_act_and_declares_the_version_it_is_bound_to(api, capsys, monkeypatch, scope):
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", AUTO)
    api.listed = listed(scope)
    assert main(act("world_record_event", RECORD)) == 0
    probe, prepare, commit = api.requests
    assert (probe["method"], probe["path"], probe["query"], probe["authorization"]) == (
        "GET", "/v1/world/objects", {"limit": ["1"]}, f"Bearer {TOKEN}")
    assert prepare["body"]["contract_version"] == commit["body"]["contract_version"] == scope
    assert main(act("world_start", {"declaration": DECLARATION}, TARGET, "--prepare-only")) == 0
    assert [r["path"] for r in api.requests[3:]] == ["/v1/world/objects", "/v1/actions/prepare"]
    assert api.requests[-1]["body"]["contract_version"] == scope


@pytest.mark.parametrize("value", [None, "", " "])
def test_an_unset_or_empty_contract_version_follows_the_scope_like_auto(api, capsys, monkeypatch, value):
    """不设或设成空白时就是 auto，同远程 MCP：面同 0.3，act 之前列一个对象、按它绑定的版本声明。0.1 的写入退役
    （#245）之后，不设版本的本机用户不再默认声明 0.1、撞 409。"""
    if value is None:
        monkeypatch.delenv("TKOS_WORLD_CONTRACT_VERSION")
    else:
        monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", value)
    api.listed = listed(V02)  # 还没升级的 scope：声明 0.2 才说明是跟随，不是钉在 0.3
    assert main(act("world_record_event", RECORD)) == 0
    assert [r["path"] for r in api.requests] == ["/v1/world/objects", "/v1/actions/prepare", "/v1/actions"]
    assert [r["body"]["contract_version"] for r in api.requests[1:]] == [V02, V02]
    with pytest.raises(SystemExit) as exit_:
        main(["children", OBJ])
    assert exit_.value.code == 2 and choices(capsys.readouterr().err) == COMMANDS_03


def test_auto_reads_do_not_ask_for_the_scope_version(api, capsys, monkeypatch):
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", AUTO)
    base = f"/v1/world/objects/{OBJ}"
    for argv in (["get", OBJ], ["state", OBJ], ["events", OBJ], ["context", OBJ, "--question", "进展？"], ["whoami"],
                 ["list", "--type", "Task"], ["find-events", "--category", "meeting"]):
        assert main(argv) == 0
    assert [(r["method"], r["path"], r["query"]) for r in api.requests] == [
        ("GET", base, {}), ("GET", base + "/state", {}), ("GET", base + "/events", {}), ("POST", base + "/context", {}),
        ("GET", "/v1/whoami", {}), ("GET", "/v1/world/objects", {"type": ["Task"]}),
        ("GET", "/v1/world/events", {"category": ["meeting"]})]


@pytest.mark.parametrize("version", [V03, AUTO])
def test_find_events_passes_each_option_as_the_query_parameter_of_the_same_name(api, capsys, monkeypatch, version):
    """事件检索（#201）：选项是 HTTP 查询参数的连字符写法，给了的原样带上（中文关键词照原样编码），不给就不带；
    返回原样打出。"""
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", version)
    given = {"category": "meeting", "occurred_from": "2026-10-20T08:00:00+08:00", "occurred_to": "2026-10-20T18:00:00Z",
             "subject": OBJ, "principal": REV, "on_behalf_of": REV, "cites": EVENT, "q": "灯塔 周会", "limit": "20",
             "cursor": "c2"}
    argv = ["find-events"] + [part for name, value in given.items() for part in (f"--{name.replace('_', '-')}", value)]
    assert main(argv) == 0 and json.loads(capsys.readouterr().out) == FOUND
    assert main(["find-events"]) == 0
    assert [(r["method"], r["path"], r["query"]) for r in api.requests] == [
        ("GET", "/v1/world/events", {name: [value] for name, value in given.items()}),
        ("GET", "/v1/world/events", {})]


def test_find_events_is_not_on_the_0_2_cli(api, capsys, monkeypatch):
    """同 MCP：事件检索只在 0.3 的面上（world-02 的五个 scope 都已是 0.3）。"""
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", V02)
    with pytest.raises(SystemExit) as exit_:
        main(["find-events"])
    assert exit_.value.code == 2 and choices(capsys.readouterr().err) == COMMANDS
    assert api.requests == []


@pytest.mark.parametrize("scope", [None, V01])
def test_auto_that_finds_no_0_2_or_0_3_object_writes_nothing(api, capsys, monkeypatch, scope):
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", AUTO)
    api.listed = listed(scope)
    assert main(act("world_record_event", RECORD)) == 2
    err = capsys.readouterr().err
    assert "no object bound to tkos.world/0.2 or tkos.world/0.3" in err and "Nothing written" in err
    assert [r["path"] for r in api.requests] == ["/v1/world/objects"]


def test_auto_whose_listing_is_refused_prints_the_refusal_and_writes_nothing(api, capsys, monkeypatch):
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", AUTO)
    api.listed = (401, {"error": {"code": "UNAUTHENTICATED"}})
    assert main(act("world_record_event", RECORD)) == 1
    out = capsys.readouterr()
    assert json.loads(out.out) == {"error": {"code": "UNAUTHENTICATED"}} and "HTTP 401" in out.err
    assert "nothing written" in out.err and [r["path"] for r in api.requests] == ["/v1/world/objects"]


def test_a_pinned_0_3_act_does_not_ask_for_the_scope_version(api):
    assert main(act("world_record_event", RECORD)) == 0
    assert [r["path"] for r in api.requests] == ["/v1/actions/prepare", "/v1/actions"]


@pytest.mark.parametrize("value", ["tkos.world/0.4", "AUTO", "Auto", "0.3", "tkos.world/auto"])
def test_an_unknown_contract_version_is_a_usage_error_before_any_http_call(api, capsys, monkeypatch, value):
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", value)
    assert main(["get", OBJ]) == 2
    err = capsys.readouterr().err
    assert "TKOS_WORLD_CONTRACT_VERSION" in err and V03 in err and AUTO in err and TOKEN not in err
    assert api.requests == []
