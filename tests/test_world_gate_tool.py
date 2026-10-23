"""tkos-gate（#217，ADR-0014）：人用的门命令。用假服务，不连库、不起服务；经真 API 的一遍见 test_world_gate_tool_db.py。

- 只在终端里由本人运行：标准输入不是终端就拒绝，凭证都不问；参数写错在粘贴之前就停；Agent 与只读凭证说明原因后停下。
- 钉内容版本：命令写的 `<id>@<版本>` 是 business.version，对象不是这一版就停；expected_version 取现读的对象版本。
- 每个发到 prepare 与提交的请求都按仓库的 0.3 模型成立（信封与各动作的参数）。
- 先 prepare、本人输入 y 才提交；不是 y 什么都不写；请求先记下，中断后原样重发；凭证不打印、不落盘。记下的回执与
  请求只给同一个人用：同一台机器上换了人的凭证跑同一条命令，照常预检、问 y，记在这个人名下。
- 代记模式（#223，ADR-0015）：加 --for、--record 由本人的 Agent 运行，不要终端、不问 y；只收 Agent 的完整凭证；
  请求带 on_behalf_of，外部确认时刻由工具现打；参数不全在发请求之前就停；没有委托时说明怎样登记；中断后重发带原来的时刻。
- 对话里确认（ADR-0016，一人一枚人凭证）：加 --confirmed <本人的原话> 由 Agent 运行，不要终端、不问 y；凭证取存好的
  那一枚，只收人的完整凭证；门事件写上原话；建对象、指派也走这条路；不在终端里时只读查看用存好的凭证。
- 第三批（#217）：Strategy 的开轮、Agreement、确认，标记核心战役，Task 的三道门，确认完成、重开、取消，每条命令发出的
  请求都过 0.3 模型；本人模式与对话里确认都能记；参数不全（没有证据、重开或取消没写理由、本轮责任人重复、治理点引用
  形式不对、四项说明空着）在粘贴凭证之前停；「等我记的门」给出这些门的整行命令，没有命令的门说明没有。
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from io import BytesIO
import os
from pathlib import Path
import stat

import pytest

from memory_service_runtime.governed.models import ActionRequest
from memory_service_runtime.governed import world_v03_models as models
from tkos_world_gate import cli
from tkos_world_cli import user_agent

V03 = "tkos.world/0.3"
TOKEN = "gate-test-credential-0123456789"
PG = "11111111-1111-4111-8111-111111111111"
LTG = "22222222-2222-4222-8222-222222222222"
MISSION = "33333333-3333-4333-8333-333333333333"
SNAP = "44444444-4444-4444-8444-444444444444"
REVIEW = "55555555-5555-4555-8555-555555555555"
AGENT = "66666666-6666-4666-8666-666666666666"
DOMAIN = "77777777-7777-4777-8777-777777777777"
DELEGATION = "88888888-8888-4888-8888-888888888888"
NEW = "bbbbbbbb-0000-4000-8000-000000000001"
TASK = "99999999-9999-4999-8999-999999999999"
STRATEGY = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
ACTIVITY = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
REVISION = {PG: "aaaaaaaa-0000-4000-8000-000000000001", LTG: "aaaaaaaa-0000-4000-8000-000000000002",
            MISSION: "aaaaaaaa-0000-4000-8000-000000000003", REVIEW: "aaaaaaaa-0000-4000-8000-000000000004",
            TASK: "aaaaaaaa-0000-4000-8000-000000000005", STRATEGY: "aaaaaaaa-0000-4000-8000-000000000006",
            ACTIVITY: "aaaaaaaa-0000-4000-8000-000000000007"}
TYPES = {PG: ("PeriodGoal", "周期目标"), LTG: ("LongTermGoal", "长期目标"), MISSION: ("Mission", "Mission"),
         TASK: ("Task", "Task"), STRATEGY: ("Strategy", "Strategy"), ACTIVITY: ("Activity", "Activity")}
NEXT = {"world_commit_period_goal": "committed", "world_confirm_period_goal": "confirmed",
        "world_confirm_long_term_goal": "confirmed", "world_commit_mission": "committed",
        "world_confirm_mission": "established"}
PATCH = {"blocks": {"definition": {"components": [{"id": "ac-1", "type": "acceptance_criterion", "text": "新验收标准"}]}}}


def test_gate_http_requests_identify_the_tool_and_version(monkeypatch) -> None:
    def answer(request, timeout):
        assert request.get_header("User-agent") == user_agent("tkos-gate")
        assert request.get_header("Authorization") == "Bearer " + TOKEN and timeout == 60
        response = BytesIO(b"{}")
        response.status = 200
        return response

    monkeypatch.setattr(cli.urllib.request, "urlopen", answer)
    assert cli.Http("https://world.example", TOKEN).call("GET", "/v1/whoami") == (200, {})


class Tty:
    def __init__(self, tty: bool = True):
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


class Service:
    """假服务：对象带状态，门提交后状态前进、对象版本加一；记下每个请求，并按 0.3 模型校验。"""

    def __init__(self, *, kind: str = "human", level: str = "full", life: dict | None = None,
                 materials: str | None = None, lose_answer: bool = False, pending_route: bool = True):
        self.kind, self.level, self.materials, self.lose_answer = kind, level, materials, lose_answer
        self.pending_route = pending_route
        self.life = {PG: "draft", LTG: "draft", MISSION: "draft", TASK: "draft", STRATEGY: "draft", ACTIVITY: "draft",
                     **(life or {})}
        self.object_version = {PG: 1, LTG: 1, MISSION: 4, REVIEW: 1, TASK: 1, STRATEGY: 1, ACTIVITY: 1}
        self.calls: list[tuple[str, str, object]] = []
        self.invalid: list[str] = []
        self.principal = "p"  # 凭证的主体；测试换成别人，模拟同一台机器上换了人的凭证
        # (主体, 幂等键) → (请求, 回执)：同服务端，回执按主体与键查，同一个人重发同一请求交回原回执
        self.done: dict[tuple[str, str], tuple[dict, dict]] = {}

    def __call__(self, base: str, token: str) -> "Service":
        assert base == "https://world.example" and token == TOKEN
        return self

    def view(self, oid: str) -> dict:
        kind, name = TYPES[oid]
        return {"protocol": {"contract_version": V03}, "business": {
            "object_id": oid, "object_type": kind, "type_display_name": name, "title": f"合成{name}",
            "version": 2 if oid == MISSION else 1, "revision_id": REVISION[oid], "object_version": self.object_version[oid],
            "attributes": {"period": "2026-10"} if kind == "PeriodGoal" else {},
            "relations": [], "blocks": [{"id": "target" if kind != "Mission" else "definition", "display_name": "目标定义",
                                        "value": {"components": [{"id": "outcome-1", "type": "outcome", "text": "合成结果"}]}}],
            "formal": {"lifecycle_status": "draft", "effective_revision_id": None}, "round": None},
            "identity": {"responsible": {"principals": [{"display_name": "合成负责人"}]}},
            "records": {"lifecycle": {"status": self.life[oid], "display_name": self.life[oid]}}}

    def snapshot(self) -> dict:
        return {"object_id": REVIEW, "object_type": "StateSnapshot", "title": "合成公司复盘", "version": 1,
                "revision_id": REVISION[REVIEW], "period": "2026-09", "payload_type": {"display_name": "公司复盘"},
                "protocol": {"contract_version": V03}, "blocks": [{"id": "results", "display_name": "结果",
                                                                  "value": {"text": "合成：上期结果"}}]}

    def call(self, method: str, path: str, body=None):
        self.calls.append((method, path, body))
        if path == "/v1/whoami":
            return 200, {"principal": {"principal_id": self.principal, "display_name": "合成本人", "principal_type": self.kind},
                         "credential": {"access_level": self.level}}
        if path == "/v1/world/gates/pending":
            if not self.pending_route:
                return 404, {"detail": "Not Found"}
            return 200, {"contract_version": V03, "principal": {}, "optional": [
                {"object": {"object_id": MISSION, "object_type": "Mission", "title": "合成 Mission", "version": 2},
                 "gate": {"action": "world_mark_core_battle", "display_name": "标记核心战役（关注）"},
                 "outcomes": [{"outcome": None, "recordable": True, "blocked_by": []}]},
                {"object": {"object_id": PG, "object_type": "PeriodGoal", "title": "合成周期目标", "version": 1},
                 "gate": {"action": "world_reconfirm_period_goal", "display_name": "再确认周期目标"},
                 "outcomes": [{"outcome": None, "recordable": True, "blocked_by": []}]}], "gates": [
                {"object": {"object_id": STRATEGY, "object_type": "Strategy", "title": "合成战略", "version": 1},
                 "gate": {"action": "world_agree_strategy", "display_name": "记 Agreement"},
                 "outcomes": [{"outcome": None, "recordable": True, "blocked_by": []}]},
                {"object": {"object_id": TASK, "object_type": "Task", "title": "合成 Task", "version": 1},
                 "gate": {"action": "world_confirm_task_plan", "display_name": "确认 Task 计划"},
                 "outcomes": [{"outcome": None, "recordable": True, "blocked_by": []}]},
                {"object": {"object_id": LTG, "object_type": "LongTermGoal", "title": "合成长期目标", "version": 1},
                 "gate": {"action": "world_confirm_long_term_goal", "display_name": "确认长期目标"},
                 "outcomes": [{"outcome": "accepted", "recordable": True, "blocked_by": []},
                              {"outcome": "returned", "recordable": True, "blocked_by": []}]},
                {"object": {"object_id": PG, "object_type": "PeriodGoal", "title": "合成周期目标", "version": 1},
                 "gate": {"action": "world_commit_period_goal", "display_name": "承诺周期目标"},
                 "outcomes": [{"outcome": None, "recordable": False, "blocked_by": [
                     {"guard": "formation_anchors", "description": "形成锚定", "waiting_on": [
                         {"object": {"title": "合成长期目标"}, "gate": {"display_name": "确认长期目标"}}]}]}]}]}
        if path.startswith("/v1/world/objects?"):
            return 200, {"items": [{"object_id": REVIEW, "object_version": self.object_version[REVIEW]}],
                         "next_cursor": None}
        if path.endswith("/state"):
            snapshot = None if self.materials is None else {
                "ref": f"{SNAP}@1", "blocks": [{"id": "materials", "value": {"text": self.materials}}]}
            return 200, {"snapshot": snapshot}
        if path.startswith("/v1/world/objects/"):
            oid = path.rsplit("/", 1)[-1]
            return 200, self.snapshot() if oid == REVIEW else self.view(oid)
        try:
            ActionRequest.model_validate(body)
            models.ACTION_PARAMS[body["action_type"]].model_validate(body["params"])
        except Exception as exc:  # 模型拒收：记下来，按 422 回
            self.invalid.append(f"{body['action_type']}: {exc}")
            return 422, {"error": {"code": "INVALID_REQUEST"}}
        if path == "/v1/actions/prepare":  # 同服务端：依赖里不含目标本身；周期目标依赖它钉的长期目标
            target = body["target"] or {}
            return 200, {"expected_versions": [{"object_id": LTG, "expected_version": self.object_version[LTG]}]
                         if target.get("object_id") == PG else []}
        key = (self.principal, body["idempotency_key"])
        if key in self.done:
            earlier, receipt = self.done[key]
            return (200, receipt) if earlier == body else (409, {"error": {"code": "IDEMPOTENCY_CONFLICT"}})
        target = body["target"]
        if target and target["expected_version"] != self.object_version[target["object_id"]]:
            return 409, {"error": {"code": "VERSION_CONFLICT"}}
        if target and target["object_id"] in self.life and body["action_type"] in NEXT:  # 指派不改状态
            self.life[target["object_id"]] = NEXT[body["action_type"]]
        if target:
            self.object_version[target["object_id"]] += 1
        created = {"object_id": NEW} if body["action_type"] == "world_create_object" else {}
        receipt = {"status": "committed", "receipt_id": f"receipt-{len(self.done) + 1}", "actor_id": self.principal,
                   "result": {"event_id": f"event-{len(self.done) + 1}", **created}}
        self.done[key] = (body, receipt)
        if self.lose_answer:
            self.lose_answer = False
            cli.fail("连不上 https://world.example（模拟断线）")
        return 200, receipt

    def sent(self, path: str = "/v1/actions") -> list[dict]:
        return [body for method, path_, body in self.calls if method == "POST" and path_ == path]


def run(service: Service, argv: list[str], tmp_path: Path, *, answer: str = "y", tty: bool = True,
        token: str = TOKEN, capsys=None) -> tuple[int, list[str], list[str]]:
    """像本人那样跑一条命令：终端、粘贴凭证、输入回答。返回 (退出码, 输出行, 被问到的提示)。"""
    lines: list[str] = []
    asked: list[str] = []

    def secret(prompt: str) -> str:
        asked.append(prompt)
        return token

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return answer

    code = cli.main(["--api", "https://world.example", *argv], stdin=Tty(tty), http=service, secret=secret, ask=ask,
                    say=lines.append, state_path=tmp_path / "gate-state.json")
    return code, lines, asked


# ------------------------------------------------------------------ 本人、终端与凭证
def test_without_a_terminal_a_write_stops_before_any_credential_is_read(tmp_path, capsys) -> None:
    service = Service()
    code, _, asked = run(service, ["confirm", f"{LTG}@1", "--accept"], tmp_path, tty=False)
    assert code == 1 and asked == [] and service.calls == []
    err = capsys.readouterr().err
    assert "--confirmed" in err and "先把要记的内容讲给本人" in err


def test_without_an_address_it_stops_before_asking(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.delenv("TKOS_WORLD_API_URL", raising=False)
    asked = []
    code = cli.main(["confirm", f"{LTG}@1", "--accept"], stdin=Tty(), http=Service(), secret=asked.append,
                    ask=asked.append, say=print, state_path=tmp_path / "s.json")
    assert code == 1 and asked == [] and "TKOS_WORLD_API_URL" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["confirm", LTG, "--accept"], ["confirm", f"{LTG}@0", "--accept"],
                                  ["commit", "not-an-id@1"], ["revoke-delegation", "x"],
                                  ["delegate", "--to", AGENT, "--families", "gate,nope", "--domains", DOMAIN,
                                   "--until", "2026-12-28T23:59:59+08:00"],
                                  ["delegate", "--to", AGENT, "--families", "gate,gate", "--domains", DOMAIN,
                                   "--until", "2026-12-28T23:59:59+08:00"],
                                  ["delegate", "--to", AGENT, "--families", "gate", "--domains", DOMAIN,
                                   "--until", "2026-12-28T23:59:59"]])
def test_a_badly_written_command_stops_before_the_credential_is_pasted(tmp_path, argv) -> None:
    service = Service()
    code, _, asked = run(service, argv, tmp_path)
    assert code == 1 and asked == [] and service.calls == []


def test_a_return_without_a_reason_stops_before_the_credential_is_pasted(tmp_path) -> None:
    service = Service(life={PG: "committed"})
    code, _, asked = run(service, ["confirm", f"{PG}@1", "--return"], tmp_path)
    assert code == 1 and asked == [] and service.calls == []


@pytest.mark.parametrize(("kind", "level", "says"), [("agent", "full", "Agent"), ("human", "read", "只读")])
def test_an_agent_or_read_only_credential_is_named_and_refused(tmp_path, capsys, kind, level, says) -> None:
    service = Service(kind=kind, level=level)
    code, _, _ = run(service, ["confirm", f"{LTG}@1", "--accept"], tmp_path)
    assert code == 1 and says in capsys.readouterr().err
    assert [path for _, path, _ in service.calls] == ["/v1/whoami"]


def test_the_credential_is_never_printed_or_written(tmp_path, capsys) -> None:
    service = Service()
    _, lines, _ = run(service, ["confirm", f"{LTG}@1", "--accept"], tmp_path)
    state = tmp_path / "gate-state.json"
    assert TOKEN not in "\n".join(lines) + capsys.readouterr().out and TOKEN not in state.read_text(encoding="utf-8")
    if os.name == "posix":
        assert stat.S_IMODE(state.stat().st_mode) == 0o600


# ------------------------------------------------------------------ 钉版本、请求与提交
def test_a_confirmation_pins_the_content_version_and_sends_the_current_object_version(tmp_path) -> None:
    service = Service()
    service.object_version[LTG] = 3  # 门让对象版本加过；内容仍是第 1 版
    code, lines, asked = run(service, ["confirm", f"{LTG}@1", "--accept"], tmp_path)
    assert code == 0 and not service.invalid and asked[-1] == cli.PROMPT_YES
    [body] = service.sent()
    assert body["action_type"] == "world_confirm_long_term_goal" and body["contract_version"] == V03
    assert body["target"] == {"object_id": LTG, "revision_id": REVISION[LTG], "expected_version": 3}
    assert body["params"] == {"outcome": "accepted"}
    assert body["expected_versions"] == []
    assert body["idempotency_key"] == cli.gate_key(body["action_type"], body["target"], body["params"])
    assert body["idempotency_key"] != cli.gate_key(body["action_type"], {**body["target"], "expected_version": 1},
                                                   body["params"])  # 对象版本变了就是新请求
    assert service.life[LTG] == "confirmed"
    assert any("已记上：事件 event-1，回执 receipt-1" in line for line in lines)


def test_a_command_written_for_another_version_stops_before_anything_is_prepared(tmp_path, capsys) -> None:
    service = Service()
    code, _, _ = run(service, ["confirm", f"{MISSION}@1", "--accept"], tmp_path)
    assert code == 1 and service.sent("/v1/actions/prepare") == []
    assert "现在是第 2 版，命令写的是第 1 版" in capsys.readouterr().err


@pytest.mark.parametrize(("argv", "says"), [(["commit", f"{LTG}@1"], "长期目标不用这条命令"),
                                           (["confirm-review", f"{PG}@1"], "复盘确认的对象是状态快照")])
def test_a_command_for_the_wrong_kind_of_object_stops(tmp_path, capsys, argv, says) -> None:
    service = Service()
    code, _, _ = run(service, argv, tmp_path)
    assert code == 1 and service.sent("/v1/actions/prepare") == [] and says in capsys.readouterr().err


def test_a_plain_commitment_carries_no_candidate_and_parses(tmp_path) -> None:
    service = Service()
    code, lines, _ = run(service, ["commit", f"{PG}@1"], tmp_path)
    assert code == 0 and not service.invalid
    [body] = service.sent()
    assert body["action_type"] == "world_commit_period_goal" and body["params"] == {}
    assert body["expected_versions"] == [{"object_id": LTG, "expected_version": 1}]  # 取 prepare 给的
    assert any("不带候选" in line for line in lines) and any("合成结果" in line for line in lines)


def test_a_commitment_from_the_snapshot_carries_the_candidate_and_cites_the_materials(tmp_path) -> None:
    text = f"候选修订：{MISSION}@2\n```json\n{json.dumps(PATCH, ensure_ascii=False)}\n```\n"
    service = Service(materials=text)
    code, _, _ = run(service, ["commit", f"{MISSION}@2", "--from-snapshot"], tmp_path)
    assert code == 0 and not service.invalid
    [body] = service.sent()
    assert body["action_type"] == "world_commit_mission" and body["params"]["payload"] == PATCH
    assert body["params"]["content"]["refs"] == [f"{SNAP}@1#materials"]


def test_a_stale_snapshot_candidate_is_refused(tmp_path) -> None:
    text = f"候选修订：{MISSION}@1\n```json\n{json.dumps(PATCH)}\n```\n"
    service = Service(materials=text)
    code, _, _ = run(service, ["commit", f"{MISSION}@2", "--from-snapshot"], tmp_path)
    assert code == 1 and service.sent("/v1/actions/prepare") == []


def test_a_return_carries_its_reason(tmp_path) -> None:
    service = Service(life={PG: "committed"})
    code, _, _ = run(service, ["confirm", f"{PG}@1", "--return", "--note", "先补验收标准"], tmp_path)
    assert code == 0 and not service.invalid
    [body] = service.sent()
    assert body["params"] == {"outcome": "returned", "content": {"text": "先补验收标准"}}


def test_a_review_confirmation_targets_the_snapshot_at_its_listed_object_version(tmp_path) -> None:
    service = Service()
    service.object_version[REVIEW] = 1
    code, _, _ = run(service, ["confirm-review", f"{REVIEW}@1"], tmp_path)
    assert code == 0 and not service.invalid
    [body] = service.sent()
    assert body["action_type"] == "world_confirm_review" and body["params"] == {}
    assert body["target"] == {"object_id": REVIEW, "revision_id": REVISION[REVIEW], "expected_version": 1}


def test_a_delegation_is_granted_and_revoked_with_the_parameters_written(tmp_path) -> None:
    service = Service()
    code, _, _ = run(service, ["delegate", "--to", AGENT, "--families", "gate,lifecycle", "--domains", DOMAIN,
                               "--until", "2026-12-28T23:59:59+08:00"], tmp_path)
    assert code == 0
    code, _, _ = run(service, ["revoke-delegation", f"event:{DELEGATION}"], tmp_path)
    assert code == 0 and not service.invalid
    grant, revoke = service.sent()
    assert grant["target"] is None and grant["params"] == {
        "delegate_principal_id": AGENT, "families": ["gate", "lifecycle"], "domain_ids": [DOMAIN],
        "valid_until": "2026-12-28T23:59:59+08:00"}
    assert revoke["params"] == {"delegation_event_id": DELEGATION}


def test_without_a_yes_nothing_is_committed_or_remembered(tmp_path) -> None:
    service = Service()
    code, lines, _ = run(service, ["confirm", f"{LTG}@1", "--accept"], tmp_path, answer="n")
    assert code == 0 and lines[-1] == "已停止，什么都没写。" and service.sent() == []
    assert not (tmp_path / "gate-state.json").exists()


def test_a_commit_whose_answer_was_lost_is_resent_as_is_and_not_recorded_twice(tmp_path) -> None:
    service = Service(lose_answer=True)
    code, _, _ = run(service, ["confirm", f"{LTG}@1", "--accept"], tmp_path)
    assert code == 1 and service.life[LTG] == "confirmed"  # 断线：提交其实已经记上了
    state = json.loads((tmp_path / "gate-state.json").read_text(encoding="utf-8"))
    [pending] = state["pending"].values()
    # 重跑同一条命令：对象版本已经变了，现算的是新键；原样重发记下的那一条，服务端交回原回执，不再预检、不再问 y
    code, lines, asked = run(service, ["confirm", f"{LTG}@1", "--accept"], tmp_path)
    assert code == 0 and any("上次中断的那一条已经记上了" in line for line in lines)
    assert service.sent()[1] == pending and len(service.sent()) == 2 and len(service.sent("/v1/actions/prepare")) == 1
    assert cli.PROMPT_YES not in asked and any("事件 event-1" in line for line in lines)
    state = json.loads((tmp_path / "gate-state.json").read_text(encoding="utf-8"))
    assert state["pending"] == {} and list(state["receipts"]) == [pending["idempotency_key"]]


def test_the_same_command_after_it_is_recorded_is_not_sent_again(tmp_path) -> None:
    service = Service()
    run(service, ["delegate", "--to", AGENT, "--families", "gate", "--domains", DOMAIN,
                  "--until", "2026-12-28T23:59:59+08:00"], tmp_path)
    code, lines, _ = run(service, ["delegate", "--to", AGENT, "--families", "gate", "--domains", DOMAIN,
                                   "--until", "2026-12-28T23:59:59+08:00"], tmp_path)
    assert code == 0 and len(service.sent()) == 1 and any("已经提交过" in line for line in lines)


DELEGATE = ["delegate", "--to", AGENT, "--families", "gate", "--domains", DOMAIN, "--until", "2026-12-28T23:59:59+08:00"]


def test_another_persons_credential_is_not_answered_with_the_first_persons_receipt(tmp_path) -> None:
    """同一台机器上，先用一个人的凭证记上，再换另一个人的凭证跑同一条命令：不能拿前一个人的回执说「已经提交过」。"""
    service = Service()
    run(service, DELEGATE, tmp_path)
    service.principal = "q"
    code, lines, asked = run(service, DELEGATE, tmp_path)
    assert code == 0 and not any("已经提交过" in line for line in lines) and cli.PROMPT_YES in asked
    assert len(service.sent()) == 2 and any("事件 event-2" in line for line in lines)


def test_an_interrupted_request_is_resent_only_for_the_person_who_made_it(tmp_path) -> None:
    """前一个人的请求没收到回答，换了人的凭证跑同一条命令：不能不问 y，就用这个人的凭证把那一条重发。"""
    service = Service(lose_answer=True)
    assert run(service, DELEGATE, tmp_path)[0] == 1
    service.principal = "q"
    code, lines, asked = run(service, DELEGATE, tmp_path)
    assert code == 0 and cli.PROMPT_YES in asked and not any("上次中断" in line for line in lines)


# ------------------------------------------------------------------ 等我记的门
def test_the_list_gives_a_command_for_what_can_be_recorded_and_says_what_blocks_the_rest(tmp_path) -> None:
    service = Service()
    code, lines, _ = run(service, ["list"], tmp_path)
    text = "\n".join(lines)
    assert code == 0
    assert f"tkos-gate --api https://world.example confirm {LTG}@1 --accept" in text
    assert f"tkos-gate --api https://world.example confirm {LTG}@1 --return --note <理由>" in text
    assert "被拦：形成锚定（等「合成长期目标」的确认长期目标）" in text


def test_the_list_says_when_the_service_is_older_than_the_pending_gates_read(tmp_path, capsys) -> None:
    code, _, _ = run(Service(pending_route=False), ["list"], tmp_path)
    assert code == 1 and "v0.8.0" in capsys.readouterr().err


def test_the_entry_points_are_declared() -> None:
    text = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert 'tkos-gate = "tkos_world_gate.cli:main"' in text and '"src/tkos_world_gate"' in text


def test_a_lingering_request_with_another_outcome_is_not_resent_as_this_one(tmp_path) -> None:
    """上次退回没收到回答（其实已记上，对象回到草稿），这次在同一对象上接受：不能把上次的退回当成这次的结果。"""
    service = Service(life={PG: "committed"}, lose_answer=True)
    code, _, _ = run(service, ["confirm", f"{PG}@1", "--return", "--note", "先补"], tmp_path)
    assert code == 1 and service.life[PG] == "confirmed"  # 假服务只往前走；要点在下面不重发
    [returned] = service.sent()
    service.life[PG] = "committed"
    code, lines, asked = run(service, ["confirm", f"{PG}@1", "--accept"], tmp_path)
    assert code == 0 and cli.PROMPT_YES in asked and not any("上次中断" in line for line in lines)
    assert service.sent()[-1]["params"] == {"outcome": "accepted"} and service.sent()[-1] != returned


# ------------------------------------------------------------------ 代记模式（#223，ADR-0015）
PERSON = "99999999-9999-4999-8999-999999999999"
RECORD = f"claude-code:2026-10-21T12:00:00+08:00:{LTG}@1"


def proxy(service: Service, argv: list[str], tmp_path: Path, monkeypatch, *, token: str | None = TOKEN):
    """像本人的 Agent 那样跑：不是终端，凭证取 TKOS_WORLD_AGENT_TOKEN（没有就读 agent.token），不粘贴、不问 y。"""
    if token is None:
        monkeypatch.delenv("TKOS_WORLD_AGENT_TOKEN", raising=False)
    else:
        monkeypatch.setenv("TKOS_WORLD_AGENT_TOKEN", token)
    return run(service, argv, tmp_path, tty=False)


def test_a_delegated_confirmation_needs_no_terminal_and_records_on_behalf_of_the_person(tmp_path, monkeypatch) -> None:
    service = Service(kind="agent")
    code, lines, asked = proxy(service, ["confirm", f"{LTG}@1", "--accept", "--for", PERSON, "--record", RECORD],
                               tmp_path, monkeypatch)
    assert code == 0 and asked == [] and not service.invalid  # 不粘贴凭证、不问 y；请求按 0.3 模型成立
    [body] = service.sent()
    behalf = body["params"]["on_behalf_of"]
    assert behalf["principal_id"] == PERSON and behalf["external_record_id"] == RECORD
    confirmed = datetime.fromisoformat(behalf["external_confirmed_at"])
    assert confirmed.microsecond == 0 and confirmed <= datetime.now(timezone.utc)  # 工具现打，截到整秒
    assert body["params"]["outcome"] == "accepted" and body["reason"] == "tkos-gate 代记：确认长期目标"
    assert body["idempotency_key"].startswith(cli.PROXY_PREFIX)
    assert body["idempotency_key"] == cli.gate_key(body["action_type"], body["target"], body["params"], cli.PROXY_PREFIX)
    assert any(f"代 {PERSON} 记" in line for line in lines) and any("事件 event-1" in line for line in lines)


@pytest.mark.parametrize("argv", [["commit", f"{PG}@1"], ["confirm-review", f"{REVIEW}@1"]])
def test_commitments_and_review_confirmations_can_be_delegated_too(tmp_path, monkeypatch, argv) -> None:
    service = Service(kind="agent")
    code, _, _ = proxy(service, [*argv, "--for", PERSON, "--record", RECORD], tmp_path, monkeypatch)
    assert code == 0 and not service.invalid
    assert service.sent()[0]["params"]["on_behalf_of"]["principal_id"] == PERSON


@pytest.mark.parametrize(("kind", "level", "says"), [("human", "full", "这是人"), ("agent", "read", "只读")])
def test_delegated_mode_takes_only_a_full_agent_credential(tmp_path, monkeypatch, capsys, kind, level, says) -> None:
    service = Service(kind=kind, level=level)
    code, _, _ = proxy(service, ["confirm", f"{LTG}@1", "--accept", "--for", PERSON, "--record", RECORD],
                       tmp_path, monkeypatch)
    assert code == 1 and says in capsys.readouterr().err
    assert [path for _, path, _ in service.calls] == ["/v1/whoami"]


@pytest.mark.parametrize("extra", [["--for", PERSON], ["--record", RECORD], ["--for", "not-an-id", "--record", RECORD],
                                   ["--for", PERSON, "--record", "  "], ["--for", PERSON, "--record", "x" * 257]])
def test_a_badly_written_delegation_stops_before_the_service_is_asked(tmp_path, monkeypatch, extra) -> None:
    service = Service(kind="agent")
    code, _, asked = proxy(service, ["confirm", f"{LTG}@1", "--accept", *extra], tmp_path, monkeypatch)
    assert code == 1 and asked == [] and service.calls == []


def test_delegated_mode_reads_the_agent_token_file_and_stops_when_there_is_none(tmp_path, monkeypatch, capsys) -> None:
    argv = ["confirm", f"{LTG}@1", "--accept", "--for", PERSON, "--record", RECORD]
    monkeypatch.setattr(cli, "AGENT_TOKEN", tmp_path / "agent.token")
    service = Service(kind="agent")
    code, _, _ = proxy(service, argv, tmp_path, monkeypatch, token=None)
    assert code == 1 and service.calls == [] and "找不到 Agent 的凭证" in capsys.readouterr().err
    (tmp_path / "agent.token").write_text(TOKEN + "\n", encoding="utf-8")
    code, _, _ = proxy(service, argv, tmp_path, monkeypatch, token=None)
    assert code == 0 and len(service.sent()) == 1


def test_without_a_delegation_the_refusal_says_how_to_get_one(tmp_path, monkeypatch, capsys) -> None:
    service = Service(kind="agent")
    original = service.call

    def no_delegation(method, path, body=None):
        if path == "/v1/actions/prepare":
            return 403, {"error": {"code": "FORBIDDEN", "message": "No delegation in force"}}
        return original(method, path, body)
    service.call = no_delegation
    code, _, _ = proxy(service, ["confirm", f"{LTG}@1", "--accept", "--for", PERSON, "--record", RECORD],
                       tmp_path, monkeypatch)
    err = capsys.readouterr().err
    assert code == 1 and "没有能用的委托" in err and "tkos-gate delegate" in err and service.sent() == []


def test_a_delegated_write_whose_answer_was_lost_is_resent_with_its_original_confirmation_time(tmp_path, monkeypatch) -> None:
    service = Service(kind="agent", lose_answer=True)
    argv = ["confirm", f"{LTG}@1", "--accept", "--for", PERSON, "--record", RECORD]
    code, _, _ = proxy(service, argv, tmp_path, monkeypatch)
    assert code == 1 and service.life[LTG] == "confirmed"
    path = tmp_path / "gate-state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    [(key, pending)] = state["pending"].items()
    pending["params"]["on_behalf_of"]["external_confirmed_at"] = "2026-10-21T04:00:00+00:00"  # 上次那一刻
    path.write_text(json.dumps(state), encoding="utf-8")
    service.done[(service.principal, key)] = (pending, service.done[(service.principal, key)][1])
    code, lines, _ = proxy(service, argv, tmp_path, monkeypatch)
    assert code == 0 and any("上次中断的那一条已经记上了" in line for line in lines)
    assert service.sent()[-1]["params"]["on_behalf_of"]["external_confirmed_at"] == "2026-10-21T04:00:00+00:00"


@pytest.mark.parametrize("argv", [["list", "--for", PERSON], ["show", LTG, "--record", RECORD],
                                  ["delegate", "--to", AGENT, "--families", "gate", "--domains", DOMAIN,
                                   "--until", "2026-12-28T23:59:59+08:00", "--for", PERSON]])
def test_listing_showing_and_delegating_have_no_delegated_mode(tmp_path, monkeypatch, argv) -> None:
    with pytest.raises(SystemExit):
        proxy(Service(kind="agent"), argv, tmp_path, monkeypatch)


def test_a_failed_read_after_the_write_is_reported_without_failing_the_command(tmp_path) -> None:
    service = Service()
    original = service.call

    def flaky(method, path, body=None):
        if method == "GET" and path.endswith(LTG) and service.sent():
            return 503, {"error": {"code": "UNAVAILABLE"}}
        return original(method, path, body)
    service.call = flaky
    code, lines, _ = run(service, ["confirm", f"{LTG}@1", "--accept"], tmp_path)
    assert code == 0 and any("已记上，但读回现在的状态失败" in line for line in lines)


# ------------------------------------------------------------------ 对话里确认（ADR-0016，一人一枚人凭证）
SAID = "确认，就按这一版"


def chat(service: Service, argv: list[str], tmp_path: Path, monkeypatch, *, token: str | None = TOKEN,
         said: str = SAID):
    """像 Agent 那样跑：不是终端，凭证取存好的那一枚（TKOS_WORLD_TOKEN），带本人的原话，不粘贴、不问 y。"""
    monkeypatch.delenv("TKOS_WORLD_AGENT_TOKEN", raising=False)
    if token is None:
        monkeypatch.delenv("TKOS_WORLD_TOKEN", raising=False)
    else:
        monkeypatch.setenv("TKOS_WORLD_TOKEN", token)
    return run(service, [*argv, "--confirmed", said], tmp_path, tty=False)


def test_a_confirmation_said_in_chat_is_recorded_with_the_persons_own_credential(tmp_path, monkeypatch) -> None:
    service = Service()
    code, lines, asked = chat(service, ["confirm", f"{LTG}@1", "--accept"], tmp_path, monkeypatch)
    assert code == 0 and asked == [] and not service.invalid  # 不粘贴凭证、不问 y；请求按 0.3 模型成立
    [body] = service.sent()
    assert body["params"]["content"]["text"] == f"本人在对话里确认：{SAID}" and "on_behalf_of" not in body["params"]
    assert body["reason"] == "tkos-gate（对话里确认）：确认长期目标"
    assert body["idempotency_key"] == cli.gate_key(body["action_type"], body["target"], body["params"], cli.CHAT_PREFIX)
    assert any("你在对话里确认过" in line for line in lines) and service.life[LTG] == "confirmed"
    state = json.loads((tmp_path / "gate-state.json").read_text(encoding="utf-8"))
    assert state["confirmed"] == {body["idempotency_key"]: SAID} and TOKEN not in json.dumps(state)


def test_a_return_said_in_chat_keeps_the_reason_and_adds_the_words(tmp_path, monkeypatch) -> None:
    service = Service(life={PG: "committed"})
    code, _, _ = chat(service, ["confirm", f"{PG}@1", "--return", "--note", "目标结果要改"], tmp_path, monkeypatch,
                      said="退回，目标结果要改")
    assert code == 0 and not service.invalid
    assert service.sent()[0]["params"]["content"]["text"] == "目标结果要改\n本人在对话里确认：退回，目标结果要改"


@pytest.mark.parametrize(("kind", "level", "says"), [("agent", "full", "这是 Agent"), ("human", "read", "只读")])
def test_chat_mode_takes_only_the_persons_full_credential(tmp_path, monkeypatch, capsys, kind, level, says) -> None:
    service = Service(kind=kind, level=level)
    code, _, _ = chat(service, ["commit", f"{PG}@1"], tmp_path, monkeypatch)
    assert code == 1 and says in capsys.readouterr().err
    assert [path for _, path, _ in service.calls] == ["/v1/whoami"]


def test_chat_mode_reads_the_stored_credential_and_stops_without_one(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "AGENT_TOKEN", tmp_path / "agent.token")
    service = Service()
    code, _, _ = chat(service, ["commit", f"{PG}@1"], tmp_path, monkeypatch, token=None)
    assert code == 1 and service.calls == [] and "找不到存好的凭证" in capsys.readouterr().err
    (tmp_path / "agent.token").write_text(TOKEN + "\n", encoding="utf-8")  # 放在原来 Agent 凭证的位置也认
    code, _, _ = chat(service, ["commit", f"{PG}@1"], tmp_path, monkeypatch, token=None)
    assert code == 0 and len(service.sent()) == 1


@pytest.mark.parametrize("extra", [["--confirmed", "  "], ["--confirmed", "x" * 501],
                                   ["--confirmed", SAID, "--for", PERSON, "--record", RECORD]])
def test_a_badly_written_chat_confirmation_stops_before_the_service_is_asked(tmp_path, monkeypatch, extra) -> None:
    monkeypatch.setenv("TKOS_WORLD_TOKEN", TOKEN)
    service = Service()
    code, _, asked = run(service, ["confirm", f"{LTG}@1", "--accept", *extra], tmp_path, tty=False)
    assert code == 1 and asked == [] and service.calls == []


def test_outside_a_terminal_listing_and_showing_read_with_the_stored_credential(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TKOS_WORLD_TOKEN", TOKEN)
    service = Service(kind="agent")  # 只读查看：凭证有效就行
    code, lines, asked = run(service, ["show", LTG], tmp_path, tty=False)
    assert code == 0 and asked == [] and service.sent("/v1/actions/prepare") == [] and service.sent() == []
    assert any("只读查看" in line for line in lines)


def test_a_mission_is_created_from_a_payload_file_after_a_chat_confirmation(tmp_path, monkeypatch) -> None:
    payload = {"title": "合成 Mission", "goal_ref": f"{PG}@1", "blocks": {"definition": {"components": [
        {"id": "outcome", "type": "outcome", "text": "合成战役结果"}]}}}
    path = tmp_path / "mission.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    service = Service()
    code, lines, asked = chat(service, ["create", "Mission", "--domain", DOMAIN, "--payload", str(path)],
                              tmp_path, monkeypatch, said="确认，照这张卡建")
    assert code == 0 and asked == [] and not service.invalid
    [body] = service.sent()
    assert body["action_type"] == "world_create_object" and body["target"] is None
    assert body["params"] == {"domain_id": DOMAIN, "object_type": "Mission", "payload": payload}
    assert body["idempotency_key"].startswith(cli.CHAT_PREFIX + "create:")
    assert any("合成战役结果" in line for line in lines) and any(f"新对象：{NEW}" in line for line in lines)


def test_creating_in_the_terminal_still_asks_for_the_credential_and_a_yes(tmp_path) -> None:
    path = tmp_path / "mission.json"
    path.write_text(json.dumps({"title": "合成 Mission"}, ensure_ascii=False), encoding="utf-8")
    service = Service()
    code, _, asked = run(service, ["create", "Mission", "--domain", DOMAIN, "--payload", str(path)], tmp_path,
                         answer="n")
    assert code == 0 and asked == [cli.PROMPT_TOKEN, cli.PROMPT_YES] and service.sent() == []


def test_an_owner_is_assigned_to_a_pinned_mission_after_a_chat_confirmation(tmp_path, monkeypatch) -> None:
    service = Service()
    code, _, _ = chat(service, ["assign", f"{MISSION}@2", "--to", PERSON], tmp_path, monkeypatch,
                      said="确认，Owner 是我")
    assert code == 0 and not service.invalid
    [body] = service.sent()
    assert body["action_type"] == "world_assign" and body["params"] == {"principal_id": PERSON}
    assert (body["target"]["object_id"], body["target"]["expected_version"]) == (MISSION, 4)
    assert body["reason"] == "tkos-gate（对话里确认）：指派"


def test_a_delegation_can_be_registered_after_a_chat_confirmation(tmp_path, monkeypatch) -> None:
    service = Service()
    code, _, asked = chat(service, ["delegate", "--to", AGENT, "--families", "gate", "--domains", DOMAIN,
                                    "--until", "2026-12-31T23:59:59+08:00"], tmp_path, monkeypatch,
                          said="确认，把门委托给天枢")
    assert code == 0 and asked == [] and not service.invalid
    [body] = service.sent()
    assert body["action_type"] == "world_grant_delegation"
    assert body["idempotency_key"].startswith(cli.CHAT_PREFIX + "delegate:")


@pytest.mark.parametrize("argv", [["create", "Mission", "--domain", "not-a-domain", "--payload", "x.json"],
                                  ["assign", f"{MISSION}@2", "--to", "someone"], ["assign", MISSION, "--to", PERSON]])
def test_create_and_assign_check_their_arguments_before_any_credential(tmp_path, argv) -> None:
    service = Service()
    code, _, asked = run(service, argv, tmp_path)
    assert code == 1 and asked == [] and service.calls == []


# ------------------------------------------------------------------ 第三批（#217）
CHECKPOINT = f"{TASK}@1#execution_plan/cp-1"
EXPLAINED = ["--purpose", "合成：原来防什么", "--evidence", "合成：实际证据", "--risk", "合成：剩余风险",
             "--fallback", "合成：替代措施"]
CITED_EVENT = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
LINK = "https://example.invalid/acceptance.pdf"
THIRD = [
    (["confirm", f"{STRATEGY}@1", "--accept"], "world_confirm_strategy", STRATEGY, {"outcome": "accepted"}),
    (["open-round", f"{STRATEGY}@1", "--to", f"{PERSON},{AGENT}"], "world_assign_strategy_round", STRATEGY,
     {"principal_ids": [PERSON, AGENT]}),
    (["agree", f"{STRATEGY}@1", "--note", "合成：同意"], "world_agree_strategy", STRATEGY,
     {"content": {"text": "合成：同意"}}),
    (["mark-core", f"{MISSION}@2"], "world_mark_core_battle", MISSION, {}),
    (["confirm-plan", f"{TASK}@1"], "world_confirm_task_plan", TASK, {}),
    (["confirm-change", f"{TASK}@1", "--note", "合成：改后的结果可以"], "world_confirm_task_change", TASK,
     {"content": {"text": "合成：改后的结果可以"}}),
    (["confirm-checkpoint", f"{TASK}@1", "--checkpoint", CHECKPOINT, *EXPLAINED], "world_confirm_checkpoint_change",
     TASK, {"checkpoint_ref": CHECKPOINT, "explanation": {"purpose": "合成：原来防什么", "evidence": "合成：实际证据",
                                                         "residual_risk": "合成：剩余风险", "fallback": "合成：替代措施"}}),
    (["complete", f"{TASK}@1", "--cite", CITED_EVENT, "--link", LINK, "--note", "合成：做完了"],
     "world_confirm_completion", TASK,
     {"content": {"text": "合成：做完了", "refs": [f"event:{CITED_EVENT}"], "artifacts": [LINK]}}),
    (["reopen", f"{ACTIVITY}@1", "--cite", f"{TASK}@1#issues/i-1", "--note", "合成：要返工"], "world_reopen",
     ACTIVITY, {"content": {"text": "合成：要返工", "refs": [f"{TASK}@1#issues/i-1"]}}),
    (["cancel", f"{PG}@1", "--note", "合成：不做了"], "world_cancel", PG, {"content": {"text": "合成：不做了"}}),
]


@pytest.mark.parametrize(("argv", "action", "target", "params"), THIRD)
def test_each_third_batch_command_sends_one_request_the_0_3_models_accept(tmp_path, argv, action, target,
                                                                            params) -> None:
    service = Service()
    code, lines, asked = run(service, argv, tmp_path)
    assert code == 0 and not service.invalid and asked == [cli.PROMPT_TOKEN, cli.PROMPT_YES]
    [body] = service.sent()
    assert (body["action_type"], body["target"]["object_id"], body["params"]) == (action, target, params)
    assert body["target"]["expected_version"] == service.object_version[target] - 1  # 现读的对象版本，提交后加一
    assert body["reason"] == f"tkos-gate：{cli.NAMES[action]}"
    assert any(line.startswith(f"将要记：{cli.NAMES[action]}") for line in lines)


@pytest.mark.parametrize(("argv", "action", "target", "params"), THIRD)
def test_each_third_batch_command_runs_after_a_chat_confirmation(tmp_path, monkeypatch, argv, action, target,
                                                                   params) -> None:
    service = Service()
    code, _, asked = chat(service, argv, tmp_path, monkeypatch)
    assert code == 0 and asked == [] and not service.invalid
    [body] = service.sent()
    if action == "world_assign_strategy_round":  # 记录事件，不带事件内容：原话只记在本机状态里（同指派）
        assert body["params"] == params
        state = json.loads((tmp_path / "gate-state.json").read_text(encoding="utf-8"))
        assert state["confirmed"] == {body["idempotency_key"]: SAID}
    else:
        assert body["params"]["content"]["text"].endswith(f"本人在对话里确认：{SAID}")


def test_a_strategy_round_can_carry_a_candidate_from_a_file(tmp_path) -> None:
    candidate = tmp_path / "candidate.json"
    candidate.write_text(json.dumps(PATCH, ensure_ascii=False), encoding="utf-8")
    service = Service()
    code, lines, _ = run(service, ["open-round", f"{STRATEGY}@1", "--to", PERSON, "--candidate-file", str(candidate)],
                         tmp_path)
    assert code == 0 and not service.invalid
    assert service.sent()[0]["params"] == {"principal_ids": [PERSON], "payload": PATCH}
    assert any("新验收标准" in line for line in lines)  # 候选逐处列给本人看


@pytest.mark.parametrize(("argv", "said"), [
    (["complete", f"{TASK}@1"], "至少写一项证据"),
    (["complete", f"{TASK}@1", "--cite", "not-a-ref"], "不是引用"),
    (["complete", f"{TASK}@1", "--link", "ftp://example.invalid/x"], "不是链接"),
    (["reopen", f"{TASK}@1", "--link", LINK], "重开要写理由"),
    (["cancel", f"{PG}@1"], "取消要写理由"),
    (["open-round", f"{STRATEGY}@1", "--to", f"{PERSON},{PERSON}"], "重复"),
    (["open-round", f"{STRATEGY}@1", "--to", "someone"], "不是主体 id"),
    (["confirm-checkpoint", f"{TASK}@1", "--checkpoint", f"{TASK}@1#execution_plan", *EXPLAINED], "治理点"),
    (["confirm-checkpoint", f"{TASK}@1", "--checkpoint", CHECKPOINT, *EXPLAINED[:-1], " "], "四项说明"),
    (["mark-core", MISSION], "<对象 id>@<版本>"),
])
def test_a_badly_written_third_batch_command_stops_before_the_credential_is_pasted(tmp_path, capsys, argv,
                                                                                    said) -> None:
    service = Service()
    code, _, asked = run(service, argv, tmp_path)
    assert code == 1 and asked == [] and service.calls == []
    assert said in capsys.readouterr().err


@pytest.mark.parametrize(("argv", "says"), [(["complete", f"{PG}@1", "--link", LINK], "周期目标不用这条命令"),
                                            (["confirm-plan", f"{MISSION}@2"], "Mission不用这条命令"),
                                            (["agree", f"{TASK}@1"], "Task不用这条命令")])
def test_a_third_batch_command_for_the_wrong_kind_of_object_stops(tmp_path, capsys, argv, says) -> None:
    service = Service()
    code, _, _ = run(service, argv, tmp_path)
    assert code == 1 and says in capsys.readouterr().err and service.sent("/v1/actions/prepare") == []


def test_the_list_gives_whole_commands_for_the_third_batch_gates_and_says_which_have_none(tmp_path) -> None:
    code, lines, _ = run(Service(), ["list"], tmp_path)
    text = "\n".join(lines)
    assert code == 0
    for line in (f"agree {STRATEGY}@1", f"confirm-plan {TASK}@1", f"mark-core {MISSION}@2"):
        assert f"tkos-gate --api https://world.example {line}" in text
    assert "能记：tkos-gate 还没有这道门的命令" in text  # 再确认不在这一批


# ------------------------------------------------------------------ 门回应的请求（#208）
REQUEST = "ffffffff-ffff-4fff-8fff-ffffffffffff"


@pytest.mark.parametrize(("argv", "refs"), [
    (["confirm", f"{LTG}@1", "--accept", "--request", REQUEST], [f"event:{REQUEST}"]),
    (["confirm", f"{LTG}@1", "--accept", "--request", f"event:{REQUEST.upper()}"], [f"event:{REQUEST}"]),
    (["complete", f"{TASK}@1", "--cite", CITED_EVENT, "--request", REQUEST], [f"event:{CITED_EVENT}", f"event:{REQUEST}"]),
    (["confirm-plan", f"{TASK}@1", "--request", REQUEST], [f"event:{REQUEST}"]),
])
def test_a_gate_answering_a_request_cites_it_in_its_content(tmp_path, argv, refs) -> None:
    service = Service()
    code, lines, _ = run(service, argv, tmp_path)
    assert code == 0 and not service.invalid
    [body] = service.sent()
    assert body["params"]["content"]["refs"] == refs  # 原有的引用在前，请求加在最后
    assert any(f"回应的请求：event:{REQUEST}" in line for line in lines)


def test_a_request_is_cited_after_a_chat_confirmation_too(tmp_path, monkeypatch) -> None:
    service = Service()
    code, _, _ = chat(service, ["confirm", f"{LTG}@1", "--accept", "--request", REQUEST], tmp_path, monkeypatch)
    assert code == 0 and not service.invalid
    assert service.sent()[0]["params"]["content"] == {"refs": [f"event:{REQUEST}"], "text": f"本人在对话里确认：{SAID}"}


def test_a_request_that_is_not_an_event_id_stops_before_the_credential(tmp_path) -> None:
    service = Service()
    code, _, asked = run(service, ["confirm", f"{LTG}@1", "--accept", "--request", "not-an-event"], tmp_path)
    assert code == 1 and asked == [] and service.calls == []


@pytest.mark.parametrize("argv", [["open-round", f"{STRATEGY}@1", "--to", PERSON, "--request", REQUEST],
                                  ["assign", f"{MISSION}@2", "--to", PERSON, "--request", REQUEST]])
def test_records_without_event_content_take_no_request(tmp_path, argv) -> None:
    with pytest.raises(SystemExit) as stopped:
        run(Service(), argv, tmp_path)
    assert stopped.value.code == 2  # 参数里放不下引用：没有这个选项
