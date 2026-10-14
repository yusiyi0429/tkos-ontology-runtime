"""tkos.world/0.3 生命周期引擎（world_v03_lifecycle）的真实库测试（ADR-0011）：在隔离栈上经 HTTP 播种一个 0.2 scope，
拿它的真实事件行做分段重放。由原地升级的可行性验证迁来（原型已删），引擎与 0.3 登记都换成正式的。

供给照 deploy/world-02/provision-and-install.sh：provision.py 建随机 tenant 的 scope、域与主体，控制面装 0.2 的 profile、
scope 策略、支持登记、各域激活策略，签凭证；之后每个对象只经 /v1/actions（prepare 再 commit）推到下表那一格。
装策略、签凭证走控制面（迁移所有者），标 owner。

断言都在 CEO 凭证的认证事务里做（RLS 强制）：
1. 跨版本读取（多取 contract_version、两个版本都收）的 0.2 段去掉版本列，与 0.2 的读取逐行相同；
2. 恒等映射（0.3 登记取 0.2 登记、对照表为空）推出的生命周期与 0.2 读投影相同，scope 里每个有生命周期的对象；
3. 按对照表与 0.3 登记推导：0.3 状态、推出它的事件、upgraded_from、带过去的候选、进行中的一轮与 TABLE 一致；
4. 真实行后面接几条内存里的 0.3 事件（守卫事实按 0.3 状态表给）：确认完成、确认接受写回、撤回升级前的事件被拒；
5. 干跑：按（类型、0.2 状态、0.3 状态）计数，另数带过去的候选与进行中的一轮。

期望值抄自计划 §4.2 的表与契约 0.3 第 1.3、1.4 节，事件 id 取自播种时的回执，不从被测函数推。

没覆盖的：播种里没有确认复盘（review.confirmed，跨版本读取按第二个主体取行的分支）和 Strategy 的 Agreement
（round_complete 守卫事实），这两支只有 SQL 在；库里没有 0.3 的行（迁移 0039 只认 0.1、0.2），分界只在内存里。
第 2 项在只有 0.2 行时等于拿同一个 0.2 推导比两遍，证明的是读取与种子交接没走样；引擎本身与 0.2 一致由纯函数测试证明。
"""
from __future__ import annotations

from collections import Counter
import importlib.util
from itertools import count
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from memory_service_runtime.governed import control, db, world_v02_readers
from memory_service_runtime.governed import world_v02_lifecycle as v02
from memory_service_runtime.governed import world_v03_lifecycle as lifecycle
from memory_service_runtime.governed.world_v03_lifecycle import V02, V03, seed, split_eras
from tests.test_world_v03_lifecycle import R02, R02_LISTED, R03

pytestmark = [pytest.mark.db, pytest.mark.owner]
ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
_spec = importlib.util.spec_from_file_location("world_02_provision", ROOT / "deploy" / "world-02" / "provision.py")
provision = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(provision)

