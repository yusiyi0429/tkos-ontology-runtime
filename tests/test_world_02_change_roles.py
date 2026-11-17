"""deploy/world-02/change_roles.py：调整已有主体在已有域里的角色。

前半是纯逻辑（校验与按内容幂等，到期时间算内容），不连库；后半标 db 与 owner：先用 provision.py 供给一个随机 tenant
的 scope 并装好策略，再按样例把 E&O 的 DOMAIN_DRI 从 eo-dri 换到 eo-owner，核对库里的指派停用与新建、auth_epoch 前进、
两人的门判权随之互换，重跑不变，写不成或 ids.json 与库不一致时库与 ids.json 都不变；另加一个带到期时间的角色，到期即
不再算（不用撤），到期以后照样能撤。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy" / "world-02"


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"world_02_{name}", DEPLOY / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


provision, change_roles = load("provision"), load("change_roles")
EO_EXAMPLE = json.loads((DEPLOY / "spec.eo.example.json").read_text(encoding="utf-8"))
CHANGE_EXAMPLE = json.loads((DEPLOY / "roles-change.example.json").read_text(encoding="utf-8"))


def ids_for(spec: dict) -> dict:
    """provision.py 写出的 ids.json 的形状，id 随机。"""
    return {"scope_id": str(uuid4()), "tenant_id": spec["tenant_id"], "company_id": str(uuid4()),
            "contract_version": "tkos.world/0.2", "domains": {key: str(uuid4()) for key in spec["domains"]},
            "principals": {key: {"principal_id": str(uuid4()), "type": p["type"], "display_name": p["display_name"],
                                 "assignments": [{"domain": domain, "role": role, "assignment_id": str(uuid4())}
                                                 for domain, roles in p["roles"].items() for role in roles]}
                           for key, p in spec["principals"].items()}}


def test_the_example_moves_the_eo_dri_role_from_one_person_to_the_other() -> None:
    ids = ids_for(EO_EXAMPLE)
    grants, revokes, skipped = change_roles.plan(ids, CHANGE_EXAMPLE)
    assert grants == {"eo-owner": {"eo": ["DOMAIN_DRI"]}}
    assert revokes == {"eo-dri": [row for row in ids["principals"]["eo-dri"]["assignments"]
                                  if (row["domain"], row["role"]) == ("eo", "DOMAIN_DRI")]}
    assert skipped == []


def test_once_applied_the_same_list_changes_nothing() -> None:
    spec = deepcopy(EO_EXAMPLE)
    spec["principals"]["eo-dri"]["roles"]["eo"] = ["OWNER", "IC"]
    spec["principals"]["eo-owner"]["roles"]["eo"] = ["OWNER", "IC", "DOMAIN_DRI"]
    grants, revokes, skipped = change_roles.plan(ids_for(spec), CHANGE_EXAMPLE)
    assert (grants, revokes) == ({}, {})
    assert skipped == ["加 eo-owner 在 eo 的 DOMAIN_DRI：已持有", "撤 eo-dri 在 eo 的 DOMAIN_DRI：ids.json 里已没有"]


@pytest.mark.parametrize(("changes", "says"), [
    ({}, "至少有一项"),
    ({"grant": {}, "notes": "x"}, "只能有 grant 与 revoke"),
    ({"grant": {"nobody": {"eo": ["IC"]}}}, "不在 ids.json 里"),
    ({"revoke": {"eo-dri": {"agents": ["DOMAIN_DRI"]}}}, "已有的域"),
    ({"revoke": {"eo-dri": {"eo": ["DOMAIN-DRI"]}}}, "world 角色"),
    ({"grant": {"tianshu": {"eo": ["OWNER"]}}}, "Agent 只持 AGENT"),
    ({"grant": {"eo-owner": {"eo": ["AGENT"]}}}, "人不持 AGENT"),
    ({"grant": {"eo-owner": {"eo": ["DOMAIN_DRI"]}}, "revoke": {"eo-owner": {"eo": ["DOMAIN_DRI"]}}}, "既要加又要撤"),
])
def test_a_change_that_does_not_hold_is_refused_before_anything_is_written(changes, says) -> None:
    with pytest.raises(ValueError, match=says):
        change_roles.plan(ids_for(EO_EXAMPLE), changes)


LATER = {"role": "CEO", "valid_to": "2099-10-22T00:00:00+08:00"}


def test_the_same_role_with_another_expiry_is_another_assignment() -> None:
    ids = ids_for(EO_EXAMPLE)  # ceo 在 eo 持不到期的 CEO
    grants, revokes, skipped = change_roles.plan(ids, {"grant": {"ceo": {"eo": [LATER]}}})
    assert (grants, revokes, skipped) == ({"ceo": {"eo": [LATER]}}, {}, [])


def test_the_same_role_with_the_same_expiry_is_already_held() -> None:
    ids = ids_for(EO_EXAMPLE)
    ids["principals"]["ceo"]["assignments"].append({"domain": "company", "role": "VERIFIER",
                                                    "assignment_id": str(uuid4()), "valid_to": LATER["valid_to"]})
    grants, revokes, skipped = change_roles.plan(ids, {"grant": {"ceo": {"company": [
        {"role": "VERIFIER", "valid_to": "2099-10-21T16:00:00Z"}]}}})
    assert (grants, revokes) == ({}, {})
    assert skipped == ["加 ceo 在 company 的 VERIFIER（到期 2099-10-21T16:00:00Z）：已持有"]


def test_a_revoke_takes_every_assignment_of_the_role_whatever_its_expiry() -> None:
    ids = ids_for(EO_EXAMPLE)
    extra = {"domain": "eo", "role": "CEO", "assignment_id": str(uuid4()), "valid_to": LATER["valid_to"]}
    ids["principals"]["ceo"]["assignments"].append(extra)
    grants, revokes, skipped = change_roles.plan(ids, {"revoke": {"ceo": {"eo": ["CEO"]}}})
    assert grants == {} and skipped == []
    assert revokes == {"ceo": [row for row in ids["principals"]["ceo"]["assignments"] if row["domain"] == "eo"]}
    assert len(revokes["ceo"]) == 2


@pytest.mark.parametrize(("changes", "says"), [
    ({"revoke": {"ceo": {"eo": [LATER]}}}, "不写到期时间"),
    ({"grant": {"ceo": {"company": [{"role": "VERIFIER", "valid_to": "2026-01-01T00:00:00+08:00"}]}}}, "晚于现在"),
    ({"grant": {"ceo": {"eo": [LATER]}}, "revoke": {"ceo": {"eo": ["CEO"]}}}, "既要加又要撤"),
])
def test_an_expiry_change_that_does_not_hold_is_refused(changes, says) -> None:
    with pytest.raises(ValueError, match=says):
        change_roles.plan(ids_for(EO_EXAMPLE), changes)


def test_a_list_with_nothing_to_do_leaves_ids_json_alone_and_never_connects(tmp_path, monkeypatch, capsys) -> None:
    ids = ids_for(EO_EXAMPLE)
    (tmp_path / "ids.json").write_text(json.dumps(ids, ensure_ascii=False, indent=1), encoding="utf-8")
    before = (tmp_path / "ids.json").read_bytes()
    changes = tmp_path / "change.json"
    changes.write_text(json.dumps({"grant": {"eo-dri": {"eo": ["IC"]}}}), encoding="utf-8")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(sys, "argv", ["change_roles.py", str(changes), str(tmp_path)])
    change_roles.main()
    assert (tmp_path / "ids.json").read_bytes() == before
    assert json.loads(capsys.readouterr().out)["skipped"] == ["加 eo-dri 在 eo 的 IC：已持有"]


# ---- 连库：迁移所有者那一轮跑（CI 的 -m owner） ----

@pytest.fixture
def provisioned(tmp_path, monkeypatch) -> Path:
    """用 provision.py 供给一个随机 tenant 的 scope（实验 scope 的名单），并像 provision-and-install.sh 那样给它的域
    装上激活策略，返回输出目录。"""
    from memory_service_runtime.governed import control

    spec = deepcopy(EO_EXAMPLE) | {"tenant_id": f"runtime-acceptance-world-02-role-{uuid4().hex[:12]}"}
    (tmp_path / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(provision, "DOCS", ROOT / "docs")
    monkeypatch.setattr(sys, "argv", ["provision.py", str(tmp_path / "spec.json"), str(tmp_path / "out")])
    provision.main()
    monkeypatch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    ids = json.loads((tmp_path / "out" / "ids.json").read_text(encoding="utf-8"))
    for domain_id in ids["domains"].values():
        with control._connect() as conn:
            control.install_activation_policy(conn, SimpleNamespace(
                actor="test", reason="world-02 change roles test", scope_id=ids["scope_id"], domain_id=domain_id,
                content_json=str(tmp_path / "out" / f"activation-{domain_id}.json")))
    return tmp_path / "out"


def _change(out: Path, changes: Path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", ["change_roles.py", str(changes), str(out)])
    change_roles.main()


def _state(scope_id: str) -> tuple[list[dict], int]:
    from memory_service_runtime.governed import control

    with control._connect() as conn:
        control._begin(conn, scope_id)
        assignments = conn.execute(
            "SELECT assignment_id::text, principal_id::text, domain_id::text, role, active, valid_to IS NOT NULL AS ended"
            " FROM gov_role_assignments WHERE scope_id=%s ORDER BY assignment_id", (scope_id,)).fetchall()
        epoch = conn.execute("SELECT auth_epoch FROM gov_scopes WHERE scope_id=%s", (scope_id,)).fetchone()["auth_epoch"]
    return assignments, epoch


def _can_commit_period_goal(token: str, eo: str) -> bool:
    from memory_service_runtime.governed import db
    from memory_service_runtime.governed.errors import GovernedError

    try:
        with db.transaction(token) as (conn, ctx):
            db.authorize_domain(conn, ctx, eo, "world_commit_period_goal")
        return True
    except GovernedError as exc:
        assert exc.code == "FORBIDDEN"
        return False


@pytest.mark.db
@pytest.mark.owner
def test_the_dri_role_moves_and_the_gate_moves_with_it(provisioned, tmp_path, monkeypatch) -> None:
    from memory_service_runtime.governed import control, db

    ids = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    eo = ids["domains"]["eo"]
    old = next(row for row in ids["principals"]["eo-dri"]["assignments"] if row["role"] == "DOMAIN_DRI")
    rows_before, epoch_before = _state(ids["scope_id"])
    db._close_pool()
    try:
        tokens = {}
        for key in ("eo-dri", "eo-owner"):
            with control._connect() as conn:
                control.issue_credential(conn, SimpleNamespace(
                    actor="test", reason="world-02 change roles test", scope_id=ids["scope_id"],
                    principal_id=ids["principals"][key]["principal_id"], label=key,
                    token_file=str(tmp_path / f"{key}.token"), expires_in_days=1))
            tokens[key] = (tmp_path / f"{key}.token").read_text().strip()
        assert (_can_commit_period_goal(tokens["eo-dri"], eo), _can_commit_period_goal(tokens["eo-owner"], eo)) == (
            True, False)

        _change(provisioned, DEPLOY / "roles-change.example.json", monkeypatch)
        assert (_can_commit_period_goal(tokens["eo-dri"], eo), _can_commit_period_goal(tokens["eo-owner"], eo)) == (
            False, True)
    finally:
        db._close_pool()

    after = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    assert [(row["domain"], row["role"]) for row in after["principals"]["eo-dri"]["assignments"]] == [
        ("eo", "OWNER"), ("eo", "IC")]
    assert [(row["domain"], row["role"]) for row in after["principals"]["eo-owner"]["assignments"]] == [
        ("eo", "OWNER"), ("eo", "IC"), ("eo", "DOMAIN_DRI")]
    rows, epoch = _state(ids["scope_id"])
    assert epoch == epoch_before + 1
    # 旧指派停用并记了结束时间，没有删；只多了一条新指派。
    by_id = {row["assignment_id"]: row for row in rows}
    assert (by_id[old["assignment_id"]]["active"], by_id[old["assignment_id"]]["ended"]) == (False, True)
    assert len(rows) == len(rows_before) + 1

    # 重跑：什么都不做，库、auth_epoch 与 ids.json 都不变。
    ids_bytes = (provisioned / "ids.json").read_bytes()
    _change(provisioned, DEPLOY / "roles-change.example.json", monkeypatch)
    assert (provisioned / "ids.json").read_bytes() == ids_bytes and _state(ids["scope_id"]) == (rows, epoch)


def _can_confirm_period_goal(token: str, eo: str) -> bool:
    from memory_service_runtime.governed import db
    from memory_service_runtime.governed.errors import GovernedError

    try:
        with db.transaction(token) as (conn, ctx):
            db.authorize_domain(conn, ctx, eo, "world_confirm_period_goal")
        return True
    except GovernedError as exc:
        assert exc.code == "FORBIDDEN"
        return False


@pytest.mark.db
@pytest.mark.owner
def test_a_granted_expiry_ends_the_role_by_itself_and_revoking_it_afterwards_still_works(
        provisioned, tmp_path, monkeypatch, capsys) -> None:
    from memory_service_runtime.governed import control, db

    ids = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    eo = ids["domains"]["eo"]
    expires = datetime.now(timezone.utc) + timedelta(seconds=12)
    soon = expires.astimezone(timezone(timedelta(hours=8))).isoformat()
    later = (expires + timedelta(hours=1)).isoformat()
    changes = tmp_path / "grant.json"
    changes.write_text(json.dumps({"grant": {"eo-owner": {"eo": [{"role": "CEO", "valid_to": soon}],
                                             "company": [{"role": "VERIFIER", "valid_to": later}]}}}), encoding="utf-8")
    _change(provisioned, changes, monkeypatch)
    assert json.loads(capsys.readouterr().out)["granted"] == {"eo-owner": {
        "company": [{"role": "VERIFIER", "valid_to": later}], "eo": [{"role": "CEO", "valid_to": soon}]}}
    granted = {row["role"]: row for row in json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))[
        "principals"]["eo-owner"]["assignments"] if "valid_to" in row}
    assert {role: row["valid_to"] for role, row in granted.items()} == {"CEO": soon, "VERIFIER": later}

    db._close_pool()
    try:
        with control._connect() as conn:
            control.issue_credential(conn, SimpleNamespace(
                actor="test", reason="world-02 change roles test", scope_id=ids["scope_id"],
                principal_id=ids["principals"]["eo-owner"]["principal_id"], label="eo-owner",
                token_file=str(tmp_path / "eo-owner.token"), expires_in_days=1))
        token = (tmp_path / "eo-owner.token").read_text().strip()
        before = _can_confirm_period_goal(token, eo)
        assert datetime.now(timezone.utc) < expires, "到期前的检查没在到期之前做完：窗口太短"
        assert before
        time.sleep(max(0.0, (expires - datetime.now(timezone.utc)).total_seconds()) + 1)
        after = _can_confirm_period_goal(token, eo)
        assert not after  # 没撤，到期就不再算
    finally:
        db._close_pool()

    # 到期以后照样能撤：已到期的那条停用、valid_to 不动、标「已到期」；没到期的那条 valid_to 提前到此刻。
    revoke = tmp_path / "revoke.json"
    revoke.write_text(json.dumps({"revoke": {"eo-owner": {"eo": ["CEO"], "company": ["VERIFIER"]}}}), encoding="utf-8")
    _change(provisioned, revoke, monkeypatch)
    assert json.loads(capsys.readouterr().out)["revoked"] == {"eo-owner": ["company VERIFIER", "eo CEO（已到期）"]}
    after = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    assert [(row["domain"], row["role"]) for row in after["principals"]["eo-owner"]["assignments"]] == [
        ("eo", "OWNER"), ("eo", "IC")]
    with control._connect() as conn:
        control._begin(conn, ids["scope_id"])
        ended = {row["role"]: row for row in conn.execute(
            "SELECT role, active, valid_to FROM gov_role_assignments WHERE scope_id=%s AND assignment_id = ANY(%s::uuid[])",
            (ids["scope_id"], [row["assignment_id"] for row in granted.values()])).fetchall()}
    assert (ended["CEO"]["active"], ended["CEO"]["valid_to"]) == (False, expires)
    assert ended["VERIFIER"]["active"] is False and ended["VERIFIER"]["valid_to"] < datetime.fromisoformat(later)


@pytest.mark.db
@pytest.mark.owner
def test_when_ids_json_cannot_be_replaced_the_database_rolls_back(provisioned, monkeypatch) -> None:
    before = (provisioned / "ids.json").read_bytes()
    state_before = _state(json.loads(before)["scope_id"])

    def refuse(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(change_roles.os, "replace", refuse)
    with pytest.raises(OSError, match="disk full"):
        _change(provisioned, DEPLOY / "roles-change.example.json", monkeypatch)
    assert (provisioned / "ids.json").read_bytes() == before and not (provisioned / "ids.json.tmp").exists()
    assert _state(json.loads(before)["scope_id"]) == state_before


@pytest.mark.db
@pytest.mark.owner
def test_an_assignment_ids_json_lists_but_the_database_has_ended_is_refused(provisioned, monkeypatch) -> None:
    from memory_service_runtime.governed import control

    ids = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    old = next(row for row in ids["principals"]["eo-dri"]["assignments"] if row["role"] == "DOMAIN_DRI")
    with control._connect() as conn:
        control._begin(conn, ids["scope_id"])
        conn.execute("UPDATE gov_role_assignments SET active=false WHERE scope_id=%s AND assignment_id=%s",
                     (ids["scope_id"], old["assignment_id"]))
    before = (provisioned / "ids.json").read_bytes()
    state_before = _state(ids["scope_id"])
    with pytest.raises(ValueError, match="ids.json 与库不一致"):
        _change(provisioned, DEPLOY / "roles-change.example.json", monkeypatch)
    assert (provisioned / "ids.json").read_bytes() == before and _state(ids["scope_id"]) == state_before


@pytest.mark.db
@pytest.mark.owner
def test_an_ids_json_that_still_has_the_old_tenant_name_finds_its_scope(provisioned, monkeypatch) -> None:
    """A27：控制面 rename-tenant 改名后，ids.json 里的 tenant_id 还是旧名；护栏只核 scope_id，照常办。"""
    ids = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    (provisioned / "ids.json").write_text(json.dumps(ids | {"tenant_id": ids["tenant_id"] + "-old"}, ensure_ascii=False,
                                                     indent=1), encoding="utf-8")
    before = _state(ids["scope_id"])
    _change(provisioned, DEPLOY / "roles-change.example.json", monkeypatch)
    assert _state(ids["scope_id"]) != before


@pytest.mark.db
@pytest.mark.owner
def test_an_ids_json_for_a_scope_this_database_does_not_have_is_refused(provisioned, monkeypatch) -> None:
    ids = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    (provisioned / "ids.json").write_text(json.dumps(ids | {"scope_id": str(uuid4())}, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
    before = (provisioned / "ids.json").read_bytes()
    with pytest.raises(ValueError, match="连错了库"):
        _change(provisioned, DEPLOY / "roles-change.example.json", monkeypatch)
    assert (provisioned / "ids.json").read_bytes() == before
