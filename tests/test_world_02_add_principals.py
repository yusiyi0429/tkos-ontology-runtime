"""deploy/world-02/add_principals.py：往已供给的 scope 里追加主体。

前半是纯逻辑（校验与按键幂等，角色可带到期时间），不连库；后半标 db 与 owner：先用 provision.py 供给一个随机 tenant
的 scope，再追加主体，核对库里的主体与角色、新凭证能认证、带到期时间的角色到期即不再算（不用撤）、重跑不变、写不成时
库与 ids.json 都不变。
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


provision, add_principals = load("provision"), load("add_principals")
EO_EXAMPLE = json.loads((DEPLOY / "spec.eo.example.json").read_text(encoding="utf-8"))
ADD_EXAMPLE = json.loads((DEPLOY / "principals-add.example.json").read_text(encoding="utf-8"))


def ids_for(spec: dict) -> dict:
    """provision.py 写出的 ids.json 的形状，id 随机。"""
    return {"scope_id": str(uuid4()), "tenant_id": spec["tenant_id"], "company_id": str(uuid4()),
            "contract_version": "tkos.world/0.2", "domains": {key: str(uuid4()) for key in spec["domains"]},
            "principals": {key: {"principal_id": str(uuid4()), "type": p["type"], "display_name": p["display_name"],
                                 "assignments": [{"domain": domain, "role": role, "assignment_id": str(uuid4())}
                                                 for domain, roles in p["roles"].items() for role in roles]}
                           for key, p in spec["principals"].items()}}


def test_the_example_adds_one_agent_holding_agent_in_the_company_domain_only() -> None:
    new, skipped = add_principals.plan(ids_for(EO_EXAMPLE), ADD_EXAMPLE)
    assert new == {"ceo-codex": {"type": "agent", "display_name": "CEO 的 Codex", "roles": {"company": ["AGENT"]}}}
    assert skipped == []


def test_a_key_already_listed_with_the_same_content_is_skipped_whatever_the_order() -> None:
    same = {"type": "agent", "display_name": EO_EXAMPLE["principals"]["tianshu"]["display_name"],
            "roles": {"eo": ["AGENT"], "company": ["AGENT"]}}
    assert add_principals.plan(ids_for(EO_EXAMPLE), {"principals": {"tianshu": same}}) == ({}, ["tianshu"])


def test_a_key_already_listed_with_other_content_is_refused_with_everything_else() -> None:
    narrower = deepcopy(EO_EXAMPLE["principals"]["tianshu"]) | {"roles": {"company": ["AGENT"]}}
    with pytest.raises(ValueError, match="内容不同"):
        add_principals.plan(ids_for(EO_EXAMPLE), {"principals": {"tianshu": narrower, **ADD_EXAMPLE["principals"]}})


PROXY = {"type": "human", "display_name": "代录身份",
         "roles": {"company": [{"role": "CEO", "valid_to": "2099-10-22T00:00:00+08:00"}], "eo": ["VERIFIER"]}}


def ids_with(ids: dict, key: str, principal: dict) -> dict:
    """ids.json 里已经有这个主体（照 add 写的形状：带到期时间的指派行多一个 valid_to）。"""
    rows = [{"domain": domain, "role": provision.role_of(entry), "assignment_id": str(uuid4())}
            | ({} if provision.valid_to_of(entry) is None else {"valid_to": provision.valid_to_of(entry)})
            for domain, entries in principal["roles"].items() for entry in entries]
    return ids | {"principals": ids["principals"] | {key: {
        "principal_id": str(uuid4()), "type": principal["type"], "display_name": principal["display_name"],
        "assignments": rows}}}


def test_a_new_reader_keeps_read_only_and_a_listed_key_whose_read_only_differs_is_refused() -> None:
    reader = {"type": "agent", "display_name": "拆解产品（读取）", "roles": {"eo": ["AGENT"]}, "read_only": True}
    assert add_principals.plan(ids_for(EO_EXAMPLE), {"principals": {"reader": reader}}) == ({"reader": reader}, [])
    listed = ids_with(ids_for(EO_EXAMPLE), "reader", reader)
    listed["principals"]["reader"]["read_only"] = True
    assert add_principals.plan(listed, {"principals": {"reader": reader}}) == ({}, ["reader"])
    with pytest.raises(ValueError, match="内容不同"):  # 已签的凭证改不了级别，这里也不改
        add_principals.plan(listed, {"principals": {"reader": {k: v for k, v in reader.items() if k != "read_only"}}})


def test_a_new_principal_keeps_the_expiry_of_its_roles() -> None:
    assert add_principals.plan(ids_for(EO_EXAMPLE), {"principals": {"proxy": PROXY}}) == ({"proxy": PROXY}, [])


def test_issuance_metadata_is_preserved_and_conflicting_metadata_is_not_silently_skipped() -> None:
    principal = deepcopy(ADD_EXAMPLE["principals"]["ceo-codex"]) | {
        "issued_to": "公司域接入维护方", "purpose": "Synthetic integration"}
    additions = {"principals": {"ceo-codex": principal}}
    new, skipped = add_principals.plan(ids_for(EO_EXAMPLE), additions)
    assert new == additions["principals"] and skipped == []
    listed = ids_for(EO_EXAMPLE)
    listed["principals"]["ceo-codex"] = provision.principal_row(str(uuid4()), principal, [
        {"domain": "company", "role": "AGENT", "assignment_id": str(uuid4())}])
    assert add_principals.plan(listed, additions) == ({}, ["ceo-codex"])
    additions["principals"]["ceo-codex"]["purpose"] = "Changed purpose"
    with pytest.raises(ValueError, match="内容不同"):
        add_principals.plan(listed, additions)


def test_the_same_expiry_written_in_another_time_zone_is_skipped() -> None:
    same = deepcopy(PROXY)
    same["roles"]["company"] = [{"role": "CEO", "valid_to": "2099-10-21T16:00:00Z"}]
    assert add_principals.plan(ids_with(ids_for(EO_EXAMPLE), "proxy", PROXY), {"principals": {"proxy": same}}) == (
        {}, ["proxy"])


@pytest.mark.parametrize("company", [["CEO"], [{"role": "CEO", "valid_to": "2099-10-23T00:00:00+08:00"}]])
def test_a_listed_key_whose_expiry_differs_is_refused(company) -> None:
    other = deepcopy(PROXY)
    other["roles"]["company"] = company
    with pytest.raises(ValueError, match="内容不同"):
        add_principals.plan(ids_with(ids_for(EO_EXAMPLE), "proxy", PROXY), {"principals": {"proxy": other}})


@pytest.mark.parametrize(("additions", "says"), [
    ({"principals": {"x-codex": {"type": "agent", "display_name": "X", "roles": {"agents": ["AGENT"]}}}}, "不在 domains"),
    ({"principals": {"x-codex": {"type": "agent", "display_name": "X", "roles": {"eo": ["OWNER"]}}}}, "Agent 只持 AGENT"),
    ({"principals": {"x": {"type": "human", "display_name": "X", "roles": {"eo": ["IC", "AGENT"]}}}}, "人不持 AGENT"),
    ({"principals": {"Bad Key": {"type": "agent", "display_name": "X", "roles": {"eo": ["AGENT"]}}}}, "凭证文件名"),
    ({"principals": {"x-codex": {"type": "agent", "display_name": "X", "roles": {"eo": ["AGENT"]}, "email": "x"}}},
     "只能且必须"),
    ({"principals": {}}, "principals 不能为空"),
    ({"principals": {}, "notes": "x"}, "只能且必须有 principals"),
    ({"principals": {"x": {"type": "human", "display_name": "X",
                           "roles": {"eo": [{"role": "IC", "valid_to": "2026-01-01T00:00:00+08:00"}]}}}}, "晚于现在"),
])
def test_an_addition_that_does_not_hold_is_refused_before_anything_is_written(additions, says) -> None:
    with pytest.raises(ValueError, match=says):
        add_principals.plan(ids_for(EO_EXAMPLE), additions)


def test_a_rerun_with_nothing_new_leaves_ids_json_alone_and_never_connects(tmp_path, monkeypatch, capsys) -> None:
    ids = ids_for(EO_EXAMPLE)
    (tmp_path / "ids.json").write_text(json.dumps(ids, ensure_ascii=False, indent=1), encoding="utf-8")
    before = (tmp_path / "ids.json").read_bytes()
    additions = tmp_path / "add.json"
    additions.write_text(json.dumps({"principals": {"tianshu": EO_EXAMPLE["principals"]["tianshu"]}}), encoding="utf-8")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(sys, "argv", ["add_principals.py", str(additions), str(tmp_path)])
    add_principals.main()
    assert (tmp_path / "ids.json").read_bytes() == before
    assert json.loads(capsys.readouterr().out) == {"scope_id": ids["scope_id"], "added": {}, "skipped": ["tianshu"]}


# ---- 连库：迁移所有者那一轮跑（CI 的 -m owner） ----

@pytest.fixture
def provisioned(tmp_path, monkeypatch) -> Path:
    """用 provision.py 供给一个随机 tenant 的 scope（实验 scope 的名单），返回输出目录。"""
    spec = deepcopy(EO_EXAMPLE) | {"tenant_id": f"runtime-acceptance-world-02-add-{uuid4().hex[:12]}"}
    (tmp_path / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(provision, "DOCS", ROOT / "docs")
    monkeypatch.setattr(sys, "argv", ["provision.py", str(tmp_path / "spec.json"), str(tmp_path / "out")])
    provision.main()
    monkeypatch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    return tmp_path / "out"


def _add(out: Path, additions: Path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", ["add_principals.py", str(additions), str(out)])
    add_principals.main()


def _rows(scope_id: str) -> tuple[list[dict], list[dict]]:
    from memory_service_runtime.governed import control

    with control._connect() as conn:
        control._begin(conn, scope_id)
        principals = conn.execute("SELECT principal_id::text, principal_type, display_name, active FROM gov_principals"
                                  " WHERE scope_id=%s ORDER BY display_name", (scope_id,)).fetchall()
        assignments = conn.execute("SELECT principal_id::text, domain_id::text, role FROM gov_role_assignments"
                                   " WHERE scope_id=%s", (scope_id,)).fetchall()
    return principals, assignments


@pytest.mark.db
@pytest.mark.owner
def test_an_added_agent_holds_only_its_roles_and_its_credential_authenticates(provisioned, tmp_path, monkeypatch) -> None:
    from memory_service_runtime.governed import control, db

    _add(provisioned, DEPLOY / "principals-add.example.json", monkeypatch)
    ids = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    added = ids["principals"]["ceo-codex"]
    assert (added["type"], added["display_name"]) == ("agent", "CEO 的 Codex")
    assert [(row["domain"], row["role"]) for row in added["assignments"]] == [("company", "AGENT")]
    assert set(ids["principals"]) == set(EO_EXAMPLE["principals"]) | {"ceo-codex"}

    principals, assignments = _rows(ids["scope_id"])
    assert {row["principal_id"]: (row["principal_type"], row["display_name"], row["active"]) for row in principals}[
        added["principal_id"]] == ("agent", "CEO 的 Codex", True)
    assert [(row["domain_id"], row["role"]) for row in assignments if row["principal_id"] == added["principal_id"]] == [
        (ids["domains"]["company"], "AGENT")]

    db._close_pool()
    try:
        with control._connect() as conn:
            control.issue_credential(conn, SimpleNamespace(
                actor="test", reason="world-02 add principal test", scope_id=ids["scope_id"],
                principal_id=added["principal_id"], label="ceo-codex",
                token_file=str(tmp_path / "ceo-codex.token"), expires_in_days=1))
        token = (tmp_path / "ceo-codex.token").read_text().strip()
        with db.transaction(token) as (_, ctx):
            assert (ctx.principal_id, ctx.principal_type) == (added["principal_id"], "agent")
            assert {(str(row["domain_id"]), row["role"]) for row in ctx.assignments} == {(ids["domains"]["company"], "AGENT")}
    finally:
        db._close_pool()


@pytest.mark.db
@pytest.mark.owner
def test_a_role_with_an_expiry_stops_counting_when_it_expires_without_being_revoked(
        provisioned, tmp_path, monkeypatch, capsys) -> None:
    from memory_service_runtime.governed import control, db

    expires = datetime.now(timezone.utc) + timedelta(seconds=12)
    valid_to = expires.astimezone(timezone(timedelta(hours=8))).isoformat()
    proxy = deepcopy(PROXY) | {"roles": {"company": [{"role": "CEO", "valid_to": valid_to}], "eo": ["VERIFIER"]}}
    (tmp_path / "add.json").write_text(json.dumps({"principals": {"proxy": proxy}}, ensure_ascii=False), encoding="utf-8")
    _add(provisioned, tmp_path / "add.json", monkeypatch)
    assert json.loads(capsys.readouterr().out)["expiring"] == {"proxy": [f"company CEO 到期 {valid_to}"]}
    ids = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    added = ids["principals"]["proxy"]
    assert [(row["domain"], row["role"], row.get("valid_to")) for row in added["assignments"]] == [
        ("company", "CEO", valid_to), ("eo", "VERIFIER", None)]
    with control._connect() as conn:
        control._begin(conn, ids["scope_id"])
        stored = {row["role"]: row["valid_to"] for row in conn.execute(
            "SELECT role, valid_to FROM gov_role_assignments WHERE scope_id=%s AND principal_id=%s",
            (ids["scope_id"], added["principal_id"])).fetchall()}
    assert stored == {"CEO": expires, "VERIFIER": None}

    def held(token: str) -> set[tuple[str, str]]:
        """鉴权时认的生效指派（db._assignments 按 valid_to 过滤）。"""
        with db.transaction(token) as (_, ctx):
            return {(str(row["domain_id"]), row["role"]) for row in ctx.assignments}

    db._close_pool()
    try:
        with control._connect() as conn:
            control.issue_credential(conn, SimpleNamespace(
                actor="test", reason="world-02 add principal test", scope_id=ids["scope_id"],
                principal_id=added["principal_id"], label="proxy",
                token_file=str(tmp_path / "proxy.token"), expires_in_days=1))
        token = (tmp_path / "proxy.token").read_text().strip()
        before = held(token)
        assert datetime.now(timezone.utc) < expires, "到期前的检查没在到期之前做完：窗口太短"
        assert before == {(ids["domains"]["company"], "CEO"), (ids["domains"]["eo"], "VERIFIER")}
        time.sleep(max(0.0, (expires - datetime.now(timezone.utc)).total_seconds()) + 1)
        after = held(token)
        assert after == {(ids["domains"]["eo"], "VERIFIER")}  # 没撤，CEO 到期就不再算；不到期的 VERIFIER 照旧在
    finally:
        db._close_pool()


@pytest.mark.db
@pytest.mark.owner
def test_a_rerun_adds_nothing(provisioned, monkeypatch) -> None:
    _add(provisioned, DEPLOY / "principals-add.example.json", monkeypatch)
    ids_after_first = (provisioned / "ids.json").read_bytes()
    rows_after_first = _rows(json.loads(ids_after_first)["scope_id"])
    _add(provisioned, DEPLOY / "principals-add.example.json", monkeypatch)
    assert (provisioned / "ids.json").read_bytes() == ids_after_first
    assert _rows(json.loads(ids_after_first)["scope_id"]) == rows_after_first


@pytest.mark.db
@pytest.mark.owner
def test_when_ids_json_cannot_be_replaced_the_database_rolls_back(provisioned, monkeypatch) -> None:
    before = (provisioned / "ids.json").read_bytes()
    scope_id = json.loads(before)["scope_id"]
    rows_before = _rows(scope_id)

    def refuse(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(add_principals.os, "replace", refuse)
    with pytest.raises(OSError, match="disk full"):
        _add(provisioned, DEPLOY / "principals-add.example.json", monkeypatch)
    assert (provisioned / "ids.json").read_bytes() == before and not (provisioned / "ids.json.tmp").exists()
    assert _rows(scope_id) == rows_before


@pytest.mark.db
@pytest.mark.owner
def test_an_ids_json_that_still_has_the_old_tenant_name_finds_its_scope(provisioned, monkeypatch) -> None:
    """A27：控制面 rename-tenant 改名后，ids.json 里的 tenant_id 还是旧名；护栏只核 scope_id，照常办。"""
    ids = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    (provisioned / "ids.json").write_text(json.dumps(ids | {"tenant_id": ids["tenant_id"] + "-old"}, ensure_ascii=False,
                                                     indent=1), encoding="utf-8")
    before = _rows(ids["scope_id"])
    _add(provisioned, DEPLOY / "principals-add.example.json", monkeypatch)
    assert _rows(ids["scope_id"]) != before


@pytest.mark.db
@pytest.mark.owner
def test_an_ids_json_for_a_scope_this_database_does_not_have_is_refused(provisioned, monkeypatch) -> None:
    ids = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    (provisioned / "ids.json").write_text(json.dumps(ids | {"scope_id": str(uuid4())}, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
    before = (provisioned / "ids.json").read_bytes()
    with pytest.raises(ValueError, match="连错了库"):
        _add(provisioned, DEPLOY / "principals-add.example.json", monkeypatch)
    assert (provisioned / "ids.json").read_bytes() == before
