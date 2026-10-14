"""#169：0.3 的执行类与读侧，经真 API 在隔离栈上测（ADR-0011，契约 0.3 第 1、9、10、12、14、15 节）。

一个随机 tenant 的 0.2 scope：照 tests/test_world_v03_lifecycle_db.py 经 HTTP 播种各状态的对象，另记几条给跨版本
查询用的 0.2 行（委托、关注标记、外部事件、问题、Strategy 的一轮、公司复盘），然后照原地升级把整个 scope 切到 0.3
（tests/world_v03_fixture.py）。之后的写入都声明 0.3，断言：

- 完成的规则：Task、Mission 由对象 DRI 本人带证据确认完成，Agent 不能记；Activity 交付即关闭；重开由对象 DRI 或
  上一级记、引用证据或问题，撤回两者都能记；升级前记的事件不能撤回。
- 新门：Task 计划确认过才能开始；再确认 Mission 不出新修订；承诺 Mission 须带 Task 全景。
- 守卫：Task 计划确认之后改了工作结果、验收标准，Mission DRI 确认之前 Task 不能确认完成，确认之后能（#171；治理点变更
  的确认与修订守卫在 tests/test_world_v03_task_changes_db.py）。
- 跨版本：升级前登记的委托照常代记、0.3 的撤销撤得掉它；升级前的关注标记算数；升级前提出的问题接着路由；0.3 的更正
  与引用指向 0.2 的事件；取事件按每行的版本解释种类；升级前开的一轮在 0.3 补齐；升级前确认的公司复盘锚定 0.3 的周期目标。
- 读侧：取对象、列对象与取上下文给出 upgraded_from；重放 0.3 的回执返回原回执。

对照值取自播种时的回执与契约，不从被测函数推。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from memory_service_runtime.governed import control, db, world_v03_readers
from tests.test_world_v03_lifecycle_db import SPEC, World, _install, _run, _seed, provision
from tests.world_v03_fixture import DOCS, V02, V03, World03, upgrade

pytestmark = [pytest.mark.db, pytest.mark.owner]
EVIDENCE = {"text": "合成：验收记录", "artifacts": ["https://example.invalid/acceptance.pdf"]}


def _moment(**delta) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat(timespec="seconds")


def _of_type(w: World, object_type: str) -> list[dict]:
    response = w.clients["ceo"].get("/v1/world/objects", params={"type": object_type, "limit": 100})
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _seed_cross_era(w: World03, made: dict[str, str]) -> dict[str, str]:
    """升级前再记几条 0.2 的行，给 0.2 里只查 0.2 行、0.3 要两段都读的查询用（ADR-0011「后果」）。"""
    pid = {key: p["principal_id"] for key, p in w.ids["principals"].items()}
    extra = {"strategy": _of_type(w, "Strategy")[0]["object_id"], "company": _of_type(w, "Company")[0]["object_id"]}
    extra["grant"] = w.act("ic", "world_grant_delegation", contract=V02, params={
        "delegate_principal_id": pid["agent"], "families": ["lifecycle", "gate"], "domain_ids": [w.ids["domains"]["eo"]],
        "valid_until": _moment(days=1)})["event_id"]
    extra["marked"] = w.act("ceo", "world_mark_core_battle", made["M_prog"], contract=V02)["event_id"]
    extra["meeting"] = w.act("ceo", "world_record_event", contract=V02, params={
        "category": "meeting", "subject_refs": [w.ref(made["T_prog"])], "occurred_at": _moment(hours=-2),
        "content": {"text": "合成：周会记了 T_prog 的进展"}})["event_id"]
    declared = {"scene": w.ref(made["M_prog"]), "trigger": "合成：周检", "human_acceptance": {"required": False}}
    snapshot = w.act("agent", "world_refresh_state", contract=V02, params={"declaration": declared, "payload": {
        "title": "合成：M_prog 周检", "subject_ref": w.ref(made["M_prog"]), "as_of": _moment(hours=-1),
        "payload_type": "execution_state", "source_event_refs": [f"event:{extra['meeting']}"],
        "blocks": {"issues": {"components": [{"id": "iss-x", "type": "issue", "text": "要不要换供应商？",
                                               "attributes": {"core_question": "要不要换供应商？"}}]}}}})
    extra["issue_ref"] = f"{snapshot['ref']}#issues/iss-x"
    extra["raised"] = w.act("agent", "world_raise_issue", contract=V02,
                            params={"issue_ref": extra["issue_ref"], "declaration": declared})["event_id"]
    extra["round"] = w.act("ceo", "world_assign_strategy_round", extra["strategy"], contract=V02,
                           params={"principal_ids": [pid["dri"]]})["event_id"]
    # 公司复盘最后记：此后 scope 里有了已确认的公司复盘，新的周期目标都要以它为依据（补 24）
    review = w.act("ceo", "world_refresh_state", contract=V02, params={"payload": {
        "title": "合成：公司复盘", "subject_ref": w.ref(extra["company"]), "as_of": _moment(minutes=-30),
        "period": "2040-03", "payload_type": "company_review", "source_event_refs": [f"event:{extra['meeting']}"],
        "blocks": {"results": {"text": "合成：上期结果"}}}})
    extra["review"], extra["review_ref"] = review["object_id"], review["ref"]
    extra["review_confirmed"] = w.act("ceo", "world_confirm_review", contract=V02, target={
        "object_id": review["object_id"], "revision_id": review["revision_id"], "expected_version": 1})["event_id"]
    return extra


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-03-actions")
    spec = {**SPEC, "tenant_id": f"runtime-acceptance-world-03-actions-{uuid4().hex[:12]}"}
    (tmp / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    patch.setattr(provision, "DOCS", DOCS)
    patch.setattr(sys, "argv", ["provision.py", str(tmp / "spec.json"), str(tmp / "out")])
    try:
        provision.main()
        ids, tokens = _install(tmp / "out", tmp)
        made, at = _seed(World(ids, tokens))
        w = World03(ids, tokens)
        extra = _seed_cross_era(w, made)
        round_before = w.read(extra["strategy"])["business"]["round"]
        dry = _run(control.upgrade_world, scope_id=ids["scope_id"], to=V03, dry_run=True)
        rebound = upgrade(ids, tmp)
        yield SimpleNamespace(ids=ids, made=made, at=at, extra=extra, rebound=rebound, w=w, dry=dry,
                              round_before=round_before,
                              pid={key: p["principal_id"] for key, p in ids["principals"].items()},
                              session=lambda: db.transaction(tokens["ceo"]))
    finally:
        db._close_pool()
        patch.undo()


def _lifecycle(world, oid: str) -> dict:
    return world.w.read(oid)["records"]["lifecycle"]


def _events(world, oid: str) -> dict[str, dict]:
    response = world.w.clients["ceo"].get(f"/v1/world/objects/{oid}/events")
    assert response.status_code == 200, response.text
    return {event["event_id"]: event for event in response.json()["events"]}


# ------------------------------------------------------------------ 升级与读侧
def test_the_whole_scope_is_rebound_to_0_3_and_reads_with_the_pre_upgrade_state(world):
    made, at = world.made, world.at
    with world.session() as (conn, ctx):
        latest = {row["object_id"]: (row["contract_version"], row["binding_version"]) for row in conn.execute(
            """SELECT o.object_id::text AS object_id, b.contract_version, b.binding_version FROM gov_objects o
                 JOIN LATERAL (SELECT contract_version, binding_version FROM gov_object_protocol_bindings x
                                WHERE x.scope_id=o.scope_id AND x.object_id=o.object_id
                                ORDER BY binding_version DESC LIMIT 1) b ON true
                WHERE o.scope_id=%s""", (ctx.scope_id,)).fetchall()}
    assert set(world.rebound) <= set(latest) and {latest[oid] for oid in world.rebound} == {(V03, 2)}
    assert {version for version, _ in latest.values()} == {V03}  # 升级后建的对象直接绑在 0.3
    view = world.w.read(made["M_deliv"])
    assert view["protocol"]["interpretation_status"] == "world_v0_3"
    assert view["records"]["lifecycle"] == {
        "status": "in_progress", "display_name": "进行中", "event_id": at["M_deliv.deliver"],
        "upgraded_from": {"contract_version": V02, "status": "delivered", "display_name": "已交付",
                          "event_id": at["M_deliv.deliver"]}}
    assert _lifecycle(world, made["M_est"])["upgraded_from"] is None  # 状态没被映射改过的不标
    items = {item["object_id"]: item for item in _of_type(world.w, "Activity")}
    assert {item["contract_version"] for item in items.values()} == {V03}
    assert items[made["A_agent_deliv"]]["lifecycle"] == {
        "status": "closed", "display_name": "已关闭", "event_id": at["A_agent_deliv.deliver"],
        "upgraded_from": {"contract_version": V02, "status": "delivered", "display_name": "已交付",
                          "event_id": at["A_agent_deliv.deliver"]}}


def test_the_context_of_an_upgraded_object_names_its_pre_upgrade_state(world):
    response = world.w.clients["ceo"].post(f"/v1/world/objects/{world.made['M_deliv']}/context",
                                           json={"question": "进展到哪了"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["contract_version"] == V03
    assert (f"生命周期：进行中（事件 `event:{world.at['M_deliv.deliver']}`），升级前（{V02}）：已交付"
            f"（事件 `event:{world.at['M_deliv.deliver']}`）") in body["context_pack"]["markdown"]
    layer = body["context_pack"]["layers"][0]["object"]
    assert layer["lifecycle"]["upgraded_from"]["status"] == "delivered"


def test_events_of_an_upgraded_object_are_read_each_by_the_version_it_was_recorded_under(world):
    events = _events(world, world.made["M_closed"])
    accepted = events[world.at["M_closed.accept"]]  # 验收通过只在 0.2 的登记里
    assert (accepted["kind"], accepted["class"], accepted["action"]) == ("accept", "lifecycle", "world_accept")


# ------------------------------------------------------------------ 完成的规则
def test_only_the_task_dri_confirms_completion_and_only_with_evidence(world):
    w, task = world.w, world.made["T_deliv"]
    assert w.refused("INVALID_REQUEST", "ic", "world_confirm_completion", task)["code"]  # 必带内容
    error = w.refused("INVALID_STATE", "ic", "world_confirm_completion", task, {"content": {"text": "做完了"}})
    assert "evidence_cited" in error["message"]
    w.refused("FORBIDDEN", "owner", "world_confirm_completion", task, {"content": EVIDENCE})  # Mission DRI 不替 Task DRI 记
    declared = {"scene": w.ref(task), "trigger": "合成", "human_acceptance": {"required": False}}
    w.refused("FORBIDDEN", "agent", "world_confirm_completion", task, {"content": EVIDENCE, "declaration": declared})
    w.refused("ACTION_NOT_SUPPORTED_FOR_PROTOCOL", "ic", "world_deliver", task)  # 0.3 的交付只接 Activity
    done = w.act("ic", "world_confirm_completion", task, {"content": EVIDENCE})
    assert done["contract_version"] == V03
    assert _lifecycle(world, task) == {"status": "closed", "display_name": "已关闭", "event_id": done["event_id"],
                                       "upgraded_from": None}
    event = _events(world, task)[done["event_id"]]
    assert (event["kind"], event["class"], event["content"]["artifacts"]) == ("complete", "lifecycle",
                                                                               EVIDENCE["artifacts"])


def test_a_task_starts_only_after_its_task_dri_confirms_the_plan(world):
    w, task = world.w, world.made["T_assigned"]
    assert "task_plan_confirmed" in w.refused("INVALID_STATE", "ic", "world_start", task)["message"]
    w.refused("FORBIDDEN", "owner", "world_confirm_task_plan", task)  # 持 IC，但不是这个 Task 的 Task DRI
    before = w.read(task)["business"]
    confirmed = w.act("ic", "world_confirm_task_plan", task, {"content": {"text": "合成：计划已核对"}})
    after = w.read(task)["business"]
    assert (after["version"], after["revision_id"]) == (before["version"], before["revision_id"])  # 不出新修订
    event = _events(world, task)[confirmed["event_id"]]
    assert event["kind"] == "plan.confirmed" and event["subject_refs"][0]["revision_id"] == before["revision_id"]
    started = w.act("ic", "world_start", task)
    assert _lifecycle(world, task)["event_id"] == started["event_id"]
    w.act("ic", "world_confirm_task_plan", task)  # 进行中也能再确认，自环
    assert _lifecycle(world, task)["status"] == "in_progress"


def test_a_changed_outcome_after_the_plan_is_confirmed_holds_completion(world):
    w, task = world.w, world.made["T_prog"]
    w.act("ic", "world_confirm_task_plan", task)
    since = w.read(task)["business"]["version"]
    w.act("ic", "world_revise_object", task, {"payload": {"blocks": {"definition": {"components": [
        {"id": "out-1", "type": "outcome", "text": "合成：改后的工作结果"}]}}}})
    error = w.refused("INVALID_STATE", "ic", "world_confirm_completion", task, {"content": EVIDENCE})
    assert "task_change_confirmed" in error["message"]
    with world.session() as (conn, ctx):
        head = world_v03_readers.head_and_binding(conn, ctx, task)[0]
        assert world_v03_readers.pending_task_change(conn, ctx, head) == {"since_version": since,
                                                                         "components": ["out-1"]}
    assert w.read(task)["business"]["pending_change"] == {"since_version": since, "components": ["out-1"]}
    # Mission DRI 确认这次改动（#171），钉住改后的修订；之后没有待确认的改动，Task DRI 能确认完成。
    w.refused("FORBIDDEN", "ic", "world_confirm_task_change", task)  # 策略：OWNER，Task DRI 不替 Mission DRI 记
    confirmed = w.act("owner", "world_confirm_task_change", task, {"content": {"text": "合成：改后的工作结果可以"}})
    event = _events(world, task)[confirmed["event_id"]]
    assert (event["kind"], event["class"], event["subject_refs"][0]["object_version"]) == (
        "task_change.confirmed", "gate", since + 1)
    assert w.read(task)["business"]["pending_change"] is None
    error = w.refused("INVALID_STATE", "owner", "world_confirm_task_change", task)  # 没有待确认的改动
    assert "task_change_pending" in error["message"]
    done = w.act("ic", "world_confirm_completion", task, {"content": EVIDENCE})
    assert _lifecycle(world, task) == {"status": "closed", "display_name": "已关闭", "event_id": done["event_id"],
                                       "upgraded_from": None}


def test_an_activity_closes_on_delivery_and_its_task_dri_reopens_it_with_evidence(world):
    w, activity = world.w, world.made["A_adj"]
    declared = {"scene": w.ref(activity), "trigger": "合成：执行", "human_acceptance": {"required": False}}
    delivered = w.act("agent", "world_deliver", activity, {"content": {"text": "合成：交付"}, "declaration": declared})
    assert _lifecycle(world, activity) == {"status": "closed", "display_name": "已关闭",
                                           "event_id": delivered["event_id"], "upgraded_from": None}
    error = w.refused("INVALID_STATE", "ic", "world_reopen", activity, {"content": {"text": "要返工"}})
    assert "evidence_or_issue_cited" in error["message"]
    w.refused("FORBIDDEN", "agent", "world_reopen", activity,
              {"content": {"text": "返工", "refs": [f"event:{delivered['event_id']}"]}, "declaration": declared})
    reopened = w.act("ic", "world_reopen", activity, {"content": {"text": "合成：质量不够",
                                                                  "refs": [f"event:{delivered['event_id']}"]}})
    assert _lifecycle(world, activity)["event_id"] == reopened["event_id"]


def test_the_mission_dri_reopens_a_task_on_an_issue_and_the_task_dri_may_withdraw_it(world):
    """重开的记录者是合成类别 self_or_parent：Mission DRI（上一级）记的重开，Task DRI（对象 DRI）也能撤回。"""
    w, task = world.w, world.made["T_closed"]
    reopened = w.act("owner", "world_reopen", task, {"content": {"text": "合成：见问题",
                                                                 "refs": [world.extra["issue_ref"]]}})
    assert _lifecycle(world, task)["status"] == "in_progress"
    back = w.act("ic", "world_reopen", task, {"outcome": "withdrawn", "supersedes_event_id": reopened["event_id"]})
    assert _lifecycle(world, task) == {"status": "closed", "display_name": "已关闭", "event_id": back["event_id"],
                                       "upgraded_from": None}


def test_an_event_recorded_before_the_upgrade_is_not_withdrawn(world):
    w, task = world.w, world.made["T_cancelled"]
    w.refused("INVALID_STATE", "owner", "world_cancel", task,
              {"outcome": "withdrawn", "supersedes_event_id": world.at["T_cancelled.cancel"]})


def test_a_mission_dri_confirms_completion_and_a_round_in_progress_is_voided(world):
    w, mission = world.w, world.made["M_deliv_round"]
    assert w.read(mission)["business"]["round"] is not None
    w.refused("FORBIDDEN", "dri", "world_confirm_completion", mission, {"content": EVIDENCE})  # RU DRI 不替 Mission DRI 记
    done = w.act("owner", "world_confirm_completion", mission, {"content": EVIDENCE})
    view = w.read(mission)
    assert view["business"]["round"] is None and view["records"]["lifecycle"]["event_id"] == done["event_id"]


# ------------------------------------------------------------------ 新门
def test_the_ru_dri_reconfirms_an_established_mission_without_a_new_revision(world):
    w, mission = world.w, world.made["M_est"]
    w.refused("FORBIDDEN", "owner", "world_reconfirm_mission", mission)  # 策略：DOMAIN_DRI
    w.refused("INVALID_REQUEST", "dri", "world_reconfirm_mission", mission,
              {"outcome": "withdrawn", "supersedes_event_id": world.at["M_est.confirm"]})
    before = w.read(mission)["business"]
    reconfirmed = w.act("dri", "world_reconfirm_mission", mission, {"content": {"text": "合成：Task 全景定为新基线"}})
    after = w.read(mission)
    assert (after["business"]["version"], after["business"]["revision_id"]) == (before["version"], before["revision_id"])
    assert after["records"]["lifecycle"]["status"] == "established"
    event = _events(world, mission)[reconfirmed["event_id"]]
    assert event["kind"] == "reconfirm" and event["subject_refs"][0]["revision_id"] == before["revision_id"]


def test_a_mission_is_committed_only_with_a_task_panorama(world):
    w, pid = world.w, world.pid
    goal_ref = w.ref(world.made["P1"])
    mission = w.act("dri", "world_create_object", params={
        "domain_id": world.ids["domains"]["eo"], "object_type": "Mission",
        "payload": {"title": "合成 Mission（0.3 立项）", "goal_ref": goal_ref,
                    "blocks": {"mission_plan": {"text": "Play：合成打法。"}}}})["object_id"]
    w.act("dri", "world_assign", mission, {"principal_id": pid["owner"]})
    assert "task_panorama_present" in w.refused("INVALID_STATE", "owner", "world_commit_mission", mission)["message"]
    w.act("owner", "world_revise_object", mission, {"payload": {"blocks": {"execution_plan": {"components": [
        {"id": "task-a", "type": "plan_item", "text": "Task A：合成", "attributes": {}}]}}}})
    w.refused("INVALID_STATE", "owner", "world_commit_mission", mission)  # 没写 Task DRI
    w.act("owner", "world_revise_object", mission, {"payload": {"blocks": {"execution_plan": {"components": [
        {"id": "task-a", "type": "plan_item", "text": "Task A：合成", "attributes": {"responsible": pid["ic"]}}]}}}})
    w.act("owner", "world_commit_mission", mission)
    confirmed = w.act("dri", "world_confirm_mission", mission, {"outcome": "accepted"})
    assert _lifecycle(world, mission) == {"status": "established", "display_name": "已成立",
                                          "event_id": confirmed["event_id"], "upgraded_from": None}


# ------------------------------------------------------------------ 跨版本
def test_a_delegation_granted_before_the_upgrade_records_on_behalf_until_revoked_after_it(world):
    w, pid, grant = world.w, world.pid, world.extra["grant"]
    on_behalf = {"principal_id": pid["ic"], "external_record_id": "synthetic:confirm:1",
                 "external_confirmed_at": _moment(minutes=-1)}
    delegations = w.read(world.made["T_adj"])["identity"]["delegations"]
    assert [item["event_id"] for item in delegations] == [grant]
    done = w.act("agent", "world_confirm_completion", world.made["T_adj"],
                 {"content": EVIDENCE, "on_behalf_of": on_behalf})
    assert done["on_behalf_of"]["delegation_event_id"] == grant  # 确认完成只由人记，但可以按委托代记
    event = _events(world, world.made["T_adj"])[done["event_id"]]
    assert event["principal"]["principal_id"] == pid["agent"] and event["on_behalf_of"]["principal_id"] == pid["ic"]
    w.act("ic", "world_revoke_delegation", params={"delegation_event_id": grant})
    w.refused("INVALID_STATE", "ic", "world_revoke_delegation", params={"delegation_event_id": grant})
    w.refused("FORBIDDEN", "agent", "world_confirm_completion", world.made["T_wd"],
              {"content": EVIDENCE, "on_behalf_of": {**on_behalf, "external_record_id": "synthetic:confirm:2"}})


def test_a_core_battle_marked_before_the_upgrade_is_not_marked_again(world):
    error = world.w.refused("INVALID_STATE", "ceo", "world_mark_core_battle", world.made["M_prog"])
    assert "once" in error["message"]


def test_an_issue_raised_before_the_upgrade_is_routed_after_it(world):
    w = world.w
    declared = {"scene": w.ref(world.made["M_prog"]), "trigger": "合成：周检", "human_acceptance": {"required": False}}
    routed = w.act("agent", "world_route_issue", params={"issue_ref": world.extra["issue_ref"],
                                                          "to_principal_id": world.pid["dri"], "declaration": declared})
    assert routed["contract_version"] == V03 and routed["issue"]["status"] == "routed"
    issue, = w.read(world.made["M_prog"])["records"]["open_issues"]
    assert (issue["component_id"], issue["lifecycle"]["event_id"], issue["route_target"]["principal_id"]) == (
        "iss-x", routed["event_id"], world.pid["dri"])


def test_0_3_corrections_and_references_reach_events_recorded_before_the_upgrade(world):
    w, task, meeting = world.w, world.made["T_prog"], world.extra["meeting"]
    correction = w.act("ceo", "world_record_event", params={
        "category": "correction", "subject_refs": [w.ref(task)], "occurred_at": _moment(hours=-2),
        "content": {"text": "合成：周会记错了"}, "supersedes_event_id": meeting})
    assert _events(world, task)[meeting]["corrected_by"] == [correction["event_id"]]
    cited = w.act("ceo", "world_record_event", params={
        "category": "other", "subject_refs": [w.ref(task)], "occurred_at": _moment(minutes=-5),
        "content": {"text": "合成：引用升级前的验收", "refs": [f"event:{world.at['M_closed.accept']}"]}})
    assert _events(world, task)[cited["event_id"]]["content"]["refs"][0]["event_id"] == world.at["M_closed.accept"]


def test_the_dry_run_counts_a_strategy_round_opened_in_draft(world):
    """Strategy 草稿时指定本轮开的一轮也是带过去的一轮（契约 0.3 第 10.1、1.4 节）：干跑按读侧的 business.round 计。"""
    assert world.round_before["opened_by_event_id"] == world.extra["round"]
    mapped = {item["object_id"]: item for item in world.dry["mapping"]}
    assert mapped[world.extra["strategy"]]["from_status"] == "draft"
    assert mapped[world.extra["strategy"]]["open_round"] is True
    assert world.dry["open_rounds"] == sum(item["open_round"] for item in world.dry["mapping"])


def test_a_strategy_round_opened_before_the_upgrade_completes_after_it(world):
    w, strategy = world.w, world.extra["strategy"]
    assert w.read(strategy)["business"]["round"]["opened_by_event_id"] == world.extra["round"]
    agreed = w.act("dri", "world_agree_strategy", strategy, {"content": {"text": "合成：同意"}})
    assert _lifecycle(world, strategy)["event_id"] == agreed["event_id"]  # 本轮补齐，推出已达成判断
    assert _lifecycle(world, strategy)["status"] == "agreed"
    w.act("ceo", "world_confirm_strategy", strategy, {"outcome": "accepted"})
    view = w.read(strategy)
    assert view["records"]["lifecycle"]["status"] == "effective" and view["business"]["round"] is None


def test_a_company_review_confirmed_before_the_upgrade_anchors_a_period_goal_formed_after_it(world):
    w = world.w
    unit_goal = next(item for item in w.read(world.made["P1"])["business"]["relations"]
                     if item["field"] == "goal_ref")["value"]["object_id"]
    payload = {"title": "合成周期目标（0.3 形成）", "period": "2040-04", "goal_ref": w.ref(unit_goal)}
    eo = world.ids["domains"]["eo"]
    unanchored = w.act("dri", "world_create_object", params={"domain_id": eo, "object_type": "PeriodGoal",
                                                             "payload": payload})["object_id"]
    assert "formation_anchors" in w.refused("INVALID_STATE", "dri", "world_commit_period_goal", unanchored)["message"]
    anchored = w.act("dri", "world_create_object", params={
        "domain_id": eo, "object_type": "PeriodGoal",
        "payload": {**payload, "period": "2040-05", "review_ref": world.extra["review_ref"]}})["object_id"]
    committed = w.act("dri", "world_commit_period_goal", anchored)
    assert _lifecycle(world, anchored)["event_id"] == committed["event_id"]
    company = w.read(world.extra["company"])["records"]["confirmed_review"]
    assert company["event_id"] == world.extra["review_confirmed"]


# ------------------------------------------------------------------ 重放
def test_replaying_a_0_3_command_returns_the_original_receipt(world):
    """同一个幂等键、同一个请求再提交一次：按回执里的版本由 0.3 的读侧复核当前权限，返回原回执，不写第二条。"""
    w, mission = world.w, world.made["M_round"]
    body = w.body("world_reconfirm_mission", mission)
    prepared = w.clients["dri"].post("/v1/actions/prepare", json=body)
    assert prepared.status_code == 200, prepared.text
    body["expected_versions"] = prepared.json()["expected_versions"]
    first = w.clients["dri"].post("/v1/actions", json=body)
    assert first.status_code in (200, 201) and first.json()["status"] == "committed", first.text
    events = len(_events(world, mission))
    again = w.clients["dri"].post("/v1/actions", json=body)
    assert again.status_code in (200, 201), again.text
    assert again.json()["receipt_id"] == first.json()["receipt_id"] and len(_events(world, mission)) == events
