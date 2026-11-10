"""名册（锁版契约之外的读，ADR-0012）不连库的部分：指派状态与主体处境的判定、Selection 的取片规则、排序、读回的形状与
摘要的口径，以及路由挂在假事务上的参数检查（不认识的、重复的参数在进事务之前 422）。Roster 是值，用例里直接构造；连库与
经真 API 的在 test_world_roster_db.py。
"""
from __future__ import annotations

import ast
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from memory_service_runtime.governed import world_roster
from memory_service_runtime.governed.world_roster import Activation, Assignment, Domain, Principal, Roster, Selection

AS_OF = datetime(2026, 11, 10, 2, 0, tzinfo=timezone.utc)
TICK = timedelta(microseconds=1)
DAY = timedelta(days=1)


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


SCOPE, COMPANY_ID = uid(0), uid(9)
EO, COMPANY, FRESH = uid(1), uid(2), uid(3)
AGENT, CEO, DRI, GONE, LEAVER = uid(11), uid(12), uid(13), uid(14), uid(15)
POLICY = Activation(1, "tkos.world/0.3", AS_OF - 30 * DAY, "a" * 64, 35)


def domain(domain_id: str, name: str, activation: Activation | None = POLICY) -> Domain:
    return Domain(domain_id, name, AS_OF - 40 * DAY, activation)


def principal(principal_id: str, name: str, *, kind: str = "human", active: bool = True) -> Principal:
    return Principal(principal_id, kind, name, active, AS_OF - 40 * DAY)


def grant(n: int, principal_id: str, domain_id: str, role: str, *, active: bool = True,
          valid_from: datetime = AS_OF - DAY, valid_to: datetime | None = None) -> Assignment:
    return Assignment(uid(n), principal_id, domain_id, role, active, valid_from, valid_to)


def roster(domains, principals, assignments, as_of: datetime = AS_OF) -> Roster:
    return Roster(SCOPE, "tenant-roster-test", COMPANY_ID, as_of, tuple(domains), tuple(principals), tuple(assignments))


# 公司与 E&O 装了策略，数据平台还没装、也没有人；CEO 两个域，DRI 的角色带到期时间，离职者的指派被撤，停用者的主体停用。
# 域名按码点排：E&O、公司、数据平台。
DOMAINS = [domain(COMPANY, "公司"), domain(EO, "E&O"), domain(FRESH, "数据平台", None)]
PRINCIPALS = [principal(CEO, "CEO"), principal(DRI, "DRI"), principal(AGENT, "Agent", kind="agent"),
              principal(LEAVER, "Leaver"), principal(GONE, "Gone", active=False)]
GRANTS = [grant(21, CEO, COMPANY, "CEO"), grant(22, CEO, EO, "CEO"), grant(23, DRI, EO, "DOMAIN_DRI", valid_to=AS_OF + 30 * DAY),
          grant(24, AGENT, EO, "AGENT"), grant(25, LEAVER, EO, "IC", active=False), grant(26, GONE, EO, "IC")]
ROSTER = roster(DOMAINS, PRINCIPALS, GRANTS)


def picked(selection: Selection, value: Roster = ROSTER) -> tuple[list[str], list[str], list[str]]:
    shown = world_roster.view(value, selection)
    return ([item["domain_id"] for item in shown["domains"]], [item["principal_id"] for item in shown["principals"]],
            [item["assignment_id"] for item in shown["assignments"]])


