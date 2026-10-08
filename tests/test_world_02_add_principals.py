"""deploy/world-02/add_principals.py：往已供给的 scope 里追加主体。

前半是纯逻辑（校验与按键幂等），不连库；后半标 db 与 owner：先用 provision.py 供给一个随机 tenant 的 scope，
再追加主体，核对库里的主体与角色、新凭证能认证、重跑不变、写不成时库与 ids.json 都不变。
"""
from __future__ import annotations

from copy import deepcopy
import importlib.util
import json
import os
from pathlib import Path
import sys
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


@pytest.mark.parametrize(("additions", "says"), [
    ({"principals": {"x-codex": {"type": "agent", "display_name": "X", "roles": {"agents": ["AGENT"]}}}}, "不在 domains"),
    ({"principals": {"x-codex": {"type": "agent", "display_name": "X", "roles": {"eo": ["OWNER"]}}}}, "Agent 只持 AGENT"),
    ({"principals": {"x": {"type": "human", "display_name": "X", "roles": {"eo": ["IC", "AGENT"]}}}}, "人不持 AGENT"),
    ({"principals": {"Bad Key": {"type": "agent", "display_name": "X", "roles": {"eo": ["AGENT"]}}}}, "凭证文件名"),
    ({"principals": {"x-codex": {"type": "agent", "display_name": "X", "roles": {"eo": ["AGENT"]}, "email": "x"}}},
     "只能且必须"),
    ({"principals": {}}, "principals 不能为空"),
    ({"principals": {}, "notes": "x"}, "只能且必须有 principals"),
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
def test_an_ids_json_for_a_scope_this_database_does_not_have_is_refused(provisioned, monkeypatch) -> None:
    ids = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    (provisioned / "ids.json").write_text(json.dumps(ids | {"scope_id": str(uuid4())}, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
    before = (provisioned / "ids.json").read_bytes()
    with pytest.raises(ValueError, match="连错了库"):
        _add(provisioned, DEPLOY / "principals-add.example.json", monkeypatch)
    assert (provisioned / "ids.json").read_bytes() == before