SPEC = {
    "domains": {"company": "合成公司域", "eo": "E&O（合成责任单元）"},
    "principals": {
        "ceo": {"type": "human", "display_name": "Synthetic CEO", "roles": {"company": ["CEO"], "eo": ["CEO"]}},
        "dri": {"type": "human", "display_name": "Synthetic E&O DRI", "roles": {"eo": ["DOMAIN_DRI"]}},
        "owner": {"type": "human", "display_name": "Synthetic Mission Owner", "roles": {"eo": ["OWNER", "IC"]}},
        "ic": {"type": "human", "display_name": "Synthetic IC", "roles": {"eo": ["IC"]}},
        "agent": {"type": "agent", "display_name": "Synthetic execution agent", "roles": {"eo": ["AGENT"]}}},
    "notes": "world 0.3 原地升级验证（合成数据）",
}
NAMES02 = {t: {s["id"]: s["display_name"] for s in spec["states"]} for t, spec in R02["lifecycles"].items()}
# 键: (类型, 0.2 状态, 0.3 状态, 推出它的那一步, 带过去的候选来自哪一步, 进行中的一轮由哪一步开)
TABLE = {
    "P1": ("PeriodGoal", "confirmed", "confirmed", "confirm", None, "commit_c"),
    "P2": ("PeriodGoal", "committed", "committed", "commit_c", "commit_c", None),
    "M_cand": ("Mission", "committed", "committed", "commit_c", "commit_c", None),
    "M_cand_wret": ("Mission", "committed", "committed", "withdraw", "commit_c", None),
    "M_est": ("Mission", "established", "established", "confirm", None, None),
    "M_prog": ("Mission", "in_progress", "in_progress", "start", None, None),
    "M_round": ("Mission", "established", "established", "confirm", None, "commit_c"),
    "M_deliv": ("Mission", "delivered", "in_progress", "deliver", None, None),
    "M_deliv_round": ("Mission", "delivered", "in_progress", "deliver", None, "commit_c"),
    "M_adj": ("Mission", "adjusting", "in_progress", "reject", None, None),
    "M_closed": ("Mission", "closed", "closed", "accept", None, None),
    "T_unassigned": ("Task", "unassigned", "unassigned", "create", None, None),
    "T_assigned": ("Task", "assigned", "assigned", "assign", None, None),
    "T_prog": ("Task", "in_progress", "in_progress", "start", None, None),
    "T_deliv": ("Task", "delivered", "in_progress", "deliver", None, None),
    "T_adj": ("Task", "adjusting", "in_progress", "reject", None, None),
    "T_closed": ("Task", "closed", "closed", "accept", None, None),
    "T_cancelled": ("Task", "cancelled", "cancelled", "cancel", None, None),
    "T_wd": ("Task", "in_progress", "in_progress", "withdraw", None, None),
    "A_agent_deliv": ("Activity", "delivered", "closed", "deliver", None, None),
    "A_adj": ("Activity", "adjusting", "in_progress", "reject", None, None),
}
# 骨架对象（Strategy 草稿、公司与单元长期目标、Mission 挂的周期目标 P1）也在干跑里。
DRY_RUN = Counter({
    ("Strategy", "draft", "draft"): 1, ("LongTermGoal", "confirmed", "confirmed"): 2,
    ("PeriodGoal", "confirmed", "confirmed"): 1, ("PeriodGoal", "committed", "committed"): 1,
    ("Mission", "committed", "committed"): 2, ("Mission", "established", "established"): 2,
    ("Mission", "in_progress", "in_progress"): 1, ("Mission", "delivered", "in_progress"): 2,
    ("Mission", "adjusting", "in_progress"): 1, ("Mission", "closed", "closed"): 1,
    ("Task", "unassigned", "unassigned"): 1, ("Task", "assigned", "assigned"): 1,
    ("Task", "in_progress", "in_progress"): 2, ("Task", "delivered", "in_progress"): 1,
    ("Task", "adjusting", "in_progress"): 1, ("Task", "closed", "closed"): 1, ("Task", "cancelled", "cancelled"): 1,
    ("Activity", "delivered", "closed"): 1, ("Activity", "adjusting", "in_progress"): 1,
})
_ids = count(1)


def ev03(action, outcome=None, *, supersedes=None, guards=None, by=()):
    return {"event_id": f"synthetic-0.3-{next(_ids)}", "action": action, "outcome": outcome, "disposition": None,
            "supersedes_event_id": supersedes, "candidate": False, "guards": dict(guards or {}),
            "recorders": set(by), "contract_version": V03}


# ------------------------------------------------------------------ 供给与 HTTP 播种

def _run(handler, **kwargs) -> dict:
    with control._connect() as conn:
        return handler(conn, SimpleNamespace(actor="test", reason="world 0.3 upgrade spike", **kwargs))


def _install(out: Path, tmp: Path) -> tuple[dict, dict[str, str]]:
    """provision-and-install.sh 第 5 步：装 0.2，给每个主体签一枚一天有效的凭证；读进内存后删掉凭证文件。"""
    ids = json.loads((out / "ids.json").read_text(encoding="utf-8"))
    scope = ids["scope_id"]
    _run(control.install_profile, scope_id=scope, profile_json=str(DOCS / "contracts" / "world-profile-0.2.json"),
         contract_file=str(DOCS / "contracts" / "tkos-world-0.2.md"),
         world_registry_file=str(DOCS / "contracts" / "world-registry-0.2.json"))
    _run(control.install_policy, scope_id=scope, domain_id=None, content_json=str(out / "scope-policy.json"))
    _run(control.set_registry, scope_id=scope, protocol_id="tkos.world", contract_version=V02,
         content_json=str(DOCS / "runtime-world-support-0.2.json"))
    for domain_id in ids["domains"].values():
        _run(control.install_activation_policy, scope_id=scope, domain_id=domain_id,
             content_json=str(out / f"activation-{domain_id}.json"))
    tokens = {}
    for key, principal in ids["principals"].items():
        path = tmp / f"{key}.token"
        _run(control.issue_credential, scope_id=scope, principal_id=principal["principal_id"], label=key,
             expires_in_days=1, token_file=str(path))
        tokens[key] = path.read_text(encoding="utf-8").strip()
        path.unlink()
    return ids, tokens


