"""结构核心写库与控制面两条命令（ADR-0022 第 2 步），在隔离库上测。

两个随机 tenant 的 scope，都用 provision.py --contract-version tkos.world/0.3 直接按 0.3 供给，控制面装 0.3 的材料。A 装
ADR-0022 的默认结构策略（交给结构核心），B 不装（三个旧脚本仍是写入方）。A：公司、E&O、运营三个域，公司域的 CEO、E&O
的 DOMAIN_DRI、运营的一位 IC、公司域一个 Agent。B：公司域与它的 CEO。

对照值不从被测函数推：写完另开事务重读名册，历史行与步骤逐项对；旧脚本从 deploy/world-02/ 按路径加载、直接调。
装材料与读库走控制面（迁移所有者），标 owner；结构接口那个入口用应用角色的连接。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from pydantic import TypeAdapter
import pytest

from memory_service_runtime.governed import canon, control, db, world_roster, world_v03_upgrade
from memory_service_runtime.governed import world_structure as structure
from memory_service_runtime.governed.errors import GovernedError
from memory_service_runtime.governed.world_structure_models import (
    INTERFACE_VERSION, POLICY_SCHEMA, Intent, Step, StructureRequest,
)
from tests.test_world_v03_lifecycle_db import DOCS, _run

pytestmark = [pytest.mark.db, pytest.mark.owner]
WORLD_02 = Path(__file__).resolve().parents[1] / "deploy" / "world-02"
V03 = "tkos.world/0.3"
EVERYTHING = ["add_principal", "grant_role", "revoke_role", "set_role_expiry", "create_domain"]


def _script(name: str):
    spec = importlib.util.spec_from_file_location(f"world_02_{name}", WORLD_02 / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


provision, add_principals, change_roles, add_domains = (
    _script(name) for name in ("provision", "add_principals", "change_roles", "add_domains"))

SPEC_A = {"domains": {"company": "合成公司域", "eo": "E&O（合成）", "ops": "运营（合成）"},
          "principals": {"ceo": {"type": "human", "display_name": "Synthetic CEO", "roles": {"company": ["CEO"]}},
                         "dri": {"type": "human", "display_name": "Synthetic E&O DRI", "roles": {"eo": ["DOMAIN_DRI"]}},
                         "ic": {"type": "human", "display_name": "Synthetic IC", "roles": {"ops": ["IC"]}},
                         "bot": {"type": "agent", "display_name": "Synthetic bot", "roles": {"company": ["AGENT"]}}},
          "notes": "结构核心测试：交给结构核心的 scope（合成数据）"}
SPEC_B = {"domains": {"company": "合成公司域 B"},
          "principals": {"ceo": {"type": "human", "display_name": "Synthetic CEO B", "roles": {"company": ["CEO"]}}},
          "notes": "结构核心测试：没交接的 scope（合成数据）"}


def _provision(tmp: Path, label: str, spec: dict, *, materials: bool = True) -> dict:
    """按 0.3 供给一个随机 tenant 的 scope；materials 为假时不装 0.3 的 profile、创建策略、支持登记与激活策略。"""
    out = tmp / f"out-{label}"
    (tmp / f"{label}.json").write_text(json.dumps(
        {**spec, "tenant_id": f"runtime-acceptance-world-structure-{label}-{uuid4().hex[:12]}"}, ensure_ascii=False),
        encoding="utf-8")
    patch = pytest.MonkeyPatch()
    patch.setattr(sys, "argv", ["provision.py", str(tmp / f"{label}.json"), str(out), "--contract-version", V03])
    try:
        provision.main()
    finally:
        patch.undo()
    ids = json.loads((out / "ids.json").read_text(encoding="utf-8"))
    scope = ids["scope_id"]
    if not materials:
        return ids
    _run(control.install_profile, scope_id=scope, profile_json=str(DOCS / "contracts/world-profile-0.3.json"),
         contract_file=str(DOCS / "contracts/tkos-world-0.3.md"),
         world_registry_file=str(DOCS / "contracts/world-registry-0.3.json"))
    _run(control.install_policy, scope_id=scope, domain_id=None, content_json=str(out / "scope-policy.json"))
    _run(control.set_registry, scope_id=scope, protocol_id="tkos.world", contract_version=V03,
         content_json=str(DOCS / "runtime-world-support-0.3.json"))
    for domain_id in ids["domains"].values():
        _run(control.install_activation_policy, scope_id=scope, domain_id=domain_id,
             content_json=str(out / f"activation-{domain_id}.json"))
    return ids


def _policy_file(tmp: Path, ids: dict) -> Path:
    path = tmp / f"structure-policy-{ids['scope_id']}.json"
    path.write_text(json.dumps({"schema_version": POLICY_SCHEMA, "grants": [
        {"holder": {"domain_id": ids["domains"]["company"], "role": "CEO"}, "operations": EVERYTHING},
        {"holder": {"domain_id": ids["domains"]["eo"], "role": "DOMAIN_DRI"}, "operations": EVERYTHING[:4]}],
        "notes": "ADR-0022 本人定的默认结构策略"}), encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    patch.setattr(provision, "DOCS", DOCS)
    tmp = tmp_path_factory.mktemp("world-structure")
    try:
        a, b = _provision(tmp, "a", SPEC_A), _provision(tmp, "b", SPEC_B)
        installed = _run(control.install_structure_policy, scope_id=a["scope_id"],
                         content_json=str(_policy_file(tmp, a)))
        yield SimpleNamespace(a=a, b=b, tmp=tmp, installed=installed,
                              pid={key: p["principal_id"] for key, p in a["principals"].items()},
                              domain=a["domains"])
    finally:
        patch.undo()


def _intent(body: dict):
    return TypeAdapter(Intent).validate_python(body)


def _scope(ids: dict) -> SimpleNamespace:
    return SimpleNamespace(scope_id=ids["scope_id"], tenant_id=ids["tenant_id"], company_id=ids["company_id"])


def _apply(ids: dict, **kwargs) -> dict:
    with control._connect() as conn:
        control._begin(conn, ids["scope_id"])
        return structure.apply_as_control_plane(conn, ids["scope_id"], label="test operator", **kwargs)


def _handmade(ids: dict, steps: list[dict], *, selection: dict | None = None, after_digest: str | None = None,
              change_id: str | None = None) -> StructureRequest:
    """不经 prepare 拼一份摘要自洽的请求：那一片与两个摘要照名册算，除非另给。"""
    roster, parsed = _roster(ids), TypeAdapter(list[Step]).validate_python(steps)
    touched = structure.selection(roster, parsed)
    ref = selection or {"domain_ids": sorted(touched.domain_ids), "principal_ids": sorted(touched.principal_ids)}
    sliced = world_roster.Selection(frozenset(ref["domain_ids"]), frozenset(ref["principal_ids"]), "current")
    body = {"interface_version": INTERFACE_VERSION, "scope_id": ids["scope_id"], "actor_principal_id": None,
            "change_id": change_id or str(uuid4()), "steps": [step.model_dump(mode="json") for step in parsed],
            "reason": "手工拼的请求", "baseline": {
                "selection": ref, "before_digest": world_roster.digest(roster, sliced),
                "after_digest": after_digest or world_roster.digest(structure.apply_steps(roster, parsed), sliced)}}
    return StructureRequest.model_validate({**body, "digest": canon.digest(body)})


def _roster(ids: dict) -> world_roster.Roster:
    with control._connect() as conn:
        control._begin(conn, ids["scope_id"])
        return world_roster.load(conn, _scope(ids))


def _held(ids: dict, principal_id: str, domain_id: str, role: str) -> str:
    """名册里这个人在这个域持这个角色、生效的那条指派的 id。"""
    roster = _roster(ids)
    [found] = [item.assignment_id for item in roster.assignments
               if (item.principal_id, item.domain_id, item.role) == (principal_id, domain_id, role)
               and roster.status(item) == "in_force"]
    return found


def _footprint(ids: dict) -> dict[str, int]:
    """本 scope 的 auth_epoch，以及结构核心会碰的每张表、控制事件在本 scope 的行数。"""
    scope = ids["scope_id"]
    with control._connect() as conn:
        control._begin(conn, scope)
        counts = {table: conn.execute(f"SELECT count(*) AS n FROM {table} WHERE scope_id=%s", (scope,)).fetchone()["n"]
                  for table in ("gov_principals", "gov_role_assignments", "gov_domains", "gov_activation_policies",
                                "gov_structure_changes", "gov_roster_history", "gov_structure_policies",
                                "gov_protocol_control_events")}
        counts["auth_epoch"] = conn.execute("SELECT auth_epoch FROM gov_scopes WHERE scope_id=%s",
                                            (scope,)).fetchone()["auth_epoch"]
        return counts


def _history(ids: dict, change_id: str) -> list[dict]:
    with control._connect() as conn:
        control._begin(conn, ids["scope_id"])
        return conn.execute("SELECT table_name, row_id, op, old_row, new_row FROM gov_roster_history"
                            " WHERE scope_id=%s AND change_id=%s ORDER BY history_seq",
                            (ids["scope_id"], change_id)).fetchall()


def _moment(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)


def _expected_history(request: StructureRequest) -> list[tuple]:
    """每个加人、授、撤、改到期的步骤正好一行历史：表、行 id、操作，以及这一步该改动的那几列改前改后。"""
    rows = []
    for step in request.steps:
        if step.step == "add_principal":
            rows.append(("gov_principals", step.principal_id, "INSERT", None,
                         {"principal_type": step.principal_type, "display_name": step.display_name, "active": True}))
        elif step.step == "grant_role":
            rows.append(("gov_role_assignments", step.assignment_id, "INSERT", None,
                         {"principal_id": step.principal_id, "domain_id": step.domain_id, "role": step.role,
                          "active": True, "valid_to": step.valid_to}))
        elif step.step == "revoke_role":
            rows.append(("gov_role_assignments", step.assignment_id, "UPDATE", {"active": True}, {"active": False}))
        elif step.step == "set_role_expiry":
            rows.append(("gov_role_assignments", step.assignment_id, "UPDATE", None, {"valid_to": step.valid_to}))
    return rows


def _as_written(row: dict | None, keys) -> dict | None:
    if row is None:
        return None
    return {key: _moment(row[key]) if key == "valid_to" else row[key] for key in keys}


def _check_written(ids: dict, result: dict, before: dict[str, int]) -> StructureRequest:
    request = StructureRequest.model_validate(result["request"])
    change = result["change"]
    assert result["dry_run"] is False and result["replayed"] is False
    assert world_roster.digest(_roster(ids), structure.selection_of(request.baseline.selection)) \
        == request.baseline.after_digest
    after = _footprint(ids)
    assert change["auth_epoch"] == before["auth_epoch"] + 1 == after["auth_epoch"]
    assert (change["change_id"], change["request_digest"], change["channel"], change["actor"]) == (
        request.change_id, request.digest, "control_plane", {"control_plane": "test operator"})
    history = _history(ids, request.change_id)
    expected = _expected_history(request)
    assert [(row["table_name"], str(row["row_id"]), row["op"]) for row in history] == [item[:3] for item in expected]
    for row, (_, _, op, old, new) in zip(history, expected):
        assert _as_written(row["new_row"], new) == new
        if op == "UPDATE" and old is not None:
            assert _as_written(row["old_row"], old) == old
    created = [step for step in request.steps if step.step == "create_domain"]
    assert after["gov_domains"] - before["gov_domains"] == len(created)
    assert after["gov_activation_policies"] - before["gov_activation_policies"] == len(created)
    assert after["gov_roster_history"] - before["gov_roster_history"] == len(expected)
    return request


# ------------------------------------------------------------------ 每种步骤写完读回等于请求答应的
def test_each_kind_of_change_writes_what_its_request_promised(world):
    a, pid, domain = world.a, world.pid, world.domain
    later = (datetime.now(timezone.utc) + timedelta(days=30)).replace(microsecond=0)

    before = _footprint(a)
    added = _apply(a, change=_intent({"intent": "add_principal", "principal_type": "human",
                                      "display_name": "Synthetic newcomer", "roles": [
                                          {"domain_id": domain["eo"], "role": "IC"},
                                          {"domain_id": domain["ops"], "role": "VERIFIER", "valid_to": later.isoformat()}]}),
                   reason="新同事入职，E&O 做 IC，运营做验收")
    request = _check_written(a, added, before)
    newcomer = request.steps[0].principal_id
    assert [item["display_name"] for item in world_roster.view(
        _roster(a), world_roster.Selection(principal_ids=frozenset({newcomer})))["principals"]] == ["Synthetic newcomer"]

    before = _footprint(a)
    moved = _apply(a, change=_intent({"intent": "change_roles", "revoke": [_held(a, pid["ic"], domain["ops"], "IC")],
                                      "grant": [{"principal_id": pid["ic"], "domain_id": domain["eo"], "role": "IC"}]}),
                   reason="IC 从运营调到 E&O")
    assert [step.step for step in _check_written(a, moved, before).steps] == ["revoke_role", "grant_role"]

    before = _footprint(a)
    redated = _apply(a, change=_intent({"intent": "change_roles", "set_expiry": [
        {"assignment_id": _held(a, newcomer, domain["eo"], "IC"), "valid_to": later.isoformat()}]}),
        reason="试用期到下个月为止")
    _check_written(a, redated, before)

    before = _footprint(a)
    created = _apply(a, change=_intent({"intent": "create_domain", "name": "合成新能力域", "roles": [
        {"principal_id": pid["ceo"], "role": "CEO"}, {"principal_id": pid["ic"], "role": "IC"}]}),
        reason="新增一个能力域")
    request = _check_written(a, created, before)
    step = request.steps[0]
    with control._connect() as conn:
        control._begin(conn, a["scope_id"])
        [policy] = conn.execute("SELECT policy_id, policy_seq, content, recorded_by FROM gov_activation_policies"
                                " WHERE scope_id=%s AND domain_id=%s",
                                (a["scope_id"], step.domain_id)).fetchall()
        name = conn.execute("SELECT name FROM gov_domains WHERE domain_id=%s", (step.domain_id,)).fetchone()["name"]
    assert (str(policy["policy_id"]), policy["policy_seq"], policy["content"], policy["recorded_by"], name) == (
        step.policy_id, 1, world_v03_upgrade.activation_policy(), None, "合成新能力域")


def test_the_same_request_again_returns_the_first_result_and_writes_nothing(world):
    a, pid, domain = world.a, world.pid, world.domain
    dry = _apply(a, change=_intent({"intent": "change_roles", "grant": [
        {"principal_id": pid["dri"], "domain_id": domain["ops"], "role": "VERIFIER"}]}), reason="DRI 兼运营验收",
        dry_run=True)
    request = StructureRequest.model_validate(dry["request"])
    first = _apply(a, request=request)
    footprint = _footprint(a)
    again = _apply(a, request=request)
    assert again["replayed"] is True and first["replayed"] is False
    assert again["change"] == first["change"] and again["request"] == first["request"]
    assert _footprint(a) == footprint


def test_a_roster_changed_since_prepare_conflicts_and_writes_nothing(world):
    a, pid, domain = world.a, world.pid, world.domain
    dry = _apply(a, change=_intent({"intent": "change_roles", "grant": [
        {"principal_id": pid["dri"], "domain_id": domain["company"], "role": "MISSION_DRI"}]}),
        reason="DRI 在公司域带一个 Mission", dry_run=True)
    _apply(a, change=_intent({"intent": "change_roles", "grant": [
        {"principal_id": pid["dri"], "domain_id": domain["company"], "role": "VERIFIER"}]}),
        reason="DRI 先在公司域做验收")
    footprint = _footprint(a)
    with pytest.raises(GovernedError) as refused:
        _apply(a, request=StructureRequest.model_validate(dry["request"]))
    assert refused.value.code == "VERSION_CONFLICT"
    assert _footprint(a) == footprint


def test_a_request_is_refused_when_the_assignment_it_would_revoke_has_changed(world):
    a, pid, domain = world.a, world.pid, world.domain
    granted = _apply(a, change=_intent({"intent": "change_roles", "grant": [
        {"principal_id": pid["dri"], "domain_id": domain["ops"], "role": "IC"}]}), reason="DRI 在运营做 IC")
    assignment = granted["request"]["steps"][0]["assignment_id"]
    dry = _apply(a, change=_intent({"intent": "change_roles", "revoke": [assignment]}), reason="撤掉 DRI 在运营的 IC",
                 dry_run=True)
    later = (datetime.now(timezone.utc) + timedelta(days=7)).replace(microsecond=0)
    _apply(a, change=_intent({"intent": "change_roles", "set_expiry": [
        {"assignment_id": assignment, "valid_to": later.isoformat()}]}), reason="先改成一周后到期")
    footprint = _footprint(a)
    with pytest.raises(GovernedError) as refused:
        _apply(a, request=StructureRequest.model_validate(dry["request"]))
    assert refused.value.code == "VERSION_CONFLICT"
    assert _footprint(a) == footprint


def test_commit_judges_a_handmade_request_like_any_other(world):
    a, pid, domain = world.a, world.pid, world.domain
    grant = {"step": "grant_role", "assignment_id": str(uuid4()), "principal_id": pid["ic"],
             "domain_id": domain["company"], "role": "OWNER", "valid_to": None}
    footprint = _footprint(a)
    for code, request in (
            ("INVALID_REQUEST", _handmade(a, [{**grant, "role": "AGENT"}])),  # 规矩不成立
            ("INVALID_REQUEST", _handmade(a, [grant], selection={"domain_ids": [], "principal_ids": []})),
            ("VERSION_CONFLICT", _handmade(a, [grant], after_digest="0" * 64))):
        with pytest.raises(GovernedError) as refused:
            _apply(a, request=request)
        assert refused.value.code == code
        assert _footprint(a) == footprint
    first = _handmade(a, [grant])
    assert _apply(a, request=first)["replayed"] is False

    footprint = _footprint(a)
    other = _handmade(a, [{**grant, "assignment_id": str(uuid4()), "role": "VERIFIER"}], change_id=first.change_id)
    with pytest.raises(GovernedError) as refused:
        _apply(a, request=other)
    assert refused.value.code == "IDEMPOTENCY_CONFLICT"
    assert _footprint(a) == footprint


def test_a_write_that_differs_from_the_promise_commits_nothing(world, monkeypatch):
    a = world.a
    footprint = _footprint(a)
    monkeypatch.setattr(structure, "_write", lambda *args: None)
    with pytest.raises(GovernedError) as refused:
        _apply(a, change=_intent({"intent": "change_roles", "grant": [
            {"principal_id": world.pid["ic"], "domain_id": world.domain["company"], "role": "MISSION_DRI"}]}),
            reason="写库没照步骤写")
    assert (refused.value.code, refused.value.status) == ("STRUCTURE_WRITE_MISMATCH", 500)
    assert _footprint(a) == footprint


def test_a_dry_run_shows_before_and_after_and_writes_nothing(world):
    a, pid, domain = world.a, world.pid, world.domain
    footprint = _footprint(a)
    dry = _apply(a, change=_intent({"intent": "change_roles", "grant": [
        {"principal_id": pid["ic"], "domain_id": domain["company"], "role": "IC"}]}), reason="IC 进公司域", dry_run=True)
    assert _footprint(a) == footprint
    assert dry["before"]["digest"] == dry["request"]["baseline"]["before_digest"]
    assert dry["after"]["digest"] == dry["request"]["baseline"]["after_digest"]
    assert {(item["principal"]["principal_id"], item["role"]) for item in dry["after"]["assignments"]} - {
        (item["principal"]["principal_id"], item["role"]) for item in dry["before"]["assignments"]} == {(pid["ic"], "IC")}


def test_a_domain_is_created_only_where_the_default_contract_is_0_3(world):
    bare = _provision(world.tmp, "bare", SPEC_B, materials=False)
    policy = world.tmp / "structure-policy-bare.json"
    policy.write_text(json.dumps({"schema_version": POLICY_SCHEMA, "grants": [
        {"holder": {"domain_id": bare["domains"]["company"], "role": "CEO"}, "operations": EVERYTHING}]}),
        encoding="utf-8")
    _run(control.install_structure_policy, scope_id=bare["scope_id"], content_json=str(policy))
    ceo = bare["principals"]["ceo"]["principal_id"]
    footprint = _footprint(bare)
    for dry_run in (True, False):
        with pytest.raises(GovernedError) as refused:
            _apply(bare, change=_intent({"intent": "create_domain", "name": "合成域（没装 0.3）", "roles": [
                {"principal_id": ceo, "role": "CEO"}]}), reason="没装 0.3 材料的 scope 上建域", dry_run=dry_run)
        assert refused.value.code == "PROTOCOL_NOT_SUPPORTED", dry_run
    assert _footprint(bare) == footprint
    granted = _apply(bare, change=_intent({"intent": "change_roles", "grant": [
        {"principal_id": ceo, "domain_id": bare["domains"]["company"], "role": "VERIFIER"}]}),
        reason="改角色不看契约版本")
    assert granted["replayed"] is False


# ------------------------------------------------------------------ 结构接口那个入口：应用角色、本人与确认原话
def _app_transaction(ids: dict):
    conn = psycopg.connect(os.environ["APP_DATABASE_URL"], row_factory=dict_row)
    conn.execute("SELECT set_config('app.governed_scope_id', %s, true)", (ids["scope_id"],))
    db.set_write_capability(conn)
    return conn


def test_a_person_s_change_records_who_and_their_words_under_the_application_role(world):
    a, pid, domain = world.a, world.pid, world.domain
    ceo = structure.Person(pid["ceo"], {"mode": "current_dialogue", "decision": "confirm", "text": "确认，建这个域"})
    before = _footprint(a)
    with _app_transaction(a) as conn:
        policy, roster = structure.current_policy(conn, a["scope_id"]), world_roster.load(conn, _scope(a))
        request = structure.prepare(policy, roster, ceo, _intent({"intent": "create_domain", "name": "合成本人建的域",
                                                                  "roles": [{"principal_id": pid["ceo"], "role": "CEO"}]}),
                                    "CEO 自己建一个域并在里面任 CEO", change_id=str(uuid4()))
        outcome = structure.commit(conn, a["scope_id"], request, ceo)
    assert outcome.replayed is False
    assert (outcome.change["channel"], outcome.change["actor"], outcome.change["confirmation"]) == (
        "structure_interface", {"principal_id": pid["ceo"]}, ceo.confirmation)
    assert _footprint(a)["auth_epoch"] == before["auth_epoch"] + 1
    with control._connect() as conn:
        control._begin(conn, a["scope_id"])
        recorded_by = conn.execute("SELECT recorded_by FROM gov_activation_policies WHERE domain_id=%s",
                                   (request.steps[0].domain_id,)).fetchone()["recorded_by"]
    assert str(recorded_by) == pid["ceo"]

    with _app_transaction(a) as conn:
        policy, roster = structure.current_policy(conn, a["scope_id"]), world_roster.load(conn, _scope(a))
        request = structure.prepare(policy, roster, ceo, _intent({"intent": "change_roles", "grant": [
            {"principal_id": pid["ic"], "domain_id": domain["eo"], "role": "VERIFIER"}]}), "IC 兼 E&O 验收",
            change_id=str(uuid4()))
    footprint = _footprint(a)
    dri = structure.Person(pid["dri"], {"mode": "current_dialogue", "decision": "confirm", "text": "确认"})
    with pytest.raises(GovernedError) as refused, _app_transaction(a) as conn:
        structure.commit(conn, a["scope_id"], request, dri)
    assert refused.value.code == "FORBIDDEN"
    assert _footprint(a) == footprint


# ------------------------------------------------------------------ 栅栏：交了接的 scope 上旧脚本被库拒绝
def test_the_old_scripts_are_refused_on_a_managed_scope_and_change_nothing(world):
    a = world.a
    new, _ = add_principals.plan(a, {"principals": {"late": {"type": "human", "display_name": "Synthetic late",
                                                             "roles": {"eo": ["IC"]}}}})
    grants, revokes, _ = change_roles.plan(a, {"revoke": {"bot": {"company": ["AGENT"]}}})
    listed = {"lab": "合成实验域"}
    new_domains, new_grants, _ = add_domains.plan(a, {"domains": listed})
    footprint = _footprint(a)
    for write in (lambda conn: add_principals.add(conn, a, new),
                  lambda conn: change_roles.apply(conn, a, grants, revokes),
                  lambda conn: add_domains.add(conn, a, listed, new_domains, new_grants)):
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="structure-apply") as refused:
            with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
                write(conn)
        assert refused.value.sqlstate == "55000"
        assert _footprint(a) == footprint


def test_the_old_scripts_still_write_an_unmanaged_scope_and_leave_unregistered_history(world):
    b = world.b
    before = _footprint(b)
    with control._connect() as conn:
        control._begin(conn, b["scope_id"])
        seen = conn.execute("SELECT coalesce(max(history_seq), 0) AS seq FROM gov_roster_history WHERE scope_id=%s",
                            (b["scope_id"],)).fetchone()["seq"]
    new, _ = add_principals.plan(b, {"principals": {"late": {"type": "human", "display_name": "Synthetic late B",
                                                             "roles": {"company": ["IC"]}}}})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        updated = add_principals.add(conn, b, new)
    grants, revokes, _ = change_roles.plan(updated, {"grant": {"ceo": {"company": ["VERIFIER"]}}})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        change_roles.apply(conn, updated, grants, revokes)
    listed = {"lab": "合成实验域 B"}
    new_domains, new_grants, _ = add_domains.plan(updated, {"domains": listed})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        add_domains.add(conn, updated, listed, new_domains, new_grants)
    after = _footprint(b)
    assert (after["gov_principals"] - before["gov_principals"], after["gov_role_assignments"] - before["gov_role_assignments"],
            after["gov_domains"] - before["gov_domains"]) == (1, 2, 1)
    with control._connect() as conn:
        control._begin(conn, b["scope_id"])
        rows = conn.execute("SELECT table_name, op, change_id FROM gov_roster_history WHERE scope_id=%s"
                            " AND history_seq > %s ORDER BY history_seq", (b["scope_id"], seen)).fetchall()
    assert [(row["table_name"], row["op"], row["change_id"]) for row in rows] == [
        ("gov_principals", "INSERT", None), ("gov_role_assignments", "INSERT", None),
        ("gov_role_assignments", "INSERT", None)]
    with pytest.raises(GovernedError) as refused:
        _apply(b, change=_intent({"intent": "change_roles", "grant": [
            {"principal_id": b["principals"]["ceo"]["principal_id"], "domain_id": b["domains"]["company"],
             "role": "MISSION_DRI"}]}), reason="没交接的 scope 不归结构核心")
    assert (refused.value.code, refused.value.status) == ("STRUCTURE_NOT_MANAGED", 409)


def test_a_declared_change_must_be_recorded_for_this_scope_in_this_transaction(world):
    a = world.a
    earlier = _apply(a, change=_intent({"intent": "change_roles", "grant": [
        {"principal_id": world.pid["ceo"], "domain_id": world.domain["ops"], "role": "VERIFIER"}]}),
        reason="CEO 兼运营验收")["change"]["change_id"]
    footprint = _footprint(a)
    for declared in (str(uuid4()), earlier, "not-a-uuid"):
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="was not recorded"):
            with control._connect() as conn:
                control._begin(conn, a["scope_id"])
                conn.execute("SELECT set_config('app.structure_change_id', %s, true)", (declared,))
                conn.execute("INSERT INTO gov_principals(principal_id, scope_id, principal_type, display_name)"
                             " VALUES (%s,%s,'human','Synthetic smuggled')", (str(uuid4()), a["scope_id"]))
    assert _footprint(a) == footprint


def test_after_a_change_the_same_transaction_cannot_write_undeclared(world):
    a = world.a
    footprint = _footprint(a)
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="structure-apply"):
        with control._connect() as conn:
            control._begin(conn, a["scope_id"])
            structure.apply_as_control_plane(conn, a["scope_id"], label="test operator", reason="先办一次正经的变更",
                                             change=_intent({"intent": "change_roles", "grant": [
                                                 {"principal_id": world.pid["ic"], "domain_id": world.domain["eo"],
                                                  "role": "OWNER"}]}))
            conn.execute("INSERT INTO gov_principals(principal_id, scope_id, principal_type, display_name)"
                         " VALUES (%s,%s,'human','Synthetic smuggled')", (str(uuid4()), a["scope_id"]))
    assert _footprint(a) == footprint


def test_a_delete_is_fenced_and_recorded_like_any_other_write(world):
    a, b = world.a, world.b
    target = _held(a, world.pid["bot"], world.domain["company"], "AGENT")
    footprint = _footprint(a)
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="structure-apply"):
        with control._connect() as conn:
            control._begin(conn, a["scope_id"])
            conn.execute("DELETE FROM gov_role_assignments WHERE scope_id=%s AND assignment_id=%s",
                         (a["scope_id"], target))
    assert _footprint(a) == footprint

    assignment = str(uuid4())
    with control._connect() as conn:
        control._begin(conn, b["scope_id"])
        conn.execute("INSERT INTO gov_role_assignments(assignment_id, scope_id, principal_id, domain_id, role)"
                     " VALUES (%s,%s,%s,%s,'IC')",
                     (assignment, b["scope_id"], b["principals"]["ceo"]["principal_id"], b["domains"]["company"]))
        conn.execute("DELETE FROM gov_role_assignments WHERE scope_id=%s AND assignment_id=%s",
                     (b["scope_id"], assignment))
        rows = conn.execute("SELECT op, old_row->>'role' AS was, new_row->>'role' AS now, change_id"
                            " FROM gov_roster_history WHERE scope_id=%s AND row_id=%s ORDER BY history_seq",
                            (b["scope_id"], assignment)).fetchall()
    assert [(row["op"], row["was"], row["now"], row["change_id"]) for row in rows] == [
        ("INSERT", None, "IC", None), ("DELETE", "IC", None, None)]


# ------------------------------------------------------------------ 控制面两条命令
def test_install_structure_policy_records_an_event_appends_a_version_and_names_who_is_seated(world, tmp_path):
    a, b, pid = world.a, world.b, world.pid
    first = world.installed
    assert (first["policy_seq"], first["first"]) == (1, True)
    assert [[person["principal_id"] for person in grant["seated"]] for grant in first["grants"]] == [
        [pid["ceo"]], [pid["dri"]]]
    before = _footprint(a)
    second = _run(control.install_structure_policy, scope_id=a["scope_id"], content_json=str(_policy_file(tmp_path, a)))
    assert (second["policy_seq"], second["first"], second["auth_epoch"]) == (2, False, before["auth_epoch"] + 1)
    with control._connect() as conn:
        control._begin(conn, a["scope_id"])
        events = conn.execute("SELECT detail FROM gov_protocol_control_events WHERE scope_id=%s"
                              " AND event_type='install_structure_policy' ORDER BY recorded_at", (a["scope_id"],)).fetchall()
    assert [{key: event["detail"][key] for key in ("policy_seq", "content_sha256", "auth_epoch")} for event in events] == [
        {key: report[key] for key in ("policy_seq", "content_sha256", "auth_epoch")} for report in (first, second)]

    foreign = tmp_path / "foreign.json"
    foreign.write_text(json.dumps({"schema_version": POLICY_SCHEMA, "grants": [
        {"holder": {"domain_id": b["domains"]["company"], "role": "CEO"}, "operations": EVERYTHING}]}), encoding="utf-8")
    footprint = _footprint(a)
    with pytest.raises(control.ControlError) as refused:
        _run(control.install_structure_policy, scope_id=a["scope_id"], content_json=str(foreign))
    assert refused.value.code == "DOMAIN_NOT_FOUND" and _footprint(a) == footprint

    with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
        assert conn.execute("SELECT has_table_privilege(current_user, 'public.gov_structure_policies', 'SELECT'),"
                            " has_table_privilege(current_user, 'public.gov_structure_policies', 'INSERT')"
                            ).fetchone() == (True, False)


def _command(ids: dict, tmp: Path, *, change: dict | None = None, request: dict | None = None,
             reason: str | None = None, dry_run: bool = False) -> dict:
    paths = {}
    for name, body in (("change", change), ("request", request)):
        if body is not None:
            paths[name] = tmp / f"{name}-{uuid4().hex[:8]}.json"
            paths[name].write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    with control._connect() as conn:
        return control.structure_apply(conn, SimpleNamespace(
            scope_id=ids["scope_id"], change_json=str(paths["change"]) if "change" in paths else None,
            request_json=str(paths["request"]) if "request" in paths else None, reason=reason, dry_run=dry_run,
            actor="test operator"))


def _apply_events(ids: dict) -> list[dict]:
    with control._connect() as conn:
        control._begin(conn, ids["scope_id"])
        return [row["detail"] for row in conn.execute(
            "SELECT detail FROM gov_protocol_control_events WHERE scope_id=%s AND event_type='structure_apply'"
            " ORDER BY recorded_at", (ids["scope_id"],)).fetchall()]


def test_the_structure_apply_command(world, tmp_path):
    a, pid, domain = world.a, world.pid, world.domain
    events = _apply_events(a)
    once = _command(a, tmp_path, change={"intent": "change_roles", "grant": [
        {"principal_id": pid["bot"], "domain_id": domain["eo"], "role": "AGENT"}]}, reason="Agent 也进 E&O")
    assert once["dry_run"] is False and once["replayed"] is False
    assert _apply_events(a) == [*events, {
        "change_id": once["change"]["change_id"], "request_digest": once["change"]["request_digest"],
        "steps": ["grant_role"], "auth_epoch": once["change"]["auth_epoch"], "reason": "Agent 也进 E&O"}]

    footprint = _footprint(a)
    dry = _command(a, tmp_path, change={"intent": "change_roles", "grant": [
        {"principal_id": pid["bot"], "domain_id": domain["ops"], "role": "AGENT"}]}, reason="Agent 也进运营", dry_run=True)
    assert dry["dry_run"] is True and _footprint(a) == footprint
    first = _command(a, tmp_path, request=dry["request"])
    again = _command(a, tmp_path, request=dry["request"])
    assert (first["replayed"], again["replayed"], again["change"]) == (False, True, first["change"])
    assert len(_apply_events(a)) == len(events) + 2

    for kwargs in ({"request": dry["request"], "reason": "再写一遍理由"}, {"request": dry["request"], "dry_run": True},
                   {"change": {"intent": "change_roles"}, "reason": "什么都不改"},
                   {"change": {"intent": "change_roles", "revoke": [_held(a, pid["dri"], domain["eo"], "DOMAIN_DRI")]}}):
        with pytest.raises(control.ControlError) as refused:
            _command(a, tmp_path, **kwargs)
        assert refused.value.code == "INVALID_REQUEST", kwargs
    with pytest.raises(control.ControlError) as refused:
        _command(world.b, tmp_path, change={"intent": "change_roles", "revoke": [str(uuid4())]}, reason="没交接的 scope")
    assert refused.value.code == "STRUCTURE_NOT_MANAGED"


def test_a_scope_id_in_another_spelling_names_the_same_scope(world):
    a, pid, domain = world.a, world.pid, world.domain
    shouted = {**a, "scope_id": a["scope_id"].upper()}
    result = _apply(shouted, change=_intent({"intent": "change_roles", "grant": [
        {"principal_id": pid["ic"], "domain_id": domain["ops"], "role": "MISSION_DRI"}]}), reason="IC 在运营带 Mission")
    assert result["change"]["scope_id"] == a["scope_id"]
    assert _apply(shouted, request=StructureRequest.model_validate(result["request"]))["replayed"] is True