@pytest.mark.parametrize("change, principal_active, status, standing", [
    ({"valid_to": AS_OF}, True, "expired", "no_role"),                       # 到期时间正好是 as_of：已到期
    ({"valid_to": AS_OF + TICK}, True, "in_force", "effective"),
    ({"valid_from": AS_OF}, True, "in_force", "effective"),                  # 生效时间正好是 as_of：已生效
    ({"valid_from": AS_OF + TICK}, True, "scheduled", "no_role"),
    ({}, False, "suspended", "inactive"),
    ({"active": False, "valid_to": AS_OF - DAY + TICK}, False, "revoked", "inactive"),  # 被撤先于到期与停用
    ({"valid_to": AS_OF - DAY + TICK}, False, "expired", "inactive"),        # 到期先于停用
    ({"valid_from": AS_OF + DAY}, False, "scheduled", "inactive"),           # 未生效先于停用
])
def test_assignment_status_is_judged_at_as_of_in_the_documented_order(change, principal_active, status, standing):
    one = roster([domain(EO, "E&O")], [principal(CEO, "CEO", active=principal_active)],
                 [replace(grant(21, CEO, EO, "IC"), **change)])
    shown = world_roster.view(one, Selection(status="all"))
    assert [item["status"] for item in shown["assignments"]] == [status]
    assert [item["standing"] for item in shown["principals"]] == [standing]


@pytest.mark.parametrize("selection, expected", [
    (Selection(), ([EO, COMPANY, FRESH], [AGENT, CEO, DRI], [uid(24), uid(22), uid(23), uid(21)])),
    (Selection(status="all"),
     ([EO, COMPANY, FRESH], [AGENT, CEO, DRI, GONE, LEAVER], [uid(24), uid(22), uid(23), uid(26), uid(25), uid(21)])),
    (Selection(domain_ids=frozenset({EO})), ([EO], [AGENT, CEO, DRI], [uid(24), uid(22), uid(23)])),
    (Selection(domain_ids=frozenset({EO}), status="all"),
     ([EO], [AGENT, CEO, DRI, GONE, LEAVER], [uid(24), uid(22), uid(23), uid(26), uid(25)])),
    (Selection(domain_ids=frozenset({FRESH})), ([FRESH], [], [])),
    (Selection(principal_ids=frozenset({CEO})), ([EO, COMPANY], [CEO], [uid(22), uid(21)])),
    (Selection(principal_ids=frozenset({LEAVER})), ([], [LEAVER], [])),       # 点了名就给，不论处境
    (Selection(principal_ids=frozenset({LEAVER}), status="all"), ([EO], [LEAVER], [uid(25)])),
    (Selection(domain_ids=frozenset({COMPANY}), principal_ids=frozenset({DRI})), ([COMPANY], [DRI], [])),
    (Selection(domain_ids=frozenset({EO}), principal_ids=frozenset({CEO, AGENT})), ([EO], [AGENT, CEO], [uid(24), uid(22)])),
    (Selection(domain_ids=frozenset({uid(98)}), principal_ids=frozenset({uid(99)})), ([], [], [])),  # 名册里没有的跳过
])
def test_selection_rules(selection, expected):
    assert picked(selection) == expected


def test_standing_is_judged_on_the_whole_roster_not_on_the_selected_slice():
    shown = world_roster.view(ROSTER, Selection(domain_ids=frozenset({COMPANY}), principal_ids=frozenset({DRI}),
                                                status="all"))
    assert shown["assignments"] == [] and [(p["principal_id"], p["standing"]) for p in shown["principals"]] == [
        (DRI, "effective")]


def test_view_orders_are_total_and_independent_of_tuple_order():
    twins = [principal(uid(31), "Twin"), principal(uid(30), "Twin")]
    grants = [*GRANTS, grant(27, uid(31), EO, "IC"), grant(28, uid(30), EO, "IC")]
    value = roster(DOMAINS, [*PRINCIPALS, *twins], grants)
    shuffled = roster(DOMAINS[::-1], [*twins, *PRINCIPALS][::-1], grants[3:] + grants[:3])
    for selection in (Selection(), Selection(status="all"), Selection(domain_ids=frozenset({EO}))):
        assert world_roster.view(value, selection) == world_roster.view(shuffled, selection)
    # 同名的主体按 id；同域同角色的指派按主体显示名（Gone 在 Leaver 前），显示名也相同再按指派 id。
    assert picked(Selection(), value) == ([EO, COMPANY, FRESH], [AGENT, CEO, DRI, uid(30), uid(31)],
                                          [uid(24), uid(22), uid(23), uid(27), uid(28), uid(21)])
    assert picked(Selection(status="all"), value)[2] == [uid(24), uid(22), uid(23), uid(26), uid(25), uid(27), uid(28),
                                                         uid(21)]


