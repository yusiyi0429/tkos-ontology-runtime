"""deploy/world-02 的代录脚本（#156）：契约版本跟随对象与 scope（0.2 或 0.3）、请求按所声明版本的模型成立、模板按类型
校验、占位与过期版本本地拒绝、放弃不提交、中断后重发、重跑只补代录说明、代录说明的正文（替谁录、待谁复核）与主体、凭证文件权限、
没有门动词。用假服务，不连库、不起服务；真实写入在隔离栈上走（见票 #156）。"""
from __future__ import annotations

import copy
from datetime import datetime
from importlib.metadata import version
import importlib.util
import json
import os
from pathlib import Path
import re

import pytest

from memory_service_runtime.governed import world_v02_models as models
from memory_service_runtime.governed import world_v03_models as models_v03

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("world_02_proxy", ROOT / "deploy" / "world-02" / "proxy.py")
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)
TEMPLATES = ROOT / "deploy" / "world-02" / "proxy-templates"

V02, V03 = "tkos.world/0.2", "tkos.world/0.3"
SCOPE = "5c1d2e3f-4a5b-4c6d-8e7f-90a1b2c3d4e5"
CEO = "c0c0c0c0-1111-4222-8333-444455556666"
OPERATOR = "0e0e0e0e-1111-4222-8333-444455556666"
AGENT = "a9a9a9a9-1111-4222-8333-444455556666"
DRI = "d1d1d1d1-1111-4222-8333-444455556666"
DOMAIN = "dddddddd-1111-4222-8333-444455556666"
GOAL = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
MISSION = "7c1f2a3b-4d5e-4f60-8a71-92b3c4d5e6f7"
REVISION = "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9a8b7c6b"
IDS = {"scope_id": SCOPE, "tenant_id": "t", "domains": {"method": DOMAIN},
       "principals": {"ceo": {"principal_id": CEO, "type": "human", "display_name": "CEO"},
                      "eo-dri": {"principal_id": OPERATOR, "type": "human", "display_name": "E&O DRI"},
                      "tianshu": {"principal_id": AGENT, "type": "agent", "display_name": "天枢服务主体"},
                      "method-dri": {"principal_id": DRI, "type": "human", "display_name": "Method DRI"}}}
PATCH = {"blocks": {"execution_plan": {"components": [
    {"id": "t01", "type": "plan_item", "text": "T01｜完成方法升级", "attributes": {"responsible": DRI}}]}}}
SOURCE = "Method DRI 10/12 13:22 飞书单聊书面要求"


