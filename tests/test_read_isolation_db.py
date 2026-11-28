"""读隔离第一步接到直接读面（ADR-0029，#163）：泄漏矩阵、shadow 与没有读策略一字不差、shadow 记下的等于 enforce 拦下的、
撤权栅栏，在隔离库上测。

世界见 tests/read_isolation_fixture.py：两个单元加公司域，每个块、事件、快照、问题与候选里埋一个金丝雀。同一批请求
（每个主体 × 每个直接读路由，``COVERED``）跑三遍：没有读策略、装 shadow、装 enforce；MCP 的读工具在进程内经同一个 HTTP
面再走一遍。期望照 ADR-0029 的规则表手写（``LEVELS``），事件的主体、正式内容指针与回执涉及的对象另开控制面事务读，
不从被测函数推。

装策略、发授权、撤指派走控制面（迁移所有者），标 owner。
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

import pytest

from memory_service_runtime import observability
from memory_service_runtime.governed import control
from memory_service_runtime.governed.world_read_policy import POLICY_SCHEMA
from tests.read_isolation_fixture import seeded

pytestmark = [pytest.mark.db, pytest.mark.owner]

PRINCIPALS = ("ceo", "svc", "a_ic", "a_dri", "b_ic", "b_dri", "assignee", "designee", "mover")
SNAPSHOTS = frozenset({"company.review", "company.review_draft", "ua.snapshot", "ub.snapshot"})
COMPANY = frozenset({"company", "strategy", "company.ltg", "company.ltg_draft"})  # 公司域里不是快照的对象


def _unit(u: str) -> frozenset[str]:
    return frozenset(f"{u}.{part}" for part in ("unit", "ltg", "pg", "mission", "task", "activity", "snapshot"))


# 每个主体能 full 读、只能读到 formal 的对象（fixture 的键），照 ADR-0029 的规则表写：
# R1 本域成员 full；R2 公司域不是快照的对象 formal；R3 已确认的公司复盘对 CEO、DOMAIN_DRI full；R4a 问题当前的承接人
# 对主受影响对象 full；R4b Strategy 本轮被指定的人对它 full；R5 svc 持 scope 级 full 授权。
def _levels(made: dict[str, str]) -> dict[str, tuple[frozenset[str], frozenset[str]]]:
    everything = frozenset(made)
    return {
        "ceo": (everything, frozenset()),  # 三个域都持 CEO
        "svc": (everything, frozenset()),  # scope 级 full 授权
        "a_ic": (_unit("ua"), COMPANY),
        "a_dri": (_unit("ua") | {"company.review"}, COMPANY),
        "b_ic": (_unit("ub"), COMPANY),
        "b_dri": (_unit("ub") | {"company.review"}, COMPANY),
        "assignee": (_unit("ub") | {"ua.mission"}, COMPANY),
        "designee": (_unit("ub") | {"strategy"}, COMPANY - {"strategy"}),
        "mover": (_unit("ua") | _unit("ub"), COMPANY),
    }


# 快照内容还会内联在主体的读投影里：最新状态快照（records.latest_state）与最近的已确认复盘（records.confirmed_review）。
INLINE = {"ua.snapshot": ("ua.mission",), "ub.snapshot": ("ub.mission",), "company.review_draft": ("company",),
          "company.review": ("company",)}
# 本模块覆盖的直接读路由；路由归类（tests/test_read_isolation_routes.py）拿它核对。
COVERED = frozenset({
    ("GET", "/v1/world/objects"), ("GET", "/v1/world/objects/{object_id}"),
    ("GET", "/v1/world/objects/{object_id}/state"), ("GET", "/v1/world/objects/{object_id}/events"),
    ("GET", "/v1/world/objects/{object_id}/children"), ("GET", "/v1/world/events"),
    ("GET", "/v1/world/gates/pending"), ("GET", "/v1/action-receipts/{receipt_id}"),
    ("GET", "/v1/task-writeback/tasks/{task_id}"),
})
OBJECT_ROUTES = {"object": "", "state": "/state", "events": "/events", "children": "/children"}
# 事件检索的 cites 只取带金丝雀的事件与几条门事件，免得请求数随事件数翻倍。
CITED = ("company.meeting", "ua.task.meeting", "ub.task.meeting", "cross_unit", "ub.task.cites", "strategy.round2",
         "ua.issue.owned", "company.review.confirm")
# Task 回写的取 Task 带着按当前时刻算的新鲜度与质量（observed_at），三遍之间比的是其余部分。
VOLATILE = {"task": ("freshness", "quality")}


@dataclass
class Answer:
    status: int
    text: str
    logs: list[dict] = field(default_factory=list)

    @property
    def body(self):
        return json.loads(self.text)


def _moment(**delta) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat(timespec="seconds")


def _cmd(handler, **kwargs) -> dict:
    with control._connect() as conn:
        return handler(conn, SimpleNamespace(**{"actor": "test operator", "reason": "读隔离测试（合成数据）", **kwargs}))


def _install(world, tmp_path_factory, mode: str, **content) -> None:
    path = tmp_path_factory.mktemp("read-policy") / "policy.json"
    path.write_text(json.dumps({"schema_version": POLICY_SCHEMA, "mode": mode, **content}), encoding="utf-8")
    _cmd(control.install_read_policy, scope_id=world.scope, content_json=str(path))


def _grant(world, principal: str, level: str, **target) -> str:
    return str(_cmd(control.grant_read, scope_id=world.scope, principal_id=world.pid[principal], level=level,
                    read_as=False, valid_until=_moment(days=1), scope_wide=not target, domain_id=target.get("domain"),
                    object_id=target.get("object"))["grant_id"])


def _facts(world) -> SimpleNamespace:
    """另开控制面事务读回的事实：事件的主体与正文，对象的正式内容指针，回执的记录者与涉及的对象。"""
    with control._connect() as conn:
        control._begin(conn, world.scope)
        subjects: dict[str, set[str]] = defaultdict(set)
        for row in conn.execute("SELECT event_id::text AS event_id, object_id FROM gov_world_event_subjects"
                                " WHERE scope_id=%s", (world.scope,)).fetchall():
            subjects[row["event_id"]].add(row["object_id"])
        texts = {row["event_id"]: row["text"] for row in conn.execute(
            "SELECT event_id::text AS event_id, content->>'text' AS text FROM gov_world_events WHERE scope_id=%s",
            (world.scope,)).fetchall()}
        formal_now = {str(row["object_id"]) for row in conn.execute(
            "SELECT object_id FROM gov_objects WHERE scope_id=%s AND effective_revision_id IS NOT NULL"
            " AND effective_revision_id=latest_revision_id", (world.scope,)).fetchall()}
        receipts = {}
        for row in conn.execute("SELECT receipt_id::text AS receipt_id, principal_id::text AS principal_id,"
                                " object_versions, result, target_object_id::text AS target FROM gov_action_receipts"
                                " WHERE scope_id=%s", (world.scope,)).fetchall():
            ids = {str(item["object_id"]) for item in row["object_versions"]}
            ids.update(str(item["object_id"]) for item in row["result"].get("subject_refs", []))
            if row["target"]:
                ids.add(row["target"])
            receipts[row["receipt_id"]] = (row["principal_id"], ids)
    return SimpleNamespace(subjects=subjects, texts=texts, formal_now=formal_now, receipts=receipts)


@dataclass
class Expect:
    """一个主体在 enforce 下该看到什么（照 LEVELS 与事实算）。"""
    full: frozenset[str]  # 键
    formal: frozenset[str]
    full_ids: frozenset[str]
    events: frozenset[str]  # 可见事件 id
    canaries: frozenset[str]

    def object_status(self, key: str, route: str) -> int:
        if key in self.full or (route == "object" and key in self.formal and key not in SNAPSHOTS):
            return 200
        return 404

    def listed(self, made: dict[str, str]) -> set[str]:
        return {made[key] for key in made if key in self.full or (key in self.formal and key not in SNAPSHOTS)}


def _expect(world, facts, principal: str) -> Expect:
    full, formal = _levels(world.made)[principal]
    full_ids = frozenset(world.made[key] for key in full)
    events = frozenset(event_id for event_id, objects in facts.subjects.items() if objects & full_ids)
    allowed = set()
    for record in world.canaries:
        kind, key = record["kind"], record["object"]
        if kind == "event":
            seen = world.events[record["event"]] in events
        elif kind == "block":
            seen = key in full
        elif kind == "formal_block":
            seen = key in full or (key in formal and world.made[key] in facts.formal_now)
        elif kind in ("snapshot_block", "issue"):
            seen = key in full or any(subject in full for subject in INLINE.get(key, ()))
        else:  # candidate：Strategy 本轮的候选，在 business.round 与开轮的门事件里
            seen = "strategy" in full
        if seen:
            allowed.add(record["canary"])
    return Expect(frozenset(full), frozenset(formal), full_ids, events, frozenset(allowed))


def _requests(world, principal: str) -> list[tuple[tuple, str, bool]]:
    """(标签, 路径, 是否翻页) 一批：每个对象四个读，列对象（含按单元筛），事件检索（全部、按子串、按对象、按引用），
    每张回执，等我记的门（本人或替 CEO 看），两个 Task 的回写取 Task。"""
    made, found = world.made, []
    for key, oid in made.items():
        for route, suffix in OBJECT_ROUTES.items():
            found.append(((route, key), f"/v1/world/objects/{oid}{suffix}", False))
    found.append((("list",), "/v1/world/objects?limit=7", True))
    for unit in ("ua.unit", "ub.unit"):
        found.append((("list.unit", unit), f"/v1/world/objects?limit=7&unit_id={made[unit]}", True))
    found.append((("search",), "/v1/world/events?limit=25", True))
    found.append((("search.q",), "/v1/world/events?limit=25&q=CANARY-", True))
    for key, oid in made.items():
        found.append((("search.subject", key), f"/v1/world/events?limit=25&subject={oid}", True))
    for key in CITED:
        found.append((("search.cites", key), f"/v1/world/events?limit=25&cites={world.events[key]}", True))
    for key, receipt in world.receipts.items():
        found.append((("receipt", key), f"/v1/action-receipts/{receipt}", False))
    if principal != "svc":
        found.append((("gates", "self"), "/v1/world/gates/pending", False))
    found.append((("gates", "ceo"), f"/v1/world/gates/pending?principal={world.pid['ceo']}", False))
    for task in ("ua.task", "ub.task"):
        found.append((("task", task), f"/v1/task-writeback/tasks/{made[task]}", False))
    return found


def _run(world, logs: list[dict]) -> dict[str, dict[tuple, list[Answer]]]:
    """每个主体跑一遍 _requests；翻页的跟着 next_cursor 读完。每个答复带上它那次请求记下的读策略运行日志。"""
    def get(client, path) -> Answer:
        start = len(logs)
        response = client.get(path)
        return Answer(response.status_code, response.text, logs[start:])

    out = {}
    for principal in PRINCIPALS:
        client, answers = world.w.clients[principal], {}
        for label, path, paged in _requests(world, principal):
            pages = [get(client, path)]
            while paged and pages[-1].status == 200 and pages[-1].body["next_cursor"]:
                pages.append(get(client, f"{path}&cursor={quote(pages[-1].body['next_cursor'])}"))
            answers[label] = pages
        out[principal] = answers
    return out


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    with seeded(tmp_path_factory) as seeded_world:
        _grant(seeded_world, "svc", "full")  # 服务主体的 scope 级授权：没有读策略时不起作用
        seeded_world.facts = _facts(seeded_world)
        yield seeded_world


@pytest.fixture(scope="module")
def runs(world, tmp_path_factory):
    """同一批请求跑三遍：没有读策略、shadow、enforce（跑完停在 enforce）；运行日志只收 governed_read_policy。"""
    logs: list[dict] = []
    original = observability.log

    def capture(event: str, **fields) -> None:
        if event == "governed_read_policy":
            logs.append(fields)
        original(event, **fields)

    patch = pytest.MonkeyPatch()
    patch.setattr(observability, "log", capture)
    try:
        none = _run(world, logs)
        none_logs = list(logs)
        _install(world, tmp_path_factory, "shadow")
        shadow = _run(world, logs)
        _install(world, tmp_path_factory, "enforce")
        enforce = _run(world, logs)
    finally:
        patch.undo()
    return SimpleNamespace(none=none, shadow=shadow, enforce=enforce, none_logs=none_logs)


def _canaries(world, text: str) -> set[str]:
    return {record["canary"] for record in world.canaries if record["canary"] in text}


def _ids(pages: list[Answer], key: str = "items", field_name: str = "object_id") -> list[str]:
    return [item[field_name] for page in pages if page.status == 200 for item in page.body[key]]


def _comparable(label: tuple, answer: Answer):
    body = answer.body
    for key in VOLATILE.get(label[0], ()):
        body.pop(key, None)
    return answer.status, body


# ------------------------------------------------------------------ 夹具与没有读策略
def test_without_a_policy_every_principal_reads_every_canary_and_nothing_is_logged(world, runs):
    kinds = {record["kind"] for record in world.canaries}
    assert kinds == {"formal_block", "block", "event", "snapshot_block", "issue", "candidate"}
    everything = {record["canary"] for record in world.canaries}
    for principal in PRINCIPALS:
        seen = set().union(*(_canaries(world, page.text) for pages in runs.none[principal].values() for page in pages))
        assert seen == everything, principal
        # 0.3 契约第 15.1 节：scope 内有生效指派即可读全部，每个对象的四个读都是 200。
        assert {label for label, pages in runs.none[principal].items()
                if label[0] in OBJECT_ROUTES and pages[0].status != 200} == set(), principal
    assert runs.none_logs == []
    mission_b = runs.none["ceo"][("object", "ub.mission")][0].body
    assert [(item["field"], item["source"]["object_id"]) for item in mission_b["business"]["referenced_by"]] == [
        ("depends_on", world.made["ua.mission"])]
    cited = next(event for event in runs.none["ceo"][("events", "ua.task")][0].body["events"]
                 if event["event_id"] == world.events["ua.task.meeting"])
    assert [item["event_id"] for item in cited["cited_by"]] == [world.events["ub.task.cites"]]
    # 夹具播成了期望里假定的样子：单元甲的问题由 assignee 承接着，Strategy 生效后开着第二轮、指定了 designee。
    issue, = runs.none["ceo"][("object", "ua.mission")][0].body["records"]["open_issues"]
    assert (issue["lifecycle"]["status"], issue["route_target"]["principal_id"], issue["owner"]["principal_id"]) == (
        "owned", world.pid["assignee"], world.pid["assignee"])
    strategy = runs.none["ceo"][("object", "strategy")][0].body
    assert strategy["records"]["lifecycle"]["status"] == "effective"
    assert strategy["business"]["round"]["designated"] == [world.pid["designee"]]
    assert strategy["business"]["round"]["opened_by_event_id"] == world.events["strategy.round2"]


def test_shadow_answers_every_read_byte_for_byte_as_without_a_policy(runs):
    for principal in PRINCIPALS:
        for label, pages in runs.none[principal].items():
            shadowed = runs.shadow[principal][label]
            assert [_comparable(label, page) for page in shadowed] == [_comparable(label, page) for page in pages], (
                principal, label)


# ------------------------------------------------------------------ enforce：泄漏矩阵
def test_enforce_shows_each_principal_exactly_the_canaries_its_level_allows(world, runs):
    leaks, missing = [], {}
    for principal in PRINCIPALS:
        expect = _expect(world, world.facts, principal)
        seen = set()
        for label, pages in runs.enforce[principal].items():
            for page in pages:
                found = _canaries(world, page.text)
                leaks.extend((principal, label, canary) for canary in found - expect.canaries)
                seen |= found
        if expect.canaries - seen:
            missing[principal] = sorted(expect.canaries - seen)
    assert leaks == []
    assert missing == {}


def test_enforce_answers_each_object_read_per_its_level_and_a_denial_is_a_plain_not_found(world, runs):
    not_found = world.w.clients["a_ic"].get(f"/v1/world/objects/{uuid4()}")
    assert not_found.status_code == 404
    for principal in PRINCIPALS:
        expect = _expect(world, world.facts, principal)
        for key in world.made:
            for route in OBJECT_ROUTES:
                answer = runs.enforce[principal][(route, key)][0]
                assert answer.status == expect.object_status(key, route), (principal, route, key, answer.text)
                if answer.status == 404:
                    assert answer.text == not_found.text, (principal, route, key)
        for task in ("ua.task", "ub.task"):
            assert runs.enforce[principal][("task", task)][0].status == (200 if task in expect.full else 404)


def test_enforce_lists_only_full_and_formal_objects_and_snapshots_only_in_full(world, runs):
    for principal in PRINCIPALS:
        expect = _expect(world, world.facts, principal)
        listed = _ids(runs.enforce[principal][("list",)])
        assert sorted(listed) == sorted(expect.listed(world.made)), principal
        assert len(listed) == len(set(listed))  # 翻页不重不漏
        for unit, domain in (("ua.unit", "ua"), ("ub.unit", "ub")):
            pages = runs.enforce[principal][("list.unit", unit)]
            if unit in expect.full or unit in expect.formal:
                assert sorted(_ids(pages)) == sorted(oid for key, oid in world.made.items()
                                                     if key.startswith(f"{domain}.") and oid in listed), principal
            else:  # 看不见的单元同不存在的单元
                assert [page.status for page in pages] == [404], principal


def test_enforce_event_search_lists_only_events_with_a_full_subject(world, runs):
    for principal in PRINCIPALS:
        expect = _expect(world, world.facts, principal)
        everything = set(_ids(runs.none[principal][("search",)], field_name="event_id"))
        assert set(_ids(runs.enforce[principal][("search",)], field_name="event_id")) == everything & expect.events
        matched = {event_id for event_id in everything if "CANARY-" in (world.facts.texts.get(event_id) or "")}
        assert set(_ids(runs.enforce[principal][("search.q",)], field_name="event_id")) == matched & expect.events
        for key, oid in world.made.items():
            pages = runs.enforce[principal][("search.subject", key)]
            assert pages[0].status == (200 if key in expect.full else 404), (principal, key)
        for key in CITED:
            pages = runs.enforce[principal][("search.cites", key)]
            assert pages[0].status == (200 if world.events[key] in expect.events else 404), (principal, key)
            assert not {item for page in pages if page.status == 200 for item in page.body} - {"items", "next_cursor"}


def test_enforce_reads_own_receipts_and_others_only_with_full_on_every_object(world, runs):
    for principal in PRINCIPALS:
        expect = _expect(world, world.facts, principal)
        for key, receipt in world.receipts.items():
            owner, objects = world.facts.receipts[receipt]
            readable = owner == world.pid[principal] or objects <= expect.full_ids
            assert runs.enforce[principal][("receipt", key)][0].status == (200 if readable else 404), (principal, key)


def test_enforce_drops_gates_on_objects_the_caller_cannot_read_in_full_and_counts_them(world, runs):
    for principal in PRINCIPALS:
        expect = _expect(world, world.facts, principal)
        for label in [label for label in runs.enforce[principal] if label[0] == "gates"]:
            before, after = runs.none[principal][label][0].body, runs.enforce[principal][label][0].body
            ids = [item["object"]["object_id"] for item in [*before["gates"], *before["optional"]]]
            kept = [oid for oid in ids if oid in expect.full_ids]
            assert [item["object"]["object_id"] for item in [*after["gates"], *after["optional"]]] == kept
            dropped = len(ids) - len(kept)
            assert after["withheld"] == ([{"kind": "gates", "count": dropped, "reason": "not_visible"}]
                                         if dropped else []), (principal, label)


def test_enforce_formal_view_gives_the_formal_definition_blocks_and_marks_a_draft(world, runs):
    def view(key):
        return runs.enforce["a_ic"][("object", key)][0].body

    confirmed, draft, strategy = view("company.ltg"), view("company.ltg_draft"), view("strategy")
    assert (confirmed["business"]["access"], [block["id"] for block in confirmed["business"]["blocks"]]) == (
        "formal", ["alignment", "target"])
    assert confirmed["business"]["withheld"] == []
    assert (draft["business"]["blocks"], draft["business"]["withheld"]) == (
        [], [{"kind": "blocks", "count": 2, "reason": "not_formal_yet"}])
    assert strategy["business"]["round"] is None and len(strategy["business"]["blocks"]) == 3
    company = view("company")
    assert company["records"]["latest_state"] is None and company["records"]["confirmed_review"] is None
    assert company["identity"]["delegations"] == [] and company["records"]["open_issues"] == []
    # full 的对象另带 access=full；Mission A 的依赖对端（单元乙）按 R4c 是 stub，钉定引用照列。
    mission = runs.enforce["a_ic"][("object", "ua.mission")][0].body["business"]
    assert (mission["access"], mission["withheld"]) == ("full", [])
    depends = next(item for item in mission["relations"] if item["field"] == "depends_on")["value"]
    assert [pin["object_id"] for pin in depends] == [world.made["ub.mission"]]
    # 承接人凭 R4a 读 Mission A：投影项（单元甲的 Task）他看不见，只计条数。
    held = runs.enforce["assignee"][("object", "ua.mission")][0].body["business"]
    assert held["projection"]["items"] == [] and held["withheld"] == [
        {"kind": "projection", "count": 1, "reason": "not_visible"}]


def test_a_formal_domain_grant_gives_formal_views_and_still_no_snapshots_or_events(world, runs):
    # R5 按域给 formal：单元甲不是快照的对象都是 formal 视图；快照、事件、状态、子对象仍要 full。
    grant = _grant(world, "b_ic", "formal", domain=world.domain["ua"])
    client, made = world.w.clients["b_ic"], world.made
    try:
        mission = client.get(f"/v1/world/objects/{made['ua.mission']}").json()["business"]
        assert (mission["access"], [block["id"] for block in mission["blocks"]]) == ("formal", ["definition"])
        assert mission["withheld"] == [{"kind": "blocks", "count": 2, "reason": "formal_only"}]
        task = client.get(f"/v1/world/objects/{made['ua.task']}").json()["business"]  # 无门类型：定义类块都给
        assert [block["id"] for block in task["blocks"]] == ["definition", "task_plan"]
        for path in (made["ua.snapshot"], f"{made['ua.mission']}/events", f"{made['ua.mission']}/state",
                     f"{made['ua.mission']}/children"):
            assert client.get(f"/v1/world/objects/{path}").status_code == 404, path
        listed = {item["object_id"] for item in client.get("/v1/world/objects?limit=100").json()["items"]}
        assert {made[key] for key in _unit("ua") - {"ua.snapshot"}} <= listed and made["ua.snapshot"] not in listed
    finally:
        _cmd(control.revoke_read, scope_id=world.scope, grant_id=grant)


def test_enforce_cited_by_keeps_only_citing_events_the_caller_can_see(world, runs):
    def cited_by(principal):
        events = runs.enforce[principal][("events", "ua.task")][0].body["events"]
        return [item["event_id"] for event in events if event["event_id"] == world.events["ua.task.meeting"]
                for item in event["cited_by"]]
    assert cited_by("a_ic") == []  # 引用它的那条只挂在 Task B 上
    assert cited_by("mover") == [world.events["ub.task.cites"]]


# ------------------------------------------------------------------ shadow 记下的等于 enforce 拦下的
def test_what_shadow_logs_as_denied_hidden_or_downgraded_is_what_enforce_does(world, runs):
    for principal in PRINCIPALS:
        for label, pages in runs.none[principal].items():
            shadowed, enforced = runs.shadow[principal][label], runs.enforce[principal][label]
            logged = [entry for page in shadowed for entry in page.logs]
            assert all(entry["mode"] == "shadow" and entry["principal_id"] == world.pid[principal] for entry in logged)
            denied = {item for entry in logged for item in entry["denied"]}
            would_404 = pages[0].status == 200 and enforced[0].status == 404
            assert bool(denied) == would_404, (principal, label, denied, enforced[0].status)
            if would_404:
                continue
            hidden = defaultdict(set)
            for entry in logged:
                for kind, ids in entry["hidden"].items():
                    hidden[kind].update(ids)
            if label[0] in ("list", "list.unit"):
                assert hidden["objects"] == set(_ids(pages)) - set(_ids(enforced)), (principal, label)
            elif label[0].startswith("search"):
                assert hidden["events"] == set(_ids(pages, field_name="event_id")) - set(
                    _ids(enforced, field_name="event_id")), (principal, label)
            elif label[0] == "children":
                assert hidden["children"] == set(_ids(pages, "children")) - set(_ids(enforced, "children"))
            elif label[0] == "gates":
                def gate_ids(answer):
                    return {item["object"]["object_id"] for item in [*answer.body["gates"], *answer.body["optional"]]}
                assert hidden["gates"] == gate_ids(pages[0]) - gate_ids(enforced[0]), (principal, label)
            downgraded = {item for entry in logged for item in entry["downgraded"]}
            formal = {page.body["object_id"] for page in enforced
                      if label[0] == "object" and page.body.get("business", {}).get("access") == "formal"}
            assert downgraded == formal, (principal, label)
            # enforce 记的同一行：mode 换成 enforce，拒绝与降级照记（列表、检索在 SQL 里筛掉的不在其中）。
            for entry in [entry for page in enforced for entry in page.logs]:
                assert entry["mode"] == "enforce" and set(entry["downgraded"]) == formal


# ------------------------------------------------------------------ MCP 读工具：经同一个 HTTP 面，不另判
def test_every_mcp_read_tool_on_a_covered_route_forwards_the_enforced_answer(world, runs, tmp_path):
    pytest.importorskip("mcp")
    import anyio
    import httpx
    from memory_service_app.main import app
    from tests.test_read_isolation_routes import mcp_reads
    from tkos_world_mcp.server import Face, RunLog, WorldTools

    tools = {name: entry for name, entry in mcp_reads().items() if (entry[0], entry[1]) in COVERED}
    assert set(tools) >= {"world_get_object", "world_get_state", "world_get_events", "world_list_objects",
                          "world_find_events", "world_pending_gates", "world_get_action_receipt", "world_app_get_task"}

    def arguments(principal: str, template: str) -> list[tuple[dict, tuple]]:
        if "{object_id}" in template:
            route = next(route for route, suffix in OBJECT_ROUTES.items() if template.endswith(f"{{object_id}}{suffix}")
                         and (suffix or template.endswith("{object_id}")))
            return [({"object_id": oid}, (route, key)) for key, oid in world.made.items()]
        if "{receipt_id}" in template:
            return [({"receipt_id": receipt}, ("receipt", key)) for key, receipt in world.receipts.items()]
        if "{task_id}" in template:
            return [({"task_id": world.made[key]}, ("task", key)) for key in ("ua.task", "ub.task")]
        if template.endswith("/gates/pending"):
            return [({"principal": world.pid["ceo"]}, ("gates", "ceo"))]
        if template == "/v1/world/objects":
            return [({"limit": 7}, ("list",))]
        return [({"limit": 25}, ("search",))]

    async def call_all():
        leaks, mismatched = [], []
        for principal in PRINCIPALS:
            expect = _expect(world, world.facts, principal)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://world.test",
                                         headers={"Authorization": f"Bearer {world.tokens[principal]}"}) as http:
                face = Face("tkos.world/0.3", {}, tools, None, None, "")
                worker = WorldTools(http, RunLog(tmp_path, face), face)
                for name, (_, template, _) in tools.items():
                    for args, label in arguments(principal, template):
                        response = await worker.read(name, args)
                        leaks.extend((principal, name, canary) for canary in _canaries(world, response.text)
                                     - expect.canaries)
                        first = runs.enforce[principal][label][0]
                        if (response.status_code, response.text) != (first.status, first.text) and label[0] != "task":
                            mismatched.append((principal, name, label))
        return leaks, mismatched

    leaks, mismatched = anyio.run(call_all)
    assert leaks == [] and mismatched == []


# ------------------------------------------------------------------ 撤权栅栏与回退
def test_revoking_a_grant_or_an_assignment_makes_the_next_read_a_not_found(world, runs, tmp_path_factory):
    mission = world.made["ua.mission"]

    def status(principal: str) -> int:
        return world.w.clients[principal].get(f"/v1/world/objects/{mission}/events").status_code

    assert status("b_ic") == 404
    grant = _grant(world, "b_ic", "full", object=mission)
    assert status("b_ic") == 200
    _cmd(control.revoke_read, scope_id=world.scope, grant_id=grant)
    assert status("b_ic") == 404

    assert status("mover") == 200
    scope, person = world.scope, world.pid["mover"]
    with control._connect() as conn:  # 撤指派：只撤单元甲那一条，mover 仍在单元乙，所以是 404 而不是 403
        control._begin(conn, scope)
        control._require_scope(conn, scope, lock=True)
        rows = conn.execute("SELECT assignment_id, valid_to FROM gov_role_assignments WHERE scope_id=%s"
                            " AND principal_id=%s AND domain_id=%s AND active",
                            (scope, person, world.domain["ua"])).fetchall()
        conn.execute("UPDATE gov_role_assignments SET valid_to=clock_timestamp()-interval '1 second'"
                     " WHERE scope_id=%s AND assignment_id = ANY(%s)", (scope, [row["assignment_id"] for row in rows]))
        control._advance_epoch(conn, scope)
    try:
        assert status("mover") == 404
        assert world.w.clients["mover"].get(f"/v1/world/objects/{world.made['ub.mission']}/events").status_code == 200
    finally:
        with control._connect() as conn:
            control._begin(conn, scope)
            control._require_scope(conn, scope, lock=True)
            for row in rows:
                conn.execute("UPDATE gov_role_assignments SET valid_to=%s WHERE scope_id=%s AND assignment_id=%s",
                             (row["valid_to"], scope, row["assignment_id"]))
            control._advance_epoch(conn, scope)
    assert status("mover") == 200


def test_cross_unit_reference_none_counts_the_counterpart_instead_of_listing_it(world, runs, tmp_path_factory):
    _install(world, tmp_path_factory, "enforce", cross_unit_reference={"level": "none", "show_title": True})
    try:
        mission = world.w.clients["a_ic"].get(f"/v1/world/objects/{world.made['ua.mission']}").json()["business"]
        assert next(item for item in mission["relations"] if item["field"] == "depends_on")["value"] == []
        assert mission["withheld"] == [{"kind": "relations", "count": 1, "reason": "not_visible"}]
        target = world.w.clients["b_ic"].get(f"/v1/world/objects/{world.made['ub.mission']}").json()["business"]
        assert target["referenced_by"] == []
        assert target["withheld"] == [{"kind": "referenced_by", "count": 1, "reason": "not_visible"}]
    finally:
        _install(world, tmp_path_factory, "enforce")


def test_rolling_back_to_shadow_restores_every_answer(world, runs, tmp_path_factory):
    _install(world, tmp_path_factory, "shadow")
    try:
        for principal in ("a_ic", "assignee", "designee"):
            client = world.w.clients[principal]
            for key, oid in world.made.items():
                for route, suffix in OBJECT_ROUTES.items():
                    response = client.get(f"/v1/world/objects/{oid}{suffix}")
                    first = runs.none[principal][(route, key)][0]
                    assert (response.status_code, response.text) == (first.status, first.text), (principal, route, key)
    finally:
        _install(world, tmp_path_factory, "enforce")
