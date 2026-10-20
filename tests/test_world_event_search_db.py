"""事件检索（#201，锁版契约之外，ADR-0012）经真 API 在隔离栈上测：#201「验收」一节逐条。

两个随机 tenant 的 scope，都用 provision.py --contract-version tkos.world/0.3 直接按 0.3 供给（同
tests/test_world_02_add_domains.py），控制面装 0.3 的材料、签凭证；业务记录只经 HTTP（prepare 再 commit）播种：

- A：公司、战略（带一个组件）、公司级长期目标、责任单元；CEO 给 Agent 登记修订族委托，Agent 代 CEO 修订公司（代记）；CEO
  确认长期目标（一道门）再撤回这条确认；之后八条外部事件，
  发生时刻都取责任单元建立时刻（库里的时钟）往后几毫秒，迟记因此可以算准：
  - E1（战略，+20ms）先记，E2（战略，+10ms）、E3（责任单元与战略的组件，+10ms）后记，E2、E3 在战略上迟记，E3 在责任单元
    上不迟记；
  - 一场会 M（+30ms）、引用它的补充 S1（+40ms）、更正它的 C1（+50ms）、引用 S1 的补充的补充 S2（+60ms）；
  - 责任单元上的 U1（+70ms）；
  - 正文有中文，也有大小写不同的 ModelHub / modelhub。
  另有一位指派被撤掉的人。
- B：公司与一条正文同样带「灯塔」的会议事件。

对照值取自播种时的回执、上面的安排与「取事件」，不从被测函数推：
1. 各筛选单用与组合用，空结果；分页逐页取全与一次取全相同，游标换了筛选、换了调用者就不认；不认识的参数 422；
2. 中文关键词子串匹配（区分大小写）；cites（事件 id 或 event:<id>）对原事件取到它本身、补充与更正，对门事件取到它的
   撤回，只看一层；
3. 按 subject 检索与取事件逐条相同（迟记、被更正、代记、动作都在里面）；不给 subject 时，单主体事件的迟记与被更正同取事件，
   多主体事件按自己挂的任一对象算；
4. 读权限：scope 内没有生效指派是 403；别的 scope 的事件检不到，别的 scope 的对象与事件作筛选是 404；
5. MCP（0.3）与命令行经真 API 检索，limit 按 Codex 的传法传成字符串也一样。

装材料、签凭证、撤指派走控制面（迁移所有者），标 owner。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import anyio
import pytest

from memory_service_runtime.governed import control, db
from memory_service_runtime.governed.world_v01_models import utc_text
from tests.test_world_agent_face_v03_db import _serve
from tests.test_world_v03_lifecycle_db import _run, provision
from tests.world_v03_fixture import DOCS, V03, World03

pytestmark = [pytest.mark.db, pytest.mark.owner]
ROOT = Path(__file__).resolve().parents[1]
SPEC_A = {
    "domains": {"company": "合成公司域", "eo": "E&O（合成责任单元）"},
    "principals": {
        "ceo": {"type": "human", "display_name": "Synthetic CEO", "roles": {"company": ["CEO"], "eo": ["CEO"]}},
        "dri": {"type": "human", "display_name": "Synthetic E&O DRI", "roles": {"eo": ["DOMAIN_DRI"]}},
        "agent": {"type": "agent", "display_name": "Synthetic service agent",
                  "roles": {"company": ["AGENT"], "eo": ["AGENT"]}},
        "leaver": {"type": "human", "display_name": "Synthetic leaver", "roles": {"eo": ["IC"]}}},
    "notes": "事件检索测试（合成数据）",
}
SPEC_B = {"domains": {"company": "合成公司域 B"},
          "principals": {"ceo": {"type": "human", "display_name": "Synthetic CEO B", "roles": {"company": ["CEO"]}}},
          "notes": "事件检索测试：另一个 scope（合成数据）"}


def _provision(tmp: Path, label: str, spec: dict) -> tuple[dict, dict[str, str]]:
    """直接按 0.3 供给一个随机 tenant 的 scope，装 0.3 的 profile、默认策略、支持登记与各域激活策略，给每个主体签一枚
    一天有效的凭证（读进内存后删掉文件）。"""
    out = tmp / f"out-{label}"
    (tmp / f"{label}.json").write_text(json.dumps(
        {**spec, "tenant_id": f"runtime-acceptance-world-events-{label}-{uuid4().hex[:12]}"}, ensure_ascii=False),
        encoding="utf-8")
    patch = pytest.MonkeyPatch()
    patch.setattr(sys, "argv", ["provision.py", str(tmp / f"{label}.json"), str(out), "--contract-version", V03])
    try:
        provision.main()
    finally:
        patch.undo()
    ids = json.loads((out / "ids.json").read_text(encoding="utf-8"))
    scope = ids["scope_id"]
    _run(control.install_profile, scope_id=scope, profile_json=str(DOCS / "contracts/world-profile-0.3.json"),
         contract_file=str(DOCS / "contracts/tkos-world-0.3.md"),
         world_registry_file=str(DOCS / "contracts/world-registry-0.3.json"))
    _run(control.install_policy, scope_id=scope, domain_id=None, content_json=str(out / "scope-policy.json"))
    _run(control.set_registry, scope_id=scope, protocol_id="tkos.world", contract_version=V03,
         content_json=str(DOCS / "runtime-world-support-0.3.json"))
    for domain_id in ids["domains"].values():
        _run(control.install_activation_policy, scope_id=scope, domain_id=domain_id,
             content_json=str(out / f"activation-{domain_id}.json"))
    tokens = {}
    for key, principal in ids["principals"].items():
        path = tmp / f"{label}-{key}.token"
        _run(control.issue_credential, scope_id=scope, principal_id=principal["principal_id"], label=key,
             expires_in_days=1, token_file=str(path))
        tokens[key] = path.read_text(encoding="utf-8").strip()
        path.unlink()
    return ids, tokens


def _moment(**delta) -> str:
    return utc_text((datetime.now(timezone.utc) + timedelta(**delta)).isoformat())


def _seed_a(w: World03) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """A 的骨架、代记与八条外部事件；返回对象 id、事件 id 与八条外部事件的发生时刻。"""
    pid = {key: p["principal_id"] for key, p in w.ids["principals"].items()}
    company = w.create("ceo", "Company", "company", {"title": "合成公司"})["object_id"]
    strategy = w.create("ceo", "Strategy", "company", {
        "title": "合成战略", "parent_ref": w.ref(company),
        "blocks": {"responsibility_structure": {"text": "一个责任单元。", "components": [
            {"id": "eo", "type": "unit_entry", "text": "E&O"}]}}})["object_id"]
    ev = {"grant": w.act("ceo", "world_grant_delegation", params={
        "delegate_principal_id": pid["agent"], "families": ["revise"], "domain_ids": [w.ids["domains"]["company"]],
        "valid_until": _moment(days=1)})["event_id"]}
    ev["revised"] = w.act("agent", "world_revise_object", company, {
        "payload": {"blocks": {"identity": {"text": "合成：代 CEO 改的公司身份"}}},
        "on_behalf_of": {"principal_id": pid["ceo"], "external_record_id": "synthetic:tianshu-card-1",
                         "external_confirmed_at": _moment(minutes=-1)}})["event_id"]
    # 一道门与它的撤回：CEO 确认公司级长期目标，再撤回这条确认（同一动作、同一角色，outcome withdrawn）。
    goal = w.create("ceo", "LongTermGoal", "company", {
        "title": "合成公司长期目标", "scope": "company", "horizon": "2028", "parent_ref": w.ref(company)})["object_id"]
    ev["confirmed"] = w.act("ceo", "world_confirm_long_term_goal", goal, {"outcome": "accepted"})["event_id"]
    ev["withdrawn"] = w.act("ceo", "world_confirm_long_term_goal", goal, {
        "outcome": "withdrawn", "supersedes_event_id": ev["confirmed"]})["event_id"]
    unit = w.create("ceo", "ResponsibilityUnit", "eo", {
        "title": "E&O", "unit_kind": "domain", "architecture_ref": f"{w.ref(strategy)}#responsibility_structure/eo",
        "blocks": {"definition": {"text": "合成责任单元。"}}})["object_id"]
    made = {"company": company, "strategy": strategy, "goal": goal, "unit": unit}
    # 外部事件的发生时刻：责任单元建立的时刻（库里的时钟）往后几毫秒；先等一会儿，这些时刻都已过去。
    created = w.clients["ceo"].get(f"/v1/world/objects/{unit}/events").json()["events"][0]["occurred_at"]
    t0 = datetime.fromisoformat(created.replace("Z", "+00:00"))
    time.sleep(0.3)
    at = {key: utc_text((t0 + timedelta(milliseconds=ms)).isoformat())
          for key, ms in (("E1", 20), ("E2", 10), ("E3", 10), ("M", 30), ("S1", 40), ("C1", 50), ("S2", 60), ("U1", 70))}
    s, u = f"{strategy}@1", f"{unit}@1"
    declared = {"scene": s, "trigger": "合成：事件检索测试", "human_acceptance": {"required": False}}

    def record(key, who, category, subjects, text, refs=(), supersedes=None):
        params = {"category": category, "subject_refs": subjects, "occurred_at": at[key],
                  "content": {"text": text, "refs": list(refs)}}
        if supersedes is not None:
            params["supersedes_event_id"] = supersedes
        if who == "agent":
            params["declaration"] = declared
        ev[key] = w.act(who, "world_record_event", params=params)["event_id"]

    record("E1", "dri", "review", [s], "评审：ModelHub 接口评审通过")
    record("E2", "ceo", "meeting", [s], "补记：上午的灯塔周会")
    record("E3", "agent", "other", [u, f"{s}#responsibility_structure/eo"], "跨单元同步：E&O 与战略")
    record("M", "ceo", "meeting", [s], "灯塔周会：ModelHub 的接口由斯一负责")
    record("S1", "dri", "meeting", [s], "会后补充：接口文档见链接", refs=[f"event:{ev['M']}"])
    record("C1", "ceo", "correction", [s], "更正：接口改由研发负责人负责", supersedes=ev["M"])
    record("S2", "agent", "other", [s], "补充的补充：modelhub 的测试环境", refs=[f"event:{ev['S1']}"])
    record("U1", "dri", "delivery", [u], "E&O 交付周报")
    return made, ev, at


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from memory_service_app.main import app
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    patch.setattr(provision, "DOCS", DOCS)
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-event-search")
    server = thread = None
    try:
        ids, tokens = _provision(tmp, "a", SPEC_A)
        ids_b, tokens_b = _provision(tmp, "b", SPEC_B)
        w, w_b = World03(ids, tokens), World03(ids_b, tokens_b)
        made, ev, at = _seed_a(w)
        made["company_b"] = w_b.create("ceo", "Company", "company", {"title": "合成公司 B"})["object_id"]
        ev["B"] = w_b.act("ceo", "world_record_event", params={
            "category": "meeting", "subject_refs": [w_b.ref(made["company_b"])], "occurred_at": _moment(seconds=-1),
            "content": {"text": "B 的灯塔周会"}})["event_id"]
        leaver = ids["principals"]["leaver"]["principal_id"]
        with control._connect() as conn:  # 合成的权限变更（owner SQL）：撤掉这个人在 scope 里的全部指派
            control._begin(conn, ids["scope_id"])
            assert conn.execute("UPDATE gov_role_assignments SET active=false WHERE scope_id=%s AND principal_id=%s",
                                (ids["scope_id"], leaver)).rowcount == 1
        server, thread, url = _serve(app)
        yield SimpleNamespace(ids=ids, made=made, ev=ev, at=at, w=w, w_b=w_b, url=url, tokens=tokens,
                              pid={key: p["principal_id"] for key, p in ids["principals"].items()})
    finally:
        if server is not None:  # 先收掉 API，再关连接池
            server.should_exit = True
            thread.join(30)
        db._close_pool()
        patch.undo()


def _get(client, **query):
    return client.get("/v1/world/events", params=query)


def _page(client, **query) -> dict:
    response = _get(client, **query)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def _all(client, limit: int = 2, **query) -> list[dict]:
    """逐页取全：每页不超过 limit 条，next_cursor 为空即最后一页。"""
    items, cursor = [], None
    while True:
        page = _page(client, **query, limit=limit, **({"cursor": cursor} if cursor else {}))
        assert len(page["items"]) <= limit and (page["next_cursor"] is None or len(page["items"]) == limit)
        items += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            return items


def _events(client, oid: str) -> list[dict]:
    response = client.get(f"/v1/world/objects/{oid}/events")
    assert response.status_code == 200, response.text
    return response.json()["events"]


def _ids(items: list[dict]) -> list[str]:
    return [item["event_id"] for item in items]


def _order(item: dict) -> tuple:
    return (datetime.fromisoformat(item["occurred_at"].replace("Z", "+00:00")),
            datetime.fromisoformat(item["recorded_at"].replace("Z", "+00:00")), item["event_id"])


# ------------------------------------------------------------------ 与取事件同一个投影
@pytest.mark.parametrize("key", ["company", "strategy", "goal", "unit"])  # goal 上有被撤回的门（withdrawn_by）
def test_searching_by_subject_is_event_for_event_what_get_events_returns(world, key):
    ceo = world.w.clients["ceo"]
    oid = world.made[key]
    assert _all(ceo, subject=oid) == _events(ceo, oid)
    assert _all(ceo, subject=oid.upper(), limit=100) == _events(ceo, oid)


def test_the_late_flag_and_the_corrections_match_get_events(world):
    """迟记：E1 先记、发生在 +20ms；E2、E3 后记、发生在 +10ms，在战略上迟记；E3 另挂在责任单元上，那里没有发生更晚的
    事件，按责任单元取事件不迟记。不给 subject 时，单主体事件与取事件逐条相同，E3 按它挂的任一对象算——迟记。"""
    ceo, ev = world.w.clients["ceo"], world.ev
    on_strategy = {item["event_id"]: item for item in _events(ceo, world.made["strategy"])}
    on_unit = {item["event_id"]: item for item in _events(ceo, world.made["unit"])}
    assert {key: on_strategy[ev[key]]["late"] for key in ("E1", "E2", "E3", "M", "S1", "C1", "S2")} == {
        "E1": False, "E2": True, "E3": True, "M": False, "S1": False, "C1": False, "S2": False}
    assert (on_unit[ev["E3"]]["late"], on_unit[ev["U1"]]["late"]) == (False, False)
    assert on_strategy[ev["M"]]["corrected_by"] == [ev["C1"]] and on_strategy[ev["C1"]]["supersedes_event_id"] == ev["M"]

    found = {item["event_id"]: item for item in _all(ceo, limit=100)}
    for key in ("E1", "E2", "M", "S1", "C1", "S2"):  # 只挂在战略上
        assert found[ev[key]] == on_strategy[ev[key]], key
    assert found[ev["U1"]] == on_unit[ev["U1"]]
    assert found[ev["E3"]]["late"] is True and {**found[ev["E3"]], "late": False} == on_unit[ev["E3"]]
    assert [item["late"] for item in _all(ceo, subject=world.made["unit"]) if item["event_id"] == ev["E3"]] == [False]


def test_the_on_behalf_record_reads_back_with_its_recorder_and_the_person_it_was_for(world):
    ceo, pid = world.w.clients["ceo"], world.pid
    revised, = _all(ceo, on_behalf_of=pid["ceo"])
    assert revised["event_id"] == world.ev["revised"] and revised["action"] == "world_revise_object"
    assert (revised["kind"], revised["principal"]["principal_id"], revised["on_behalf_of"]["principal_id"]) == (
        "object.revised", pid["agent"], pid["ceo"])
    assert revised["external_confirmation"]["external_record_id"] == "synthetic:tianshu-card-1"


# ------------------------------------------------------------------ 筛选、组合、空结果
def test_each_filter_alone(world):
    ceo, ev, at, pid, made = world.w.clients["ceo"], world.ev, world.at, world.pid, world.made
    full = _all(ceo, limit=100)
    assert all(item["scope_id"] == world.ids["scope_id"] for item in full)
    expect = {
        (("category", "meeting"),): ["E2", "M", "S1"],
        (("category", "correction"),): ["C1"],
        (("occurred_from", at["E1"]), ("occurred_to", at["S1"])): ["E1", "M", "S1"],  # 两端都含
        (("occurred_from", at["C1"]),): ["C1", "S2", "U1"],
        (("principal", pid["dri"]),): ["E1", "S1", "U1"],
        (("q", "灯塔"),): ["E2", "M"],  # 中文子串原样匹配；B 的「灯塔」不在这里
        (("q", "ModelHub"),): ["E1", "M"],  # 区分大小写
        (("q", "modelhub"),): ["S2"],
    }
    for query, keys in expect.items():
        got = _all(ceo, **dict(query))
        assert _ids(got) == [ev[key] for key in keys], query
        assert got == [item for item in full if item["event_id"] in set(_ids(got))]  # 同一事件，同一个样子
    agent = _all(ceo, principal=pid["agent"])
    assert _ids(agent) == [item["event_id"] for item in full if item["principal"]["principal_id"] == pid["agent"]]
    assert {ev["revised"], ev["E3"], ev["S2"]} == set(_ids(agent))
    cut = datetime.fromisoformat(at["E2"].replace("Z", "+00:00"))
    before = _all(ceo, occurred_to=at["E2"])  # 外部事件里只有 +10ms 的两条，另有之前记的建对象、委托与代记
    assert {ev["E2"], ev["E3"]} <= set(_ids(before)) and not {ev[key] for key in ("E1", "M", "U1")} & set(_ids(before))
    assert _ids(before) == [item["event_id"] for item in full if _order(item)[0] <= cut]
    # subject 含它的组件：E3 挂的是战略的组件
    assert ev["E3"] in _ids(_all(ceo, subject=made["strategy"]))


def test_filters_combine(world):
    ceo, ev, at, pid = world.w.clients["ceo"], world.ev, world.at, world.pid
    assert _ids(_all(ceo, category="meeting", q="灯塔", principal=pid["ceo"])) == [ev["E2"], ev["M"]]
    assert _ids(_all(ceo, category="meeting", q="灯塔", principal=pid["ceo"], occurred_from=at["M"])) == [ev["M"]]
    assert _ids(_all(ceo, subject=world.made["strategy"], category="meeting", occurred_to=at["E2"])) == [ev["E2"]]
    assert _ids(_all(ceo, cites=ev["M"], category="meeting")) == [ev["M"], ev["S1"]]
    assert _ids(_all(ceo, cites=ev["M"], principal=pid["ceo"])) == [ev["M"], ev["C1"]]


@pytest.mark.parametrize("query", [{"category": "acceptance"}, {"q": "没有这句话"},
                                   {"occurred_to": "2000-01-01T00:00:00Z"},
                                   {"category": "delivery", "q": "灯塔"}])
def test_nothing_matches_gives_an_empty_page(world, query):
    assert _page(world.w.clients["ceo"], **query) == {"items": [], "next_cursor": None}


# ------------------------------------------------------------------ cites：补记链
def test_cites_takes_the_event_its_supplements_and_its_corrections_one_level_deep(world):
    """对原事件按 cites 取：原事件本身、content.refs 引用它的补充、以 supersedes_event_id 更正它的事件。"""
    ceo, ev = world.w.clients["ceo"], world.ev
    chain = _all(ceo, cites=ev["M"])
    assert _ids(chain) == [ev["M"], ev["S1"], ev["C1"]]  # S2 引用的是 S1，不是 M：只看一层
    assert chain[0]["corrected_by"] == [ev["C1"]] and chain[2]["supersedes_event_id"] == ev["M"]
    assert chain[2]["category"] == "correction" and chain[2]["content"]["refs"] == []  # 更正没在正文里引用 M
    assert _all(ceo, cites=f"event:{ev['M']}") == chain  # 引用形式 event:<id> 同样
    assert _ids(_all(ceo, cites=ev["S1"])) == [ev["S1"], ev["S2"]]
    assert _ids(_all(ceo, cites=ev["U1"])) == [ev["U1"]]  # 没人引用、没被更正的只有它自己


def test_cites_on_a_gate_event_takes_its_withdrawal(world):
    """撤回也以 supersedes_event_id 指向原事件，所以对门事件按 cites 取，取到它的撤回（取代链，P8）。"""
    ceo, ev = world.w.clients["ceo"], world.ev
    chain = _all(ceo, cites=f"event:{ev['confirmed']}")
    assert _ids(chain) == [ev["confirmed"], ev["withdrawn"]]
    gate, withdrawal = chain
    assert (gate["kind"], gate["class"], gate["outcome"], gate["withdrawn_by"]) == (
        "confirm", "gate", "accepted", [ev["withdrawn"]])
    assert (withdrawal["outcome"], withdrawal["supersedes_event_id"]) == ("withdrawn", ev["confirmed"])
    assert chain == [item for item in _events(ceo, world.made["goal"]) if item["event_id"] in _ids(chain)]


# ------------------------------------------------------------------ 分页
def test_pages_follow_the_order_and_add_up_to_the_whole(world):
    ceo, dri = world.w.clients["ceo"], world.w.clients["dri"]
    whole = _page(ceo, limit=100)  # 建四个对象、委托、代记、一道门与它的撤回，加八条外部事件
    assert whole["next_cursor"] is None and len(whole["items"]) == 16
    assert [_order(item) for item in whole["items"]] == sorted(_order(item) for item in whole["items"])
    assert _all(ceo, limit=1) == _all(ceo, limit=3) == whole["items"]
    first = _page(ceo, limit=2, category="meeting")
    assert _ids(first["items"]) == [world.ev["E2"], world.ev["M"]] and first["next_cursor"]
    assert _ids(_page(ceo, limit=2, category="meeting", cursor=first["next_cursor"])["items"]) == [world.ev["S1"]]
    for client, query in ((ceo, {"category": "review"}), (ceo, {}), (dri, {"category": "meeting"})):
        refused = _get(client, limit=2, cursor=first["next_cursor"], **query)  # 换了筛选、换了调用者的游标不认
        assert refused.status_code == 422 and refused.json()["error"]["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize("query", [{"since": "2026-10-20T00:00:00Z"}, {"object_id": "x"}, {"kind": "event.recorded"},
                                   {"category": "decision"}, {"occurred_from": "2026-10-20T08:00:00"}])
def test_unknown_parameters_and_malformed_values_are_refused(world, query):
    response = _get(world.w.clients["ceo"], **query)
    assert response.status_code == 422 and response.json()["error"]["code"] == "INVALID_REQUEST"


# ------------------------------------------------------------------ 读权限
def test_a_caller_without_a_current_assignment_in_the_scope_is_refused(world):
    response = _get(world.w.clients["leaver"])
    assert response.status_code == 403 and response.json()["error"]["code"] == "FORBIDDEN"
    assert _get(world.w.clients["agent"]).status_code == 200  # 有指派的 Agent 照常能读


def test_another_scope_s_events_are_out_of_sight(world):
    ceo, ceo_b, ev, made = world.w.clients["ceo"], world.w_b.clients["ceo"], world.ev, world.made
    assert ev["B"] not in _ids(_all(ceo, limit=100)) and ev["B"] not in _ids(_all(ceo, q="灯塔"))
    in_b = _all(ceo_b, limit=100)
    assert ev["B"] in _ids(in_b) and not {ev[key] for key in ("M", "E1", "revised")} & set(_ids(in_b))
    assert _ids(_all(ceo_b, q="灯塔")) == [ev["B"]]
    for client, query in ((ceo, {"subject": made["company_b"]}), (ceo, {"cites": ev["B"]}),
                          (ceo_b, {"subject": made["strategy"]}), (ceo_b, {"cites": ev["M"]})):
        response = _get(client, **query)
        assert response.status_code == 404 and response.json()["error"]["code"] == "NOT_FOUND", query


# ------------------------------------------------------------------ MCP 与命令行
def test_the_0_3_mcp_finds_events_through_the_real_api_with_limit_sent_as_a_string(world, tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    ev, ceo = world.ev, world.w.clients["ceo"]
    params = StdioServerParameters(command=sys.executable, args=["-m", "tkos_world_mcp.cli"], cwd=str(ROOT), env={
        "PYTHONPATH": str(ROOT / "src"), "TKOS_WORLD_API_URL": world.url, "TKOS_WORLD_AGENT_TOKEN": world.tokens["agent"],
        "TKOS_WORLD_MCP_LOG_DIR": str(tmp_path), "TKOS_WORLD_CONTRACT_VERSION": V03})

    async def session_run():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            names = {tool.name for tool in (await session.list_tools()).tools}
            results = [await session.call_tool("world_find_events", arguments) for arguments in (
                {"cites": ev["M"], "limit": "2"}, {"q": "灯塔", "category": "meeting"},
                {"subject": world.made["unit"], "limit": 100})]
            return names, results

    names, results = anyio.run(session_run)
    assert "world_find_events" in names and not any(result.is_error for result in results)
    first, meeting, unit = [json.loads(result.content[0].text) for result in results]
    # 游标绑定调用者（这里是 Agent），比条目；同一事件对谁读都是同一个样子。
    assert first["items"] == _page(ceo, cites=ev["M"], limit=2)["items"] and first["next_cursor"]
    assert _ids(first["items"]) == [ev["M"], ev["S1"]]
    assert meeting == _page(ceo, q="灯塔", category="meeting")
    assert unit["items"] == _events(ceo, world.made["unit"]) and unit["next_cursor"] is None
    line = json.loads(next(tmp_path.iterdir()).read_text().splitlines()[0])
    assert line["coerced"] == ["limit"] and line["arguments"]["limit"] == 2
    assert world.tokens["agent"] not in next(tmp_path.iterdir()).read_text()


def test_the_cli_finds_events_through_the_real_api(world, monkeypatch, capsys):
    from tkos_world_cli.cli import main

    ev, ceo = world.ev, world.w.clients["ceo"]
    monkeypatch.setenv("TKOS_WORLD_API_URL", world.url)
    monkeypatch.setenv("TKOS_WORLD_TOKEN", world.tokens["agent"])
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", "auto")
    assert main(["find-events", "--cites", ev["M"], "--limit", "2"]) == 0
    printed = json.loads(capsys.readouterr().out)  # 游标绑定调用者，这里比条目
    assert printed["items"] == _page(ceo, cites=ev["M"], limit=2)["items"] and printed["next_cursor"]
    assert main(["find-events", "--q", "灯塔", "--occurred-from", world.at["M"]]) == 0
    assert _ids(json.loads(capsys.readouterr().out)["items"]) == [ev["M"]]
    with pytest.raises(SystemExit) as exit_:  # 取事件的 --since 不是检索的选项：用法错误，不发请求
        main(["find-events", "--since", "2026-10-20T00:00:00Z"])
    assert exit_.value.code == 2
    capsys.readouterr()
    assert main(["find-events", "--category", "decision"]) == 1  # 服务端按登记拒绝，原样打出
    refused = capsys.readouterr()
    assert json.loads(refused.out)["error"]["code"] == "INVALID_REQUEST" and "HTTP 422" in refused.err