def test_the_view_reads_back_utc_text_activation_state_and_the_contract_principal_keys():
    value = roster([domain(EO, "E&O"), domain(FRESH, "数据平台", None)], [principal(DRI, "DRI")],
                   [grant(23, DRI, EO, "DOMAIN_DRI", valid_from=datetime(2026, 11, 1, 9, 30, tzinfo=timezone(timedelta(hours=8))),
                          valid_to=datetime(2027, 1, 1, tzinfo=timezone.utc))],
                   as_of=AS_OF + timedelta(microseconds=123))
    selection = Selection(domain_ids=frozenset({FRESH, EO}))
    assert world_roster.view(value, selection) == {
        "interface_version": "tkos.world-roster/0.1",
        "scope": {"scope_id": SCOPE, "tenant_id": "tenant-roster-test", "company_id": COMPANY_ID},
        "as_of": "2026-11-10T02:00:00.000123Z",
        "status": "current",
        "filters": {"domain_ids": [EO, FRESH], "principal_ids": None},
        "domains": [
            {"domain_id": EO, "name": "E&O", "created_at": "2026-10-01T02:00:00Z",
             "activation": {"status": "installed", "policy_seq": 1, "contract_version": "tkos.world/0.3",
                            "installed_at": "2026-10-11T02:00:00Z", "content_sha256": "a" * 64, "actions": 35}},
            {"domain_id": FRESH, "name": "数据平台", "created_at": "2026-10-01T02:00:00Z",
             "activation": {"status": "missing"}}],
        "principals": [{"principal_id": DRI, "principal_type": "human", "display_name": "DRI", "active": True,
                        "standing": "effective", "created_at": "2026-10-01T02:00:00Z"}],
        "assignments": [{"assignment_id": uid(23),
                         "principal": {"principal_id": DRI, "principal_type": "human", "display_name": "DRI"},
                         "domain": {"domain_id": EO, "name": "E&O"}, "role": "DOMAIN_DRI",
                         "valid_from": "2026-11-01T01:30:00Z", "valid_to": "2027-01-01T00:00:00Z",
                         "status": "in_force"}],
        "digest": world_roster.digest(value, selection)}


def test_digest_ignores_clock_fields_and_follows_content():
    base = world_roster.digest(ROSTER, Selection(status="all"))
    clock_only = roster(
        [replace(d, created_at=AS_OF - DAY) if d.activation is None else
         replace(d, created_at=AS_OF - DAY, activation=replace(d.activation, policy_seq=7, installed_at=AS_OF - DAY))
         for d in DOMAINS],
        [replace(p, created_at=AS_OF - 2 * DAY) for p in PRINCIPALS],
        [replace(a, valid_from=AS_OF - 3 * DAY) for a in GRANTS],
        as_of=AS_OF + 29 * DAY)                                    # 不跨过 DRI 的到期时间
    assert world_roster.digest(clock_only, Selection(status="all")) == base

    def changed(*, domains=DOMAINS, principals=PRINCIPALS, assignments=GRANTS, as_of=AS_OF) -> str:
        return world_roster.digest(roster(domains, principals, assignments, as_of), Selection(status="all"))

    edited = {
        "显示名": changed(principals=[replace(PRINCIPALS[0], display_name="CEO（新）"), *PRINCIPALS[1:]]),
        "角色": changed(assignments=[replace(GRANTS[0], role="DOMAIN_DRI"), *GRANTS[1:]]),
        "到期时间": changed(assignments=[replace(GRANTS[0], valid_to=AS_OF + DAY), *GRANTS[1:]]),
        "撤销": changed(assignments=[replace(GRANTS[0], active=False), *GRANTS[1:]]),
        "停用": changed(principals=[replace(PRINCIPALS[0], active=False), *PRINCIPALS[1:]]),
        "策略内容": changed(domains=[replace(DOMAINS[0], activation=replace(POLICY, content_sha256="b" * 64)),
                                  *DOMAINS[1:]]),
        "跨过到期": changed(as_of=AS_OF + 30 * DAY),
    }
    assert base not in edited.values() and len(set(edited.values())) == len(edited)
    # 只看生效的那一片：DRI 的角色到期，这一片少了一条，摘要也变。
    assert (world_roster.digest(roster(DOMAINS, PRINCIPALS, GRANTS, AS_OF + 30 * DAY), Selection())
            != world_roster.digest(ROSTER, Selection()))


