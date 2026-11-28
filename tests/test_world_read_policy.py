"""读隔离的判级（world_read_policy，ADR-0029）：静态规则 R1、R2、R5 各条与取最高级，以及读策略内容的严格校验。无库。

期望级别照 ADR-0029 与设计稿 A3 的规则表写，不从被测函数推。
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from memory_service_runtime.governed.world_read_policy import (
    POLICY_SCHEMA, Access, ReadPolicy, ReadScope, access, domain_access,
)

COMPANY, UNIT_A, UNIT_B = "company-domain", "unit-a", "unit-b"


def _scope(*, members=(), company=COMPANY, upstream="formal", scope_level=Access.NONE, domains=None,
           objects=None) -> ReadScope:
    policy = ReadPolicy.model_validate({"schema_version": POLICY_SCHEMA, "mode": "enforce", "upstream_level": upstream})
    return ReadScope(policy_seq=1, policy=policy, company_domain=company, member_domains=frozenset(members),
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
