"""#204：等我记的门（GET /v1/world/gates/pending，锁版契约之外的读，ADR-0013），经真 API 在隔离栈上测。

一个随机 tenant 的 scope，形状照 world-02 在 2026-10-20 的门（产品研究员第 1 轮 gate-analysis 第 2 节）：公司与六个责任
单元，CEO 同时是 Agents 单元的 RU DRI，E&O 有两位 DRI。升级之前在 0.2 里确认公司与 E&O 的长期目标、E&O 承诺本期周期
目标（等待起算是升级前的事件）；照原地升级把整个 scope 切到 0.3（tests/world_v03_fixture.py）之后再建其余对象：
Agents、Method 的长期目标已确认，三个新单元（n1–n3）的长期目标是草稿；Method 的周期目标已承诺，Agents 与三个新单元的
是草稿；四个 Mission 各有 Mission DRI，一个没有 Task 全景，一个已标为核心战役。断言：

- 每个人读到的清单（等他记的门与另列的再确认、关注标记）逐项是期望的那几道：CEO 能记的长期目标确认、周期目标确认与
  他自己单元的承诺；三位新 DRI 的承诺被形成锚定拦着、等 CEO 确认长期目标；Mission DRI 的承诺被父周期目标拦着、等谁的
  哪道门；E&O 的周期目标带升级前那条承诺的时刻。
- 清单与判权一致：对每个人、每个有门对象、每道门（与每个结果）真去 prepare：prepare 通过的正是清单说能记的；清单说被拦
  的 prepare 回 INVALID_STATE，拒绝里点名同样的守卫；其余的不在清单里。在初始状态与一路推进之后各核一遍。
- 推进：能记的门真提交得上，提交之后清单跟着变（确认长期目标 → 承诺可记 → 确认周期目标 → Mission 承诺可记 → 确认
  Mission → 再确认另列；Task 计划第一次确认之前在清单里、之后另列；Strategy 的一轮：Agreement、确认生效；公司复盘：
  确认复盘可记，引用了没确认的复盘等复盘确认，确认之后没引用它的承诺与确认接受被拦、退回照样能记）。
- 读的规矩：不认识、重复的参数 422；principal 不是本 scope 有效的人（Agent、不存在、不是 id）422；Agent 不给 principal
  422；Agent 与只读凭证带 principal 读到同一张清单，但读完照样不能写；还没升级的 scope 409。
- 只读：读前读后回执、事件、修订、上下文包的行数不变；判权所在的事务是只读的，写入由数据库拒绝。

对照值取自播种时的回执与登记，不从被测函数推。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import sys
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest

from memory_service_runtime.governed import control, db, world_read_policy, world_v03_gates
from memory_service_runtime.governed import world_v03_registry as registry
from memory_service_runtime.governed.world_v03_models import GATE_ACTIONS
from tests.test_world_v03_lifecycle_db import World, _install, _run, provision
from tests.world_v03_fixture import DOCS, V03, World03, upgrade

pytestmark = [pytest.mark.db, pytest.mark.owner]

UNITS = ("eo", "agents", "method", "n1", "n2", "n3")
NEW = ("n1", "n2", "n3")  # 三位新 DRI 的单元：长期目标是草稿
SPEC = {
    "domains": {"company": "合成公司域", **{unit: f"合成责任单元 {unit}" for unit in UNITS}},
    "principals": {
        "ceo": {"type": "human", "display_name": "Synthetic CEO",
                "roles": {"company": ["CEO"], **{unit: ["CEO"] for unit in UNITS}, "agents": ["CEO", "DOMAIN_DRI"]}},
        "eo-dri": {"type": "human", "display_name": "Synthetic E&O DRI", "roles": {"eo": ["DOMAIN_DRI"]}},
        "eo-dri2": {"type": "human", "display_name": "Synthetic second E&O DRI", "roles": {"eo": ["DOMAIN_DRI"]}},
        "method-dri": {"type": "human", "display_name": "Synthetic Method DRI", "roles": {"method": ["DOMAIN_DRI"]}},
        **{f"{unit}-dri": {"type": "human", "display_name": f"Synthetic new DRI {unit}", "roles": {unit: ["DOMAIN_DRI"]}}
           for unit in NEW},
        "owner-a": {"type": "human", "display_name": "Synthetic Mission DRI A", "roles": {"eo": ["OWNER", "IC"]}},
        "owner-b": {"type": "human", "display_name": "Synthetic Mission DRI B", "roles": {"eo": ["OWNER", "IC"]}},
        "owner-c": {"type": "human", "display_name": "Synthetic Mission DRI C", "roles": {"agents": ["OWNER", "IC"]}},
        "owner-d": {"type": "human", "display_name": "Synthetic Mission DRI D", "roles": {"method": ["OWNER", "IC"]}},
        "ic": {"type": "human", "display_name": "Synthetic IC", "roles": {"eo": ["IC"]}},
        "agent": {"type": "agent", "display_name": "Synthetic agent", "roles": {"eo": ["AGENT"], "company": ["AGENT"]}}},
    "notes": "#204 等我记的门（合成数据）",
}
DRI = {"eo": "eo-dri", "agents": "ceo", "method": "method-dri", **{unit: f"{unit}-dri" for unit in NEW}}
PEOPLE = ("ceo", "eo-dri", "eo-dri2", "method-dri", *(f"{unit}-dri" for unit in NEW), "owner-a", "owner-b", "owner-c",
          "owner-d", "ic")
# 判的门：目标类型的门动作，去掉读面不判的两个（指定 Strategy 本轮、确认治理点变更）；结果去掉撤回。
JUDGED = {action: target for action, target in GATE_ACTIONS.items() if action not in world_v03_gates.NOT_JUDGED}
OK = (True, ())  # 一个结果能记：(recordable, 拦着的守卫)


def _outcomes(action: str) -> list[str | None]:
    return [outcome for outcome in registry.action_spec(action)["outcomes"] if outcome != "withdrawn"] or [None]


def _moment(**delta) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat(timespec="seconds")


def _plan(pid: dict[str, str]) -> dict:
    """Mission 计划与 Task 全景（承诺的守卫 task_panorama_present 要一条写明 Task DRI 的计划条目）。"""
    return {"mission_plan": {"text": "Play：合成打法。"},
            "execution_plan": {"components": [{"id": "task-a", "type": "plan_item", "text": "Task A：合成",
                                               "attributes": {"responsible": pid["ic"]}}]}}


def _seed_02(w: World, pid: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """升级前（0.2）：公司、Strategy 草稿、六个单元与 DRI，公司与 E&O 的长期目标已确认，E&O 本期周期目标已承诺。"""
    made: dict[str, str] = {}
    at: dict[str, str] = {}
    made["company"] = w.create("ceo", "Company", "company", {"title": "合成公司"})["object_id"]
    made["strategy"] = w.create("ceo", "Strategy", "company", {
        "title": "合成战略", "parent_ref": w.ref(made["company"]),
        "blocks": {"responsibility_structure": {"text": "六个责任单元。", "components": [
            {"id": unit, "type": "unit_entry", "text": unit} for unit in UNITS]}}})["object_id"]
    for unit in UNITS:
        made[f"{unit}.unit"] = w.create("ceo", "ResponsibilityUnit", unit, {
            "title": f"合成单元 {unit}", "unit_kind": "domain",
            "architecture_ref": f"{w.ref(made['strategy'])}#responsibility_structure/{unit}",
            "blocks": {"definition": {"text": "合成责任单元。"}}})["object_id"]
        w.act("ceo", "world_assign", made[f"{unit}.unit"], {"principal_id": pid[DRI[unit]]})
    made["company.goal"] = w.create("ceo", "LongTermGoal", "company", {
        "title": "合成公司长期目标", "scope": "company", "horizon": "2028", "parent_ref": w.ref(made["company"])})["object_id"]
    w.act("ceo", "world_confirm_long_term_goal", made["company.goal"], {"outcome": "accepted"})
    made["eo.goal"] = w.create("eo-dri", "LongTermGoal", "eo", {
        "title": "合成 E&O 长期目标", "scope": "unit", "horizon": "2027", "parent_ref": w.ref(made["eo.unit"]),
        "goal_ref": w.ref(made["company.goal"])})["object_id"]
    w.act("ceo", "world_confirm_long_term_goal", made["eo.goal"], {"outcome": "accepted"})
    created = w.create("eo-dri", "PeriodGoal", "eo", {"title": "合成 E&O 本期目标", "period": "2040-10",
                                                      "goal_ref": w.ref(made["eo.goal"])})
    made["eo.pg"], at["eo.pg.create"] = created["object_id"], created["event_id"]
    at["eo.pg.commit"] = w.act("eo-dri", "world_commit_period_goal", made["eo.pg"])["event_id"]
    return made, at


def _seed_03(w: World03, made: dict[str, str], at: dict[str, str], pid: dict[str, str]) -> None:
    """升级后（0.3）：其余长期目标、周期目标与四个 Mission；M-a 已标为核心战役。"""
    for unit in ("agents", "method", *NEW):
        created = w.create(DRI[unit], "LongTermGoal", unit, {
            "title": f"合成 {unit} 长期目标", "scope": "unit", "horizon": "2027",
            "parent_ref": w.ref(made[f"{unit}.unit"]), "goal_ref": w.ref(made["company.goal"])})
        made[f"{unit}.goal"], at[f"{unit}.goal.create"] = created["object_id"], created["event_id"]
    for unit in ("agents", "method"):
        w.act("ceo", "world_confirm_long_term_goal", made[f"{unit}.goal"], {"outcome": "accepted"})
    for unit in ("agents", "method", *NEW):
        created = w.create(DRI[unit], "PeriodGoal", unit, {"title": f"合成 {unit} 本期目标", "period": "2040-10",
                                                           "goal_ref": w.ref(made[f"{unit}.goal"])})
        made[f"{unit}.pg"], at[f"{unit}.pg.create"] = created["object_id"], created["event_id"]
    at["method.pg.commit"] = w.act("method-dri", "world_commit_period_goal", made["method.pg"])["event_id"]
    for key, unit, owner, blocks in (("M-a", "eo", "owner-a", _plan(pid)), ("M-b", "eo", "owner-b",
                                                                              {"mission_plan": {"text": "Play：合成。"}}),
                                     ("M-c", "agents", "owner-c", _plan(pid)), ("M-d", "method", "owner-d", _plan(pid))):
        created = w.create(DRI[unit], "Mission", unit, {"title": f"合成 Mission {key}",
                                                        "goal_ref": w.ref(made[f"{unit}.pg"]), "blocks": blocks})
        made[key] = created["object_id"]
        at[f"{key}.assign"] = w.act(DRI[unit], "world_assign", made[key], {"principal_id": pid[owner]})["event_id"]
    w.act("ceo", "world_mark_core_battle", made["M-a"])


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-03-pending-gates")
    spec = {**SPEC, "tenant_id": f"runtime-acceptance-world-03-gates-{uuid4().hex[:12]}"}
    (tmp / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    patch.setattr(provision, "DOCS", DOCS)
    patch.setattr(sys, "argv", ["provision.py", str(tmp / "spec.json"), str(tmp / "out")])
    try:
        provision.main()
        ids, tokens = _install(tmp / "out", tmp)
        pid = {key: p["principal_id"] for key, p in ids["principals"].items()}
        made, at = _seed_02(World(ids, tokens), pid)
        before_upgrade = World(ids, tokens).clients["ceo"].get("/v1/world/gates/pending")
        upgrade(ids, tmp)
        w = World03(ids, tokens)
        _seed_03(w, made, at, pid)
        path = tmp / "reader.token"
        _run(control.issue_credential, scope_id=ids["scope_id"], principal_id=pid["agent"], label="reader",
             expires_in_days=1, token_file=str(path), read_only=True)
        from fastapi.testclient import TestClient
        from memory_service_app.main import app
        reader = TestClient(app, headers={"Authorization": f"Bearer {path.read_text(encoding='utf-8').strip()}"})
        path.unlink()
        yield SimpleNamespace(ids=ids, w=w, made=made, at=at, pid=pid, reader=reader, targets={},
                              before_upgrade=before_upgrade, key={oid: key for key, oid in made.items()},
                              session=lambda: db.transaction(tokens["ceo"]))
    finally:
        db._close_pool()
        patch.undo()


# ------------------------------------------------------------------ 读与比对
def _read(world, who: str, principal: str | None = None, client=None) -> dict:
    response = (client or world.w.clients[who]).get(
        "/v1/world/gates/pending", params={"principal": world.pid[principal]} if principal else None)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def _table(world, items: list[dict]) -> dict[tuple[str, str], dict]:
    """清单 → {(对象键, 门动作): {结果: (能记, 拦着的守卫)}}。"""
    return {(world.key[item["object"]["object_id"]], item["gate"]["action"]): {
        entry["outcome"]: (entry["recordable"], tuple(guard["guard"] for guard in entry["blocked_by"]))
        for entry in item["outcomes"]} for item in items}


def _lists(world, who: str) -> tuple[dict, dict]:
    body = _read(world, who)
    assert body["principal"]["principal_id"] == world.pid[who] and body["contract_version"] == V03
    return _table(world, body["gates"]), _table(world, body["optional"])


def _item(world, who: str, key: str, action: str, section: str = "gates") -> dict:
    return next(item for item in _read(world, who)[section]
                if item["object"]["object_id"] == world.made[key] and item["gate"]["action"] == action)


def _event(world, oid: str, event_id: str) -> dict:
    response = world.w.clients["ceo"].get(f"/v1/world/objects/{oid}/events")
    assert response.status_code == 200, response.text
    return next(event for event in response.json()["events"] if event["event_id"] == event_id)


def _prepare(world, who: str, key: str, action: str, outcome: str | None):
    params = {"outcome": outcome} if outcome is not None else {}
    body = world.w.body(action, world.made[key], params, target=world.targets.get(key))
    return world.w.clients[who].post("/v1/actions/prepare", json=body)


def _agrees_with_prepare(world, people=PEOPLE) -> int:
    """清单与判权一致：每个人、每个有门对象、每道门与每个结果真去 prepare（不提交）。返回核过的组数。"""
    types = {world.key[oid]: kind for oid, kind in _gated(world).items()}
    checked = 0
    for who in people:
        body = _read(world, who)
        listed = {**{(key, action, outcome): verdict for (key, action), outcomes in _table(world, body["gates"]).items()
                     for outcome, verdict in outcomes.items()},
                  **{(key, action, outcome): verdict
                     for (key, action), outcomes in _table(world, body["optional"]).items()
                     for outcome, verdict in outcomes.items()}}
        tried = set()
        for key, kind in types.items():
            for action in (action for action, target in JUDGED.items() if target == kind):
                for outcome in _outcomes(action):
                    tried.add((key, action, outcome))
                    response = _prepare(world, who, key, action, outcome)
                    verdict = listed.get((key, action, outcome))
                    if response.status_code == 200:
                        assert verdict is not None and verdict[0], (who, key, action, outcome)
                    else:
                        assert verdict is None or not verdict[0], (who, key, action, outcome, response.text)
                        if verdict is not None:  # 清单说被拦：prepare 被同样的守卫拒
                            error = response.json()["error"]
                            assert response.status_code == 409 and error["code"] == "INVALID_STATE", (who, key, action)
                            assert all(guard in error["message"] for guard in verdict[1]), (who, key, error)
                    checked += 1
        assert set(listed) <= tried, (who, set(listed) - tried)
    return checked


def _gated(world) -> dict[str, str]:
    """本 scope 里有门动作的对象 → 类型（状态快照只取已登记进 targets 的公司复盘）。"""
    with world.session() as (conn, ctx):
        rows = conn.execute("SELECT object_id::text AS object_id, object_type FROM gov_objects WHERE scope_id=%s",
                            (ctx.scope_id,)).fetchall()
    return {row["object_id"]: row["object_type"] for row in rows
            if row["object_type"] in set(JUDGED.values()) - {"StateSnapshot"}
            or world.key.get(row["object_id"]) in world.targets}


# ------------------------------------------------------------------ 初始状态：照 world-02 10/20
CEO_GATES = {
    **{(f"{unit}.goal", "world_confirm_long_term_goal"): {"accepted": OK, "returned": OK} for unit in NEW},
    ("eo.pg", "world_confirm_period_goal"): {"accepted": OK, "returned": OK},
    ("method.pg", "world_confirm_period_goal"): {"accepted": OK, "returned": OK},
    ("agents.pg", "world_commit_period_goal"): {None: OK},
}
CEO_OPTIONAL = {
    **{(f"{unit}.goal", "world_reconfirm_long_term_goal"): {None: OK} for unit in ("company", "eo", "agents", "method")},
    **{(key, "world_mark_core_battle"): {None: OK} for key in ("M-b", "M-c", "M-d")},  # M-a 已标过（只标一次）
}


def test_before_the_upgrade_the_scope_is_refused_rather_than_answered_with_an_empty_list(world):
    response = world.before_upgrade
    assert response.status_code == 409 and response.json()["error"]["code"] == "PROTOCOL_NOT_SUPPORTED"


def test_each_person_reads_the_gates_the_ticket_describes(world):
    """CEO：三条草稿长期目标的确认、两条已承诺周期目标的确认、他自己单元周期目标的承诺；另列四道再确认与三个关注标记。
    三位新 DRI 的承诺被形成锚定拦着；四位 Mission DRI 的承诺被父周期目标拦着，没有 Task 全景的另被它拦着；其余人没有。"""
    assert _lists(world, "ceo") == (CEO_GATES, CEO_OPTIONAL)
    for unit in NEW:
        assert _lists(world, f"{unit}-dri") == (
            {(f"{unit}.pg", "world_commit_period_goal"): {None: (False, ("formation_anchors",))}}, {})
    for key, owner in (("M-a", "owner-a"), ("M-c", "owner-c"), ("M-d", "owner-d")):
        assert _lists(world, owner) == (
            {(key, "world_commit_mission"): {None: (False, ("parent_goal_confirmed",))}}, {}), owner
    assert _lists(world, "owner-b") == (
        {("M-b", "world_commit_mission"): {None: (False, ("parent_goal_confirmed", "task_panorama_present"))}}, {})
    for who in ("eo-dri", "eo-dri2", "method-dri", "ic"):
        assert _lists(world, who) == ({}, {}), who


def test_items_carry_the_waiting_moment_the_candidate_source_and_whom_a_guard_waits_on(world):
    made, at = world.made, world.at
    item = _item(world, "ceo", "eo.pg", "world_confirm_period_goal")  # 升级前的承诺：等待从那一刻起算
    committed = _event(world, made["eo.pg"], at["eo.pg.commit"])
    assert item["waiting_since"] == {"event_id": at["eo.pg.commit"], "recorded_at": committed["recorded_at"]}
    assert committed["kind"] == "commit" and item["recordable"] is True
    assert item["gate"] == {"action": "world_confirm_period_goal", "display_name": "确认周期目标",
                            "event_kind": "confirm", "recorded_by": "CEO"}
    version = world.w.read(made["eo.pg"])["business"]["version"]
    assert item["candidate_source"] == {"pins": f"{made['eo.pg']}@{version}", "event_id": None, "snapshot": None}
    assert (item["object"]["object_type"], item["object"]["lifecycle"]["status"]) == ("PeriodGoal", "committed")
    draft = _item(world, "ceo", "n1.goal", "world_confirm_long_term_goal")  # 草稿：从建对象起算
    assert draft["waiting_since"]["event_id"] == at["n1.goal.create"]

    blocked = _item(world, "n1-dri", "n1.pg", "world_commit_period_goal")
    assert blocked["recordable"] is False and blocked["waiting_since"]["event_id"] == at["n1.pg.create"]
    (outcome,) = blocked["outcomes"]
    (guard,) = outcome["blocked_by"]
    assert guard["guard"] == "formation_anchors" and guard["description"]
    (waiting,) = guard["waiting_on"]
    assert waiting["gate"] == {"action": "world_confirm_long_term_goal", "display_name": "确认长期目标",
                               "recorded_by": "CEO"}
    assert (waiting["object"]["object_id"], waiting["object"]["lifecycle"]["status"]) == (made["n1.goal"], "draft")

    for owner, key, goal, action, recorded_by in (
            ("owner-a", "M-a", "eo.pg", "world_confirm_period_goal", "CEO"),
            ("owner-c", "M-c", "agents.pg", "world_commit_period_goal", "RU DRI"),
            ("owner-d", "M-d", "method.pg", "world_confirm_period_goal", "CEO")):
        (outcome,) = _item(world, owner, key, "world_commit_mission")["outcomes"]
        (waiting,) = outcome["blocked_by"][0]["waiting_on"]
        assert (waiting["object"]["object_id"], waiting["gate"]["action"], waiting["gate"]["recorded_by"]) == (
            made[goal], action, recorded_by), owner
    (outcome,) = _item(world, "owner-b", "M-b", "world_commit_mission")["outcomes"]
    assert [(guard["guard"], len(guard["waiting_on"])) for guard in outcome["blocked_by"]] == [
        ("parent_goal_confirmed", 1), ("task_panorama_present", 0)]  # 全景在他自己手里，没有可等的门


def test_the_list_agrees_with_prepare_for_every_person_object_and_gate(world):
    assert _agrees_with_prepare(world) > 600


def test_agents_and_read_only_credentials_read_a_named_persons_list_but_cannot_record_it(world):
    for client in (world.w.clients["agent"], world.reader):
        assert _read(world, "", "ceo", client) == _read(world, "ceo")
        assert _read(world, "", "n1-dri", client) == _read(world, "n1-dri")
    # 读到了也只是读：CEO 能记的那道门，Agent 记不了（门只由人记），只读凭证连 prepare 都不行。
    assert _prepare(world, "agent", "n1.goal", "world_confirm_long_term_goal", "accepted").json()["error"][
        "code"] == "FORBIDDEN"
    body = world.w.body("world_confirm_long_term_goal", world.made["n1.goal"], {"outcome": "accepted"})
    response = world.reader.post("/v1/actions/prepare", json=body)
    assert response.status_code == 403 and response.json()["error"]["code"] == "READ_ONLY_CREDENTIAL"


@pytest.mark.parametrize("query, code", [
    ({"principal": "ceo", "extra": "1"}, "INVALID_REQUEST"),
    ([("principal", "ceo"), ("principal", "ceo")], "INVALID_REQUEST"),
    ({"principal": "not-an-id"}, "INVALID_REQUEST"),
    ({"principal": "agent"}, "INVALID_REQUEST"),
    ({"principal": "nobody"}, "INVALID_REQUEST"),
])
def test_unknown_repeated_or_invalid_parameters_are_refused(world, query, code):
    def value(name):
        return world.pid.get(name) or (str(uuid4()) if name == "nobody" else name)
    params = [(key, value(name)) for key, name in (query.items() if isinstance(query, dict) else query)]
    response = world.w.clients["ceo"].get("/v1/world/gates/pending", params=params)
    assert response.status_code == 422 and response.json()["error"]["code"] == code, response.text


def test_an_agent_names_the_person_whose_gates_it_reads(world):
    for client in (world.w.clients["agent"], world.reader):
        response = client.get("/v1/world/gates/pending")
        assert response.status_code == 422 and "principal" in response.json()["error"]["message"], response.text


def test_reading_writes_nothing_and_judges_in_a_read_only_transaction(world):
    def counts():
        with world.session() as (conn, ctx):
            return [conn.execute(f"SELECT count(*) AS n FROM {table} WHERE scope_id=%s",
                                 (ctx.scope_id,)).fetchone()["n"]
                    for table in ("gov_action_receipts", "gov_world_events", "gov_object_revisions",
                                  "gov_world_context_packs")]
    before = counts()
    for who in PEOPLE:
        _read(world, who)
    _read(world, "", "ceo", world.reader)
    assert counts() == before
    with world.session() as (conn, ctx):
        result = world_v03_gates.pending(conn, ctx, None, reading=world_read_policy.Reading(conn, ctx, None, "test"))
        assert result["gates"] and conn.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on"
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction), conn.transaction():
            conn.execute("UPDATE gov_scopes SET auth_epoch=auth_epoch WHERE scope_id=%s", (ctx.scope_id,))


# ------------------------------------------------------------------ 推进：能记的真提交得上，清单跟着变
def _act_listed(world, who: str, key: str, action: str, outcome: str | None = None, params: dict | None = None) -> dict:
    """先核清单说这一道能记，再真提交。"""
    assert _table(world, _read(world, who)["gates"])[(key, action)][outcome] == OK, (who, key, action)
    return world.w.act(who, action, world.made[key], {**({"outcome": outcome} if outcome else {}), **(params or {})})


def test_recording_a_gate_moves_the_lists_along_the_spine(world):
    made, w = world.made, world.w
    _act_listed(world, "ceo", "n1.goal", "world_confirm_long_term_goal", "accepted")
    gates, optional = _lists(world, "ceo")
    assert ("n1.goal", "world_confirm_long_term_goal") not in gates
    assert optional[("n1.goal", "world_reconfirm_long_term_goal")] == {None: OK}
    assert _lists(world, "n1-dri") == ({("n1.pg", "world_commit_period_goal"): {None: OK}}, {})

    committed = _act_listed(world, "n1-dri", "n1.pg", "world_commit_period_goal")
    assert _lists(world, "n1-dri") == ({}, {})
    item = _item(world, "ceo", "n1.pg", "world_confirm_period_goal")
    assert item["waiting_since"]["event_id"] == committed["event_id"]

    _act_listed(world, "ceo", "eo.pg", "world_confirm_period_goal", "accepted")
    assert _lists(world, "owner-a") == ({("M-a", "world_commit_mission"): {None: OK}}, {})
    assert _lists(world, "owner-b") == (
        {("M-b", "world_commit_mission"): {None: (False, ("task_panorama_present",))}}, {})
    assert _lists(world, "ceo")[1][("eo.pg", "world_reconfirm_period_goal")] == {None: OK}

    committed = _act_listed(world, "owner-a", "M-a", "world_commit_mission")
    for who in ("eo-dri", "eo-dri2"):  # E&O 的两位 DRI 都能确认
        assert _lists(world, who) == ({("M-a", "world_confirm_mission"): {"accepted": OK, "returned": OK}}, {})
    assert _item(world, "eo-dri", "M-a", "world_confirm_mission")["waiting_since"]["event_id"] == committed["event_id"]
    assert _lists(world, "owner-a") == ({}, {})

    _act_listed(world, "eo-dri", "M-a", "world_confirm_mission", "accepted")
    for who in ("eo-dri", "eo-dri2"):
        assert _lists(world, who) == ({}, {("M-a", "world_reconfirm_mission"): {None: OK}})

    # Task 计划：第一次确认之前是等 Task DRI 记的门（开始要它），之后再记一次另列。
    task = w.create("owner-a", "Task", "eo", {"title": "合成 Task", "parent_ref": w.ref(made["M-a"])})["object_id"]
    made["T-1"] = task
    world.key[task] = "T-1"
    w.act("owner-a", "world_assign", task, {"principal_id": world.pid["ic"]})
    assert _lists(world, "ic") == ({("T-1", "world_confirm_task_plan"): {None: OK}}, {})
    _act_listed(world, "ic", "T-1", "world_confirm_task_plan")
    assert _lists(world, "ic") == ({}, {("T-1", "world_confirm_task_plan"): {None: OK}})


def test_a_round_and_a_snapshot_show_as_the_candidate_source(world):
    """候选来源：Agent 写的最新状态快照（候选按 #145 放在它的材料块里）；已确认的周期目标带候选开一轮，CEO 的确认接受
    写回的是那条承诺留存的候选，等待从开轮起算。没带候选的承诺，候选事件为空。"""
    made, w = world.made, world.w
    ref = w.ref(made["eo.pg"])
    snapshot = w.act("agent", "world_refresh_state", params={
        "declaration": {"scene": ref, "trigger": "合成：周检", "human_acceptance": {"required": False}},
        "payload": {"title": "合成：E&O 本期目标周检", "subject_ref": ref, "as_of": _moment(minutes=-5),
                    "payload_type": "goal_state", "source_event_refs": [f"event:{world.at['eo.pg.commit']}"],
                    "blocks": {"progress": {"text": "合成：过半"}}}})
    opened = w.act("eo-dri", "world_commit_period_goal", made["eo.pg"], {  # 已确认：带候选的承诺开一轮
        "payload": {"blocks": {"target": {"text": "候选：本期目标改写"}}}})
    item = _item(world, "ceo", "eo.pg", "world_confirm_period_goal")
    assert _table(world, [item]) == {("eo.pg", "world_confirm_period_goal"): {"accepted": OK, "returned": OK}}
    assert item["object"]["lifecycle"]["status"] == "confirmed"  # 一轮不改生命周期
    assert item["candidate_source"]["event_id"] == item["waiting_since"]["event_id"] == opened["event_id"]
    assert item["candidate_source"]["snapshot"] == snapshot["ref"]
    bare = _item(world, "ceo", "n1.pg", "world_confirm_period_goal")  # 草稿时不带候选承诺的
    assert bare["candidate_source"]["event_id"] is None and bare["candidate_source"]["snapshot"] is None


def test_a_strategy_round_lists_the_agreement_then_the_confirmation(world):
    designated = world.w.act("ceo", "world_assign_strategy_round", world.made["strategy"],
                             {"principal_ids": [world.pid["eo-dri"]]})
    assert _lists(world, "eo-dri")[0] == {("strategy", "world_agree_strategy"): {None: OK}}
    assert _item(world, "eo-dri", "strategy", "world_agree_strategy")["waiting_since"]["event_id"] == designated[
        "event_id"]
    assert ("strategy", "world_agree_strategy") not in _lists(world, "eo-dri2")[0]  # 没被指定
    _act_listed(world, "eo-dri", "strategy", "world_agree_strategy")
    assert ("strategy", "world_agree_strategy") not in _lists(world, "eo-dri")[0]
    assert _lists(world, "ceo")[0][("strategy", "world_confirm_strategy")] == {"accepted": OK, "returned": OK}


def test_a_company_review_is_a_ceo_gate_and_anchors_the_period_goals_formed_after_it(world):
    made, w = world.made, world.w
    meeting = w.act("ceo", "world_record_event", params={
        "category": "review", "subject_refs": [w.ref(made["company"])], "occurred_at": _moment(hours=-1),
        "content": {"text": "合成：月度复盘会"}})["event_id"]
    review = w.act("ceo", "world_refresh_state", params={"payload": {
        "title": "合成：公司复盘", "subject_ref": w.ref(made["company"]), "as_of": _moment(minutes=-30),
        "period": "2040-09", "payload_type": "company_review", "source_event_refs": [f"event:{meeting}"],
        "blocks": {"results": {"text": "合成：上期结果"}}}})
    made["review"] = review["object_id"]
    world.key[review["object_id"]] = "review"
    world.targets["review"] = {"object_id": review["object_id"], "revision_id": review["revision_id"],
                               "expected_version": 1}
    assert _lists(world, "ceo")[0][("review", "world_confirm_review")] == {None: OK}
    assert _item(world, "ceo", "review", "world_confirm_review")["waiting_since"]["event_id"] == review["event_id"]

    # 引用了还没确认的复盘：承诺等 CEO 确认长期目标与复盘两道门。
    w.act("n2-dri", "world_revise_object", made["n2.pg"], {"payload": {"review_ref": review["ref"]}})
    (outcome,) = _item(world, "n2-dri", "n2.pg", "world_commit_period_goal")["outcomes"]
    (guard,) = outcome["blocked_by"]
    assert [(entry["object"]["object_id"], entry["gate"]["action"]) for entry in guard["waiting_on"]] == [
        (made["n2.goal"], "world_confirm_long_term_goal"), (review["object_id"], "world_confirm_review")]

    w.act("ceo", "world_confirm_review", target=world.targets["review"])
    gates, _ = _lists(world, "ceo")
    assert ("review", "world_confirm_review") not in gates
    # 有了已确认的公司复盘：没引用它的周期目标形成不了——n1 的确认接受被拦、退回照样能记；n3 的承诺另要引用它。
    assert gates[("n1.pg", "world_confirm_period_goal")] == {"accepted": (False, ("formation_anchors",)), "returned": OK}
    (outcome,) = _item(world, "n3-dri", "n3.pg", "world_commit_period_goal")["outcomes"]
    assert [(entry["object"]["object_id"], entry["gate"] and entry["gate"]["action"])
            for entry in outcome["blocked_by"][0]["waiting_on"]] == [
        (made["n3.goal"], "world_confirm_long_term_goal"), (review["object_id"], None)]
    assert _agrees_with_prepare(world) > 600  # 一路推进之后，清单与判权仍逐项一致
