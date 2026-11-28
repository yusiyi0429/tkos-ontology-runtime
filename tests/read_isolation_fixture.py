"""读隔离泄漏矩阵的真实库世界（ADR-0029）：一个随机 tenant 的 scope，供给后马上原地升级到 tkos.world/0.3，之后的对象
全部经 HTTP 治理路径直接建在 0.3 上。每段块文字、每条外部事件的 content.text、每段快照块文字、每个问题组件的
text 与 core_question、Strategy 本轮的候选都带一个独一无二的金丝雀串 ``CANARY-<键>-<种类>-<8 位十六进制>``；标题
只用普通的合成名字，不带金丝雀。

四个域：公司域 company、单元甲 ua、单元乙 ub，另有一个只为让服务 Agent 有一条生效指派的空域 svcd。主体：
- ceo：人，在 company、ua、ub 三个域都持 CEO；
- a_dri / b_dri：人，分别在 ua / ub 持 DOMAIN_DRI；a_ic / b_ic：人，分别在 ua / ub 持 OWNER 与 IC，是本单元 Mission 的
  Mission DRI；
- assignee：人，在 ub 持 IC，是单元甲那个问题的承接人（跨单元）；designee：人，在 ub 持 IC，是 Strategy 当前一轮被指定的人；
- mover：人，在 ua、ub 都持 IC，什么都不写，留给撤权栅栏的测试撤掉一边；
- svc：Agent，只在 svcd 持 AGENT（之后由调用方发 scope 级读授权，这里什么都不授）。

公司域：Company；Strategy 经第一轮（指定 a_dri、a_dri 同意、ceo 确认接受）生效，之后开了第二轮，指定 designee，带一条
正式块补丁的候选；公司长期目标一个已确认（company.ltg）、一个留在草稿（company.ltg_draft）；Company 上两份公司复盘，
一份已确认（company.review）、一份没确认（company.review_draft）；一条只以 Company 为主体的外部事件（会议）。

ua、ub 各有：ResponsibilityUnit（DRI 是本单元的 DRI）；单元长期目标（goal_ref 指公司已确认的长期目标，ceo 确认）；
周期目标（goal_ref 指单元长期目标，review_ref 指已确认的公司复盘，承诺后 ceo 确认）；Mission（goal_ref 指周期目标，
definition、mission_plan、execution_plan 三块，Mission DRI 已指派，已承诺并由本单元 DRI 确认成立）；Task（parent_ref
指 Mission）；Activity（parent_ref 指 Task）；Task 上一条外部事件（会议）；Mission 上一份执行状态快照，issues 块里一个
问题组件。单元甲的问题提出、路由给 assignee、由 assignee 承接（未处置，路由对象与承接人都是 assignee）；单元乙的问题
只提出。Mission A depends_on Mission B（world_relate），所以 Mission B 的 referenced_by 里有 Mission A。另有一条以
[Task A, Task B] 为主体的跨单元外部事件，和一条只以 Task B 为主体、content.refs 引用 Task A 那次会议的外部事件
（ub.task.cites），所以 Task A 那次会议的 cited_by 里带着单元乙的正文首行。

金丝雀目录 ``canaries`` 每条是 {"canary", "object", "event", "kind"}：object 是金丝雀所在对象的键（外部事件为 None），
event 是外部事件的键（其余为 None）；kind 取 formal_block（该对象 kind=definition 且 class=formal 的块，按 0.3 登记判）、
block（其余块）、event、snapshot_block、issue（问题组件的 text 与 core_question，object 是快照的键）、candidate
（Strategy 本轮的候选，object 是 strategy）。每个动作产生的事件与回执按同一个键记在 ``events``、``receipts``。

用法照 tests/test_world_read_policy_db.py 的模块夹具：``with seeded(tmp_path_factory) as world: yield world``。
供给、升级与签凭证走控制面（迁移所有者），用到它的测试标 db 与 owner。
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any, Iterator
from uuid import uuid4

import pytest

from memory_service_runtime.governed import db, world_v03_registry
from tests.test_world_v03_lifecycle_db import _install, provision
from tests.world_v03_fixture import DOCS, World03, upgrade

UNITS = ("ua", "ub")
# provision.py 的主体键只收小写字母、数字与连字符；对外的键用下划线（a_dri），这里一一对应。
SPEC = {
    "domains": {"company": "合成公司域", "ua": "单元甲（合成）", "ub": "单元乙（合成）", "svcd": "服务 Agent 域（合成）"},
    "principals": {
        "ceo": {"type": "human", "display_name": "Synthetic CEO",
                "roles": {"company": ["CEO"], "ua": ["CEO"], "ub": ["CEO"]}},
        "a-dri": {"type": "human", "display_name": "Synthetic DRI (unit A)", "roles": {"ua": ["DOMAIN_DRI"]}},
        "a-ic": {"type": "human", "display_name": "Synthetic Mission DRI (unit A)", "roles": {"ua": ["OWNER", "IC"]}},
        "b-dri": {"type": "human", "display_name": "Synthetic DRI (unit B)", "roles": {"ub": ["DOMAIN_DRI"]}},
        "b-ic": {"type": "human", "display_name": "Synthetic Mission DRI (unit B)", "roles": {"ub": ["OWNER", "IC"]}},
        "assignee": {"type": "human", "display_name": "Synthetic issue assignee (unit B)", "roles": {"ub": ["IC"]}},
        "designee": {"type": "human", "display_name": "Synthetic strategy designee (unit B)", "roles": {"ub": ["IC"]}},
        "mover": {"type": "human", "display_name": "Synthetic member of both units", "roles": {"ua": ["IC"], "ub": ["IC"]}},
        "svc": {"type": "agent", "display_name": "Synthetic service agent", "roles": {"svcd": ["AGENT"]}}},
    "notes": "读隔离泄漏矩阵：两个责任单元加公司域，块与事件带金丝雀（合成数据）",
}


def _moment(**delta) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat(timespec="seconds")


def _formal_blocks() -> dict[str, frozenset[str]]:
    """每个类型 kind=definition 且 class=formal 的块（0.3 登记）。"""
    return {spec["type"]: frozenset(block["id"] for block in spec["blocks"]
                                    if block["kind"] == "definition" and block["class"] == "formal")
            for spec in world_v03_registry.registry()["objects"]}


class _Canaries:
    """发金丝雀并记目录。"""

    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []
        self.formal = _formal_blocks()

    def new(self, kind: str, label: str, *, obj: str | None = None, event: str | None = None) -> str:
        text = f"CANARY-{obj or event}-{label}-{uuid4().hex[:8]}"
        self.records.append({"canary": text, "object": obj, "event": event, "kind": kind})
        return text

    def blocks(self, obj: str, object_type: str, ids: tuple[str, ...], **components: list[dict]) -> dict:
        """对象的块：每块一段带金丝雀的文字，另可给组件（组件文字不带金丝雀）。"""
        return {block: {"text": self.new("formal_block" if block in self.formal[object_type] else "block", block,
                                         obj=obj), **({"components": components[block]} if block in components else {})}
                for block in ids}

    def snapshot_blocks(self, obj: str, ids: tuple[str, ...]) -> dict:
        return {block: {"text": self.new("snapshot_block", block, obj=obj)} for block in ids}


def seed(tmp: Any) -> SimpleNamespace:
    """照模块说明供给并播种一个 scope。tmp 是 pytest 的 tmp_path，或 tmp_path_factory（这时另建一个目录）。
    调用前 MIGRATION_DATABASE_URL 与 provision.DOCS 要已就位，见 ``seeded``。"""
    tmp = Path(tmp.mktemp("read-isolation") if hasattr(tmp, "mktemp") else tmp)
    spec = {**SPEC, "tenant_id": f"runtime-acceptance-read-isolation-{uuid4().hex[:12]}"}
    (tmp / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    patch = pytest.MonkeyPatch()
    patch.setattr(sys, "argv", ["provision.py", str(tmp / "spec.json"), str(tmp / "out")])
    try:
        provision.main()
    finally:
        patch.undo()
    ids, issued = _install(tmp / "out", tmp)
    assert upgrade(ids) == []  # 还没有对象：之后的对象都直接建在 0.3 上
    tokens = {key.replace("-", "_"): token for key, token in issued.items()}
    pid = {key.replace("-", "_"): item["principal_id"] for key, item in ids["principals"].items()}
    domain = dict(ids["domains"])
    w = World03(ids, tokens)
    c = _Canaries()
    made: dict[str, str] = {}
    events: dict[str, str] = {}
    refs: dict[str, str] = {}  # 快照的引用（快照不修订，读回不分三组，不经 w.ref）
    receipts: dict[str, str] = {}

    def act(key: str, who: str, action: str, oid: str | None = None, params: dict | None = None, **options) -> dict:
        """提交一个动作，按 key 记下它的事件与回执。"""
        response = w.attempt(who, action, oid, params, **options)
        assert response.status_code in (200, 201) and response.json()["status"] == "committed", (
            who, action, response.text)
        events[key], receipts[key] = response.json()["result"]["event_id"], response.json()["receipt_id"]
        return response.json()["result"]

    def create(key: str, who: str, dom: str, object_type: str, payload: dict) -> dict:
        created = act(f"{key}.create", who, "world_create_object", params={
            "domain_id": domain[dom], "object_type": object_type, "payload": {"blocks": {}, **payload}})
        made[key] = created["object_id"]
        return created

    def record(key: str, who: str, subjects: list[str], hours: float, cites: str | None = None) -> None:
        content = {"text": c.new("event", "content", event=key)}
        if cites is not None:
            content["refs"] = [f"event:{events[cites]}"]
        act(key, who, "world_record_event", params={
            "category": "meeting", "subject_refs": [w.ref(made[s]) for s in subjects],
            "occurred_at": _moment(hours=-hours), "content": content})

    def snapshot(key: str, who: str, subject: str, payload: dict) -> dict:
        done = act(f"{key}.refresh", who, "world_refresh_state",
                   params={"payload": {"subject_ref": w.ref(made[subject]), **payload}})
        made[key], refs[key] = done["object_id"], done["ref"]
        return done

    # ---------------------------------------------------------------- 公司域
    create("company", "ceo", "company", "Company", {
        "title": "合成公司", "blocks": c.blocks("company", "Company", ("identity",))})
    record("company.meeting", "ceo", ["company"], 3)
    create("strategy", "ceo", "company", "Strategy", {
        "title": "合成战略", "parent_ref": w.ref(made["company"]),
        "blocks": c.blocks("strategy", "Strategy", ("strategy_core", "business_logic", "responsibility_structure"),
                           responsibility_structure=[{"id": unit, "type": "unit_entry", "text": f"合成单元 {unit}"}
                                                     for unit in UNITS])})
    act("strategy.round1", "ceo", "world_assign_strategy_round", made["strategy"], {"principal_ids": [pid["a_dri"]]})
    act("strategy.agree", "a_dri", "world_agree_strategy", made["strategy"])
    act("strategy.confirm", "ceo", "world_confirm_strategy", made["strategy"], {"outcome": "accepted"})
    for key in ("company.ltg", "company.ltg_draft"):
        create(key, "ceo", "company", "LongTermGoal", {
            "title": "合成公司长期目标" + ("（草稿）" if key.endswith("draft") else ""), "scope": "company",
            "horizon": "2030", "parent_ref": w.ref(made["company"]),
            "blocks": c.blocks(key, "LongTermGoal", ("alignment", "target"))})
    act("company.ltg.confirm", "ceo", "world_confirm_long_term_goal", made["company.ltg"], {"outcome": "accepted"})
    review = snapshot("company.review", "ceo", "company", {
        "title": "合成公司复盘", "as_of": _moment(minutes=-90), "period": "2040-09", "payload_type": "company_review",
        "source_event_refs": [f"event:{events['company.meeting']}"],
        "blocks": c.snapshot_blocks("company.review", ("overall_state", "results", "gaps"))})
    act("company.review.confirm", "ceo", "world_confirm_review", target={
        "object_id": review["object_id"], "revision_id": review["revision_id"], "expected_version": 1})

    # ---------------------------------------------------------------- 两个责任单元
    for u in UNITS:
        dri, ic = f"{u[1]}_dri", f"{u[1]}_ic"
        create(f"{u}.unit", "ceo", u, "ResponsibilityUnit", {
            "title": f"合成单元 {u}", "unit_kind": "domain",
            "architecture_ref": f"{w.ref(made['strategy'])}#responsibility_structure/{u}",
            "blocks": c.blocks(f"{u}.unit", "ResponsibilityUnit", ("definition",))})
        act(f"{u}.unit.assign", "ceo", "world_assign", made[f"{u}.unit"], {"principal_id": pid[dri]})
        create(f"{u}.ltg", dri, u, "LongTermGoal", {
            "title": f"合成单元长期目标 {u}", "scope": "unit", "horizon": "2029",
            "parent_ref": w.ref(made[f"{u}.unit"]), "goal_ref": w.ref(made["company.ltg"]),
            "blocks": c.blocks(f"{u}.ltg", "LongTermGoal", ("alignment", "target"))})
        act(f"{u}.ltg.confirm", "ceo", "world_confirm_long_term_goal", made[f"{u}.ltg"], {"outcome": "accepted"})
        create(f"{u}.pg", dri, u, "PeriodGoal", {
            "title": f"合成周期目标 {u}", "period": "2040-10", "goal_ref": w.ref(made[f"{u}.ltg"]),
            "review_ref": refs["company.review"], "blocks": c.blocks(f"{u}.pg", "PeriodGoal", ("alignment", "target"))})
        act(f"{u}.pg.commit", dri, "world_commit_period_goal", made[f"{u}.pg"])
        act(f"{u}.pg.confirm", "ceo", "world_confirm_period_goal", made[f"{u}.pg"], {"outcome": "accepted"})
        create(f"{u}.mission", dri, u, "Mission", {
            "title": f"合成 Mission {u}", "goal_ref": w.ref(made[f"{u}.pg"]),
            "blocks": c.blocks(f"{u}.mission", "Mission", ("definition", "mission_plan", "execution_plan"),
                               execution_plan=[{"id": "task-1", "type": "plan_item", "text": f"合成 Task {u}",
                                                "attributes": {"responsible": pid[ic]}}])})
        act(f"{u}.mission.assign", dri, "world_assign", made[f"{u}.mission"], {"principal_id": pid[ic]})
        act(f"{u}.mission.commit", ic, "world_commit_mission", made[f"{u}.mission"])
        act(f"{u}.mission.confirm", dri, "world_confirm_mission", made[f"{u}.mission"], {"outcome": "accepted"})
        create(f"{u}.task", ic, u, "Task", {
            "title": f"合成 Task {u}", "parent_ref": w.ref(made[f"{u}.mission"]),
            "blocks": c.blocks(f"{u}.task", "Task", ("definition", "task_plan", "plan"))})
        create(f"{u}.activity", ic, u, "Activity", {
            "title": f"合成 Activity {u}", "parent_ref": w.ref(made[f"{u}.task"]),
            "blocks": c.blocks(f"{u}.activity", "Activity", ("instruction",))})
        record(f"{u}.task.meeting", ic, [f"{u}.task"], 2)
        issue_id = f"iss-{u}"
        snap = f"{u}.snapshot"
        issues = {"text": c.new("snapshot_block", "issues", obj=snap), "components": [{
            "id": issue_id, "type": "issue", "text": c.new("issue", "text", obj=snap),
            "attributes": {"core_question": c.new("issue", "core_question", obj=snap)}}]}
        snapshot(snap, ic, f"{u}.mission", {
            "title": f"合成 Mission {u} 周检", "as_of": _moment(minutes=-30), "payload_type": "execution_state",
            "source_event_refs": [f"event:{events[f'{u}.task.meeting']}"],
            "blocks": {**c.snapshot_blocks(snap, ("current_state", "progress")), "issues": issues}})
        act(f"{u}.issue.raised", ic, "world_raise_issue", params={
            "issue_ref": f"{refs[snap]}#issues/{issue_id}"})

    issue_a = f"{refs['ua.snapshot']}#issues/iss-ua"
    act("ua.issue.routed", "a_ic", "world_route_issue", params={
        "issue_ref": issue_a, "to_principal_id": pid["assignee"]})
    act("ua.issue.owned", "assignee", "world_own_issue", params={"issue_ref": issue_a})

    # ---------------------------------------------------------------- 跨单元
    act("ua.mission.relate", "a_dri", "world_relate", made["ua.mission"], {
        "field": "depends_on", "refs": [w.ref(made["ub.mission"])]})
    record("cross_unit", "ceo", ["ua.task", "ub.task"], 1)
    record("ub.task.cites", "b_ic", ["ub.task"], 0.5, cites="ua.task.meeting")

    # ---------------------------------------------------------------- 公司域收尾：Strategy 第二轮与没确认的复盘
    act("strategy.round2", "ceo", "world_assign_strategy_round", made["strategy"], {
        "principal_ids": [pid["designee"]],
        "payload": {"blocks": {"strategy_core": {"text": c.new("candidate", "strategy_core", obj="strategy")}}}})
    snapshot("company.review_draft", "ceo", "company", {
        "title": "合成公司复盘（未确认）", "as_of": _moment(minutes=-5), "period": "2040-10",
        "payload_type": "company_review", "source_event_refs": [f"event:{events['cross_unit']}"],
        "blocks": c.snapshot_blocks("company.review_draft", ("overall_state", "results"))})

    texts = [record["canary"] for record in c.records]
    assert len(set(texts)) == len(texts)
    return SimpleNamespace(scope=ids["scope_id"], ids=ids, domain=domain, tokens=tokens, pid=pid, w=w, made=made,
                           events=events, refs=refs, receipts=receipts, canaries=c.records)


@contextmanager
def seeded(tmp_path_factory: Any) -> Iterator[SimpleNamespace]:
    """模块夹具的外壳（照 tests/test_world_read_policy_db.py）：控制面用 DATABASE_URL 的迁移所有者身份，provision.py
    读本仓库的 docs；退出时关池、撤补丁。"""
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    patch.setattr(provision, "DOCS", DOCS)
    db._close_pool()
    try:
        yield seed(tmp_path_factory)
    finally:
        db._close_pool()
        patch.undo()
