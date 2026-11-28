"""读隔离第一步的控制面（迁移 0069、tkos-governed-control 的五条读隔离命令，ADR-0029），在隔离库上测。

三个随机 tenant 的 scope，都经 HTTP 播种 Company：
- A、R 照 0.2 供给后马上原地升级到 0.3（tests/world_v03_fixture.py），公司域、单元甲 eo、单元乙 ops 三个域；CEO 在三个域都
  持 CEO，单元甲一位 DRI、一位 IC、一个 Agent，单元乙一位 IC。A 测装策略、发授权、撤授权、列授权与只追加，R 只给预演用。
- B 停在 0.2：读隔离装不上；它也是「没有策略行的 scope」，全程不该被碰。
期望值照 ADR-0029 的规则写，读回另开事务，不从被测函数推。

装材料与读库走控制面（迁移所有者），标 owner；只看库结构与应用角色权限的两条不标 owner，在应用角色那一轮跑。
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

import psycopg
import pytest

from memory_service_runtime.governed import canon, control, db
from memory_service_runtime.governed import world_read_policy as policy
from memory_service_runtime.governed.world_read_policy import POLICY_SCHEMA, Access
from tests.test_world_v03_lifecycle_db import World, _install, provision
from tests.world_v03_fixture import DOCS, World03, upgrade

pytestmark = [pytest.mark.db]
TABLES = ("gov_read_policies", "gov_read_grants", "gov_read_grant_revocations")
SPEC = {"domains": {"company": "合成公司域", "eo": "单元甲（合成）", "ops": "单元乙（合成）"},
        "principals": {
            "ceo": {"type": "human", "display_name": "Synthetic CEO",
                    "roles": {"company": ["CEO"], "eo": ["CEO"], "ops": ["CEO"]}},
            "dri": {"type": "human", "display_name": "Synthetic DRI (unit A)", "roles": {"eo": ["DOMAIN_DRI"]}},
            "ic": {"type": "human", "display_name": "Synthetic IC (unit A)", "roles": {"eo": ["IC"]}},
            "ic-ops": {"type": "human", "display_name": "Synthetic IC (unit B)", "roles": {"ops": ["IC"]}},
            "svc": {"type": "agent", "display_name": "Synthetic service agent", "roles": {"eo": ["AGENT"]}}},
        "notes": "读隔离控制面测试：两个责任单元加公司域（合成数据）"}
SPEC_B = {"domains": {"company": "合成公司域 B"},
          "principals": {"ceo": {"type": "human", "display_name": "Synthetic CEO B", "roles": {"company": ["CEO"]}}},
          "notes": "读隔离控制面测试：停在 0.2 的 scope（合成数据）"}
DEFAULTS = {"schema_version": POLICY_SCHEMA, "upstream_level": "formal",
            "confirmed_company_review_roles": ["CEO", "DOMAIN_DRI"],
            "cross_unit_reference": {"level": "stub", "show_title": True}, "pending_gates": "visible_objects_only"}


def _cmd(handler, **kwargs) -> dict:
    with control._connect() as conn:
        return handler(conn, SimpleNamespace(**{"actor": "test operator", "reason": "读隔离测试（合成数据）", **kwargs}))


def _refused(code: str, handler, **kwargs) -> str:
    with pytest.raises(control.ControlError) as refused:
        _cmd(handler, **kwargs)
    assert refused.value.code == code, refused.value.message
    return refused.value.message


def _seed(tmp: Path, label: str, spec: dict, *, on_03: bool = True) -> SimpleNamespace:
    """照 0.2 供给一个随机 tenant 的 scope、给每个主体签凭证，CEO 经 HTTP 建 Company；on_03 时建之前先原地升级到 0.3。"""
    (tmp / f"{label}.json").write_text(json.dumps(
        {**spec, "tenant_id": f"runtime-acceptance-read-policy-{label}-{uuid4().hex[:12]}"}, ensure_ascii=False),
        encoding="utf-8")
    patch = pytest.MonkeyPatch()
    patch.setattr(sys, "argv", ["provision.py", str(tmp / f"{label}.json"), str(tmp / f"out-{label}")])
    try:
        provision.main()
    finally:
        patch.undo()
    ids, tokens = _install(tmp / f"out-{label}", tmp)
    if not on_03:
        company = World(ids, tokens).create("ceo", "Company", "company", {"title": "合成公司 B"})["object_id"]
    else:
        assert upgrade(ids) == []
        company = World03(ids, tokens).act("ceo", "world_create_object", params={
            "domain_id": ids["domains"]["company"], "object_type": "Company",
            "payload": {"blocks": {}, "title": "合成公司"}})["object_id"]
    return SimpleNamespace(scope=ids["scope_id"], domain=ids["domains"], tokens=tokens, company=company,
                           pid={key: item["principal_id"] for key, item in ids["principals"].items()})


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    patch.setattr(provision, "DOCS", DOCS)
    db._close_pool()
    tmp = tmp_path_factory.mktemp("read-policy")
    try:
        yield SimpleNamespace(a=_seed(tmp, "a", SPEC), r=_seed(tmp, "r", SPEC), b=_seed(tmp, "b", SPEC_B, on_03=False))
    finally:
        db._close_pool()
        patch.undo()


def _content(tmp: Path, body: dict) -> str:
    path = tmp / f"read-policy-{uuid4().hex[:8]}.json"
    path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return str(path)


def _footprint(scope_id: str) -> dict[str, int]:
    """本 scope 的 auth_epoch、三张读隔离表与控制事件的行数。"""
    with control._connect() as conn:
        control._begin(conn, scope_id)
        counts = {table: conn.execute(f"SELECT count(*) AS n FROM {table} WHERE scope_id=%s",
                                      (scope_id,)).fetchone()["n"]
                  for table in (*TABLES, "gov_protocol_control_events")}
        counts["auth_epoch"] = conn.execute("SELECT auth_epoch FROM gov_scopes WHERE scope_id=%s",
                                            (scope_id,)).fetchone()["auth_epoch"]
        return counts


def _events(scope_id: str, event_type: str) -> list[dict]:
    with control._connect() as conn:
        control._begin(conn, scope_id)
        return [row["detail"] for row in conn.execute(
            "SELECT detail FROM gov_protocol_control_events WHERE scope_id=%s AND event_type=%s"
            " ORDER BY recorded_at, event_id", (scope_id, event_type)).fetchall()]


def _grant(scope, who: str, *, domain: str | None = None, object_id: str | None = None, level: str = "full",
           read_as: bool = False, until: datetime | None = None, **overrides) -> dict:
    until = until or datetime.now(timezone.utc) + timedelta(days=30)
    return _cmd(control.grant_read, **{
        "scope_id": scope.scope, "principal_id": scope.pid[who], "scope_wide": domain is None and object_id is None,
        "domain_id": domain, "object_id": object_id, "level": level, "read_as": read_as,
        "valid_until": until.isoformat(), **overrides})


def _read_scope(scope, who: str) -> policy.ReadScope | None:
    """读面会怎么装：这个主体凭自己的凭证开一个治理事务，栅栏之后调 load。"""
    with db.transaction(scope.tokens[who]) as (conn, ctx):
        return policy.load(conn, ctx)


# ------------------------------------------------------------------ 库结构与应用角色（应用角色那一轮）
def test_the_three_tables_force_row_security_and_only_the_control_plane_writes_them():
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        forced = conn.execute("SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class"
                              " WHERE relname = ANY(%s) AND relkind='r' ORDER BY relname", (list(TABLES),)).fetchall()
        policies = conn.execute("SELECT tablename, qual, with_check FROM pg_policies WHERE tablename = ANY(%s)"
                                " ORDER BY tablename", (list(TABLES),)).fetchall()
        triggers = conn.execute(
            """SELECT c.relname, t.tgname, p.proname FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                 JOIN pg_proc p ON p.oid=t.tgfoid WHERE c.relname = ANY(%s) AND NOT t.tgisinternal
                ORDER BY c.relname""", (list(TABLES),)).fetchall()
    assert forced == [(table, True, True) for table in sorted(TABLES)]
    assert [(table, with_check) for table, _, with_check in policies] == [
        (table, "gov_control_plane_on()") for table in sorted(TABLES)]
    assert all("gov_scope_matches(scope_id)" in qual and "gov_control_plane_on()" in qual for _, qual, _ in policies)
    assert triggers == [(table, f"trg_{table}_append_only", "gov_reject_mutation") for table in sorted(TABLES)]


def test_the_application_role_can_only_select_the_three_tables():
    with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
        assert conn.execute("SELECT NOT rolsuper AND NOT rolbypassrls FROM pg_roles WHERE rolname=current_user"
                            ).fetchone() == (True,)
        granted = {(table, verb) for table in TABLES for verb in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
                   if conn.execute("SELECT has_table_privilege(current_user, %s, %s)",
                                   (f"public.{table}", verb)).fetchone()[0]}
        assert granted == {(table, "SELECT") for table in TABLES}
        # 不在任何 scope 里时 RLS 一行都不给看。
        assert [conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in TABLES] == [0, 0, 0]
    writes = {
        "gov_read_policies": [
            "INSERT INTO gov_read_policies (scope_id, policy_seq, content, recorded_by, reason)"
            " VALUES (gen_random_uuid(), 1, '{\"mode\": \"enforce\"}', 'x', 'app role write')",
            "UPDATE gov_read_policies SET reason = 'changed by app role'", "DELETE FROM gov_read_policies"],
        "gov_read_grants": [
            "INSERT INTO gov_read_grants (scope_id, grantee_id, target_kind, level, valid_until, actor_label, reason)"
            " VALUES (gen_random_uuid(), gen_random_uuid(), 'scope', 'full', now() + interval '1 day', 'x',"
            " 'app role write')",
            "UPDATE gov_read_grants SET valid_until = now() + interval '10 years'", "DELETE FROM gov_read_grants"],
        "gov_read_grant_revocations": [
            "INSERT INTO gov_read_grant_revocations (scope_id, grant_id, actor_label, reason)"
            " VALUES (gen_random_uuid(), gen_random_uuid(), 'x', 'app role write')",
            "UPDATE gov_read_grant_revocations SET reason = 'changed by app role'",
            "DELETE FROM gov_read_grant_revocations"],
    }
    for statements in writes.values():
        for statement in statements:
            with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
                conn.execute("SELECT set_config('app.gov_control_plane', 'on', true)")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    conn.execute(statement)


# ------------------------------------------------------------------ install-read-policy
@pytest.mark.owner
def test_install_read_policy_appends_a_version_and_records_a_control_event(world, tmp_path):
    a = world.a
    before = _footprint(a.scope)
    first = _cmd(control.install_read_policy, scope_id=a.scope,
                 content_json=_content(tmp_path, {"schema_version": POLICY_SCHEMA, "mode": "shadow"}))
    second = _cmd(control.install_read_policy, scope_id=a.scope, reason="切到 enforce，公司域只给 stub",
                  content_json=_content(tmp_path, {**DEFAULTS, "mode": "enforce", "upstream_level": "stub"}))
    seqs = (before["gov_read_policies"] + 1, before["gov_read_policies"] + 2)
    assert (first["policy_seq"], second["policy_seq"]) == seqs
    assert (first["auth_epoch"], second["auth_epoch"]) == (before["auth_epoch"] + 1, before["auth_epoch"] + 2)
    with control._connect() as conn:
        control._begin(conn, a.scope)
        rows = conn.execute("SELECT policy_seq, content, recorded_by, reason FROM gov_read_policies"
                            " WHERE scope_id=%s AND policy_seq = ANY(%s) ORDER BY policy_seq",
                            (a.scope, list(seqs))).fetchall()
    assert rows == [
        {"policy_seq": seqs[0], "content": {**DEFAULTS, "mode": "shadow"}, "recorded_by": "test operator",
         "reason": "读隔离测试（合成数据）"},
        {"policy_seq": seqs[1], "content": {**DEFAULTS, "mode": "enforce", "upstream_level": "stub"},
         "recorded_by": "test operator", "reason": "切到 enforce，公司域只给 stub"}]
    events = _events(a.scope, "install_read_policy")[-2:]
    assert events == [
        {"policy_seq": seqs[0], "mode": "shadow", "content_sha256": canon.digest(rows[0]["content"]),
         "auth_epoch": first["auth_epoch"], "reason": "读隔离测试（合成数据）"},
        {"policy_seq": seqs[1], "mode": "enforce", "content_sha256": canon.digest(rows[1]["content"]),
         "auth_epoch": second["auth_epoch"], "reason": "切到 enforce，公司域只给 stub"}]
    assert (first["content_sha256"], second["content_sha256"]) == tuple(e["content_sha256"] for e in events)


@pytest.mark.owner
def test_install_read_policy_refuses_bad_input_and_changes_nothing(world, tmp_path):
    a = world.a
    before = _footprint(a.scope)
    for body in ({**DEFAULTS, "mode": "enforce", "fence": "rls"}, {**DEFAULTS, "mode": "off"}, {**DEFAULTS},
                 {**DEFAULTS, "mode": "enforce", "upstream_level": "full"}):
        _refused("INVALID_REQUEST", control.install_read_policy, scope_id=a.scope, content_json=_content(tmp_path, body))
    good = _content(tmp_path, {"schema_version": POLICY_SCHEMA, "mode": "shadow"})
    _refused("INVALID_REQUEST", control.install_read_policy, scope_id=a.scope, content_json=good, reason="太短")
    _refused("INVALID_REQUEST", control.install_read_policy, scope_id=a.scope, content_json=good, actor="  ")
    _refused("SCOPE_NOT_FOUND", control.install_read_policy, scope_id=str(uuid4()), content_json=good)
    assert _footprint(a.scope) == before


@pytest.mark.owner
def test_install_read_policy_only_takes_a_scope_whose_world_objects_are_all_on_0_3(world, tmp_path):
    b = world.b
    good = _content(tmp_path, {"schema_version": POLICY_SCHEMA, "mode": "shadow"})
    before = _footprint(b.scope)
    assert "support registry" in _refused("PROTOCOL_NOT_SUPPORTED", control.install_read_policy, scope_id=b.scope,
                                          content_json=good)
    assert _footprint(b.scope) == before
    # 有了 0.3 的支持登记，绑在 0.2 的 Company 仍挡住它。
    _cmd(control.set_registry, scope_id=b.scope, protocol_id="tkos.world", contract_version="tkos.world/0.3",
         content_json=str(DOCS / "runtime-world-support-0.3.json"))
    before = _footprint(b.scope)
    assert "1 at tkos.world/0.2" in _refused("PROTOCOL_NOT_SUPPORTED", control.install_read_policy, scope_id=b.scope,
                                             content_json=good)
    assert _footprint(b.scope) == before


# ------------------------------------------------------------------ grant-read、revoke-read、list-read-grants
@pytest.mark.owner
def test_grants_take_effect_in_the_next_transaction_and_end_by_expiry_or_revocation(world, tmp_path):
    a = world.a
    _cmd(control.install_read_policy, scope_id=a.scope,
         content_json=_content(tmp_path, {"schema_version": POLICY_SCHEMA, "mode": "shadow"}))
    before = _footprint(a.scope)
    brief = _grant(a, "dri", domain=a.domain["ops"], level="stub",
                   until=datetime.now(timezone.utc) + timedelta(seconds=5))
    assert dict(_read_scope(a, "dri").domain_levels) == {a.domain["ops"]: Access.STUB}
    to_eo = _grant(a, "ic-ops", domain=a.domain["eo"], level="formal")
    to_company = _grant(a, "ic-ops", object_id=a.company, level="full")
    service = _grant(a, "svc", level="stub", read_as=True)
    assert (to_eo["target_kind"], to_eo["domain_id"], to_eo["object_id"], to_eo["level"], to_eo["read_as"]) == (
        "domain", a.domain["eo"], None, "formal", False)
    assert (to_company["target_kind"], to_company["object_id"]) == ("object", a.company)
    assert (service["target_kind"], service["domain_id"], service["read_as"]) == ("scope", None, True)
    after = _footprint(a.scope)
    assert after["gov_read_grants"] - before["gov_read_grants"] == 4
    assert after["auth_epoch"] == before["auth_epoch"]  # 只放宽，不推进
    issued = _events(a.scope, "read_grant_issued")[-4:]
    assert issued == [{**{key: value for key, value in g.items() if key not in ("scope_id", "control_event_id")},
                       "reason": "读隔离测试（合成数据）"} for g in (brief, to_eo, to_company, service)]

    seen = _read_scope(a, "ic-ops")
    assert (seen.member_domains, seen.company_domain, seen.scope_level) == (
        frozenset({a.domain["ops"]}), a.domain["company"], Access.NONE)
    assert (dict(seen.domain_levels), dict(seen.object_levels)) == ({a.domain["eo"]: Access.FORMAL},
                                                                   {a.company: Access.FULL})
    assert policy.access(seen, {"object_id": a.company, "domain_id": a.domain["company"],
                                "object_type": "Company"}) is Access.FULL
    assert _read_scope(a, "svc").scope_level is Access.STUB

    while datetime.now(timezone.utc) <= datetime.fromisoformat(brief["valid_until"]):
        time.sleep(0.2)
    assert dict(_read_scope(a, "dri").domain_levels) == {}
    revoked = _cmd(control.revoke_read, scope_id=a.scope, grant_id=to_eo["grant_id"], reason="单元乙不再承接甲的问题")
    assert revoked["auth_epoch"] == after["auth_epoch"] + 1
    assert _events(a.scope, "read_grant_revoked")[-1] == {
        "grant_id": to_eo["grant_id"], "grantee_id": a.pid["ic-ops"], "auth_epoch": revoked["auth_epoch"],
        "reason": "单元乙不再承接甲的问题"}
    seen = _read_scope(a, "ic-ops")
    assert (dict(seen.domain_levels), dict(seen.object_levels)) == ({}, {a.company: Access.FULL})

    listed = {g["grant_id"]: g for g in _cmd(control.list_read_grants, scope_id=a.scope, principal_id=None)["grants"]}
    assert {key: listed[g["grant_id"]]["status"] for key, g in (
        ("to_eo", to_eo), ("to_company", to_company), ("service", service), ("brief", brief))} == {
        "to_eo": "revoked", "to_company": "in_force", "service": "in_force", "brief": "expired"}
    assert (listed[to_eo["grant_id"]]["revoked_by"], listed[to_eo["grant_id"]]["revoke_reason"]) == (
        "test operator", "单元乙不再承接甲的问题")
    assert listed[brief["grant_id"]]["revoked_at"] is None
    only = _cmd(control.list_read_grants, scope_id=a.scope, principal_id=a.pid["ic-ops"])["grants"]
    assert {g["grant_id"] for g in only} >= {to_eo["grant_id"], to_company["grant_id"]}
    assert {g["grantee_id"] for g in only} == {a.pid["ic-ops"]}

    before = _footprint(a.scope)
    for grant_id, scope_id in ((to_eo["grant_id"], a.scope), (brief["grant_id"], a.scope),
                               (to_company["grant_id"], world.b.scope), (str(uuid4()), a.scope)):
        _refused("GRANT_NOT_FOUND", control.revoke_read, scope_id=scope_id, grant_id=grant_id)
    _refused("INVALID_REQUEST", control.revoke_read, scope_id=a.scope, grant_id="not-a-uuid")
    _refused("INVALID_REQUEST", control.revoke_read, scope_id=a.scope, grant_id=service["grant_id"], reason="短")
    assert _footprint(a.scope) == before


@pytest.mark.owner
def test_grant_read_refusals_change_nothing(world):
    a, b = world.a, world.b
    before = _footprint(a.scope)
    past = datetime.now(timezone.utc) - timedelta(minutes=1)
    for code, who, options in (
            ("INVALID_REQUEST", "svc", {"domain": a.domain["eo"], "read_as": True}),  # 代读只给 scope 级
            ("INVALID_REQUEST", "ic", {"read_as": True}),  # 代读只给 Agent
            ("INVALID_REQUEST", "ic", {"until": past}),
            ("INVALID_REQUEST", "ic", {"valid_until": "2099-01-01T00:00:00"}),  # 没带时区
            ("INVALID_REQUEST", "ic", {"valid_until": "next month"}),
            ("INVALID_REQUEST", "ic", {"principal_id": "not-a-uuid"}),
            ("INVALID_REQUEST", "ic", {"reason": "短"}),
            ("PRINCIPAL_NOT_FOUND", "ic", {"principal_id": b.pid["ceo"]}),
            ("DOMAIN_NOT_FOUND", "ic", {"domain": b.domain["company"]}),
            ("OBJECT_NOT_FOUND", "ic", {"object_id": b.company})):
        with pytest.raises(control.ControlError) as refused:
            _grant(a, who, **options)
        assert refused.value.code == code, (options, refused.value.message)
    assert _footprint(a.scope) == before


@pytest.mark.owner
def test_the_tables_are_append_only_even_for_the_owner(world, tmp_path):
    a = world.a
    _cmd(control.install_read_policy, scope_id=a.scope,
         content_json=_content(tmp_path, {"schema_version": POLICY_SCHEMA, "mode": "shadow"}))
    grant = _grant(a, "ic", domain=a.domain["ops"], level="stub")
    _cmd(control.revoke_read, scope_id=a.scope, grant_id=grant["grant_id"])
    for statement in ("UPDATE gov_read_policies SET reason='rewritten by owner' WHERE scope_id=%s",
                      "DELETE FROM gov_read_policies WHERE scope_id=%s",
                      "UPDATE gov_read_grants SET valid_until=valid_until + interval '1 year' WHERE scope_id=%s",
                      "DELETE FROM gov_read_grants WHERE scope_id=%s",
                      "UPDATE gov_read_grant_revocations SET reason='rewritten by owner' WHERE scope_id=%s",
                      "DELETE FROM gov_read_grant_revocations WHERE scope_id=%s"):
        with control._connect() as conn:
            control._begin(conn, a.scope)
            with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
                conn.execute(statement, (a.scope,))


# ------------------------------------------------------------------ read-policy-report
@pytest.mark.owner
def test_read_policy_report_on_two_units_and_the_company_domain(world, tmp_path):
    r = world.r
    company, eo, ops = (r.domain[key] for key in ("company", "eo", "ops"))
    _cmd(control.install_read_policy, scope_id=r.scope,
         content_json=_content(tmp_path, {"schema_version": POLICY_SCHEMA, "mode": "shadow"}))
    _grant(r, "ic-ops", domain=eo, level="formal")
    _grant(r, "svc", level="stub")
    _grant(r, "ic", object_id=r.company, level="full")
    before = _footprint(r.scope)
    report = _cmd(control.read_policy_report, scope_id=r.scope)
    assert _footprint(r.scope) == before
    assert report["policy"] == {**DEFAULTS, "mode": "shadow"}
    assert {d["domain_id"]: d["name"] for d in report["domains"]} == {
        company: "合成公司域", eo: "单元甲（合成）", ops: "单元乙（合成）"}
    expected = {
        "ceo": {company: "full", eo: "full", ops: "full"},
        "dri": {company: "formal", eo: "full", ops: "none"},
        "ic": {company: "formal", eo: "full", ops: "none"},
        "ic-ops": {company: "formal", eo: "formal", ops: "full"},
        "svc": {company: "formal", eo: "full", ops: "stub"},  # scope 级 stub 低于公司域的 formal
    }
    by_id = {p["principal_id"]: p for p in report["principals"]}
    assert {key: by_id[r.pid[key]]["levels"] for key in expected} == expected
    assert len(by_id) == len(expected)
    assert {key: by_id[r.pid[key]]["object_grants"] for key in expected} == {
        "ceo": {}, "dri": {}, "ic": {r.company: "full"}, "ic-ops": {}, "svc": {}}
    lost = {item["principal_id"]: {d["domain_id"]: d["level"] for d in item["domains"]} for item in report["would_lose"]}
    assert lost == {r.pid[key]: {domain: level for domain, level in levels.items() if level != "full"}
                    for key, levels in expected.items() if key != "ceo"}

    _cmd(control.install_read_policy, scope_id=r.scope,
         content_json=_content(tmp_path, {"schema_version": POLICY_SCHEMA, "mode": "enforce", "upstream_level": "stub"}))
    again = _cmd(control.read_policy_report, scope_id=r.scope)
    assert again["policy_seq"] == report["policy_seq"] + 1
    assert {p["principal_id"]: p["levels"][company] for p in again["principals"]} == {
        r.pid["ceo"]: "full", r.pid["dri"]: "stub", r.pid["ic"]: "stub", r.pid["ic-ops"]: "stub",
        r.pid["svc"]: "stub"}


# ------------------------------------------------------------------ 没有策略行的 scope
@pytest.mark.owner
def test_a_scope_without_a_policy_row_is_untouched(world):
    b = world.b
    assert _read_scope(b, "ceo") is None
    _refused("READ_POLICY_NOT_INSTALLED", control.read_policy_report, scope_id=b.scope)
    assert _cmd(control.list_read_grants, scope_id=b.scope, principal_id=None)["grants"] == []
    counts = _footprint(b.scope)
    assert [counts[table] for table in TABLES] == [0, 0, 0]
    for event_type in ("install_read_policy", "read_grant_issued", "read_grant_revoked"):
        assert _events(b.scope, event_type) == []
    # 照旧：scope 内有生效指派就能读 Company。
    assert World({}, {"ceo": b.tokens["ceo"]}).read(b.company)["business"]["object_id"] == b.company
