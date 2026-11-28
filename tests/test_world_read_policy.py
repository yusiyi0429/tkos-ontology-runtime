"""读隔离的判级（world_read_policy，ADR-0029）：静态规则 R1、R2、R5 各条与取最高级，参与（R3、R4）与它们的先后，
一次读（Reading）在没有读策略、shadow、enforce 下怎样拦与不拦，formal 级的整形，以及读策略内容的严格校验。无库。

期望级别照 ADR-0029 与设计稿 A3 的规则表写，不从被测函数推。库里的全部读面见 tests/test_read_isolation_db.py。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from memory_service_runtime.governed import world_read_policy as policy
from memory_service_runtime.governed.errors import GovernedError
from memory_service_runtime.governed.world_read_policy import (
    POLICY_SCHEMA, Access, Judgment, ReadPolicy, ReadScope, Reading, Target, access, domain_access, judge,
)

COMPANY, UNIT_A, UNIT_B = "company-domain", "unit-a", "unit-b"


def _scope(*, members=(), company=COMPANY, upstream="formal", scope_level=Access.NONE, domains=None,
           objects=None, mode="enforce") -> ReadScope:
    content = ReadPolicy.model_validate({"schema_version": POLICY_SCHEMA, "mode": mode, "upstream_level": upstream})
    return ReadScope(policy_seq=1, policy=content, company_domain=company, member_domains=frozenset(members),
                     scope_level=scope_level, domain_levels=domains or {}, object_levels=objects or {})


def _head(domain: str, object_type: str = "Mission", object_id: str = "object-1") -> dict:
    return {"object_id": object_id, "domain_id": domain, "object_type": object_type}


# ------------------------------------------------------------------ R1 本域成员
@pytest.mark.parametrize("object_type", ["Mission", "StateSnapshot", "Company", "Strategy"])
def test_r1_a_member_of_the_domain_reads_everything_in_it(object_type):
    assert access(_scope(members=[UNIT_A]), _head(UNIT_A, object_type)) is Access.FULL


def test_r1_a_member_of_the_company_domain_reads_its_drafts_and_snapshots_in_full():
    ceo = _scope(members=[COMPANY, UNIT_A])
    assert access(ceo, _head(COMPANY, "Strategy")) is Access.FULL
    assert access(ceo, _head(COMPANY, "StateSnapshot")) is Access.FULL


def test_a_sibling_unit_is_invisible_without_a_grant():
    assert access(_scope(members=[UNIT_A]), _head(UNIT_B)) is Access.NONE
    assert access(_scope(members=[UNIT_A]), _head(UNIT_B, "StateSnapshot")) is Access.NONE


# ------------------------------------------------------------------ R2 主干上游
@pytest.mark.parametrize("object_type", ["Company", "Strategy", "LongTermGoal"])
def test_r2_company_domain_objects_are_formal_for_everyone(object_type):
    assert access(_scope(members=[UNIT_A]), _head(COMPANY, object_type)) is Access.FORMAL


def test_r2_does_not_open_company_domain_snapshots():
    assert access(_scope(members=[UNIT_A]), _head(COMPANY, "StateSnapshot")) is Access.NONE


@pytest.mark.parametrize(("upstream", "expected"), [("formal", Access.FORMAL), ("stub", Access.STUB),
                                                    ("none", Access.NONE)])
def test_r2_follows_the_scope_policy_upstream_level(upstream, expected):
    assert access(_scope(members=[UNIT_A], upstream=upstream), _head(COMPANY, "Strategy")) is expected


def test_r2_gives_nothing_while_the_scope_has_no_company():
    assert access(_scope(members=[UNIT_A], company=None), _head(COMPANY, "Strategy")) is Access.NONE


# ------------------------------------------------------------------ R5 显式授权
def test_r5_a_scope_grant_reaches_every_domain_and_snapshots():
    scope = _scope(members=[UNIT_A], scope_level=Access.STUB)
    assert access(scope, _head(UNIT_B)) is Access.STUB
    assert access(scope, _head(UNIT_B, "StateSnapshot")) is Access.STUB
    assert access(scope, _head(COMPANY, "StateSnapshot")) is Access.STUB


def test_r5_a_domain_grant_reaches_that_domain_only():
    scope = _scope(members=[UNIT_A], domains={UNIT_B: Access.FULL})
    assert access(scope, _head(UNIT_B, "StateSnapshot")) is Access.FULL
    assert access(scope, _head("unit-c")) is Access.NONE


def test_r5_an_object_grant_reaches_that_object_only():
    scope = _scope(members=[UNIT_A], objects={"granted": Access.FORMAL})
    assert access(scope, _head(UNIT_B, object_id="granted")) is Access.FORMAL
    assert access(scope, _head(UNIT_B, object_id="other")) is Access.NONE


# ------------------------------------------------------------------ 取最高级
def test_the_highest_level_any_rule_gives_wins():
    # R2 formal 高于 scope 级 stub；域级 full 又高于 R2。
    assert access(_scope(members=[UNIT_A], scope_level=Access.STUB), _head(COMPANY, "Strategy")) is Access.FORMAL
    assert access(_scope(members=[UNIT_A], domains={COMPANY: Access.FULL}), _head(COMPANY, "Strategy")) is Access.FULL
    # 对象级 full 打开 R2 不给的公司复盘快照。
    assert access(_scope(members=[UNIT_A], objects={"review": Access.FULL}),
                  _head(COMPANY, "StateSnapshot", "review")) is Access.FULL
    # 对象级 stub 不压低域级 formal；scope 级 formal 不压低对象级 full。
    assert access(_scope(members=[UNIT_A], domains={UNIT_B: Access.FORMAL}, objects={"x": Access.STUB}),
                  _head(UNIT_B, object_id="x")) is Access.FORMAL
    assert access(_scope(members=[UNIT_A], scope_level=Access.FORMAL, objects={"x": Access.FULL}),
                  _head(UNIT_B, object_id="x")) is Access.FULL
    # 本域成员不因更低的授权降级。
    assert access(_scope(members=[UNIT_A], domains={UNIT_A: Access.STUB}), _head(UNIT_A)) is Access.FULL


def test_domain_access_is_the_level_of_an_object_without_its_own_grant():
    scope = _scope(members=[UNIT_A], domains={UNIT_B: Access.STUB}, objects={"x": Access.FULL})
    assert [domain_access(scope, domain) for domain in (UNIT_A, UNIT_B, COMPANY, "unit-c")] == [
        Access.FULL, Access.STUB, Access.FORMAL, Access.NONE]
    assert domain_access(scope, COMPANY, upstream=False) is Access.NONE


# ------------------------------------------------------------------ 读策略内容
DESIGN_EXAMPLE = {"schema_version": POLICY_SCHEMA, "mode": "shadow", "upstream_level": "formal",
                  "confirmed_company_review_roles": ["CEO", "DOMAIN_DRI"],
                  "cross_unit_reference": {"level": "stub", "show_title": True},
                  "pending_gates": "visible_objects_only"}


def test_a_policy_names_only_its_mode_and_the_rest_are_the_adr_defaults():
    stored = ReadPolicy.model_validate({"schema_version": POLICY_SCHEMA, "mode": "shadow"}).model_dump(mode="json")
    assert stored == DESIGN_EXAMPLE


def test_a_fully_written_policy_round_trips():
    body = {**DESIGN_EXAMPLE, "mode": "enforce", "upstream_level": "stub", "confirmed_company_review_roles": ["CEO"],
            "cross_unit_reference": {"level": "none", "show_title": False}}
    assert ReadPolicy.model_validate(body).model_dump(mode="json") == body


@pytest.mark.parametrize("body", [
    {**DESIGN_EXAMPLE, "extra": 1},
    {**DESIGN_EXAMPLE, "cross_unit_reference": {"level": "stub", "show_title": True, "count": 2}},
], ids=["top-level", "nested"])
def test_a_policy_rejects_unknown_keys(body):
    with pytest.raises(ValidationError):
        ReadPolicy.model_validate(body)


@pytest.mark.parametrize("mode", ["off", "Enforce", "", None])
def test_a_policy_rejects_a_mode_other_than_shadow_or_enforce(mode):
    with pytest.raises(ValidationError):
        ReadPolicy.model_validate({**DESIGN_EXAMPLE, "mode": mode})


def test_a_policy_must_name_its_mode():
    with pytest.raises(ValidationError):
        ReadPolicy.model_validate({"schema_version": POLICY_SCHEMA})


@pytest.mark.parametrize(("key", "value"), [
    ("schema_version", "tkos.read-policy/0.2"),
    ("upstream_level", "full"),  # 公司域对全员最高开到 formal
    ("confirmed_company_review_roles", []),
    ("confirmed_company_review_roles", ["CEO", "CEO"]),
    ("confirmed_company_review_roles", ["BOARD"]),
    ("cross_unit_reference", {"level": "formal", "show_title": True}),
    ("cross_unit_reference", {"level": "stub", "show_title": "true"}),
    ("pending_gates", "all"),
])
def test_a_policy_rejects_values_outside_the_adr(key, value):
    with pytest.raises(ValidationError):
        ReadPolicy.model_validate({**DESIGN_EXAMPLE, key: value})


# ------------------------------------------------------------------ 参与（R3、R4a、R4b）与规则的先后
def test_participation_opens_full_where_the_static_rules_stop_and_names_its_rule():
    b_member = _scope(members=[UNIT_B])
    assert judge(b_member, _head(UNIT_A, object_id="mission-a"), {"mission-a": "issue_holder"}) == Judgment(
        Access.FULL, "issue_holder")
    # 公司域按 R2 只到 formal；本轮被指定的人对 Strategy 是 full。
    assert judge(b_member, _head(COMPANY, "Strategy", "strategy"), {"strategy": "round_designee"}) == Judgment(
        Access.FULL, "round_designee")
    assert judge(b_member, _head(COMPANY, "Strategy", "strategy")) == Judgment(Access.FORMAL, "upstream")
    # 快照不经 R2，公司复盘只凭 R3。
    assert judge(b_member, _head(COMPANY, "StateSnapshot", "review"), {"review": "company_review"}).level is Access.FULL
    assert judge(b_member, _head(COMPANY, "StateSnapshot", "review")) == policy.NOT_VISIBLE


def test_member_and_full_grants_come_before_participation_and_a_formal_tie_goes_to_the_grant():
    assert judge(_scope(members=[UNIT_A]), _head(UNIT_A, object_id="x"), {"x": "issue_holder"}).rule == "member"
    assert judge(_scope(objects={"x": Access.FULL}), _head(UNIT_A, object_id="x"), {"x": "issue_holder"}).rule == "grant"
    assert judge(_scope(domains={COMPANY: Access.FORMAL}), _head(COMPANY, "Strategy")) == Judgment(Access.FORMAL, "grant")


# ------------------------------------------------------------------ 一次读
class _Conn:
    """不该被用到的连接：没有读策略时 Reading 什么都不查；下面有策略的用例也不走到库。"""

    def execute(self, *args, **kwargs):
        raise AssertionError("the reading queried the database")


CTX = SimpleNamespace(scope_id="scope", principal_id="me")


def _target(object_type="Mission", judged=None) -> Target:
    head = {"object_id": "object-1", "domain_id": UNIT_B, "object_type": object_type, "effective_revision_id": None}
    return Target(head, "tkos.world/0.3", judged)


def test_without_a_policy_a_reading_queries_nothing_and_passes_everything_through(monkeypatch):
    logged = []
    monkeypatch.setattr(policy.observability, "log", lambda *args, **kwargs: logged.append(args))
    monkeypatch.setattr(policy.readers, "head_and_binding",
                        lambda conn, ctx, object_id: ({"object_id": object_id}, {"contract_version": "tkos.world/0.2"}))
    open_read = Reading(_Conn(), CTX, None, "test")
    target = open_read.target("object-1")
    assert (target.contract, target.judgment) == ("tkos.world/0.2", None)
    view = {"events": [{"cited_by": [{"event_id": "e"}]}]}
    assert open_read.read("events", target, lambda: view) is view
    assert open_read.event_views(view["events"]) is view["events"]
    assert open_read.objects_condition() is None and open_read.events_condition() is None
    gates = {"gates": [], "optional": []}
    assert open_read.pending_gates(gates) is gates
    open_read.require_receipt({"principal_id": "someone else", "object_versions": [], "result": {},
                               "target_object_id": None, "receipt_id": "r"})
    open_read.finish()
    assert logged == []


def test_an_object_bound_to_an_older_contract_needs_full(monkeypatch):
    monkeypatch.setattr(policy, "participation", lambda conn, ctx, scope: {})  # 静态给不到 full，才查参与
    monkeypatch.setattr(policy.readers, "head_and_binding", lambda conn, ctx, object_id: (
        {"object_id": object_id, "domain_id": COMPANY, "object_type": "Strategy"}, {"contract_version": "tkos.world/0.2"}))
    with pytest.raises(GovernedError) as refused:
        Reading(_Conn(), CTX, _scope(members=[UNIT_A]), "test").target("strategy")
    assert (refused.value.code, refused.value.message) == ("NOT_FOUND", GovernedError("NOT_FOUND").message)
    shadow = Reading(_Conn(), CTX, _scope(members=[UNIT_A], mode="shadow"), "test")
    assert shadow.target("strategy").judgment == Judgment(Access.FORMAL, "upstream") and shadow.denied == ["strategy"]


def test_a_read_below_the_projection_minimum_is_a_not_found_before_anything_is_produced():
    produced = []
    enforce = Reading(_Conn(), CTX, _scope(members=[UNIT_A]), "test")
    formal_snapshot = _target("StateSnapshot", Judgment(Access.FORMAL, "grant"))
    with pytest.raises(GovernedError) as refused:
        enforce.read("object", formal_snapshot, lambda: produced.append("view"))
    assert refused.value.code == "NOT_FOUND" and produced == [] and enforce.denied == ["object-1"]
    # shadow 照样产出、原样返回，只记下本应拒绝。
    shadow = Reading(_Conn(), CTX, _scope(members=[UNIT_A], mode="shadow"), "test")
    assert shadow.read("state", formal_snapshot, lambda: {"snapshot": "view"}) == {"snapshot": "view"}
    assert shadow.denied == ["object-1"]


def test_the_log_line_has_ids_and_counts_only_and_only_when_something_was_cut(monkeypatch):
    logged = []
    monkeypatch.setattr(policy.observability, "log", lambda event, **fields: logged.append((event, fields)))
    reading = Reading(_Conn(), CTX, _scope(members=[UNIT_A], mode="shadow"), "world_object_get")
    reading.finish()
    assert logged == []
    reading.denied.append("object-1")
    reading.finish()
    assert logged == [("governed_read_policy", {
        "surface": "world_object_get", "mode": "shadow", "scope_id": "scope", "principal_id": "me", "policy_seq": 1,
        "denied": ["object-1"], "hidden": {}, "downgraded": [], "withheld": {}})]


def test_the_listing_condition_lists_full_and_formal_and_snapshots_only_in_full(monkeypatch):
    monkeypatch.setattr(policy, "participation", lambda conn, ctx, scope: {"mission-a": "issue_holder"})
    reading = Reading(_Conn(), CTX, _scope(members=[UNIT_B], domains={UNIT_A: Access.FORMAL}), "test")
    sql, params = reading.objects_condition("o")
    assert "o.object_type <> 'StateSnapshot'" in sql
    assert params == [[UNIT_B], ["mission-a"], sorted([UNIT_A, COMPANY]), []]
    assert reading.events_condition("e")[1] == [[UNIT_B], ["mission-a"]]
    wide = Reading(_Conn(), CTX, _scope(members=[UNIT_B], scope_level=Access.FORMAL), "test")
    assert wide.objects_condition("o")[0].endswith("AND TRUE))")
    assert Reading(_Conn(), CTX, _scope(scope_level=Access.FULL), "test").objects_condition() is None
    assert Reading(_Conn(), CTX, _scope(members=[UNIT_B], mode="shadow"), "test").objects_condition() is None


# ------------------------------------------------------------------ formal 级的整形
def _business(revision_id: str, object_type: str = "LongTermGoal") -> dict:
    return {"object_type": object_type, "revision_id": revision_id, "component_ledger": [{"id": "c"}],
            "blocks": [{"id": "alignment"}, {"id": "target"}], "projection": None, "round": {"stage": "x"},
            "baseline": None, "plan_confirmation": None, "pending_change": None}


def test_formal_gives_the_formal_definition_blocks_of_the_formal_revision_only():
    confirmed = {"effective_revision_id": "rev-2"}
    shaped, withheld = policy._formal(confirmed, _business("rev-2"))
    assert [block["id"] for block in shaped["blocks"]] == ["alignment", "target"] and withheld == []
    assert (shaped["round"], shaped["component_ledger"]) == (None, [])
    assert policy._formal({"effective_revision_id": None}, _business("rev-1"))[1] == [
        {"kind": "blocks", "count": 2, "reason": "not_formal_yet"}]
    older, withheld = policy._formal(confirmed, _business("rev-1"))  # 取的是正式内容指针之外的修订
    assert older["blocks"] == [] and withheld == [{"kind": "blocks", "count": 2, "reason": "not_formal"}]


def test_formal_of_a_mission_keeps_its_definition_and_cuts_the_plans():
    business = {**_business("rev-1", "Mission"),
                "blocks": [{"id": "definition"}, {"id": "mission_plan"}, {"id": "execution_plan"}]}
    shaped, withheld = policy._formal({"effective_revision_id": "rev-1"}, business)
    assert [block["id"] for block in shaped["blocks"]] == ["definition"]
    assert withheld == [{"kind": "blocks", "count": 2, "reason": "formal_only"}]


def test_relation_values_keep_only_the_counterparts_in_sight():
    def keep(object_id):
        return object_id != "hidden"
    assert policy._keep_pins(None, keep) == (None, 0)
    assert policy._keep_pins({"object_id": "hidden"}, keep) == (None, 1)
    assert policy._keep_pins([{"object_id": "a"}, {"object_id": "hidden"}], keep) == ([{"object_id": "a"}], 1)


def test_formal_keeps_only_the_formal_and_server_attributes_and_before_formal_only_the_server_ones():
    business = {**_business("rev-2"), "attributes": {"scope": "company", "horizon": "2030", "external_refs": [
        {"system": "feishu", "id": "x"}]}}
    shaped, withheld = policy._formal({"effective_revision_id": "rev-2"}, business)
    assert shaped["attributes"] == {"scope": "company", "horizon": "2030", "external_refs": None}
    assert withheld == [{"kind": "attributes", "count": 1, "reason": "formal_only"}]
    draft, withheld = policy._formal({"effective_revision_id": None}, {**business, "revision_id": "rev-1"})
    assert draft["attributes"] == {"scope": None, "horizon": None, "external_refs": None}
    assert {"kind": "attributes", "count": 3, "reason": "not_formal_yet"} in withheld


class _Rows:
    """只答 formal_version 那一条查询：修订 id → 修订序号。"""

    def __init__(self, versions: dict[str, int]) -> None:
        self.versions, self.asked = versions, []

    def execute(self, sql, params):
        self.asked.append(params[1])
        return SimpleNamespace(fetchone=lambda: {"object_version": self.versions[params[1]]})


def test_formal_reads_the_revision_of_the_formal_pointer_and_an_other_version_is_a_not_found():
    head = {"object_id": "ltg", "domain_id": COMPANY, "object_type": "LongTermGoal",
            "effective_revision_id": "rev-2", "latest_revision_id": "rev-3"}
    formal = Target(head, "tkos.world/0.3", Judgment(Access.FORMAL, "upstream"))
    conn = _Rows({"rev-2": 2, "rev-3": 3})
    enforce = Reading(conn, CTX, _scope(members=[UNIT_A]), "test")
    assert enforce.formal_version(formal, None) == 2 and enforce.formal_version(formal, 2) == 2
    with pytest.raises(GovernedError) as refused:
        enforce.formal_version(formal, 3)  # 正式内容之后的草稿修订
    assert refused.value.code == "NOT_FOUND"
    shadow = Reading(conn, CTX, _scope(members=[UNIT_A], mode="shadow"), "test")
    assert shadow.formal_version(formal, 3) == 3 and shadow.formal_version(formal, None) is None
    assert shadow.denied == ["ltg"]
    # 还没有正式内容的只读最新修订；full 的照请求，不查库。
    draft = Target({**head, "effective_revision_id": None}, "tkos.world/0.3", Judgment(Access.FORMAL, "upstream"))
    assert enforce.formal_version(draft, None) == 3
    asked = list(conn.asked)
    full = Target(head, "tkos.world/0.3", Judgment(Access.FULL, "member"))
    assert enforce.formal_version(full, 1) == 1 and conn.asked == asked


def _gate(object_id: str, *upstream: tuple[str, str]) -> dict:
    return {"object": {"object_id": object_id, "object_type": "PeriodGoal"}, "outcomes": [{"blocked_by": [
        {"guard": "formation_anchors", "waiting_on": [{"object": {"object_id": oid, "object_type": kind}}
                                                      for oid, kind in upstream]}]}]}


def test_pending_gates_also_drop_the_upstream_a_kept_gate_waits_on_when_the_caller_cannot_list_it(monkeypatch):
    levels = {"pg-a": Access.FULL, "pg-b": Access.NONE, "ltg": Access.FORMAL, "review": Access.NONE}
    monkeypatch.setattr(Reading, "judge_ids", lambda self, ids: {
        key: Judgment(levels[key], "grant") for key in ids})
    monkeypatch.setattr(Reading, "_formal_heads", lambda self, ids, **options: {})
    result = {"gates": [_gate("pg-a", ("ltg", "LongTermGoal"), ("review", "StateSnapshot")), _gate("pg-b")],
              "optional": []}
    shaped = Reading(_Conn(), CTX, _scope(members=[UNIT_A]), "test").pending_gates(result)
    gate, = shaped["gates"]
    assert [entry["object"]["object_id"] for entry in gate["outcomes"][0]["blocked_by"][0]["waiting_on"]] == ["ltg"]
    assert shaped["withheld"] == [{"kind": "gates", "count": 1, "reason": "not_visible"},
                                  {"kind": "waiting_on", "count": 1, "reason": "not_visible"}]
    shadow = Reading(_Conn(), CTX, _scope(members=[UNIT_A], mode="shadow"), "test")
    assert shadow.pending_gates(result) is result and shadow.withheld == {"waiting_on": 1}


def test_an_upstream_seen_only_in_formal_shows_the_title_and_version_of_its_formal_revision(monkeypatch):
    levels = {"pg-a": Access.FULL, "ltg": Access.FORMAL, "unit-ltg": Access.FULL}
    monkeypatch.setattr(Reading, "judge_ids", lambda self, ids: {key: Judgment(levels[key], "grant") for key in ids})
    monkeypatch.setattr(Reading, "_formal_heads", lambda self, ids, **options: {
        key: {"version": 1, "revision_id": "rev-1", "title": "正式的标题"} for key in ids})
    gate = _gate("pg-a", ("ltg", "LongTermGoal"), ("unit-ltg", "LongTermGoal"))
    for entry in gate["outcomes"][0]["blocked_by"][0]["waiting_on"]:
        entry["object"].update(version=2, title="最新修订的标题")
    shaped = Reading(_Conn(), CTX, _scope(members=[UNIT_A]), "test").pending_gates({"gates": [gate], "optional": []})
    shown = {entry["object"]["object_id"]: (entry["object"]["version"], entry["object"]["title"])
             for entry in shaped["gates"][0]["outcomes"][0]["blocked_by"][0]["waiting_on"]}
    assert shown == {"ltg": (1, "正式的标题"), "unit-ltg": (2, "最新修订的标题")}  # full 的照旧


def test_children_seen_only_in_formal_show_their_formal_revision_and_follow_its_parent_ref(monkeypatch):
    levels = {"ltg": Access.FORMAL, "moved": Access.FORMAL, "task": Access.FULL}
    monkeypatch.setattr(Reading, "judge_ids", lambda self, ids: {key: Judgment(levels[key], "grant") for key in ids})
    pin = {"object_id": "company", "object_version": 1, "revision_id": "rev-c", "block": None, "component": None}
    monkeypatch.setattr(Reading, "_formal_heads", lambda self, ids, **options: {
        "ltg": {"version": 1, "revision_id": "rev-1", "title": "正式的标题", "parent_ref": pin},
        "moved": {"version": 1, "revision_id": "rev-m", "title": "别处", "parent_ref": {**pin, "object_id": "else"}}})

    def child(object_id, object_type="LongTermGoal"):
        return {"object_id": object_id, "object_type": object_type, "title": "最新修订的标题", "version": 3,
                "revision_id": "rev-3", "ref": f"{object_id}@3", "parent_ref": pin}
    view = {"object_id": "company", "children": [child("ltg"), child("moved"), child("task", "Task")]}
    reading = Reading(_Conn(), CTX, _scope(members=[UNIT_A]), "test")
    shaped = policy._shape_children(reading, _target("Company", Judgment(Access.FULL, "member")), view)
    assert [(item["object_id"], item["title"], item["version"], item["ref"]) for item in shaped["children"]] == [
        ("ltg", "正式的标题", 1, "ltg@1"), ("task", "最新修订的标题", 3, "task@3")]
    assert reading.hidden == {"children": ["moved"]}  # 正式修订的 parent_ref 不指向它：formal 读者那里不是它的子对象


def test_full_only_keeps_the_objects_read_in_full_and_counts_the_rest(monkeypatch):
    levels = {"task-a": Access.FULL, "task-b": Access.NONE, "strategy": Access.FORMAL}
    monkeypatch.setattr(Reading, "judge_ids", lambda self, ids: {key: Judgment(levels[key], "grant") for key in ids})
    enforce = Reading(_Conn(), CTX, _scope(members=[UNIT_A]), "test")
    assert enforce.full_only("current_objects", levels) == {"task-a"}
    assert enforce.withheld == {"current_objects": 2}
    shadow = Reading(_Conn(), CTX, _scope(members=[UNIT_A], mode="shadow"), "test")
    assert shadow.full_only("current_objects", levels) == set(levels) and shadow.withheld == {"current_objects": 2}
    assert Reading(_Conn(), CTX, None, "test").full_only("current_objects", levels) == set(levels)


def test_reading_as_a_person_takes_the_lower_level_of_the_two_and_both_listing_conditions(monkeypatch):
    monkeypatch.setattr(policy, "participation", lambda conn, ctx, scope: {})
    service = _scope(scope_level=Access.FULL)
    person = policy.ReadAs(ctx=SimpleNamespace(scope_id="scope", principal_id="person"),
                           scope=_scope(members=[UNIT_A]), grant_ids=("read-as",))
    reading = Reading(_Conn(), CTX, service, "test", person)
    assert reading.judge(_head(UNIT_A)).level is Access.FULL  # 那个人的本单元
    assert reading.judge(_head(UNIT_B)) == policy.NOT_VISIBLE  # 服务主体能读、那个人不能
    assert reading.judge(_head(COMPANY, "Strategy")).level is Access.FORMAL
    sql, params = reading.objects_condition("o")  # 服务主体是 scope 级 full，不加条件；只剩那个人的
    assert params[:2] == [[UNIT_A], []] and " AND " not in sql.split(") OR (")[0]
    narrow = Reading(_Conn(), CTX, _scope(members=[UNIT_B]), "test", person)
    assert narrow.judge(_head(UNIT_A)) == policy.NOT_VISIBLE and narrow.judge(_head(UNIT_B)) == policy.NOT_VISIBLE
    assert narrow.events_condition("e")[1] == [[UNIT_B], [], [UNIT_A], []]


def test_a_read_by_a_grant_holder_or_as_a_person_logs_governed_read_with_ids_and_counts_only(monkeypatch):
    logged = []
    monkeypatch.setattr(policy.observability, "log", lambda event, **fields: logged.append((event, fields)))
    granted = ReadScope(**{**_scope(members=[UNIT_A]).__dict__, "grant_ids": ("g-1",)})
    reading = Reading(_Conn(), CTX, granted, "world_object_get")
    reading.seen_objects.update({"a", "b"})
    reading.finish()
    assert logged == [("governed_read", {
        "surface": "world_object_get", "scope_id": "scope", "principal_id": "me", "reader": None, "grant_ids": ["g-1"],
        "reader_grant_ids": [], "mode": "enforce", "policy_seq": 1, "objects": 2, "events": 0})]
    logged.clear()
    Reading(_Conn(), CTX, _scope(members=[UNIT_A]), "test").finish()  # 不持授权、不代读：不记
    assert logged == []
    person = policy.ReadAs(ctx=SimpleNamespace(scope_id="scope", principal_id="person"), scope=None,
                           grant_ids=("read-as",))
    Reading(_Conn(), CTX, None, "test", person).finish()  # 没装读策略的代读：照记，不判级就没有条数
    assert logged == [("governed_read", {
        "surface": "test", "scope_id": "scope", "principal_id": "me", "reader": "person", "grant_ids": ["read-as"],
        "reader_grant_ids": [], "mode": None, "policy_seq": None, "objects": None, "events": None})]


def test_a_refused_write_that_names_an_invisible_object_becomes_a_not_found(monkeypatch):
    from memory_service_runtime.governed.models import ActionRequest
    hidden = "00000000-0000-4000-8000-0000000000b1"
    monkeypatch.setattr(policy, "load", lambda conn, ctx: _scope(members=[UNIT_A]))
    monkeypatch.setattr(policy, "participation", lambda conn, ctx, scope: {})
    monkeypatch.setattr(Reading, "_heads", lambda self, ids: [_head(UNIT_B, object_id=hidden)] if hidden in ids else [])
    request = ActionRequest.model_validate({
        "action_type": "world_revise_object", "contract_version": "tkos.world/0.3", "expected_versions": [],
        "target": {"object_id": hidden, "revision_id": hidden, "expected_version": 1},
        "idempotency_key": "refusal-test-0001", "reason": "读隔离测试（合成数据）", "params": {"payload": {"title": "x"}}})

    def refused(error):
        with pytest.raises(GovernedError) as raised, policy.refusals_as_not_found(None, CTX, request):
            raise error
        return raised.value.code
    assert refused(GovernedError("FORBIDDEN")) == "NOT_FOUND"
    assert refused(GovernedError("INVALID_STATE")) == "NOT_FOUND"
    assert refused(GovernedError("SERVICE_BUSY")) == "SERVICE_BUSY"  # 没提交的忙不改
    visible = request.model_copy(update={"target": request.target.model_copy(
        update={"object_id": "00000000-0000-4000-8000-0000000000a1"})})
    with pytest.raises(GovernedError) as raised, policy.refusals_as_not_found(None, CTX, visible):
        raise GovernedError("FORBIDDEN")
    assert raised.value.code == "FORBIDDEN"  # 看得见（或不是对象）的照答原来的拒绝
    # 参数里（例如正文）提到看不见的对象 id 不算点名：可见目标上的冲突照答冲突，不另造「它存在」的信号；引用到看不见的
    # 对象由 0.3 执行类解析引用时按不存在拒（WorldExecution.pin）。
    mentioned = visible.model_copy(update={"params": type(request.params).model_validate(
        {"payload": {"title": f"见 {hidden}"}})})
    with pytest.raises(GovernedError) as raised, policy.refusals_as_not_found(None, CTX, mentioned):
        raise GovernedError("VERSION_CONFLICT")
    assert raised.value.code == "VERSION_CONFLICT"
    monkeypatch.setattr(policy, "load", lambda conn, ctx: _scope(members=[UNIT_A], mode="shadow"))
    assert refused(GovernedError("FORBIDDEN")) == "FORBIDDEN"  # shadow 不改答复


class _Grants:
    """只答 read_as 的查询：调用者生效的 read_as 授权（grants）与被代的人（person）。"""

    def __init__(self, grants: list[str], person: dict | None) -> None:
        self.grants, self.person = grants, person

    def execute(self, sql, params):
        if "gov_read_grants" in sql:
            return SimpleNamespace(fetchall=lambda: [{"grant_id": grant} for grant in self.grants])
        return SimpleNamespace(fetchone=lambda: self.person)


def test_a_refused_read_as_still_logs_one_governed_read_line_with_ids_only(monkeypatch):
    logged = []
    monkeypatch.setattr(policy.observability, "log", lambda event, **fields: logged.append((event, fields)))
    for conn, reason in ((_Grants([], {"principal_type": "human"}), "no_read_as_grant"),
                         (_Grants(["g-1"], {"principal_type": "agent"}), "not_a_person"),
                         (_Grants(["g-1"], None), "not_a_person")):
        logged.clear()
        with pytest.raises(GovernedError) as refused:
            policy.read_as(conn, CTX, "person-1", "world_object_get")
        assert refused.value.code == "FORBIDDEN"
        assert logged == [("governed_read", {"surface": "world_object_get", "scope_id": "scope", "principal_id": "me",
                                             "reader": "person-1", "refused": reason})]


def test_enforce_is_refused_while_a_read_surface_is_still_unwired(monkeypatch, tmp_path):
    from memory_service_runtime.governed import control
    path = tmp_path / "policy.json"
    path.write_text('{"schema_version": "%s", "mode": "enforce"}' % POLICY_SCHEMA, encoding="utf-8")
    args = SimpleNamespace(scope_id="scope", content_json=str(path), actor="test operator", reason="合成数据测试")
    monkeypatch.setattr(policy, "UNWIRED", {("GET", "/v1/world/new-read"): "还没接"})
    with pytest.raises(control.ControlError) as refused:
        control.install_read_policy(None, args)  # 不碰库：判在连库之前
    assert refused.value.code == "READ_SURFACES_UNWIRED" and "/v1/world/new-read" in str(refused.value)
    assert policy.WIRED and not policy.WIRED & set(policy.UNWIRED)
