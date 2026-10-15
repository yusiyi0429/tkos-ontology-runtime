"""deploy/world-02 的门脚本（#145，E&O-2 T2）：候选写法的解析、请求声明对象绑定的版本（0.2 或 0.3）并按那一版的模型
成立、过期与放弃、提交前记下请求与中断后重发、凭证文件权限。用假服务，不连库、不起服务；真实一轮在隔离栈上走（见票 #145）。"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

from memory_service_runtime.governed import world_v02_models as models
from memory_service_runtime.governed import world_v03_models as models_v03

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("world_02_gate", ROOT / "deploy" / "world-02" / "gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

V02, V03 = "tkos.world/0.2", "tkos.world/0.3"
MISSION = "7c1f2a3b-4d5e-4f60-8a71-92b3c4d5e6f7"
SHOT = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
REVISION = "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b"
PATCH = {"blocks": {"definition": {"components": [
    {"id": "ac-1", "type": "acceptance_criterion", "text": "三个经营场景各自的关键数据来源可定位"}]}}}


def materials_text(object_id=MISSION, version=3, patch=PATCH, colon="："):
    return (f"Agent 起草：场景定名后改验收标准第 1 条。\n\n候选修订{colon}{object_id}@{version}\n"
            f"```json\n{json.dumps(patch, ensure_ascii=False)}\n```\n")


def mission_view(version=3, object_version=5, round_=None, object_type="Mission", contract=V02):
    return {"protocol": {"contract_version": contract}, "business": {
        "object_id": MISSION, "object_type": object_type, "type_display_name": "Mission", "title": "企业经营 Context 建模",
        "version": version, "revision_id": REVISION, "object_version": object_version,
        "attributes": {"responsible": "p", "core_battle": False, "external_refs": []},
        "relations": [{"field": "goal_ref", "relation": "serves", "value": {"ref": "goal@2"}}],
        "blocks": [{"id": "definition", "value": {"components": [
            {"id": "ac-1", "type": "acceptance_criterion", "text": "三个场景的数据来源可定位"}]}}],
        "formal": {"lifecycle_status": "confirmed", "effective_revision_id": REVISION}, "round": round_},
        "records": {"lifecycle": {"status": "established", "display_name": "已成立", "event_id": "e"}}}


def state(text):
    return {"object_id": MISSION, "as_of": None, "snapshot": None if text is None else {
        "ref": f"{SHOT}@1", "blocks": [{"id": "materials", "value": {"text": text}}], "unconfirmed": True}}


class Service:
    """假服务：按路径回读对象与快照，记下每次 prepare 与提交。"""

    def __init__(self, view, snapshot_text, commit_answers=None):
        self.view, self.snapshot_text, self.calls = view, snapshot_text, []
        self.commit_answers = list(commit_answers or [])

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path.endswith("/state"):
            return 200, state(self.snapshot_text)
        if method == "GET":
            return 200, self.view
        if path == "/v1/actions/prepare":
            return 200, {"expected_versions": [{"object_id": MISSION, "expected_version": 5}]}
        if self.commit_answers:
            return self.commit_answers.pop(0)
        return 201, {"status": "committed", "receipt_id": "r-1", "result": {"event_id": "ev-1"}}

    def posts(self, path):
        return [body for method, path_, body in self.calls if method == "POST" and path_ == path]


def make(tmp_path, service, answer="y"):
    said = []
    return gate.Gate(service, tmp_path / "gate-state.json", ask=lambda _: answer, say=said.append), said


# ------------------------------------------------------------------ 候选的写法
def test_a_candidate_is_the_marker_line_and_the_json_block_after_it():
    found = gate.parse_candidate(materials_text())
    assert found == {"object_id": MISSION, "version": 3, "patch": PATCH}
    assert gate.parse_candidate(materials_text(colon=":"))["version"] == 3  # 半角冒号也认


@pytest.mark.parametrize("text", [None, "", "只是进展，没有候选"])
def test_materials_without_a_marker_hold_no_candidate(text):
    assert gate.parse_candidate(text) is None


@pytest.mark.parametrize(("text", "says"), [
    (materials_text() + materials_text(), "不止一份"),
    (f"候选修订：{MISSION}@3\n没有代码块", "没有 json 代码块"),
    (f"候选修订：{MISSION}@3\n```json\n{{不是 json\n```", "解析不了"),
    (f"候选修订：{MISSION}@3\n```json\n[1, 2]\n```", "非空的合并补丁"),
    (f"候选修订：{MISSION}@3\n```json\n{{}}\n```", "非空的合并补丁"),
])
def test_a_badly_written_candidate_is_refused(text, says):
    with pytest.raises(gate.GateError, match=says):
        gate.parse_candidate(text)


def test_the_rows_list_only_what_the_patch_names():
    business = mission_view()["business"]
    patch = {"title": "新标题", "goal_ref": "goal@3", "blocks": {"definition": {"components": [
        {"id": "ac-1", "type": "acceptance_criterion", "text": "改后"},
        {"id": "ac-9", "type": "acceptance_criterion", "text": "新增的一条"}]}}}
    found = {where: (now, then) for where, now, then in gate.rows(business, patch)}
    assert found["definition/ac-1"] == ("三个场景的数据来源可定位", "改后")
    assert found["definition/ac-9"] == ("（新增）", "新增的一条")
    assert found["title"] == ('"企业经营 Context 建模"', '"新标题"')
    assert found["goal_ref"] == ('"goal@2"', '"goal@3"')
    removal = gate.rows(business, {"blocks": {"definition": {"components": [{"id": "ac-1", "removed": True}]}}})
    assert removal == [("definition/ac-1", "三个场景的数据来源可定位", "（删除）")]


# ------------------------------------------------------------------ 请求按所声明版本的模型成立
@pytest.mark.parametrize(("contract", "version_models"), [(V02, models), (V03, models_v03)])
@pytest.mark.parametrize(("object_type", "commit", "confirm"), [
    ("Mission", "world_commit_mission", "world_confirm_mission"),
    ("PeriodGoal", "world_commit_period_goal", "world_confirm_period_goal"),
])
def test_the_requests_parse_under_the_parameter_models_of_their_version(object_type, commit, confirm, contract,
                                                                        version_models):
    business = mission_view(object_type=object_type)["business"]
    body = gate.commit_request(business, PATCH, [f"{SHOT}@1#materials"], "带候选承诺", contract)
    assert (body["action_type"], body["contract_version"]) == (commit, contract)
    assert body["target"] == {"object_id": MISSION, "revision_id": REVISION, "expected_version": 5}
    params = version_models.ACTION_PARAMS[commit].model_validate(body["params"])
    assert params.payload == PATCH and params.content.refs == [f"{SHOT}@1#materials"]
    accept = gate.confirm_request(business, "accepted", "同意", contract)
    assert (accept["action_type"], accept["contract_version"]) == (confirm, contract)
    assert version_models.ACTION_PARAMS[confirm].model_validate(accept["params"]).outcome == "accepted"
    returned = gate.confirm_request(business, "returned", None, contract)
    assert returned["params"] == {"outcome": "returned"}


def test_the_candidate_of_the_example_carries_formal_blocks_only():
    models.check_candidate("Mission", PATCH)  # 定义块是正式块，可以作候选（第 12 节）
    with pytest.raises(ValueError):
        models.check_candidate("Mission", {"blocks": {"execution_plan": {"text": "活动块"}}})


def test_a_key_changes_with_the_object_version_so_a_second_round_on_the_same_revision_is_a_new_request():
    first = gate.commit_request(mission_view(object_version=5)["business"], PATCH, [], "x", V02)["idempotency_key"]
    again = gate.commit_request(mission_view(object_version=7)["business"], PATCH, [], "x", V02)["idempotency_key"]
    other = gate.commit_request(mission_view(object_version=5)["business"], {"title": "别的"}, [], "x",
                                V02)["idempotency_key"]
    assert len({first, again, other}) == 3 and first.startswith("world-02-gate:commit:" + MISSION + ":" + REVISION)
    accept = gate.confirm_request(mission_view()["business"], "accepted", None, V02)["idempotency_key"]
    assert accept != gate.confirm_request(mission_view()["business"], "returned", None, V02)["idempotency_key"]
    # 键不含契约版本：升级前记下的请求，升级后重跑还认得（见下面升级前后的用例）
    assert first == gate.commit_request(mission_view(object_version=5)["business"], PATCH, [], "x",
                                        V03)["idempotency_key"]


def test_only_missions_and_period_goals_are_handled():
    with pytest.raises(gate.GateError, match="只支持 Mission 与周期目标"):
        gate.commit_request(mission_view(object_type="LongTermGoal")["business"], PATCH, [], "x", V02)


# ------------------------------------------------------------------ 承诺与确认
def test_a_commit_from_the_snapshot_cites_its_materials_and_is_committed_after_a_yes(tmp_path):
    service = Service(mission_view(), materials_text())
    runner, said = make(tmp_path, service)
    receipt = runner.commit(MISSION, from_snapshot=True, candidate_file=None, note=None)
    assert receipt["result"]["event_id"] == "ev-1"
    prepared, committed = service.posts("/v1/actions/prepare"), service.posts("/v1/actions")
    assert len(prepared) == len(committed) == 1
    assert committed[0]["params"]["payload"] == PATCH
    assert committed[0]["params"]["content"]["refs"] == [f"{SHOT}@1#materials"]
    assert committed[0]["expected_versions"] == [{"object_id": MISSION, "expected_version": 5}]
    stored = json.loads((tmp_path / "gate-state.json").read_text(encoding="utf-8"))
    assert stored["pending"] == {} and list(stored["receipts"]) == [committed[0]["idempotency_key"]]
    assert stored["sent"] == {committed[0]["idempotency_key"]: committed[0]}  # 实际提交的请求体留着，可原样重发
    assert oct(os.stat(tmp_path / "gate-state.json").st_mode & 0o777) == "0o600"
    assert any("三个经营场景各自的关键数据来源可定位" in line for line in said)


def test_a_stale_candidate_is_refused_before_anything_is_prepared(tmp_path):
    service = Service(mission_view(version=4), materials_text(version=3))
    runner, _ = make(tmp_path, service)
    with pytest.raises(gate.GateError, match="已过期"):
        runner.commit(MISSION, from_snapshot=True, candidate_file=None, note=None)
    assert service.posts("/v1/actions/prepare") == []


def test_without_a_yes_nothing_is_committed_or_remembered(tmp_path):
    service = Service(mission_view(), materials_text())
    runner, _ = make(tmp_path, service, answer="n")
    with pytest.raises(gate.GateError, match="没有提交"):
        runner.commit(MISSION, from_snapshot=True, candidate_file=None, note=None)
    assert service.posts("/v1/actions") == [] and not (tmp_path / "gate-state.json").exists()


def test_an_edited_candidate_from_a_file_still_cites_the_agents_draft(tmp_path):
    edited = {"blocks": {"definition": {"components": [
        {"id": "ac-1", "type": "acceptance_criterion", "text": "本人改过的写法"}]}}}
    path = tmp_path / "edited.json"
    path.write_text(json.dumps(edited, ensure_ascii=False), encoding="utf-8")
    service = Service(mission_view(), materials_text())
    runner, _ = make(tmp_path, service)
    runner.commit(MISSION, from_snapshot=False, candidate_file=path, note=None)
    body = service.posts("/v1/actions")[0]
    assert body["params"]["payload"] == edited and body["params"]["content"]["refs"] == [f"{SHOT}@1#materials"]
    assert "据快照" in body["params"]["content"]["text"]


def test_a_candidate_written_for_another_object_is_not_taken_or_cited(tmp_path):
    other = "2b3c4d5e-6f70-4a81-9b2c-3d4e5f607182"
    runner, _ = make(tmp_path, Service(mission_view(), materials_text(object_id=other)))
    with pytest.raises(gate.GateError, match="不是这个对象"):
        runner.commit(MISSION, from_snapshot=True, candidate_file=None, note=None)
    path = tmp_path / "patch.json"
    path.write_text(json.dumps(PATCH), encoding="utf-8")
    service = Service(mission_view(), materials_text(object_id=other))
    make(tmp_path, service)[0].commit(MISSION, from_snapshot=False, candidate_file=path, note=None)
    assert "refs" not in service.posts("/v1/actions")[0]["params"]["content"]


def test_a_confirmation_shows_the_rounds_candidate_and_sends_the_outcome(tmp_path):
    round_ = {"display_name": "已承诺", "opened_by_event_id": "ev-0", "candidate": PATCH}
    service = Service(mission_view(round_=round_), None)
    runner, said = make(tmp_path, service)
    runner.confirm(MISSION, outcome="accepted", note="同意改")
    body = service.posts("/v1/actions")[0]
    assert (body["action_type"], body["params"]) == ("world_confirm_mission",
                                                    {"outcome": "accepted", "content": {"text": "同意改"}})
    assert any("这一轮留存的候选" in line for line in said)


# ------------------------------------------------------------------ 契约版本跟随对象
@pytest.mark.parametrize("contract", [V02, V03])
def test_the_requests_declare_the_version_the_object_is_bound_to(tmp_path, contract):
    service = Service(mission_view(contract=contract), materials_text())
    runner, said = make(tmp_path, service)
    runner.commit(MISSION, from_snapshot=True, candidate_file=None, note=None)
    round_ = {"display_name": "已承诺", "opened_by_event_id": "ev-0", "candidate": PATCH}
    service.view = mission_view(object_version=6, round_=round_, contract=contract)
    runner.confirm(MISSION, outcome="accepted", note=None)
    prepared, sent = service.posts("/v1/actions/prepare"), service.posts("/v1/actions")
    assert [body["action_type"] for body in sent] == ["world_commit_mission", "world_confirm_mission"]
    assert {body["contract_version"] for body in prepared + sent} == {contract}
    assert any(f"prepare 通过：world_commit_mission（{contract}）" in line for line in said)


@pytest.mark.parametrize("contract", ["tkos.world/0.1", None])
def test_an_object_bound_to_another_version_is_refused_before_anything_is_prepared(tmp_path, contract):
    service = Service(mission_view(contract=contract), materials_text())
    runner, _ = make(tmp_path, service)
    with pytest.raises(gate.GateError, match="只认 tkos.world/0.2、tkos.world/0.3"):
        runner.commit(MISSION, from_snapshot=True, candidate_file=None, note=None)
    with pytest.raises(gate.GateError, match=f"契约版本是 {contract}"):
        runner.confirm(MISSION, outcome="accepted", note=None)
    assert service.posts("/v1/actions/prepare") == [] and not (tmp_path / "gate-state.json").exists()


# ------------------------------------------------------------------ 中断后重发
def test_a_commit_whose_answer_was_lost_is_resent_as_is(tmp_path):
    service = Service(mission_view(), materials_text(), commit_answers=[(502, "bad gateway")])
    runner, _ = make(tmp_path, service)
    with pytest.raises(gate.GateError, match="提交被拒：502"):
        runner.commit(MISSION, from_snapshot=True, candidate_file=None, note=None)
    pending = json.loads((tmp_path / "gate-state.json").read_text(encoding="utf-8"))["pending"]
    assert len(pending) == 1
    again = Service(mission_view(), materials_text())
    make(tmp_path, again)[0].commit(MISSION, from_snapshot=True, candidate_file=None, note=None)
    assert again.posts("/v1/actions/prepare") == []  # 原样重发，不再 prepare
    assert again.posts("/v1/actions") == list(pending.values())


def test_a_resend_the_service_refuses_is_dropped_and_prepared_again(tmp_path):
    service = Service(mission_view(), materials_text(), commit_answers=[(502, "bad gateway")])
    runner, _ = make(tmp_path, service)
    with pytest.raises(gate.GateError):
        runner.commit(MISSION, from_snapshot=True, candidate_file=None, note=None)
    again = Service(mission_view(), materials_text(),
                    commit_answers=[(409, {"error": {"code": "STALE_DEPENDENCY"}})])
    make(tmp_path, again)[0].commit(MISSION, from_snapshot=True, candidate_file=None, note=None)
    assert len(again.posts("/v1/actions/prepare")) == 1 and len(again.posts("/v1/actions")) == 2


def test_a_request_left_from_before_the_upgrade_is_prepared_again_under_0_3(tmp_path):
    """升级前记下、没提交的 0.2 请求：升级只追加绑定，对象版本不变，所以重跑认得它、原样重发；服务端拒绝（4xx）后丢掉，
    按对象现在绑定的 0.3 重新 prepare，幂等键不变。"""
    service = Service(mission_view(contract=V02), materials_text(), commit_answers=[(502, "bad gateway")])
    runner, _ = make(tmp_path, service)
    with pytest.raises(gate.GateError, match="提交被拒：502"):
        runner.commit(MISSION, from_snapshot=True, candidate_file=None, note=None)
    [left] = json.loads((tmp_path / "gate-state.json").read_text(encoding="utf-8"))["pending"].values()
    assert left["contract_version"] == V02
    again = Service(mission_view(contract=V03), materials_text(),
                    commit_answers=[(409, {"error": {"code": "PROTOCOL_BINDING_CONFLICT"}})])
    make(tmp_path, again)[0].commit(MISSION, from_snapshot=True, candidate_file=None, note=None)
    resent, sent = again.posts("/v1/actions")
    assert resent == left
    assert (sent["contract_version"], sent["idempotency_key"]) == (V03, left["idempotency_key"])
    assert [body["contract_version"] for body in again.posts("/v1/actions/prepare")] == [V03]


# ------------------------------------------------------------------ 凭证
def test_a_token_file_must_be_private(tmp_path):
    path = tmp_path / "me.token"
    path.write_text("t0ken\n", encoding="utf-8")
    os.chmod(path, 0o644)
    with pytest.raises(gate.GateError, match="权限太宽"):
        gate.read_token(path)
    os.chmod(path, 0o600)
    assert gate.read_token(path) == "t0ken"
    with pytest.raises(gate.GateError, match="找不到凭证文件"):
        gate.read_token(tmp_path / "missing.token")