@pytest.fixture
def api(monkeypatch):
    """路由挂在假事务上：进入事务就记一次，tkos.world 支持登记许读，库里读出的名册换成 ROSTER。"""
    from memory_service_runtime.governed import db, routes
    calls = SimpleNamespace(transactions=0)

    @contextmanager
    def transaction(token):
        calls.transactions += 1
        yield SimpleNamespace(execute=lambda sql, params=None: None), SimpleNamespace(scope_id=SCOPE)

    monkeypatch.setattr(db, "transaction", transaction)
    monkeypatch.setattr(db, "_assignments", lambda conn, ctx: [])
    monkeypatch.setattr(world_roster.protocol, "current_registry",
                        lambda conn, scope_id, protocol_id, contract_version: {"content": {"can_read": True}})
    monkeypatch.setattr(world_roster, "load", lambda conn, scope: ROSTER)
    app = FastAPI()
    app.include_router(routes.router)
    routes.install_errors(app)
    return TestClient(app, headers={"Authorization": "Bearer synthetic"}), calls


@pytest.mark.parametrize("query", [
    {"limit": 1}, {"cursor": "x"}, {"principal": CEO}, {"domain": EO}, {"as_of": "2026-11-10T00:00:00Z"},
    [("domain_id", EO), ("domain_id", COMPANY)], [("status", "all"), ("status", "all")],
    {"status": "active"}, {"status": "ALL"}, {"domain_id": "not-a-uuid"}, {"principal_id": "CEO"},
])
def test_unknown_or_repeated_query_parameters_are_422_before_any_transaction(api, query):
    client, calls = api
    response = client.get("/v1/world/roster", params=query)
    assert response.status_code == 422 and response.json()["error"]["code"] == "INVALID_REQUEST"
    assert calls.transactions == 0


def test_the_route_reads_the_named_slice_and_marks_the_response_no_store(api):
    client, calls = api
    response = client.get("/v1/world/roster", params={"domain_id": EO.upper(), "status": "all"})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["status"] == "all" and body["filters"] == {"domain_ids": [EO], "principal_ids": None}
    assert [item["assignment_id"] for item in body["assignments"]] == [uid(24), uid(22), uid(23), uid(26), uid(25)]
    everyone = client.get("/v1/world/roster").json()
    assert everyone["status"] == "current" and [item["principal_id"] for item in everyone["principals"]] == [
        AGENT, CEO, DRI]
    for query in ({"domain_id": uid(78)}, {"principal_id": uid(79)}, {"domain_id": EO, "principal_id": uid(79)}):
        response = client.get("/v1/world/roster", params=query)
        assert response.status_code == 404 and response.json()["error"]["code"] == "NOT_FOUND", query
    assert calls.transactions == 5


def test_the_roster_module_imports_no_versioned_module_and_no_workbench():
    """lint-imports 允许同层互引，所以读取层里引 world_v03_readers 不会被它拦下；这里另守。"""
    tree = ast.parse(Path(world_roster.__file__).read_text(encoding="utf-8"))
    names = [name for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
             for name in [getattr(node, "module", None) or "", *(alias.name for alias in node.names)]]
    assert "world_common" in names and not [name for name in names if "_v0" in name or "workbench" in name]