class World:
    """一个 scope 的 HTTP 驱动：每个主体一个 TestClient；动作 prepare 再 commit，目标取对象当前最新修订。"""

    def __init__(self, ids: dict, tokens: dict[str, str]) -> None:
        from fastapi.testclient import TestClient
        from memory_service_app.main import app
        self.ids = ids
        self.clients = {key: TestClient(app, headers={"Authorization": f"Bearer {token}"})
                        for key, token in tokens.items()}

    def read(self, oid: str) -> dict:
        response = self.clients["ceo"].get(f"/v1/world/objects/{oid}")
        assert response.status_code == 200, response.text
        return response.json()

    def ref(self, oid: str) -> str:
        return f"{oid}@{self.read(oid)['business']['version']}"

    def act(self, who: str, action: str, oid: str | None = None, params: dict | None = None) -> dict:
        target = None
        if oid is not None:
            business = self.read(oid)["business"]
            target = {"object_id": oid, "revision_id": business["revision_id"],
                      "expected_version": business["object_version"]}
        body = {"action_type": action, "contract_version": V02, "target": target, "expected_versions": [],
                "idempotency_key": f"world-03-spike-{uuid4()}", "reason": "world 0.3 原地升级验证（合成数据）",
                "params": params or {}}
        prepared = self.clients[who].post("/v1/actions/prepare", json=body)
        assert prepared.status_code == 200, (who, action, prepared.text)
        body["expected_versions"] = prepared.json()["expected_versions"]
        receipt = self.clients[who].post("/v1/actions", json=body)
        assert receipt.status_code in (200, 201) and receipt.json()["status"] == "committed", (who, action, receipt.text)
        return receipt.json()["result"]

    def create(self, who: str, object_type: str, domain: str, payload: dict) -> dict:
        return self.act(who, "world_create_object", params={
            "domain_id": self.ids["domains"][domain], "object_type": object_type, "payload": {"blocks": {}, **payload}})


