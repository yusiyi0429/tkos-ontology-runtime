"""deploy/world-02/add_domains.py：往已供给的 scope 里追加域，并给已有主体加新域里的角色。

前半不连库：纯逻辑（校验与按键幂等），以及提交之后的文件换名写入；后半标 db 与 owner：先用 provision.py 供给
一个随机 tenant 的 scope，再追加域，核对库里的域与角色、策略文件与待装清单、装上策略之前新域里什么都不放行、
之后放行，重跑不变（上一次留下的文件写不进去也一样），新域能接着用 add_principals.py 加主体，写不成时库与
ids.json 都不变。

#178：scope 原地升级到 0.3 之后，或直接按 0.3 供给的，新域的策略与升级命令给各域装的同形（只有 notes 不同），写明
contract_version；按 0.3 供给的 scope 装上的材料（创建策略、支持登记、激活策略、profile）与升级命令装的一致。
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


provision, add_domains, add_principals = load("provision"), load("add_domains"), load("add_principals")
EO_EXAMPLE = json.loads((DEPLOY / "spec.eo.example.json").read_text(encoding="utf-8"))
ADD_EXAMPLE = json.loads((DEPLOY / "domains-add.example.json").read_text(encoding="utf-8"))


def ids_for(spec: dict) -> dict:
    """provision.py 写出的 ids.json 的形状，id 随机。"""
    return {"scope_id": str(uuid4()), "tenant_id": spec["tenant_id"], "company_id": str(uuid4()),
            "contract_version": "tkos.world/0.2", "domains": {key: str(uuid4()) for key in spec["domains"]},
            "principals": {key: {"principal_id": str(uuid4()), "type": p["type"], "display_name": p["display_name"],
                                 "assignments": [{"domain": domain, "role": role, "assignment_id": str(uuid4())}
                                                 for domain, roles in p["roles"].items() for role in roles]}
                           for key, p in spec["principals"].items()}}


def test_the_example_adds_two_domains_and_gives_the_ceo_and_tianshu_roles_there() -> None:
    new_domains, grants, skipped = add_domains.plan(ids_for(EO_EXAMPLE), ADD_EXAMPLE)
    assert new_domains == {"agents": "Agents（能力域 04）", "method": "Method（能力域 03）"}
    assert grants == {"ceo": {"agents": ["CEO"], "method": ["CEO"]},
                      "tianshu": {"agents": ["AGENT"], "method": ["AGENT"]}}
    assert skipped == []


def test_a_domain_already_added_with_its_roles_held_is_skipped() -> None:
    spec = deepcopy(EO_EXAMPLE)
    spec["domains"]["agents"] = "Agents（能力域 04）"
    spec["principals"]["ceo"]["roles"]["agents"] = ["CEO"]
    spec["principals"]["tianshu"]["roles"]["agents"] = ["AGENT"]
    ids = ids_for(spec)
    new_domains, grants, skipped = add_domains.plan(ids, ADD_EXAMPLE)
    assert new_domains == {"method": "Method（能力域 03）"}
    assert grants == {"ceo": {"method": ["CEO"]}, "tianshu": {"method": ["AGENT"]}}
    assert skipped == ["agents"]


def test_a_domain_already_added_without_the_listed_roles_is_refused() -> None:
    spec = deepcopy(EO_EXAMPLE)
    spec["domains"]["agents"] = "Agents（能力域 04）"
    spec["principals"]["ceo"]["roles"]["agents"] = ["CEO"]
    with pytest.raises(ValueError, match="tianshu 在 agents 的 AGENT"):
        add_domains.plan(ids_for(spec), ADD_EXAMPLE)


LATER = {"role": "CEO", "valid_to": "2099-10-22T00:00:00+08:00"}


def test_a_role_in_a_new_domain_may_carry_an_expiry() -> None:
    additions = {"domains": {"agents": "Agents"}, "grants": {"ceo": {"agents": [LATER]}}}
    assert add_domains.plan(ids_for(EO_EXAMPLE), additions) == ({"agents": "Agents"}, {"ceo": {"agents": [LATER]}}, [])


def test_a_domain_already_added_is_checked_against_the_expiry_of_its_roles() -> None:
    ids = ids_for(EO_EXAMPLE)
    ids["domains"]["agents"] = str(uuid4())
    ids["principals"]["ceo"]["assignments"].append({"domain": "agents", "role": "CEO", "assignment_id": str(uuid4()),
                                                    "valid_to": LATER["valid_to"]})
    same = {"domains": {"agents": "Agents"}, "grants": {"ceo": {"agents": [
        {"role": "CEO", "valid_to": "2099-10-21T16:00:00Z"}]}}}
    assert add_domains.plan(ids, same) == ({}, {}, ["agents"])
    with pytest.raises(ValueError, match="ceo 在 agents 的 CEO（到期 2099-10-23T00:00:00\\+08:00）"):
        add_domains.plan(ids, {"domains": {"agents": "Agents"}, "grants": {"ceo": {"agents": [
            {"role": "CEO", "valid_to": "2099-10-23T00:00:00+08:00"}]}}})
    with pytest.raises(ValueError, match="ceo 在 agents 的 CEO"):
        add_domains.plan(ids, {"domains": {"agents": "Agents"}, "grants": {"ceo": {"agents": ["CEO"]}}})


@pytest.mark.parametrize(("additions", "says"), [
    ({"grants": {}}, "domains 必须有"),
    ({"domains": {"agents": "Agents"}, "notes": "x"}, "只能有 domains 与 grants"),
    ({"domains": {}}, "domains 不能为空"),
    ({"domains": {"Agents": "Agents"}}, "键为小写字母"),
    ({"domains": {"agents": " "}}, "名称非空"),
    ({"domains": {"agents": "Agents"}, "grants": {"nobody": {"agents": ["CEO"]}}}, "add-principals.sh"),
    ({"domains": {"agents": "Agents"}, "grants": {"ceo": {"eo": ["DOMAIN_DRI"]}}}, "已有域里改角色"),
    ({"domains": {"agents": "Agents"}, "grants": {"tianshu": {"agents": ["OWNER"]}}}, "Agent 只持 AGENT"),
    ({"domains": {"agents": "Agents"}, "grants": {"ceo": {"agents": ["CEO", "AGENT"]}}}, "人不持 AGENT"),
    ({"domains": {"agents": "Agents"}, "grants": {"ceo": {"agents": ["BOSS"]}}}, "world 角色"),
    ({"domains": {"agents": "Agents"}, "grants": {"ceo": {"agents": [{"role": "CEO", "valid_to": "2099-10-22"}]}}},
     "要带时区"),
])
def test_an_addition_that_does_not_hold_is_refused_before_anything_is_written(additions, says) -> None:
    with pytest.raises(ValueError, match=says):
        add_domains.plan(ids_for(EO_EXAMPLE), additions)


def test_a_file_the_last_run_left_is_replaced_even_when_it_cannot_be_written(tmp_path) -> None:
    """2026-10-09 主机上：输出目录跑完 chown 回部署用户，一次性容器（uid 10001）覆盖不了上一次留下的
    activation-pending.txt，在提交之后失败、新域的策略没装。只读文件对属主也写不进去，不用 root 就能复现；
    上一次中断留下的临时文件也一样。"""
    if os.geteuid() == 0:
        pytest.skip("root 不受只读权限限制，复现不了")
    fresh = tmp_path / "fresh.txt"
    fresh.write_text("", encoding="utf-8")
    for name in ("activation-pending.txt", f"activation-{uuid4()}.json"):
        path, staged = tmp_path / name, tmp_path / f"{name}.tmp"
        for left in (path, staged):
            left.write_text("上一次\n", encoding="utf-8")
            left.chmod(0o444)
        with pytest.raises(PermissionError):
            path.write_text("这一次\n", encoding="utf-8")
        add_domains._replace(path, "这一次\n")
        assert path.read_text(encoding="utf-8") == "这一次\n" and not staged.exists()
        # 权限与直接写出的一样：add-domains.sh 在主机上以部署用户读待装清单，那时文件还属 10001。
        assert path.stat().st_mode == fresh.stat().st_mode


# ---- 连库：迁移所有者那一轮跑（CI 的 -m owner） ----

@pytest.fixture
def provisioned(tmp_path, monkeypatch) -> Path:
    """用 provision.py 供给一个随机 tenant 的 scope（实验 scope 的名单），并像 provision-and-install.sh 那样给它的域
    装上激活策略，返回输出目录。"""
    from memory_service_runtime.governed import control

    spec = deepcopy(EO_EXAMPLE) | {"tenant_id": f"runtime-acceptance-world-02-dom-{uuid4().hex[:12]}"}
    (tmp_path / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(provision, "DOCS", ROOT / "docs")
    monkeypatch.setattr(add_domains.provision, "DOCS", ROOT / "docs")
    monkeypatch.setattr(sys, "argv", ["provision.py", str(tmp_path / "spec.json"), str(tmp_path / "out")])
    provision.main()
    monkeypatch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    ids = json.loads((tmp_path / "out" / "ids.json").read_text(encoding="utf-8"))
    for domain_id in ids["domains"].values():
        with control._connect() as conn:
            control.install_activation_policy(conn, SimpleNamespace(
                actor="test", reason="world-02 add domain test", scope_id=ids["scope_id"], domain_id=domain_id,
                content_json=str(tmp_path / "out" / f"activation-{domain_id}.json")))
    return tmp_path / "out"


def _add(out: Path, additions: Path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", ["add_domains.py", str(additions), str(out)])
    add_domains.main()


def _rows(scope_id: str) -> tuple[list[dict], list[dict], list[dict]]:
    from memory_service_runtime.governed import control

    with control._connect() as conn:
        control._begin(conn, scope_id)
        domains = conn.execute("SELECT domain_id::text, name FROM gov_domains WHERE scope_id=%s ORDER BY name",
                               (scope_id,)).fetchall()
        assignments = conn.execute("SELECT principal_id::text, domain_id::text, role FROM gov_role_assignments"
                                   " WHERE scope_id=%s ORDER BY assignment_id", (scope_id,)).fetchall()
        policies = conn.execute("SELECT domain_id::text, policy_seq FROM gov_activation_policies WHERE scope_id=%s"
                                " ORDER BY domain_id, policy_seq", (scope_id,)).fetchall()
    return domains, assignments, policies


def _install(out: Path, ids: dict) -> None:
    """add-domains.sh 第二段：照 activation-pending.txt 用控制面装策略。"""
    from memory_service_runtime.governed import control

    for domain_id in (out / "activation-pending.txt").read_text(encoding="utf-8").split():
        with control._connect() as conn:
            control.install_activation_policy(conn, SimpleNamespace(
                actor="test", reason="world-02 add domain test", scope_id=ids["scope_id"], domain_id=domain_id,
                content_json=str(out / f"activation-{domain_id}.json")))


@pytest.mark.db
@pytest.mark.owner
def test_added_domains_get_their_roles_and_open_only_once_their_policy_is_installed(
        provisioned, tmp_path, monkeypatch) -> None:
    from memory_service_runtime.governed import control, db
    from memory_service_runtime.governed.errors import GovernedError

    _add(provisioned, DEPLOY / "domains-add.example.json", monkeypatch)
    ids = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    assert list(ids["domains"]) == ["company", "eo", "agents", "method"]
    new = {key: ids["domains"][key] for key in ("agents", "method")}
    for key, roles in {"ceo": ["CEO"], "tianshu": ["AGENT"]}.items():
        assert [(row["domain"], row["role"]) for row in ids["principals"][key]["assignments"]][-2:] == [
            ("agents", roles[0]), ("method", roles[0])]

    domains, assignments, policies = _rows(ids["scope_id"])
    assert {row["domain_id"]: row["name"] for row in domains}[new["agents"]] == "Agents（能力域 04）"
    assert {(row["principal_id"], row["domain_id"], row["role"]) for row in assignments} >= {
        (ids["principals"]["ceo"]["principal_id"], new["agents"], "CEO"),
        (ids["principals"]["tianshu"]["principal_id"], new["method"], "AGENT")}
    assert {row["domain_id"] for row in policies} == {ids["domains"]["company"], ids["domains"]["eo"]}
    # 待装清单正好是两个新域，策略与供给时给 E&O 的一样（只有 notes 写域键）。
    assert (provisioned / "activation-pending.txt").read_text(encoding="utf-8").split() == [new["agents"], new["method"]]
    eo_policy = json.loads((provisioned / f"activation-{ids['domains']['eo']}.json").read_text(encoding="utf-8"))
    agents_policy = json.loads((provisioned / f"activation-{new['agents']}.json").read_text(encoding="utf-8"))
    assert agents_policy["action_roles"] == eo_policy["action_roles"]

    db._close_pool()
    try:
        with control._connect() as conn:
            control.issue_credential(conn, SimpleNamespace(
                actor="test", reason="world-02 add domain test", scope_id=ids["scope_id"],
                principal_id=ids["principals"]["ceo"]["principal_id"], label="ceo",
                token_file=str(tmp_path / "ceo.token"), expires_in_days=1))
        token = (tmp_path / "ceo.token").read_text().strip()
        with pytest.raises(GovernedError) as refused:
            with db.transaction(token) as (conn, ctx):
                db.authorize_domain(conn, ctx, new["agents"], "world_create_object")
        assert refused.value.code == "FORBIDDEN"
        _install(provisioned, ids)
        with db.transaction(token) as (conn, ctx):
            assert [row["role"] for row in db.authorize_domain(conn, ctx, new["agents"], "world_create_object")] == ["CEO"]
    finally:
        db._close_pool()

    # 重跑：域跳过、库与 ids.json 不变，策略都装了，待装清单为空。
    ids_bytes, rows = (provisioned / "ids.json").read_bytes(), _rows(ids["scope_id"])
    _add(provisioned, DEPLOY / "domains-add.example.json", monkeypatch)
    assert (provisioned / "ids.json").read_bytes() == ids_bytes and _rows(ids["scope_id"]) == rows
    assert (provisioned / "activation-pending.txt").read_text(encoding="utf-8") == ""

    # 新域里的新主体接着用 add_principals.py 加。
    person = tmp_path / "person.json"
    person.write_text(json.dumps({"principals": {"agents-codex": {
        "type": "agent", "display_name": "Agents 成员的 Codex", "roles": {"agents": ["AGENT"]}}}}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["add_principals.py", str(person), str(provisioned)])
    add_principals.main()
    added = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))["principals"]["agents-codex"]
    assert [(row["domain"], row["role"]) for row in added["assignments"]] == [("agents", "AGENT")]


@pytest.mark.db
@pytest.mark.owner
def test_a_rerun_replaces_the_files_the_last_run_left_even_when_it_cannot_write_them(provisioned, monkeypatch) -> None:
    """2026-10-09 主机上的情形：上一次运行留下的文件跑完已 chown 回部署用户（这里用只读模拟）。策略还没装时重跑，
    两个新域的策略文件与待装清单照样换成同样的内容。"""
    _add(provisioned, DEPLOY / "domains-add.example.json", monkeypatch)
    left = {path: path.read_bytes() for path in provisioned.glob("activation-*")}
    for path in left:
        path.chmod(0o444)
    _add(provisioned, DEPLOY / "domains-add.example.json", monkeypatch)
    assert {path: path.read_bytes() for path in provisioned.glob("activation-*")} == left
    assert len((provisioned / "activation-pending.txt").read_text(encoding="utf-8").split()) == 2


@pytest.mark.db
@pytest.mark.owner
def test_a_listed_domain_whose_name_differs_from_the_database_is_refused(provisioned, tmp_path, monkeypatch) -> None:
    _add(provisioned, DEPLOY / "domains-add.example.json", monkeypatch)
    before = (provisioned / "ids.json").read_bytes()
    renamed = deepcopy(ADD_EXAMPLE)
    renamed["domains"]["agents"] = "Agents"
    (tmp_path / "renamed.json").write_text(json.dumps(renamed, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="名称与清单不同"):
        _add(provisioned, tmp_path / "renamed.json", monkeypatch)
    assert (provisioned / "ids.json").read_bytes() == before


@pytest.mark.db
@pytest.mark.owner
def test_when_ids_json_cannot_be_replaced_the_database_rolls_back(provisioned, monkeypatch) -> None:
    before = (provisioned / "ids.json").read_bytes()
    scope_id = json.loads(before)["scope_id"]
    rows_before = _rows(scope_id)

    def refuse(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(add_domains.os, "replace", refuse)
    with pytest.raises(OSError, match="disk full"):
        _add(provisioned, DEPLOY / "domains-add.example.json", monkeypatch)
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
    _add(provisioned, DEPLOY / "domains-add.example.json", monkeypatch)
    assert _rows(ids["scope_id"]) != before


@pytest.mark.db
@pytest.mark.owner
def test_an_ids_json_for_a_scope_this_database_does_not_have_is_refused(provisioned, monkeypatch) -> None:
    ids = json.loads((provisioned / "ids.json").read_text(encoding="utf-8"))
    (provisioned / "ids.json").write_text(json.dumps(ids | {"scope_id": str(uuid4())}, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
    before = (provisioned / "ids.json").read_bytes()
    with pytest.raises(ValueError, match="连错了库"):
        _add(provisioned, DEPLOY / "domains-add.example.json", monkeypatch)
    assert (provisioned / "ids.json").read_bytes() == before


# ---- #178：0.3 的 scope（原地升级的，与直接按 0.3 供给的） ----

V02, V03 = "tkos.world/0.2", "tkos.world/0.3"


def _control(handler, scope_id: str, **kwargs):
    from memory_service_runtime.governed import control

    with control._connect() as conn:
        return handler(conn, SimpleNamespace(actor="test", reason="world-02 add domain test", scope_id=scope_id,
                                             **kwargs))


def _install_world(out: Path, version: str) -> dict:
    """provision-and-install.sh 第 5 步（不签凭证）：按 version 装 profile（核契约与登记字节）、scope 默认策略、支持登记与
    各域的激活策略，材料取 docs/ 下（镜像里 /opt/world-ontology/docs 的同一份）。返回 ids。"""
    from memory_service_runtime.governed import control

    ids = json.loads((out / "ids.json").read_text(encoding="utf-8"))
    scope, n, docs = ids["scope_id"], version.removeprefix("tkos.world/"), ROOT / "docs"
    _control(control.install_profile, scope, profile_json=str(docs / f"contracts/world-profile-{n}.json"),
             contract_file=str(docs / f"contracts/tkos-world-{n}.md"),
             world_registry_file=str(docs / f"contracts/world-registry-{n}.json"))
    _control(control.install_policy, scope, domain_id=None, content_json=str(out / "scope-policy.json"))
    _control(control.set_registry, scope, protocol_id="tkos.world", contract_version=version,
             content_json=str(docs / f"runtime-world-support-{n}.json"))
    for domain_id in ids["domains"].values():
        _control(control.install_activation_policy, scope, domain_id=domain_id,
                 content_json=str(out / f"activation-{domain_id}.json"))
    return ids


def _provision(tmp_path: Path, monkeypatch, label: str, version: str | None) -> Path:
    """provision.py 按实验 scope 的名单供给一个随机 tenant 的 scope；version 是 --contract-version（None 就不给，同
    以前的命令）。返回输出目录。"""
    spec = deepcopy(EO_EXAMPLE) | {"tenant_id": f"runtime-acceptance-world-02-{label}-{uuid4().hex[:12]}"}
    (tmp_path / f"{label}.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(provision, "DOCS", ROOT / "docs")
    monkeypatch.setattr(add_domains.provision, "DOCS", ROOT / "docs")
    monkeypatch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    out = tmp_path / f"out-{label}"
    monkeypatch.setattr(sys, "argv", ["provision.py", str(tmp_path / f"{label}.json"), str(out),
                                      *(["--contract-version", version] if version else [])])
    provision.main()
    return out


def _latest(scope_id: str) -> dict:
    """库里这个 scope 当前的材料：scope 级创建策略、各版本支持登记与各域激活策略各取最新一条，以及装了的 profile。"""
    from memory_service_runtime.governed import control

    with control._connect() as conn:
        control._begin(conn, scope_id)
        policy = conn.execute("SELECT content FROM gov_protocol_policies WHERE scope_id=%s AND domain_id IS NULL"
                              " ORDER BY policy_seq DESC LIMIT 1", (scope_id,)).fetchone()["content"]
        registries = {row["contract_version"]: row["content"] for row in conn.execute(
            """SELECT DISTINCT ON (contract_version) contract_version, content FROM gov_protocol_support_registry
                WHERE scope_id=%s AND protocol_id='tkos.world' ORDER BY contract_version, registry_seq DESC""",
            (scope_id,)).fetchall()}
        activation = {str(row["domain_id"]): row["content"] for row in conn.execute(
            """SELECT DISTINCT ON (domain_id) domain_id, content FROM gov_activation_policies WHERE scope_id=%s
                ORDER BY domain_id, policy_seq DESC""", (scope_id,)).fetchall()}
        profiles = {(row["profile_id"], row["revision"]): row["canonical_hash"] for row in conn.execute(
            "SELECT profile_id, revision, canonical_hash FROM gov_method_profile_revisions WHERE scope_id=%s",
            (scope_id,)).fetchall()}
    return {"policy": policy, "registries": registries, "activation": activation, "profiles": profiles}


def _without_notes(content: dict) -> dict:
    return {key: value for key, value in content.items() if key != "notes"}


def _may(token: str, domain_id: str, action: str) -> bool:
    """这枚凭证的主体在这个域里能不能做这个动作（激活策略判权）。"""
    from memory_service_runtime.governed import db
    from memory_service_runtime.governed.errors import GovernedError

    try:
        with db.transaction(token) as (conn, ctx):
            db.authorize_domain(conn, ctx, domain_id, action)
        return True
    except GovernedError as exc:
        assert exc.code == "FORBIDDEN", exc.code
        return False


def _ceo_token(tmp_path: Path, ids: dict) -> str:
    from memory_service_runtime.governed import control

    path = tmp_path / f"ceo-{ids['scope_id']}.token"
    _control(control.issue_credential, ids["scope_id"], principal_id=ids["principals"]["ceo"]["principal_id"],
             label="ceo", token_file=str(path), expires_in_days=1)
    token = path.read_text().strip()
    path.unlink()
    return token


@pytest.mark.db
@pytest.mark.owner
def test_on_a_scope_upgraded_to_0_3_added_domains_get_the_policy_the_upgrade_installed(
        tmp_path, monkeypatch, capsys) -> None:
    from memory_service_runtime.governed import control, db

    out = _provision(tmp_path, monkeypatch, "dom-up", None)
    ids = _install_world(out, V02)
    _control(control.upgrade_world, ids["scope_id"], to=V03, dry_run=False)
    upgraded = _latest(ids["scope_id"])["activation"][ids["domains"]["eo"]]
    assert upgraded["contract_version"] == V03
    before = (out / "ids.json").read_bytes()
    capsys.readouterr()
    _add(out, DEPLOY / "domains-add.example.json", monkeypatch)
    assert json.loads(capsys.readouterr().out)["contract_version"] == V03
    after = json.loads((out / "ids.json").read_text(encoding="utf-8"))
    assert after["contract_version"] == V02 == json.loads(before)["contract_version"]  # 记的是供给时的版本，不改
    new = [after["domains"][key] for key in ("agents", "method")]
    assert (out / "activation-pending.txt").read_text(encoding="utf-8").split() == new
    for domain_id, key in zip(new, ("agents", "method")):
        written = json.loads((out / f"activation-{domain_id}.json").read_text(encoding="utf-8"))
        assert _without_notes(written) == _without_notes(upgraded) and key in written["notes"]
    db._close_pool()
    try:
        token = _ceo_token(tmp_path, ids)
        assert not _may(token, new[0], "world_confirm_completion")  # 装上之前新域什么都不放行
        _install(out, ids)
        assert _may(token, new[0], "world_confirm_completion") and not _may(token, new[0], "world_accept")
    finally:
        db._close_pool()
    installed = _latest(ids["scope_id"])["activation"]
    assert all(_without_notes(installed[domain_id]) == _without_notes(upgraded) for domain_id in new)


@pytest.mark.db
@pytest.mark.owner
def test_a_scope_provisioned_as_0_3_carries_what_the_upgrade_installs(tmp_path, monkeypatch) -> None:
    """直接按 0.3 供给（provision.py --contract-version tkos.world/0.3 加第 5 步按 0.3 装）的 scope，与按 0.2 供给再
    原地升级的 scope 相比：scope 级创建策略（除 notes）、0.3 的支持登记、各域激活策略（除 notes）与 0.3 的 profile 都
    一样；没有 0.2 的材料。再加域，新域按 0.3。"""
    from memory_service_runtime.governed import control, db

    fresh_out = _provision(tmp_path, monkeypatch, "dom-fresh03", V03)
    fresh_ids = json.loads((fresh_out / "ids.json").read_text(encoding="utf-8"))
    assert fresh_ids["contract_version"] == V03
    assert json.loads((fresh_out / "scope-policy.json").read_text(encoding="utf-8"))["default_contract_version"] == V03
    _install_world(fresh_out, V03)
    up_out = _provision(tmp_path, monkeypatch, "dom-up02", None)
    up_ids = _install_world(up_out, V02)
    _control(control.upgrade_world, up_ids["scope_id"], to=V03, dry_run=False)
    fresh, upgraded = _latest(fresh_ids["scope_id"]), _latest(up_ids["scope_id"])
    assert _without_notes(fresh["policy"]) == _without_notes(upgraded["policy"])
    assert fresh["registries"][V03] == upgraded["registries"][V03] and set(fresh["registries"]) == {V03}
    assert fresh["profiles"] == {key: value for key, value in upgraded["profiles"].items() if key[1] == "0.3.0"}
    eo = _without_notes(upgraded["activation"][up_ids["domains"]["eo"]])
    assert all(_without_notes(content) == eo for content in fresh["activation"].values())
    _add(fresh_out, DEPLOY / "domains-add.example.json", monkeypatch)
    added = json.loads((fresh_out / "ids.json").read_text(encoding="utf-8"))["domains"]["agents"]
    assert _without_notes(json.loads((fresh_out / f"activation-{added}.json").read_text(encoding="utf-8"))) == eo
    db._close_pool()
    try:
        token = _ceo_token(tmp_path, fresh_ids)
        assert _may(token, fresh_ids["domains"]["eo"], "world_confirm_completion")
        assert not _may(token, fresh_ids["domains"]["eo"], "world_accept")
    finally:
        db._close_pool()


@pytest.mark.db
@pytest.mark.owner
def test_on_a_0_2_scope_added_domains_still_get_the_0_2_policy(tmp_path, monkeypatch, capsys) -> None:
    out = _provision(tmp_path, monkeypatch, "dom-02", None)
    ids = _install_world(out, V02)
    capsys.readouterr()
    _add(out, DEPLOY / "domains-add.example.json", monkeypatch)
    assert json.loads(capsys.readouterr().out)["contract_version"] == V02
    added = json.loads((out / "ids.json").read_text(encoding="utf-8"))["domains"]["agents"]
    text = (out / f"activation-{added}.json").read_text(encoding="utf-8")
    eo = (out / f"activation-{ids['domains']['eo']}.json").read_text(encoding="utf-8")
    assert "contract_version" not in json.loads(text)
    assert text == eo.replace("world-02 eo：", "world-02 agents：")  # 与供给时给 E&O 的逐字节相同，只有 notes 写域键
