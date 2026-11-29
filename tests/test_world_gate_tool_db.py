"""world-gate（#217，ADR-0014）经真 API 在隔离栈上走一遍：每条命令都像本人那样跑（终端、粘贴凭证、输入 y），请求由
真服务判权、提交。

一个随机 tenant 的 scope：公司与两个责任单元（u1、u2），CEO 在各分区持 CEO，两位 DRI 各持本单元 DOMAIN_DRI，u1 另有
Mission DRI 与 IC，一个 Agent。升级前在 0.2 里建骨架、确认公司长期目标；照原地升级切到 0.3 之后，建两个单元的长期目标
（草稿）、周期目标（草稿）、u1 的 Mission（带 Task 全景，已指派）与一条公司复盘。

- 主干一路过门：CEO 确认 u1 长期目标 → u1 DRI 承诺周期目标 → CEO 确认 → Mission DRI 承诺 Mission → u1 DRI 确认；
  每一步读回状态。
- 复盘确认、登记与撤销委托：读回公司复盘已确认、委托生效后又撤掉。
- 拒绝：Agent 的凭证在核对凭证时停下，什么都不发；u2 的长期目标还是草稿时承诺 u2 周期目标，服务端预检回 INVALID_STATE，
  对象不变；命令写的版本不是对象现在的版本，在预检之前停下。
- 代记模式（#223，ADR-0015）：u2 DRI 没委托时 Agent 代记被拒；人的凭证在代记模式里不收；u2 DRI 用本人模式委托门族与
  u2 分区之后，Agent 代 u2 DRI 承诺周期目标，事件的记录者是 Agent、被代记的是 u2 DRI、外部确认照填。
- 对话里确认（ADR-0016，一人一枚人凭证）：Agent 的凭证不收；u1 DRI 本人的凭证建 Mission（带 Task 全景）、指派 Owner，
  Owner 本人的凭证承诺它；记录者都是本人，门事件里写着本人的原话。
- 第三批（#217）：CEO 给 Strategy 开一轮、指定 u1 DRI，u1 DRI 记 Agreement，CEO 确认，Strategy 生效；CEO 标记已成立的
  Mission 为核心战役；Mission 下的一个 Task：Task DRI 确认计划与治理点变更，改了工作结果后 Mission DRI 确认改动，Task DRI
  确认完成，Mission DRI 重开、取消。每一步都读回状态与记录者。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from memory_service_runtime.governed import db
from tests.test_world_v03_lifecycle_db import World, _install, provision
from tests.world_v03_fixture import DOCS, World03, upgrade
from world_gate import cli

pytestmark = [pytest.mark.db, pytest.mark.owner]

SPEC = {
    "domains": {"company": "合成公司域", "u1": "合成责任单元 u1", "u2": "合成责任单元 u2"},
    "principals": {
        "ceo": {"type": "human", "display_name": "Synthetic CEO", "roles": {"company": ["CEO"], "u1": ["CEO"], "u2": ["CEO"]}},
        "dri": {"type": "human", "display_name": "Synthetic u1 DRI", "roles": {"u1": ["DOMAIN_DRI"]}},
        "dri2": {"type": "human", "display_name": "Synthetic u2 DRI", "roles": {"u2": ["DOMAIN_DRI"]}},
        "owner": {"type": "human", "display_name": "Synthetic Mission DRI", "roles": {"u1": ["OWNER", "IC"]}},
        "ic": {"type": "human", "display_name": "Synthetic IC", "roles": {"u1": ["IC"]}},
        "agent": {"type": "agent", "display_name": "Synthetic agent", "roles": {"u1": ["AGENT"], "company": ["AGENT"]}}},
    "notes": "#217 world-gate（合成数据）",
}


class Tty:
    def isatty(self) -> bool:
        return True


class Client:
    """world-gate 的 HTTP 客户端换成真应用的 TestClient：请求照样带凭证、走真判权。"""

    def __init__(self, base: str, token: str):
        from fastapi.testclient import TestClient
        from memory_service_app.main import app
        self.client = TestClient(app, headers={"Authorization": f"Bearer {token}"})

    def call(self, method: str, path: str, body=None):
        response = self.client.request(method, path, json=body)
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, response.text


def _moment(**delta) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat(timespec="seconds")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-gate")
    spec = {**SPEC, "tenant_id": f"runtime-acceptance-world-gate-{uuid4().hex[:12]}"}
    (tmp / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    patch.setattr(provision, "DOCS", DOCS)
    patch.setattr(sys, "argv", ["provision.py", str(tmp / "spec.json"), str(tmp / "out")])
    try:
        provision.main()
        ids, tokens = _install(tmp / "out", tmp)
        pid = {key: p["principal_id"] for key, p in ids["principals"].items()}
        w = World(ids, tokens)
        made = {"company": w.create("ceo", "Company", "company", {"title": "合成公司"})["object_id"]}
        made["strategy"] = w.create("ceo", "Strategy", "company", {
            "title": "合成战略", "parent_ref": w.ref(made["company"]),
            "blocks": {"responsibility_structure": {"text": "两个责任单元。", "components": [
                {"id": unit, "type": "unit_entry", "text": unit} for unit in ("u1", "u2")]}}})["object_id"]
        for unit, dri in (("u1", "dri"), ("u2", "dri2")):
            made[unit] = w.create("ceo", "ResponsibilityUnit", unit, {
                "title": f"合成单元 {unit}", "unit_kind": "domain",
                "architecture_ref": f"{w.ref(made['strategy'])}#responsibility_structure/{unit}",
                "blocks": {"definition": {"text": "合成责任单元。"}}})["object_id"]
            w.act("ceo", "world_assign", made[unit], {"principal_id": pid[dri]})
        made["company.goal"] = w.create("ceo", "LongTermGoal", "company", {
            "title": "合成公司长期目标", "scope": "company", "horizon": "2028",
            "parent_ref": w.ref(made["company"])})["object_id"]
        w.act("ceo", "world_confirm_long_term_goal", made["company.goal"], {"outcome": "accepted"})
        upgrade(ids, tmp)
        w = World03(ids, tokens)
        for unit, dri in (("u1", "dri"), ("u2", "dri2")):
            made[f"{unit}.goal"] = w.create(dri, "LongTermGoal", unit, {
                "title": f"合成 {unit} 长期目标", "scope": "unit", "horizon": "2027", "parent_ref": w.ref(made[unit]),
                "goal_ref": w.ref(made["company.goal"])})["object_id"]
            made[f"{unit}.pg"] = w.create(dri, "PeriodGoal", unit, {
                "title": f"合成 {unit} 本期目标", "period": "2040-10", "goal_ref": w.ref(made[f"{unit}.goal"])})["object_id"]
        made["mission"] = w.create("dri", "Mission", "u1", {
            "title": "合成 Mission", "goal_ref": w.ref(made["u1.pg"]),
            "blocks": {"mission_plan": {"text": "Play：合成打法。"}, "execution_plan": {"components": [
                {"id": "t01", "type": "plan_item", "text": "Task 1：合成", "attributes": {"responsible": pid["ic"]}}]}}})[
            "object_id"]
        w.act("dri", "world_assign", made["mission"], {"principal_id": pid["owner"]})
        meeting = w.act("ceo", "world_record_event", params={
            "category": "review", "subject_refs": [w.ref(made["company"])], "occurred_at": _moment(hours=-1),
            "content": {"text": "合成：月度复盘会"}})["event_id"]
        made["review"] = w.act("ceo", "world_refresh_state", params={"payload": {
            "title": "合成：公司复盘", "subject_ref": w.ref(made["company"]), "as_of": _moment(minutes=-30),
            "period": "2040-09", "payload_type": "company_review", "source_event_refs": [f"event:{meeting}"],
            "blocks": {"results": {"text": "合成：上期结果"}}}})["object_id"]
        yield SimpleNamespace(ids=ids, w=w, made=made, pid=pid, tokens=tokens, tmp=tmp)
    finally:
        db._close_pool()
        patch.undo()


def gate(world, who: str, *argv: str, answer: str = "y") -> tuple[int, str]:
    """像本人那样跑一条 world-gate：终端、粘贴自己的凭证、输入回答。返回 (退出码, 输出)。"""
    lines: list[str] = []
    errors: list[str] = []
    stderr = sys.stderr

    class Capture:
        def write(self, text):
            errors.append(text)

        def flush(self):
            pass

    sys.stderr = Capture()
    try:
        code = cli.main(["--api", "http://testserver", *argv], stdin=Tty(), http=Client,
                        secret=lambda prompt: world.tokens[who], ask=lambda prompt: answer, say=lines.append,
                        state_path=world.tmp / f"gate-state-{who}.json")
    finally:
        sys.stderr = stderr
    return code, "\n".join(lines + errors)


def status(world, oid: str) -> str:
    return world.w.read(oid)["records"]["lifecycle"]["status"]


def version(world, oid: str) -> int:
    return world.w.read(oid)["business"]["version"]


def test_an_agent_credential_is_stopped_at_the_credential_check(world) -> None:
    code, out = gate(world, "agent", "confirm", f"{world.made['u1.goal']}@1", "--accept")
    assert code == 1 and "Agent" in out and status(world, world.made["u1.goal"]) == "draft"


def test_a_commitment_before_the_long_term_goal_is_confirmed_is_refused_by_the_service(world) -> None:
    pg = world.made["u2.pg"]
    code, out = gate(world, "dri2", "commit", f"{pg}@1")
    assert code == 1 and "服务端预检没通过：HTTP 409 INVALID_STATE" in out and status(world, pg) == "draft"


def test_a_command_for_another_version_stops_before_the_service_is_asked(world) -> None:
    code, out = gate(world, "ceo", "confirm", f"{world.made['u1.goal']}@2", "--accept")
    assert code == 1 and "现在是第 1 版，命令写的是第 2 版" in out


def test_the_spine_passes_its_gates_one_command_at_a_time(world) -> None:
    made = world.made
    assert gate(world, "ceo", "confirm", f"{made['u1.goal']}@1", "--accept")[0] == 0
    assert status(world, made["u1.goal"]) == "confirmed"
    code, out = gate(world, "dri", "commit", f"{made['u1.pg']}@1")
    assert code == 0 and "已记上：事件" in out and status(world, made["u1.pg"]) == "committed"
    assert gate(world, "ceo", "confirm", f"{made['u1.pg']}@1", "--accept")[0] == 0
    assert status(world, made["u1.pg"]) == "confirmed"
    mission = f"{made['mission']}@{version(world, made['mission'])}"
    assert gate(world, "owner", "commit", mission)[0] == 0 and status(world, made["mission"]) == "committed"
    assert gate(world, "dri", "confirm", mission, "--accept")[0] == 0 and status(world, made["mission"]) == "established"
    # 已经记过的门再跑一次：服务端按状态拒，什么都不多写
    code, out = gate(world, "ceo", "confirm", f"{made['u1.goal']}@1", "--accept")
    assert code == 1 and "INVALID_STATE" in out and status(world, made["u1.goal"]) == "confirmed"


def test_a_return_sends_the_period_goal_back_to_draft_with_its_reason(world) -> None:
    pg = world.made["u2.pg"]
    assert gate(world, "ceo", "confirm", f"{world.made['u2.goal']}@1", "--accept")[0] == 0
    assert gate(world, "dri2", "commit", f"{pg}@1")[0] == 0 and status(world, pg) == "committed"
    code, out = gate(world, "ceo", "confirm", f"{pg}@1", "--return", "--note", "合成：先补验收标准")
    assert code == 0 and status(world, pg) == "draft"
    events = world.w.clients["ceo"].get(f"/v1/world/objects/{pg}/events").json()["events"]
    returned = [event for event in events if event["action"] == "world_confirm_period_goal"]
    assert returned[-1]["outcome"] == "returned" and returned[-1]["content"]["text"] == "合成：先补验收标准"


def proxy(world, who: str, *argv: str, monkeypatch) -> tuple[int, str]:
    """像本人的 Agent 那样跑代记模式：不是终端，凭证取 TKOS_WORLD_AGENT_TOKEN（这里放 who 的凭证），不粘贴、不问 y。"""
    lines: list[str] = []
    errors: list[str] = []
    stderr = sys.stderr

    class NoTty:
        def isatty(self) -> bool:
            return False

    class Capture:
        def write(self, text):
            errors.append(text)

        def flush(self):
            pass

    def never(prompt: str) -> str:
        raise AssertionError(f"代记模式不该问：{prompt}")

    monkeypatch.setenv("TKOS_WORLD_AGENT_TOKEN", world.tokens[who])
    sys.stderr = Capture()
    try:
        code = cli.main(["--api", "http://testserver", *argv], stdin=NoTty(), http=Client, secret=never, ask=never,
                        say=lines.append, state_path=world.tmp / f"gate-state-proxy-{who}.json")
    finally:
        sys.stderr = stderr
    return code, "\n".join(lines + errors)


def test_the_persons_agent_records_a_gate_on_behalf_after_the_person_delegates(world, monkeypatch) -> None:
    """#223：u2 的周期目标刚被退回草稿（上一条测试），公司复盘还没确认（下一条才确认；确认之后不带复盘引用的承诺会被形成锚定拦下）。u2 DRI 没委托时 Agent 代记被拒；u2 DRI 用本人模式把门族、u2
    分区委托给 Agent 之后，Agent 代 u2 DRI 承诺；事件记下记录者是 Agent、被代记的是 u2 DRI，外部确认照填。"""
    pg, dri2, agent = world.made["u2.pg"], world.pid["dri2"], world.pid["agent"]
    record = f"claude-code:合成会话:{pg}@1"
    argv = ("commit", f"{pg}@1", "--for", dri2, "--record", record)
    code, out = proxy(world, "agent", *argv, monkeypatch=monkeypatch)
    assert code == 1 and "没有能用的委托" in out and status(world, pg) == "draft"
    code, out = proxy(world, "dri2", *argv, monkeypatch=monkeypatch)  # 人的凭证在代记模式里不收
    assert code == 1 and "这是人" in out and status(world, pg) == "draft"
    until = (datetime.now(timezone(timedelta(hours=8))) + timedelta(days=1)).isoformat(timespec="seconds")
    assert gate(world, "dri2", "delegate", "--to", agent, "--families", "gate",
                "--domains", world.ids["domains"]["u2"], "--until", until)[0] == 0
    code, out = proxy(world, "agent", *argv, monkeypatch=monkeypatch)
    assert code == 0 and "已记上：事件" in out and status(world, pg) == "committed"
    events = world.w.clients["ceo"].get(f"/v1/world/objects/{pg}/events").json()["events"]
    [event] = [item for item in events if item["action"] == "world_commit_period_goal"][-1:]
    assert event["principal"]["principal_id"] == agent and event["principal"]["principal_type"] == "agent"
    assert event["on_behalf_of"]["principal_id"] == dri2
    assert event["external_confirmation"]["external_record_id"] == record
    confirmed = datetime.fromisoformat(event["external_confirmation"]["external_confirmed_at"])
    assert confirmed <= datetime.fromisoformat(event["recorded_at"])


def test_a_company_review_is_confirmed(world) -> None:
    review = world.made["review"]
    company = world.made["company"]
    assert world.w.read(company)["records"]["confirmed_review"] is None
    code, out = gate(world, "ceo", "confirm-review", f"{review}@1")
    assert code == 0 and "已记上：事件" in out
    assert world.w.read(company)["records"]["confirmed_review"]["snapshot"]["object_id"] == review


def test_a_delegation_is_granted_and_revoked(world) -> None:
    unit = world.made["u1"]  # 对象的读回只列覆盖它所在分区的委托：这条只给 u1
    until = (datetime.now(timezone(timedelta(hours=8))) + timedelta(days=1)).isoformat(timespec="seconds")
    code, out = gate(world, "ceo", "delegate", "--to", world.pid["agent"], "--families", "gate,lifecycle",
                     "--domains", world.ids["domains"]["u1"], "--until", until)
    assert code == 0
    [delegation] = [item for item in world.w.read(unit)["identity"]["delegations"]
                    if item["delegate"]["principal_id"] == world.pid["agent"]]
    assert delegation["families"] == ["gate", "lifecycle"] and delegation["domain_ids"] == [world.ids["domains"]["u1"]]
    assert gate(world, "ceo", "revoke-delegation", delegation["event_id"])[0] == 0
    assert not [item for item in world.w.read(unit)["identity"]["delegations"]
                if item["delegate"]["principal_id"] == world.pid["agent"]]


def chat(world, who: str, *argv: str, said: str, monkeypatch) -> tuple[int, str]:
    """像 Agent 那样跑对话里确认（ADR-0016）：不是终端，凭证取 TKOS_WORLD_TOKEN（这里放 who 的凭证），带本人的原话，
    不粘贴、不问 y。"""
    lines: list[str] = []
    errors: list[str] = []
    stderr = sys.stderr

    class NoTty:
        def isatty(self) -> bool:
            return False

    class Capture:
        def write(self, text):
            errors.append(text)

        def flush(self):
            pass

    def never(prompt: str) -> str:
        raise AssertionError(f"对话里确认不该问：{prompt}")

    monkeypatch.delenv("TKOS_WORLD_AGENT_TOKEN", raising=False)
    monkeypatch.setenv("TKOS_WORLD_TOKEN", world.tokens[who])
    sys.stderr = Capture()
    try:
        code = cli.main(["--api", "http://testserver", *argv, "--confirmed", said], stdin=NoTty(), http=Client,
                        secret=never, ask=never, say=lines.append, state_path=world.tmp / f"gate-state-chat-{who}.json")
    finally:
        sys.stderr = stderr
    return code, "\n".join(lines + errors)


def test_a_person_creates_assigns_and_commits_after_confirming_in_chat(world, monkeypatch) -> None:
    """ADR-0016：u1 的周期目标前面已确认。Agent 的凭证在这里不收；u1 DRI 在对话里确认后，Agent 用 u1 DRI 本人的凭证建
    一个带 Task 全景的 Mission、指派 Owner；Owner 在对话里确认后，Agent 用 Owner 的凭证承诺它。记录者都是本人，承诺
    事件里写着 Owner 的原话。"""
    pg, owner, domain = world.made["u1.pg"], world.pid["owner"], world.ids["domains"]["u1"]
    path = world.tmp / "chat-mission.json"
    path.write_text(json.dumps({"title": "合成 Mission（对话里确认）", "goal_ref": f"{pg}@{version(world, pg)}",
                                "blocks": {"execution_plan": {"components": [
                                    {"id": "t01", "type": "plan_item", "text": "Task 1：合成",
                                     "attributes": {"responsible": world.pid["ic"]}}]}}}, ensure_ascii=False),
                    encoding="utf-8")
    create = ("create", "Mission", "--domain", domain, "--payload", str(path))
    code, out = chat(world, "agent", *create, said="确认，建这个 Mission", monkeypatch=monkeypatch)
    assert code == 1 and "这是 Agent" in out
    code, out = chat(world, "dri", *create, said="确认，建这个 Mission", monkeypatch=monkeypatch)
    assert code == 0 and "新对象：" in out, out
    mission = out.split("新对象：")[1].split("（")[0].strip()
    code, out = chat(world, "dri", "assign", f"{mission}@{version(world, mission)}", "--to", owner,
                     said="确认，Owner 是他", monkeypatch=monkeypatch)
    assert code == 0 and "已记上：事件" in out, out
    code, out = chat(world, "owner", "commit", f"{mission}@{version(world, mission)}", said="确认，就按这一版立项",
                     monkeypatch=monkeypatch)
    assert code == 0 and status(world, mission) == "committed", out
    events = world.w.clients["ceo"].get(f"/v1/world/objects/{mission}/events").json()["events"]
    by_action = {event["action"]: event for event in events}
    assert by_action["world_create_object"]["principal"]["principal_id"] == world.pid["dri"]
    assert by_action["world_assign"]["principal"]["principal_id"] == world.pid["dri"]
    commit = by_action["world_commit_mission"]
    assert commit["principal"]["principal_id"] == owner and commit["principal"]["principal_type"] == "human"
    assert commit["on_behalf_of"] is None and "本人在对话里确认：确认，就按这一版立项" in commit["content"]["text"]


# ------------------------------------------------------------------ 第三批（#217）
def _recorders(world, oid: str, *kinds: str) -> dict[str, str]:
    """对象上这几种事件的记录者：事件种类 -> 主体 id（同一种记了几次取最后一次）；都不是代记。"""
    events = world.w.clients["ceo"].get(f"/v1/world/objects/{oid}/events").json()["events"]
    assert all(event["on_behalf_of"] is None for event in events if event["kind"] in kinds)
    return {event["kind"]: event["principal"]["principal_id"] for event in events if event["kind"] in kinds}


def test_a_strategy_round_and_a_core_battle_mark_are_recorded_one_command_at_a_time(world) -> None:
    """Strategy 前面一直是草稿：CEO 开一轮指定 u1 DRI，u1 DRI 记 Agreement（本轮只他一人，记完即已同意），CEO 确认即生效。
    Mission 前面已成立，CEO 标记它为核心战役。"""
    made, pid = world.made, world.pid
    strategy = f"{made['strategy']}@{version(world, made['strategy'])}"
    code, out = gate(world, "ceo", "open-round", strategy, "--to", pid["dri"])
    assert code == 0 and status(world, made["strategy"]) == "draft", out
    code, out = gate(world, "dri", "agree", strategy, "--note", "合成：同意这一版")
    assert code == 0 and status(world, made["strategy"]) == "agreed", out
    code, out = gate(world, "ceo", "confirm", strategy, "--accept")
    assert code == 0 and status(world, made["strategy"]) == "effective", out
    assert gate(world, "ceo", "mark-core", f"{made['mission']}@{version(world, made['mission'])}",
                "--note", "合成：本月的核心战役")[0] == 0
    assert _recorders(world, made["strategy"], "assign", "agreement", "confirm") == {
        "assign": pid["ceo"], "agreement": pid["dri"], "confirm": pid["ceo"]}
    assert _recorders(world, made["mission"], "core_battle.marked") == {"core_battle.marked": pid["ceo"]}


def test_a_task_passes_its_gates_and_its_lifecycle_one_command_at_a_time(world) -> None:
    """Mission 前面已成立。Mission DRI 建一个带治理点的 Task、指派给 IC。Task DRI 确认计划，再确认治理点变更（没写判断人
    的治理点由 Task DRI 本人记）；开始之后改了工作结果，Mission DRI 确认改动；Task DRI 确认完成；Mission DRI 重开、取消。"""
    w, made, pid = world.w, world.made, world.pid
    task = w.act("owner", "world_create_object", params={
        "domain_id": world.ids["domains"]["u1"], "object_type": "Task", "payload": {
            "title": "合成 Task（world-gate 第三批）", "parent_ref": w.ref(made["mission"]), "blocks": {
                "definition": {"components": [{"id": "out-1", "type": "outcome", "text": "合成：工作结果"}]},
                "task_plan": {"components": [{"id": "gp-1", "type": "governance_point", "text": "合成：上线前由人把关"}]}}}})[
        "object_id"]
    w.act("owner", "world_assign", task, {"principal_id": pid["ic"]})

    def pin() -> str:
        return f"{task}@{version(world, task)}"

    assert gate(world, "ic", "confirm-plan", pin(), "--note", "合成：计划已核对")[0] == 0
    code, out = gate(world, "ic", "confirm-checkpoint", pin(), "--checkpoint", f"{pin()}#task_plan/gp-1",
                     "--purpose", "合成：上线前由人把关", "--evidence", "合成：已有自动化回归记录",
                     "--risk", "合成：边界场景没人看", "--fallback", "合成：出问题回滚到上一版")
    assert code == 0, out
    w.act("ic", "world_start", task)
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"definition": {"components": [
        {"id": "out-1", "type": "outcome", "text": "合成：改后的工作结果"}]}}}})
    code, out = gate(world, "ic", "complete", pin(), "--link", "https://example.invalid/acceptance.pdf")
    assert code == 1 and "task_change_confirmed" in out and status(world, task) == "in_progress"  # 改动还没确认
    assert gate(world, "owner", "confirm-change", pin(), "--note", "合成：改后的结果可以")[0] == 0
    code, out = gate(world, "ic", "complete", pin(), "--link", "https://example.invalid/acceptance.pdf",
                     "--note", "合成：做完了")
    assert code == 0 and status(world, task) == "closed", out
    code, out = gate(world, "owner", "reopen", pin(), "--link", "https://example.invalid/review.pdf",
                     "--note", "合成：验收没过")
    assert code == 0 and status(world, task) == "in_progress", out
    code, out = gate(world, "owner", "cancel", pin(), "--note", "合成：这一项不做了")
    assert code == 0 and status(world, task) == "cancelled", out
    expected = {"plan.confirmed": pid["ic"], "checkpoint_change.confirmed": pid["ic"], "start": pid["ic"],
                "task_change.confirmed": pid["owner"], "complete": pid["ic"], "reopen": pid["owner"],
                "cancel": pid["owner"]}
    assert _recorders(world, task, *expected) == expected


# ------------------------------------------------------------------ 门回应的请求（#208）
def test_a_confirmation_answering_a_request_is_found_from_the_request(world) -> None:
    """u1 的周期目标前面已确认。u1 DRI 建一个 Mission、指派 Owner，Owner 承诺后记一条「请求」外部事件请 u1 DRI 确认（约定的
    写法：首行【请求】）；u1 DRI 用 --request 回应它记确认。按 cites 查请求，取到请求本身与这条确认；取上下文的事件行里两条
    都写着记录者。"""
    w, made, pid = world.w, world.made, world.pid
    mission = w.act("dri", "world_create_object", params={
        "domain_id": world.ids["domains"]["u1"], "object_type": "Mission", "payload": {
            "title": "合成 Mission（请求）", "goal_ref": w.ref(made["u1.pg"]), "blocks": {"execution_plan": {"components": [
                {"id": "t01", "type": "plan_item", "text": "Task 1：合成", "attributes": {"responsible": pid["ic"]}}]}}}})[
        "object_id"]
    w.act("dri", "world_assign", mission, {"principal_id": pid["owner"]})
    w.act("owner", "world_commit_mission", mission)
    pin = f"{mission}@{version(world, mission)}"
    request = w.act("owner", "world_record_event", params={
        "category": "other", "subject_refs": [w.ref(mission)], "occurred_at": _moment(minutes=-1),
        "content": {"text": f"【请求】确认 Mission（立项） {pin} 截止 2040-10-31\n合成：请 u1 DRI 确认立项"}})["event_id"]
    code, out = gate(world, "dri", "confirm", pin, "--accept", "--request", request)
    assert code == 0 and status(world, mission) == "established", out
    found = w.clients["ceo"].get("/v1/world/events", params={"cites": request}).json()["items"]
    [confirm] = [item for item in found if item["action"] == "world_confirm_mission"]
    assert {item["event_id"] for item in found} == {request, confirm["event_id"]}
    assert [ref["ref"] for ref in confirm["content"]["refs"]] == [f"event:{request}"]  # 读回的引用是钉住的形式
    markdown = w.clients["ceo"].post(f"/v1/world/objects/{mission}/context",
                                     json={"question": "合成：谁请的、谁确认的"}).json()["context_pack"]["markdown"]
    for event_id, who in ((request, "Synthetic Mission DRI"), (confirm["event_id"], "Synthetic u1 DRI")):
        lines = [line for line in markdown.splitlines() if event_id in line]
        assert any(who in line for line in lines), (event_id, lines)