def _seed(w: World) -> tuple[dict[str, str], dict[str, str]]:
    """骨架照 smoke.py（公司、战略、E&O 单元、公司与单元长期目标），再按 TABLE 每个键一个对象。
    返回 {键: 对象 id} 与 {"键.步": 那一步的事件 id}。不记任何公司复盘：周期目标不带 review_ref，形成锚定要求 scope
    里还没有已确认的公司复盘。"""
    pid = {key: p["principal_id"] for key, p in w.ids["principals"].items()}
    made: dict[str, str] = {}
    at: dict[str, str] = {}

    company = w.create("ceo", "Company", "company", {"title": "合成公司"})["object_id"]
    strategy = w.create("ceo", "Strategy", "company", {
        "title": "合成战略", "parent_ref": w.ref(company),
        "blocks": {"responsibility_structure": {"text": "一个责任单元。", "components": [
            {"id": "eo", "type": "unit_entry", "text": "E&O"}]}}})["object_id"]
    unit = w.create("ceo", "ResponsibilityUnit", "eo", {
        "title": "E&O", "unit_kind": "domain", "architecture_ref": f"{w.ref(strategy)}#responsibility_structure/eo",
        "blocks": {"definition": {"text": "合成责任单元。"}}})["object_id"]
    w.act("ceo", "world_assign", unit, {"principal_id": pid["dri"]})
    company_goal = w.create("ceo", "LongTermGoal", "company", {
        "title": "合成公司长期目标", "scope": "company", "horizon": "2028", "parent_ref": w.ref(company)})["object_id"]
    w.act("ceo", "world_confirm_long_term_goal", company_goal, {"outcome": "accepted"})
    unit_goal = w.create("dri", "LongTermGoal", "eo", {
        "title": "合成单元长期目标", "scope": "unit", "horizon": "2027", "parent_ref": w.ref(unit),
        "goal_ref": w.ref(company_goal)})["object_id"]
    w.act("ceo", "world_confirm_long_term_goal", unit_goal, {"outcome": "accepted"})

    def walk(key, steps, ladder, *, extra=lambda name, oid: {}):
        for name in steps:
            who, action, params = ladder[name]
            at[f"{key}.{name}"] = w.act(who, action, made[key], {**params, **extra(name, made[key])})["event_id"]

    def new(key, who, object_type, payload):
        created = w.create(who, object_type, "eo", payload)
        made[key], at[f"{key}.create"] = created["object_id"], created["event_id"]

    goal = {"commit": ("dri", "world_commit_period_goal", {}),
            "commit_c": ("dri", "world_commit_period_goal", {"payload": {"blocks": {"target": {"text": "候选：本期目标"}}}}),
            "confirm": ("ceo", "world_confirm_period_goal", {"outcome": "accepted"})}
    for key, period, steps in (("P1", "2040-01", ["commit", "confirm", "commit_c"]), ("P2", "2040-02", ["commit_c"])):
        new(key, "dri", "PeriodGoal", {"title": f"合成周期目标 {key}", "period": period, "goal_ref": w.ref(unit_goal)})
        walk(key, steps, goal)

    mission = {"commit": ("owner", "world_commit_mission", {}),
               "commit_c": ("owner", "world_commit_mission", {"payload": {"blocks": {"mission_plan": {"text": "候选：换打法"}}}}),
               "confirm": ("dri", "world_confirm_mission", {"outcome": "accepted"}),
               "return": ("dri", "world_confirm_mission", {"outcome": "returned"}),
               "start": ("owner", "world_start", {}), "deliver": ("owner", "world_deliver", {}),
               "reject": ("dri", "world_reject", {}), "accept": ("dri", "world_accept", {})}
    delivered = ["commit", "confirm", "start", "deliver"]
    for key, steps in (("M_cand", ["commit_c"]), ("M_cand_wret", ["commit_c", "return"]),
                       ("M_est", ["commit", "confirm"]), ("M_prog", ["commit", "confirm", "start"]),
                       ("M_round", ["commit", "confirm", "commit_c"]), ("M_deliv", delivered),
                       ("M_deliv_round", [*delivered, "commit_c"]), ("M_adj", [*delivered, "reject"]),
                       ("M_closed", [*delivered, "accept"])):
        new(key, "dri", "Mission", {"title": f"合成 Mission {key}", "goal_ref": w.ref(made["P1"]),
                                    "blocks": {"mission_plan": {"text": "Play：合成打法。"}}})
        w.act("dri", "world_assign", made[key], {"principal_id": pid["owner"]})
        walk(key, steps, mission)
    at["M_cand_wret.withdraw"] = w.act("dri", "world_confirm_mission", made["M_cand_wret"], {
        "outcome": "withdrawn", "supersedes_event_id": at["M_cand_wret.return"]})["event_id"]

    task = {"assign": ("owner", "world_assign", {"principal_id": pid["ic"]}), "start": ("ic", "world_start", {}),
            "deliver": ("ic", "world_deliver", {}), "reject": ("owner", "world_reject", {}),
            "accept": ("owner", "world_accept", {}), "cancel": ("owner", "world_cancel", {})}
    delivered = ["assign", "start", "deliver"]
    for key, steps in (("T_unassigned", []), ("T_assigned", ["assign"]), ("T_prog", ["assign", "start"]),
                       ("T_deliv", delivered), ("T_adj", [*delivered, "reject"]), ("T_closed", [*delivered, "accept"]),
                       ("T_cancelled", ["assign", "cancel"]), ("T_wd", delivered)):
        new(key, "owner", "Task", {"title": f"合成 Task {key}", "parent_ref": w.ref(made["M_est"])})
        walk(key, steps, task)
    at["T_wd.withdraw"] = w.act("ic", "world_deliver", made["T_wd"], {
        "outcome": "withdrawn", "supersedes_event_id": at["T_wd.deliver"]})["event_id"]

    activity = {"assign": ("ic", "world_assign", {"principal_id": pid["agent"]}), "start": ("agent", "world_start", {}),
                "deliver": ("agent", "world_deliver", {"content": {"text": "合成交付"}}),
                "reject": ("ic", "world_reject", {})}

    def declared(name, oid):  # Agent 记生命周期事件带写入声明（smoke.py 同款）
        if activity[name][0] != "agent":
            return {}
        return {"declaration": {"scene": w.ref(oid), "trigger": "合成执行", "human_acceptance": {"required": False}}}

    for key, steps in (("A_agent_deliv", ["assign", "start", "deliver"]),
                       ("A_adj", ["assign", "start", "deliver", "reject"])):
        new(key, "ic", "Activity", {"title": f"合成 Activity {key}", "parent_ref": w.ref(made["T_prog"])})
        walk(key, steps, activity, extra=declared)
    return made, at


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """一个随机 tenant 的 0.2 scope，按 TABLE 播种一次，模块里的用例共用。凭证只在 World 的客户端与 session() 里。"""
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-03-spike")
    spec = {**SPEC, "tenant_id": f"runtime-acceptance-world-03-spike-{uuid4().hex[:12]}"}
    (tmp / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    patch.setattr(provision, "DOCS", DOCS)
    patch.setattr(sys, "argv", ["provision.py", str(tmp / "spec.json"), str(tmp / "out")])
    try:
        provision.main()
        ids, tokens = _install(tmp / "out", tmp)
        made, at = _seed(World(ids, tokens))
        yield SimpleNamespace(made=made, at=at, session=lambda: db.transaction(tokens["ceo"]))
    finally:
        db._close_pool()
        patch.undo()


# ------------------------------------------------------------------ 读取

def _rows(conn, ctx, object_id: str) -> list[dict]:
    """跨版本读取（计划 §3）：world_v02_readers.lifecycle_events 原样，多取 contract_version，两个版本都收。"""
    return [db.jsonable(row) for row in conn.execute(
        """SELECT e.event_id, e.contract_version, r.action_type AS action, e.outcome, e.disposition,
                  e.supersedes_event_id, COALESCE(e.detail ? 'candidate', false) AS candidate,
                  CASE WHEN e.detail ? 'round_complete'
                       THEN jsonb_build_object('round_complete', e.detail->'round_complete') END AS guards
             FROM gov_world_events e JOIN gov_action_receipts r ON r.scope_id=e.scope_id AND r.receipt_id=e.action_id
            WHERE e.scope_id=%s AND e.contract_version = ANY(%s)
              AND (e.subject_refs->0->>'object_id'=%s
                   OR (e.kind='review.confirmed' AND e.subject_refs->1->>'object_id'=%s))
            ORDER BY e.recorded_at, e.event_id""", (ctx.scope_id, [V02, V03], object_id, object_id)).fetchall()]


def _heads(conn, ctx) -> list[dict]:
    """scope 里每个有生命周期的对象，按建立先后。"""
    return [db.jsonable(row) for row in conn.execute(
        """SELECT object_id::text AS object_id, object_type FROM gov_objects
            WHERE scope_id=%s AND object_type = ANY(%s) ORDER BY created_at, object_id""",
        (ctx.scope_id, list(R02["lifecycles"]))).fetchall()]


# ------------------------------------------------------------------ 断言

def test_the_cross_era_loader_reads_the_0_2_rows_exactly_as_the_0_2_reader(world):
    with world.session() as (conn, ctx):
        heads = _heads(conn, ctx)
        for head in heads:
            e02, e03 = split_eras(_rows(conn, ctx, head["object_id"]))
            assert e03 == []
            assert [{k: v for k, v in row.items() if k != "contract_version"} for row in e02] == \
                world_v02_readers.lifecycle_events(conn, ctx, head["object_id"]), head
    assert len(heads) == sum(DRY_RUN.values())


def test_identity_replay_equals_the_0_2_lifecycle_for_every_object(world):
    with world.session() as (conn, ctx):
        for head in _heads(conn, ctx):
            found = lifecycle.derive(R02_LISTED, head["object_type"], _rows(conn, ctx, head["object_id"]),
                                     registry_02=R02, mapping={})
            assert found.pop("upgraded_from") is None
            assert found == world_v02_readers.lifecycle(conn, ctx, head), head


@pytest.mark.parametrize("key", list(TABLE))
def test_mapped_replay_gives_the_0_3_state_per_the_table(world, key):
    object_type, s02, s03, producer, pending, opened = TABLE[key]
    at = world.at
    with world.session() as (conn, ctx):
        rows = _rows(conn, ctx, world.made[key])
    found = lifecycle.derive(R03, object_type, rows, registry_02=R02)
    start = seed(R02, object_type, split_eras(rows)[0])
    upgraded = s02 != s03 and {"contract_version": V02, "status": s02, "display_name": NAMES02[object_type][s02],
                               "event_id": at[f"{key}.{producer}"]} or None
    current = opened and {"opened_by_event_id": at[f"{key}.{opened}"], "stage": "committed",
                          "candidate_event_id": at[f"{key}.{opened}"]}
    assert (found["status"], found["event_id"], found["formal_event_id"], found["round"], found["upgraded_from"]) == (
        s03, at[f"{key}.{producer}"], at.get(f"{key}.confirm"), current, upgraded)
    assert start["candidate_event_id"] == (pending and at[f"{key}.{pending}"])


def test_0_3_events_continue_from_the_seeded_0_2_state(world):
    made, at = world.made, world.at
    with world.session() as (conn, ctx):
        rows = {key: _rows(conn, ctx, made[key]) for key in ("T_deliv", "M_cand", "M_deliv_round")}

    # Task 升级前已交付（映射到进行中）：Task DRI 带证据确认完成即关闭，upgraded_from 随之消失。
    done = ev03("world_confirm_completion", guards={"evidence_cited": True, "task_change_confirmed": True}, by={"self"})
    closed = lifecycle.admit(R03, "Task", rows["T_deliv"], done, registry_02=R02)
    assert (closed["status"], closed["event_id"], closed["upgraded_from"]) == ("closed", done["event_id"], None)
    assert lifecycle.derive(R03, "Task", rows["T_deliv"] + [done], registry_02=R02)["status"] == "closed"

    # 形成中带候选的 Mission：0.3 确认接受让它成为正式的，写回的是 0.2 那条承诺的候选（与全 0.2 的准入一致）。
    accept = ev03("world_confirm_mission", "accepted", guards={"parent_goal_confirmed": True}, by={"gate_role"})
    formed = lifecycle.admit(R03, "Mission", rows["M_cand"], accept, registry_02=R02)
    assert formed["makes_formal"] and formed["candidate_event_id"] == at["M_cand.commit_c"]
    assert formed["candidate_event_id"] == v02.admit(R02, "Mission", rows["M_cand"], accept)["candidate_event_id"]

    # 0.2 在已交付时开的一轮：0.3 确认接受写回这一轮的候选；生命周期段没动，仍是映射出的进行中、仍带 upgraded_from。
    written = lifecycle.admit(R03, "Mission", rows["M_deliv_round"], accept, registry_02=R02)
    assert written["writes_back"] and written["candidate_event_id"] == at["M_deliv_round.commit_c"]
    assert (written["status"], written["round"], written["upgraded_from"]["status"]) == (
        "in_progress", None, "delivered")

    # 撤回升级前记的交付：被拒（契约 0.3 第 1.4 节）。
    back = ev03("world_deliver", "withdrawn", supersedes=at["T_deliv.deliver"], by={"self"})
    with pytest.raises(lifecycle.Refused) as refused:
        lifecycle.admit(R03, "Task", rows["T_deliv"], back, registry_02=R02)
    assert refused.value.reason == "state"


def test_the_dry_run_counts_states_carried_candidates_and_open_rounds(world):
    summary, carried, rounds = Counter(), set(), set()
    with world.session() as (conn, ctx):
        for head in _heads(conn, ctx):
            e02, _ = split_eras(_rows(conn, ctx, head["object_id"]))
            start = seed(R02, head["object_type"], e02)
            summary[(head["object_type"], start["v02"]["status"], start["status"])] += 1
            carried |= {head["object_id"]} if start["candidate_event_id"] else set()
            rounds |= {head["object_id"]} if start["round"] else set()
    print("\nworld 0.3 升级干跑（合成 scope）：类型 / 0.2 状态 -> 0.3 状态 / 个数")
    for (object_type, s02, s03), n in sorted(summary.items()):
        print(f"  {object_type:<13} {s02:<11} -> {s03:<11} {n}")
    print(f"  带过去的候选 {len(carried)}，进行中的一轮 {len(rounds)}")
    assert summary == DRY_RUN
    made = world.made
    assert carried == {made["P2"], made["M_cand"], made["M_cand_wret"]}
    assert rounds == {made["P1"], made["M_round"], made["M_deliv_round"]}