def event(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def fill(text: str) -> str:
    """把模板里的占位换成能过校验的示例值（只在测试里用）。"""
    text = re.sub(r"<填：[^>]*id>@<填：business\.version>", f"{GOAL}@2", text)
    text = re.sub(r"<填：要换的组件 id[^>]*>", "pco", text)
    text = re.sub(r"<填：该组件现在的类型[^>]*>", "outcome", text)
    text = re.sub(r"<填：Task DRI 的主体 id>", DRI, text)
    return re.sub(r"<填：[^>]*>", "示例文字", text)


def template(name: str) -> dict:
    return json.loads(fill((TEMPLATES / name).read_text(encoding="utf-8")))


def merged(base: dict, patch: dict) -> dict:
    """按组件 id 合并（同服务端的合并规则，只为让模板过按类型的校验）：给出的 id 换掉或新增，顶层字段整体替换。"""
    value = copy.deepcopy(base)
    for key, item in patch.items():
        if key != "blocks":
            value[key] = item
    for block_id, given in (patch.get("blocks") or {}).items():
        block = value["blocks"].setdefault(block_id, {"components": []})
        for item in given.get("components") or []:
            block["components"] = [c for c in block["components"] if c["id"] != item["id"]] + [item]
    return value


def mission_view(version=3, object_version=5, object_type="Mission", title="完成方法升级", contract=V02):
    return {"protocol": {"contract_version": contract}, "business": {
        "object_id": MISSION, "object_type": object_type, "type_display_name": object_type, "title": title,
        "version": version, "revision_id": REVISION, "object_version": object_version,
        "attributes": {"responsible": DRI, "core_battle": False, "external_refs": []},
        "relations": [{"field": "goal_ref", "relation": "serves", "value": {"ref": f"{GOAL}@2"}}],
        "blocks": [{"id": "execution_plan", "value": {"components": [
            {"id": "t01", "type": "plan_item", "text": "旧的 T01"}]}}],
        "formal": {"lifecycle_status": "draft", "effective_revision_id": None}},
        "records": {"lifecycle": {"status": "draft", "display_name": "草稿", "event_id": "e"}}}


def goal_view(version=2, dri=DRI, contract=V02):
    view = mission_view(version=version, object_type="PeriodGoal", title="Method 10 月", contract=contract)
    view["business"]["object_id"] = GOAL
    view["identity"] = {"responsible": {"role": "DOMAIN_DRI", "source": "role", "principals": [
        {"principal_id": dri, "principal_type": "human", "display_name": "Method DRI" if dri == DRI else "CEO"}]}}
    return view


class Service:
    """假服务：两把凭证共用一本账。按路径回读对象，列对象时给 items（默认是第一个对象的对象头，只带契约版本），记下
    每次 prepare 与提交；提交的回答可以预先排好。"""

    def __init__(self, views, answers=None, actor=CEO, items=None):
        self.views, self.calls, self.answers, self.actor = views, [], list(answers or []), actor
        self.version_after = None
        self.items = items if items is not None else [
            {"object_id": oid, "contract_version": view["protocol"]["contract_version"]}
            for oid, view in views.items()][:1]

    def client(self, who):
        service = self

        class Client:
            def call(self, method, path, body=None):
                service.calls.append((who, method, path, body))
                if method == "GET":
                    if path.startswith("/v1/world/objects?"):  # 列对象：建对象时认 scope 的契约版本
                        return 200, {"items": copy.deepcopy(service.items), "next_cursor": None}
                    object_id = path.rsplit("/", 1)[1]
                    view = copy.deepcopy(service.views[object_id])
                    if service.version_after and object_id == MISSION and service.committed():
                        view["business"]["version"] = service.version_after
                    return 200, view
                if path == "/v1/actions/prepare":
                    return 200, {"expected_versions": [{"object_id": MISSION, "expected_version": 5}]}
                if service.answers:
                    return service.answers.pop(0)
                event_id = event(len(service.posts("/v1/actions")))
                return 201, {"status": "committed", "receipt_id": f"r-{event_id}", "action_type": body["action_type"],
                             "actor_id": service.actor if who == "writer" else OPERATOR,
                             "recorded_at": "2026-10-13T08:30:00.123456+00:00",
                             "result": {"object_id": MISSION, "ref": f"{MISSION}@4", "event_id": event_id}}

        return Client()

    def committed(self):
        return any(who == "writer" and path == "/v1/actions" for who, _, path, _ in self.calls)

    def posts(self, path, who=None):
        return [body for who_, method, path_, body in self.calls
                if method == "POST" and path_ == path and (who is None or who_ == who)]


def make(tmp_path, service, answer="y", writer="ceo", operator="eo-dri", local=None, ids=IDS):
    said = []
    return proxy.Proxy(service.client("writer"), service.client("operator"), ids, writer, operator,
                       tmp_path / "proxy-state.json", local, ask=lambda _: answer, say=said.append), said


# ------------------------------------------------------------------ 请求与模板
@pytest.mark.parametrize(("contract", "version_models"), [(V02, models), (V03, models_v03)])
def test_the_requests_parse_under_the_parameter_models_of_their_version(contract, version_models):
    business = mission_view()["business"]
    create = proxy.create_request("Mission", DOMAIN, template("mission-create.json"), "代录", contract)
    assert create["target"] is None and create["action_type"] == "world_create_object"
    version_models.ACTION_PARAMS["world_create_object"].model_validate(create["params"])
    revise = proxy.revise_request(business, 3, PATCH, "代录", contract)
    assert revise["target"] == {"object_id": MISSION, "revision_id": REVISION, "expected_version": 5}
    version_models.ACTION_PARAMS["world_revise_object"].model_validate(revise["params"])
    assign = proxy.assign_request(business, 3, DRI, "代录", contract)
    assert version_models.ACTION_PARAMS["world_assign"].model_validate(assign["params"]).principal_id == DRI
    note = proxy.note_request("k", "CEO", "E&O DRI", "Method DRI", "human", "2026-10-13",
                              [("world_revise_object", event(1), "改")], f"{MISSION}@4",
                              "2026-10-13T08:30:00.123456+00:00", SOURCE, contract)
    params = version_models.ACTION_PARAMS["world_record_event"].model_validate(note["params"])
    assert params.category == "other" and params.declaration is None
    assert {body["contract_version"] for body in (create, revise, assign, note)} == {contract}


@pytest.mark.parametrize("version_models", [models, models_v03])
def test_the_mission_template_passes_the_strict_type_check(version_models):
    version_models.validate_input("Mission", template("mission-create.json"))


@pytest.mark.parametrize("version_models", [models, models_v03])
@pytest.mark.parametrize(("name", "object_type", "base"), [
    ("mission-task-landscape.json", "Mission", "mission-create.json"),
    ("mission-repin-goal.json", "Mission", "mission-create.json"),
    ("period-goal-revise-component.json", "PeriodGoal", None),
    ("period-goal-revise-title.json", "PeriodGoal", None),
    ("long-term-goal-revise.json", "LongTermGoal", None),
])
def test_each_revision_template_merges_into_a_valid_object(name, object_type, base, version_models):
    bases = {"PeriodGoal": {"title": "原标题", "period": "2026-10", "goal_ref": f"{GOAL}@1", "blocks": {
                 "target": {"components": [{"id": "pco", "type": "outcome", "text": "原文"}]}}},
             "LongTermGoal": {"title": "原标题", "scope": "unit", "horizon": "六个月", "parent_ref": f"{GOAL}@1",
                              "blocks": {"target": {"components": [{"id": "outcome", "type": "outcome", "text": "原文"}]}}}}
    value = template(base) if base else bases[object_type]
    version_models.validate_input(object_type, merged(value, template(name)))


def test_every_template_is_valid_json_with_placeholders_and_no_real_names():
    for path in TEMPLATES.glob("*.json"):
        text = path.read_text(encoding="utf-8")
        json.loads(text)
        assert proxy.PLACEHOLDER.search(text), path.name
    assert {path.name for path in TEMPLATES.glob("*.json")} == {
        "mission-create.json", "mission-task-landscape.json", "mission-repin-goal.json",
        "period-goal-revise-component.json", "period-goal-revise-title.json", "long-term-goal-revise.json"}


def test_a_payload_with_a_placeholder_left_is_refused(tmp_path):
    path = tmp_path / "p.json"
    path.write_text((TEMPLATES / "mission-repin-goal.json").read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(proxy.ProxyError, match="占位"):
        proxy.load_payload(path)


def test_keys_follow_the_request_so_a_rerun_gets_the_same_key():
    assert proxy.revise_key(MISSION, 3, PATCH) == proxy.revise_key(MISSION, 3, copy.deepcopy(PATCH))
    assert proxy.revise_key(MISSION, 3, PATCH) != proxy.revise_key(MISSION, 4, PATCH)
    other = copy.deepcopy(PATCH)
    other["blocks"]["execution_plan"]["components"][0]["text"] = "改过"
    assert proxy.revise_key(MISSION, 3, PATCH) != proxy.revise_key(MISSION, 3, other)
    assert proxy.assign_key(MISSION, 3, DRI).startswith("world-02-proxy:assign:")


def test_refs_are_found_in_relations_components_and_blocks():
    payload = {"goal_ref": f"{GOAL}@2", "blocks": {"definition": {"refs": [f"{MISSION}@1#definition"], "components": [
        {"id": "x", "type": "contribution", "refs": [f"{GOAL}@2#target/pco"]}]}}}
    assert [(oid, n) for oid, n, _ in proxy.refs_in(payload)] == [(GOAL, 2), (MISSION, 1), (GOAL, 2)]


# ------------------------------------------------------------------ 流程
def test_a_revision_is_shown_prepared_committed_after_a_yes_and_noted(tmp_path):
    service = Service({MISSION: mission_view(), GOAL: goal_view()})
    service.version_after = 4
    p, said = make(tmp_path, service)
    p.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    prepared, sent = service.posts("/v1/actions/prepare", "writer"), service.posts("/v1/actions", "writer")
    assert len(prepared) == 1 and len(sent) == 1
    assert sent[0]["target"]["expected_version"] == 5 and sent[0]["params"] == {"payload": PATCH}
    assert sent[0]["expected_versions"] == [{"object_id": MISSION, "expected_version": 5}]
    text = "\n".join(said)
    assert "当前：旧的 T01" in text and "改成：T01｜完成方法升级" in text
    assert "记在 CEO（ceo）名下" in text and "替 Method DRI 录" in text and SOURCE in text
    note = service.posts("/v1/actions", "operator")[0]
    assert note["action_type"] == "world_record_event"
    assert note["params"]["subject_refs"] == [f"{MISSION}@4"]  # 钉到写入后的版本
    assert note["params"]["occurred_at"] == "2026-10-13T08:30:00.123456+00:00"
    assert note["params"]["content"]["refs"] == [f"event:{event(1)}"]
    lines = note["params"]["content"]["text"].split("\n")
    assert lines[0] == "以下CEO名下的记录由E&O DRI按Method DRI的书面要求于 2026-10-13 代为录入，待Method DRI本人复核："
    assert lines[1].startswith(f"1. world_revise_object event:{event(1)}（修订Mission「完成方法升级」第 3 版：execution_plan/t01")
    assert lines[2] == f"来源：{SOURCE}"
    assert "declaration" not in note["params"]
    state = json.loads((tmp_path / "proxy-state.json").read_text(encoding="utf-8"))
    assert oct(os.stat(tmp_path / "proxy-state.json").st_mode & 0o777) == "0o600"
    assert state["pending"] == {} and len(state["receipts"]) == 1 and len(state["notes"]) == 1


def test_a_stale_base_is_refused_before_anything_is_prepared(tmp_path):
    service = Service({MISSION: mission_view(version=4)})
    p, _ = make(tmp_path, service)
    with pytest.raises(proxy.ProxyError, match="第 3 版.*现在是第 4 版"):
        p.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    assert service.posts("/v1/actions/prepare") == [] and not (tmp_path / "proxy-state.json").exists()


def test_without_a_yes_nothing_is_committed_or_remembered(tmp_path):
    service = Service({MISSION: mission_view(), GOAL: goal_view()})
    p, _ = make(tmp_path, service, answer="n")
    with pytest.raises(proxy.ProxyError, match="没有提交"):
        p.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    assert service.posts("/v1/actions") == [] and not (tmp_path / "proxy-state.json").exists()


def test_a_write_whose_answer_was_lost_is_resent_as_is(tmp_path):
    service = Service({MISSION: mission_view(), GOAL: goal_view()}, answers=[(502, "bad gateway")])
    p, _ = make(tmp_path, service)
    with pytest.raises(proxy.ProxyError, match="提交被拒"):
        p.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    remembered = json.loads((tmp_path / "proxy-state.json").read_text(encoding="utf-8"))["pending"]
    assert len(remembered) == 1
    service.views[MISSION] = mission_view(version=4)  # 其实已经写进去了：对象动了，但重发不再校验版本
    p2, said = make(tmp_path, service)
    p2.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    sent = service.posts("/v1/actions", "writer")
    assert len(sent) == 2 and sent[0] == sent[1] and len(service.posts("/v1/actions/prepare", "writer")) == 1


def test_a_resend_the_service_refuses_is_checked_and_prepared_again(tmp_path):
    service = Service({MISSION: mission_view(), GOAL: goal_view()},
                      answers=[(502, "bad gateway"), (409, {"error": {"code": "VERSION_CONFLICT"}})])
    p, _ = make(tmp_path, service)
    with pytest.raises(proxy.ProxyError):
        p.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    p2, said = make(tmp_path, service)
    p2.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    assert any("重新校验、重新 prepare" in line for line in said)
    assert len(service.posts("/v1/actions/prepare", "writer")) == 2 and len(service.posts("/v1/actions", "writer")) == 3


def test_a_rerun_after_a_missing_note_writes_only_the_note(tmp_path):
    service = Service({MISSION: mission_view(), GOAL: goal_view()})
    p, _ = make(tmp_path, service)
    service.answers = []
    original = service.client

    def failing_note(who):  # 代录说明这一次被拒：主写入已提交
        client = original(who)
        if who != "operator":
            return client

        class Refusing:
            def call(self, method, path, body=None):
                if method == "POST":
                    service.calls.append((who, method, path, body))
                    return 403, {"error": {"code": "FORBIDDEN"}}
                return client.call(method, path, body)

        return Refusing()

    p.operator = failing_note("operator")
    with pytest.raises(proxy.ProxyError, match="主写入已提交"):
        p.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    service.views[MISSION] = mission_view(version=4)  # 写进去以后对象是第 4 版，同一条命令仍认得
    p2, said = make(tmp_path, service)
    p2.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    assert len(service.posts("/v1/actions", "writer")) == 1  # 没有重复写
    assert any("已经提交过" in line for line in said) and any("已记代录说明" in line for line in said)
    assert json.loads((tmp_path / "proxy-state.json").read_text(encoding="utf-8"))["notes"]


def test_a_create_lists_the_payload_and_its_refs(tmp_path):
    service = Service({MISSION: mission_view(), GOAL: goal_view(version=3)})
    p, said = make(tmp_path, service)
    payload = template("mission-create.json")
    p.create("Mission", "method", payload, SOURCE, "method-dri")
    text = "\n".join(said)
    assert "放在域 method" in text and "definition/outcome（outcome）" in text
    assert "注意：钉在第 2 版，对象现在是第 3 版" in text  # 钉旧版只提示
    sent = service.posts("/v1/actions", "writer")[0]
    assert sent["params"]["domain_id"] == DOMAIN and sent["idempotency_key"].startswith("world-02-proxy:create:Mission:")


def test_a_ref_to_a_version_that_does_not_exist_is_refused(tmp_path):
    service = Service({GOAL: goal_view(version=1)})
    p, _ = make(tmp_path, service)
    with pytest.raises(proxy.ProxyError, match="还不存在"):
        p.create("Mission", "method", template("mission-create.json"), SOURCE, "method-dri")
    assert service.posts("/v1/actions/prepare") == []


def test_assigning_a_mission_warns_first_and_explains_a_refusal(tmp_path):
    service = Service({MISSION: mission_view(), GOAL: goal_view()}, answers=[])
    p, said = make(tmp_path, service)
    real = service.client("writer")

    class Forbidding:
        def call(self, method, path, body=None):
            if path == "/v1/actions/prepare":
                service.calls.append(("writer", method, path, body))
                return 403, {"error": {"code": "FORBIDDEN"}}
            return real.call(method, path, body)

    p.writer = Forbidding()
    with pytest.raises(proxy.ProxyError, match="FORBIDDEN[\\s\\S]*Mission 的 Owner 由所属周期目标的 DRI 指派"):
        p.assign(MISSION, 3, "method-dri", SOURCE, "method-dri")
    assert any("只能由所属周期目标「Method 10 月」的 DRI（Method DRI）指派" in line and "会被拒（FORBIDDEN）" in line
               for line in said)
    assert service.posts("/v1/actions") == []


def test_assigning_where_the_writer_is_the_goals_dri_says_so(tmp_path):
    service = Service({MISSION: mission_view(), GOAL: goal_view(dri=CEO)})
    p, said = make(tmp_path, service)
    p.assign(MISSION, 3, "method-dri", SOURCE, "method-dri")
    assert any("CEO 是所属周期目标「Method 10 月」的 DRI，可以指派" in line for line in said)
    assert service.posts("/v1/actions", "writer")[0]["params"] == {"principal_id": DRI}


def test_the_note_names_who_actually_wrote_and_warns_when_it_is_not_as(tmp_path):
    service = Service({MISSION: mission_view(), GOAL: goal_view()}, actor=AGENT)
    p, said = make(tmp_path, service)
    p.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    note = service.posts("/v1/actions", "operator")[0]
    assert note["params"]["content"]["text"].startswith("以下天枢服务主体名下的记录")
    assert any("不是 --as ceo" in line for line in said)


def test_when_the_writer_is_the_operator_the_note_names_them_once(tmp_path):
    service = Service({MISSION: mission_view(), GOAL: goal_view()}, actor=OPERATOR)
    p, said = make(tmp_path, service, writer="eo-dri")
    p.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    header = "以下记录由E&O DRI按Method DRI的书面要求于 {date} 代为录入，待Method DRI本人复核："
    note = service.posts("/v1/actions", "operator")[0]
    assert note["params"]["content"]["text"].split("\n")[0] == header.format(date="2026-10-13")  # 回执记下的日子
    today = datetime.now(proxy.CHINA).date().isoformat()
    assert f"  | {header.format(date=today)}" in said  # 提交前的摘要里就是这句，日子按当天预告


@pytest.mark.parametrize("for_key, why", [("nobody", "没有主体"), ("tianshu", "Agent"), ("ceo", "本人"),
                                          ("eo-dri", "本人")])
def test_for_names_a_colleague_who_is_neither_the_writer_nor_the_operator(tmp_path, for_key, why):
    service = Service({MISSION: mission_view(), GOAL: goal_view()})
    p, _ = make(tmp_path, service)
    with pytest.raises(proxy.ProxyError, match=why):
        p.revise(MISSION, 3, PATCH, SOURCE, for_key)
    assert service.calls == []  # 读对象、prepare 之前就停


def test_the_write_verbs_require_for(capsys):
    with pytest.raises(SystemExit) as stopped:
        proxy.main(["https://example.invalid", "--ids", "ids.json", "--as", "ceo", "--operator", "eo-dri",
                    "revise", MISSION, "--base", "3", "--payload", "patch.json", "--source", SOURCE])
    assert stopped.value.code == 2 and "--for" in capsys.readouterr().err


def test_an_agent_operator_writes_the_note_with_a_declaration(tmp_path):
    service = Service({MISSION: mission_view(), GOAL: goal_view()})
    p, _ = make(tmp_path, service, operator="tianshu")
    p.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    note = service.posts("/v1/actions", "operator")[0]
    assert note["params"]["declaration"]["scene"] == note["params"]["subject_refs"][0]


# ------------------------------------------------------------------ 契约版本跟随对象与 scope
@pytest.mark.parametrize("contract", [V02, V03])
def test_revise_and_assign_declare_the_version_the_object_is_bound_to_and_so_do_their_notes(tmp_path, contract):
    service = Service({MISSION: mission_view(contract=contract), GOAL: goal_view(dri=CEO, contract=contract)})
    p, said = make(tmp_path, service)
    p.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    p.assign(MISSION, 3, "method-dri", SOURCE, "method-dri")
    writes, notes = service.posts("/v1/actions", "writer"), service.posts("/v1/actions", "operator")
    assert [body["action_type"] for body in writes] == ["world_revise_object", "world_assign"]
    assert [body["action_type"] for body in notes] == ["world_record_event", "world_record_event"]
    assert {body["contract_version"] for body in service.posts("/v1/actions/prepare") + writes + notes} == {contract}
    assert f"prepare 通过：world_revise_object（{contract}）。" in said


@pytest.mark.parametrize("contract", ["tkos.world/0.1", None])
def test_an_object_bound_to_another_version_is_refused_before_anything_is_prepared(tmp_path, contract):
    service = Service({MISSION: mission_view(contract=contract), GOAL: goal_view()})
    p, _ = make(tmp_path, service)
    with pytest.raises(proxy.ProxyError, match=f"契约版本是 {contract}：这个脚本只认 tkos.world/0.2、tkos.world/0.3"):
        p.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    with pytest.raises(proxy.ProxyError, match="只认 tkos.world/0.2、tkos.world/0.3"):
        p.assign(MISSION, 3, "method-dri", SOURCE, "method-dri")
    assert service.posts("/v1/actions/prepare") == [] and not (tmp_path / "proxy-state.json").exists()


@pytest.mark.parametrize("contract", [V02, V03])
def test_a_create_lists_one_object_and_declares_the_scopes_version(tmp_path, contract):
    service = Service({MISSION: mission_view(contract=contract), GOAL: goal_view(version=3, contract=contract)})
    p, _ = make(tmp_path, service)
    p.create("Mission", "method", template("mission-create.json"), SOURCE, "method-dri")
    assert [path for _, _, path, _ in service.calls if "?" in path] == ["/v1/world/objects?limit=1"]
    sent, note = service.posts("/v1/actions", "writer")[0], service.posts("/v1/actions", "operator")[0]
    assert (sent["contract_version"], note["contract_version"]) == (contract, contract)


def test_a_create_in_a_scope_without_objects_needs_the_version_given(tmp_path):
    """scope 里还没有对象（例如刚建好的 scope）：认不出版本，不给 --contract-version 就停；给了就照它声明。"""
    service = Service({MISSION: mission_view(contract=V03)}, items=[])
    p, _ = make(tmp_path, service)
    payload = {"title": "合成公司", "blocks": {}}
    with pytest.raises(proxy.ProxyError, match="scope 里还没有对象.*--contract-version"):
        p.create("Company", "method", payload, SOURCE, "method-dri")
    assert service.posts("/v1/actions/prepare") == []
    p.create("Company", "method", payload, SOURCE, "method-dri", V03)
    sent, note = service.posts("/v1/actions", "writer")[0], service.posts("/v1/actions", "operator")[0]
    assert (sent["contract_version"], note["contract_version"]) == (V03, V03)


def test_a_create_whose_given_version_differs_from_the_scopes_is_refused(tmp_path):
    service = Service({MISSION: mission_view(contract=V02), GOAL: goal_view(version=3)})
    p, _ = make(tmp_path, service)
    payload = template("mission-create.json")
    with pytest.raises(proxy.ProxyError, match="--contract-version 给的是 tkos.world/0.3，scope 里的对象绑定在 "
                                               "tkos.world/0.2：两者不一致"):
        p.create("Mission", "method", payload, SOURCE, "method-dri", V03)
    assert service.posts("/v1/actions/prepare") == []
    p.create("Mission", "method", payload, SOURCE, "method-dri", V02)  # 一致就照常
    assert service.posts("/v1/actions", "writer")[0]["contract_version"] == V02


def test_a_create_in_a_scope_bound_to_another_version_is_refused(tmp_path):
    service = Service({MISSION: mission_view()}, items=[{"object_id": GOAL, "contract_version": "tkos.world/0.1"}])
    p, _ = make(tmp_path, service)
    with pytest.raises(proxy.ProxyError, match="scope 里的对象绑定在 tkos.world/0.1：这个脚本只认"):
        p.create("Company", "method", {"title": "合成公司", "blocks": {}}, SOURCE, "method-dri", V02)
    assert service.posts("/v1/actions/prepare") == []


def test_the_note_follows_the_subjects_binding_when_the_scope_is_upgraded_in_between(tmp_path):
    """主写入按 0.2 提交了、代录说明没记上，之后 scope 原地升级到 0.3：重跑同一条命令补记时，代录说明按主体对象现在
    绑定的 0.3 声明（服务端按声明的版本解析主体引用，0.2 已不能写），主写入不重复。"""
    service = Service({MISSION: mission_view(contract=V02), GOAL: goal_view()})
    p, _ = make(tmp_path, service)
    real = service.client("operator")

    class Unavailable:
        def call(self, method, path, body=None):
            if method == "POST":
                service.calls.append(("operator", method, path, body))
                return 503, {"error": {"code": "UNAVAILABLE"}}
            return real.call(method, path, body)

    p.operator = Unavailable()
    with pytest.raises(proxy.ProxyError, match="主写入已提交"):
        p.revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    service.views[MISSION] = mission_view(version=4, contract=V03)  # 升级只追加绑定，修订序号仍是写入后的那一版
    make(tmp_path, service)[0].revise(MISSION, 3, PATCH, SOURCE, "method-dri")
    [main] = service.posts("/v1/actions", "writer")
    note = service.posts("/v1/actions", "operator")[-1]
    assert (main["contract_version"], note["contract_version"]) == (V02, V03)
    assert note["params"]["subject_refs"] == [f"{MISSION}@4"]
    state = json.loads((tmp_path / "proxy-state.json").read_text(encoding="utf-8"))
    assert {body["contract_version"] for body in state["sent"].values()} == {V02, V03} and len(state["notes"]) == 1


def test_only_create_takes_a_contract_version_and_only_0_2_or_0_3(tmp_path, capsys):
    common = ["https://example.invalid", "--ids", str(tmp_path / "missing.json"), "--as", "ceo", "--operator", "eo-dri"]
    create = ["create", "Mission", "--domain", "method", "--payload", "p.json", "--source", SOURCE, "--for",
              "method-dri"]
    with pytest.raises(SystemExit) as stopped:
        proxy.main(common + create + ["--contract-version", "tkos.world/0.1"])
    assert stopped.value.code == 2 and "invalid choice" in capsys.readouterr().err
    with pytest.raises(SystemExit) as stopped:
        proxy.main(common + ["revise", MISSION, "--base", "3", "--payload", "p.json", "--source", SOURCE, "--for",
                             "method-dri", "--contract-version", V03])
    assert stopped.value.code == 2 and "unrecognized arguments" in capsys.readouterr().err
    assert proxy.main(common + create + ["--contract-version", V03]) == 1  # 参数认了，读 ids.json（这里没有）才停


def test_the_writer_must_be_a_person_and_the_state_must_be_this_scopes(tmp_path):
    service = Service({MISSION: mission_view()})
    with pytest.raises(proxy.ProxyError, match="Agent"):
        make(tmp_path, service, writer="tianshu")
    (tmp_path / "proxy-state.json").write_text(json.dumps({"scope_id": "other", "pending": {}}), encoding="utf-8")
    with pytest.raises(proxy.ProxyError, match="另一个 scope"):
        make(tmp_path, service)


def test_the_local_check_needs_the_same_version_as_the_service():
    local = proxy.LocalCheck(version("tkos-memory-service"))
    local.check(proxy.revise_request(mission_view()["business"], 3, PATCH, "代录", V02))
    with pytest.raises(proxy.ProxyError, match="本地校验不过"):
        local.check(proxy.create_request("Mission", DOMAIN, {"title": "缺 goal_ref", "blocks": {}}, "代录", V03))
    with pytest.raises(proxy.ProxyError, match="world-02 跑的是 0.0.0"):
        proxy.LocalCheck("0.0.0")


def test_the_local_check_uses_the_models_of_the_declared_version():
    local = proxy.LocalCheck(version("tkos-memory-service"))
    assert local.models(V02) is models and local.models(V03) is models_v03
    # 0.3 的修订可以代记（带 on_behalf_of），0.2 的修订模型不收这一项：同一份参数只在 0.3 下成立
    body = proxy.revise_request(mission_view()["business"], 3, PATCH, "代录", V03)
    body["params"]["on_behalf_of"] = {"principal_id": DRI, "external_record_id": "tianshu-1",
                                      "external_confirmed_at": "2026-10-15T08:00:00+00:00"}
    local.check(body)
    with pytest.raises(proxy.ProxyError, match="本地校验不过（tkos.world/0.2 参数模型"):
        local.check({**body, "contract_version": V02})


def test_token_files_must_be_private(tmp_path):
    path = tmp_path / "ceo.token"
    path.write_text("secret\n", encoding="utf-8")
    os.chmod(path, 0o644)
    with pytest.raises(proxy.ProxyError, match="权限太宽"):
        proxy.read_token(path, "写入凭证")
    os.chmod(path, 0o600)
    assert proxy.read_token(path, "写入凭证") == "secret"
    with pytest.raises(proxy.ProxyError, match="只走文件"):
        proxy.read_token(None, "代录说明凭证")


@pytest.mark.parametrize("verb", ["commit", "confirm", "agree", "accept"])
def test_there_are_no_gate_verbs(verb, capsys):
    with pytest.raises(SystemExit) as stopped:
        proxy.main(["https://example.invalid", "--ids", "ids.json", "--as", "ceo", "--operator", "eo-dri", verb, MISSION])
    assert stopped.value.code == 2 and "invalid choice" in capsys.readouterr().err
