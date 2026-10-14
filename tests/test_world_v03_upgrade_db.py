"""#174：原地升级的控制面命令 upgrade-world（control.upgrade_world），经真 API 在隔离栈上测（契约 0.3 第 1.1–1.6 节，
第 19.2 节决 0.3-7，ADR-0011 决定 2、4）。

一个随机 tenant 的 0.2 scope，照可行性验证（tests/test_world_v03_lifecycle_db.py 的 _seed）经 HTTP 推出各状态的对象；
E&O 域另有一条域级的创建策略（默认 0.2），升级要连它一起切：

1. 干跑：计数与可行性验证的 DRY_RUN 一致，带过去的候选是 {P2, M_cand, M_cand_wret}，进行中的一轮是
   {P1, M_round, M_deliv_round}，每个对象映射成 TABLE 写的状态；控制面的表一行不多。
2. 再按 0.2 提交几条命令并留下请求（验收通过、退回、开始、记外部事件，另有执行 Agent 按 Mission DRI 的委托代记的
   一条取消），给升级后重放用；先装上 0.3 的 profile、把
   Company 手工切到 0.3（升级要跳过已经绑在 0.3 的对象）；再干跑一次；中途失败的一次升级整个回滚；然后升级。
3. 升级：计数与第二次干跑相同，记一条控制面事件；整个 scope 切到 0.3（绑定、两级创建策略、激活策略、两个版本的
   支持登记）；第二次升级被拒、不写库；不在 0.2 上的 scope 也被拒。
4. 升级后 0.3 的写入与读取跑通；没切的 0.2 客户端按路径拿到契约第 1.2 节写的错误码；升级前提交的 0.2 命令用同一个
   幂等键重试，照样拿到原回执，0.3 的激活策略里已经没有的验收通过、退回也是（内核按回执里的契约版本判权）；代记的那条
   在委托被 0.3 的撤销撤了以后不再重放。

装策略、签凭证、升级走控制面（迁移所有者），标 owner。对照值取自播种时的回执与契约，不从被测函数推。
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

import psycopg
from psycopg.rows import dict_row

from memory_service_runtime.governed import bootstrap, control, db, protocol, world_v03_profile
from memory_service_runtime.governed import world_v03_upgrade as upgrade
from tests.test_world_v03_lifecycle_db import DRY_RUN, SPEC, TABLE, World, _install, _run, _seed, provision
from tests.world_v03_fixture import DOCS, V02, V03, World03

pytestmark = [pytest.mark.db, pytest.mark.owner]
EVIDENCE = {"text": "合成：验收记录", "artifacts": ["https://example.invalid/acceptance.pdf"]}
COUNTS = ("objects", "states", "open_rounds", "formation_candidates", "not_rebound")
TABLES = ("gov_protocol_control_events", "gov_object_protocol_bindings", "gov_protocol_policies",
          "gov_protocol_support_registry", "gov_activation_policies", "gov_method_profile_revisions")


def _moment(**delta) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat(timespec="seconds")


def _upgrade(scope: str, *, dry_run: bool) -> dict:
    return _run(control.upgrade_world, scope_id=scope, to=V03, dry_run=dry_run)


def _footprint(scope: str) -> dict:
    """这个 scope 在控制面各表里的行数，与授权纪元。"""
    with control._connect() as conn:
        control._begin(conn, scope)
        found = {table: conn.execute(f"SELECT count(*) AS n FROM {table} WHERE scope_id=%s", (scope,)).fetchone()["n"]
                 for table in TABLES}
        found["auth_epoch"] = conn.execute("SELECT auth_epoch FROM gov_scopes WHERE scope_id=%s",
                                           (scope,)).fetchone()["auth_epoch"]
    return found


def _owner_rows(scope: str, sql: str, *args) -> list[dict]:
    with control._connect() as conn:
        control._begin(conn, scope)
        return [db.jsonable(row) for row in conn.execute(sql, (scope, *args)).fetchall()]


def _rebind_company(scope: str) -> str:
    """装 0.3 的 profile（控制面，核契约与登记字节），把 Company 追加绑定到 0.3；返回它的 id。"""
    contracts = DOCS / "contracts"
    _run(control.install_profile, scope_id=scope, profile_json=str(contracts / "world-profile-0.3.json"),
         contract_file=str(contracts / "tkos-world-0.3.md"), world_registry_file=str(contracts / "world-registry-0.3.json"))
    content = world_v03_profile.content()
    with control._connect() as conn:
        control._begin(conn, scope)
        company = conn.execute("SELECT object_id::text AS object_id FROM gov_objects WHERE scope_id=%s"
                               " AND object_type='Company'", (scope,)).fetchone()["object_id"]
        protocol.insert_binding(conn, scope, company, {
            "protocol_id": "tkos.world", "contract_version": V03, "profile_id": content["profile_id"],
            "profile_revision": content["revision"], "profile_canonical_hash": content["canonical_hash"],
            "record_origin": "synthetic"}, registered_by="test-before-the-upgrade", binding_version=2)
    return company


def _fail_at_the_last_step(*args, **kwargs):
    raise RuntimeError("synthetic failure after every write of the upgrade")


def _commit(w: World03, who: str, action: str, oid: str | None = None, params: dict | None = None) -> dict:
    """按 0.2 提交一条命令，留下实际提交的请求（重放要原样再发一次）与回执。"""
    body = w.body(action, oid, params, contract=V02)
    prepared = w.clients[who].post("/v1/actions/prepare", json=body)
    assert prepared.status_code == 200, prepared.text
    body = {**body, "expected_versions": prepared.json()["expected_versions"]}
    receipt = w.clients[who].post("/v1/actions", json=body)
    assert receipt.status_code == 200 and receipt.json()["status"] == "committed", receipt.text
    return {"who": who, "body": body, "receipt": receipt.json()}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-03-upgrade")
    spec = {**SPEC, "tenant_id": f"runtime-acceptance-world-03-upgrade-{uuid4().hex[:12]}"}
    (tmp / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    patch.setattr(provision, "DOCS", DOCS)
    patch.setattr(sys, "argv", ["provision.py", str(tmp / "spec.json"), str(tmp / "out")])
    try:
        provision.main()
        ids, tokens = _install(tmp / "out", tmp)
        scope, w = ids["scope_id"], World03(ids, tokens)
        _run(control.install_policy, scope_id=scope, domain_id=ids["domains"]["eo"],
             content_json=str(tmp / "out" / "scope-policy.json"))
        made, at = _seed(World(ids, tokens))
        footprints = {"before_dry_run": _footprint(scope)}
        dry = _upgrade(scope, dry_run=True)
        footprints["after_dry_run"] = _footprint(scope)
        sent = {"accept": _commit(w, "owner", "world_accept", made["T_deliv"]),
                "reject": _commit(w, "ic", "world_reject", made["A_agent_deliv"]),
                "start": _commit(w, "ic", "world_start", made["T_assigned"]),
                "record": _commit(w, "ceo", "world_record_event", params={
                    "category": "meeting", "subject_refs": [w.ref(made["T_prog"])], "occurred_at": _moment(hours=-1),
                    "content": {"text": "合成：升级前的周会"}})}
        pid = {key: p["principal_id"] for key, p in ids["principals"].items()}
        grant = w.act("owner", "world_grant_delegation", contract=V02, params={
            "delegate_principal_id": pid["agent"], "families": ["lifecycle"], "domain_ids": [ids["domains"]["eo"]],
            "valid_until": _moment(days=1)})["event_id"]
        sent["on_behalf"] = _commit(w, "agent", "world_cancel", made["T_wd"], {"on_behalf_of": {
            "principal_id": pid["owner"], "external_record_id": "synthetic:cancel", "external_confirmed_at": _moment(minutes=-1)}})
        company = _rebind_company(scope)
        dry_again = _upgrade(scope, dry_run=True)
        footprints["before"] = _footprint(scope)
        with pytest.MonkeyPatch.context() as failing:
            failing.setattr(control, "_audit", _fail_at_the_last_step)
            with pytest.raises(RuntimeError, match="synthetic failure"):
                _upgrade(scope, dry_run=False)
        footprints["after_failure"] = _footprint(scope)
        report = _upgrade(scope, dry_run=False)
        footprints["after"] = _footprint(scope)
        yield SimpleNamespace(ids=ids, made=made, at=at, w=w, scope=scope, dry=dry, sent=sent, dry_again=dry_again,
                              company=company, report=report, footprints=footprints, pid=pid, grant=grant)
    finally:
        db._close_pool()
        patch.undo()


def _states(report: dict) -> Counter:
    return Counter({(item["object_type"], item["from_status"], item["to_status"]): item["count"]
                    for item in report["states"] if item["from_status"] is not None})


# ------------------------------------------------------------------ 干跑
def test_the_dry_run_matches_the_feasibility_counts(world):
    dry, made = world.dry, world.made
    assert dry["dry_run"] is True and dry["control_event_id"] is None
    assert _states(dry) == DRY_RUN
    mapped = {item["object_id"]: item for item in dry["mapping"]}
    assert {oid for oid, item in mapped.items() if item["formation_candidate"]} == {
        made["P2"], made["M_cand"], made["M_cand_wret"]}
    assert {oid for oid, item in mapped.items() if item["open_round"]} == {made["P1"], made["M_round"],
                                                                         made["M_deliv_round"]}
    assert (dry["open_rounds"], dry["formation_candidates"]) == (3, 3)
    for key, (object_type, before, after, *_) in TABLE.items():
        assert (mapped[made[key]]["object_type"], mapped[made[key]]["from_status"],
                mapped[made[key]]["to_status"]) == (object_type, before, after), key
    # 没有生命周期的对象也追加绑定，状态为 null：公司与责任单元
    assert {item["object_type"]: item["count"] for item in dry["states"] if item["from_status"] is None} == {
        "Company": 1, "ResponsibilityUnit": 1}
    assert dry["objects"] == len(dry["mapping"]) == sum(DRY_RUN.values()) + 2
    assert dry["not_rebound"] == {"tkos.world/0.1": 0, V03: 0}


def test_a_dry_run_writes_nothing(world):
    assert world.footprints["before_dry_run"] == world.footprints["after_dry_run"]
    dry = world.dry
    assert dry["auth_epoch"] is None and set(dry["registries"].values()) == {None}
    assert {item["policy_seq"] for item in dry["creation_policies"] + dry["activation_policies"]} == {None}


# ------------------------------------------------------------------ 升级
def test_the_upgrade_counts_what_the_dry_run_computed_and_records_one_control_event(world):
    report = world.report
    assert {key: report[key] for key in COUNTS} == {key: world.dry_again[key] for key in COUNTS}
    assert report["dry_run"] is False and "mapping" not in report
    # 升级前已经绑在 0.3 的 Company 跳过，只计数
    assert (report["objects"], report["not_rebound"]) == (world.dry["objects"] - 1, {"tkos.world/0.1": 0, V03: 1})
    assert world.company not in {item["object_id"] for item in world.dry_again["mapping"]}
    assert {item["object_type"]: item["count"] for item in report["states"] if item["from_status"] is None} == {
        "ResponsibilityUnit": 1}
    # 两次干跑之间按 0.2 验收了 T_deliv、退回了 A_agent_deliv、开始了 T_assigned、代记取消了 T_wd
    assert _states(report) == DRY_RUN - Counter({("Task", "delivered", "in_progress"): 1,
                                                 ("Activity", "delivered", "closed"): 1,
                                                 ("Task", "assigned", "assigned"): 1,
                                                 ("Task", "in_progress", "in_progress"): 1}) + Counter({
        ("Task", "closed", "closed"): 1, ("Activity", "adjusting", "in_progress"): 1,
        ("Task", "in_progress", "in_progress"): 1, ("Task", "cancelled", "cancelled"): 1})
    event, = _owner_rows(world.scope, "SELECT * FROM gov_protocol_control_events WHERE scope_id=%s AND event_id=%s",
                         report["control_event_id"])
    assert (event["event_type"], event["actor"]) == ("upgrade_world", "test")
    assert event["detail"] == {**{key: value for key, value in report.items() if key not in ("dry_run", "control_event_id")},
                               "contract_version": V03, "reason": upgrade.REASON}
    before, after = world.footprints["before"], world.footprints["after"]
    assert {table: after[table] - before[table] for table in after} == {
        "gov_protocol_control_events": 1, "gov_object_protocol_bindings": report["objects"],
        "gov_protocol_policies": 2, "gov_protocol_support_registry": 2, "gov_activation_policies": 2,
        "gov_method_profile_revisions": 0, "auth_epoch": 1}  # 0.3 的 profile 升级前已装
    assert report["auth_epoch"] == after["auth_epoch"]


def test_a_failed_upgrade_rolls_back_every_step(world):
    """最后一步（记控制面事件）失败：这次写下的策略、登记、绑定与推进的授权纪元一起回滚，各表行数回到升级之前。"""
    assert world.footprints["after_failure"] == world.footprints["before"]


def test_the_whole_scope_is_switched_to_0_3(world):
    scope, report = world.scope, world.report
    # 升级前建的对象（第 1 版绑定在 0.2，旧绑定行保留）现在都绑在 0.3 的第 2 版；另有升级前切过去的 Company
    latest = _owner_rows(scope, """SELECT DISTINCT ON (b.object_id) b.contract_version, b.binding_version,
                                          b.profile_canonical_hash
                                     FROM gov_object_protocol_bindings b
                                    WHERE b.scope_id=%s AND EXISTS (
                                          SELECT 1 FROM gov_object_protocol_bindings f
                                           WHERE f.scope_id=b.scope_id AND f.object_id=b.object_id
                                             AND f.binding_version=1 AND f.contract_version=%s)
                                    ORDER BY b.object_id, b.binding_version DESC""", V02)
    profile = world_v03_profile.content()
    assert {(row["contract_version"], row["binding_version"], row["profile_canonical_hash"]) for row in latest} == {
        (V03, 2, profile["canonical_hash"])}
    assert len(latest) == report["objects"] + 1
    assert _owner_rows(scope, """SELECT registered_by, detail->>'registration' AS registration, count(*) AS n
                                  FROM gov_object_protocol_bindings WHERE scope_id=%s AND binding_version=2
                                 GROUP BY 1, 2 ORDER BY 1""") == [
        {"registered_by": "test", "registration": "upgrade_world", "n": report["objects"]},
        {"registered_by": "test-before-the-upgrade", "registration": None, "n": 1}]
    assert report["profile"] == {"profile_id": profile["profile_id"], "revision": profile["revision"],
                                 "canonical_hash": profile["canonical_hash"], "already_installed": True}
    assert report["creation_policies"] == [{"domain_id": None, "policy_seq": 2},  # scope 级与 E&O 的域级都切
                                           {"domain_id": world.ids["domains"]["eo"], "policy_seq": 2}]
    with control._connect() as conn:
        control._begin(conn, scope)
        for domain_id in world.ids["domains"].values():
            content = protocol.creation_policy(conn, scope, domain_id)["content"]
            assert (content["default_contract_version"], content["default_profile_ref"]["revision"]) == (V03, "0.3.0")
        support_03 = protocol.current_registry(conn, scope, "tkos.world", V03)["content"]
        support_02 = protocol.current_registry(conn, scope, "tkos.world", V02)["content"]
    activation = {row["domain_id"]: row["content"] for row in _owner_rows(
        scope, """SELECT DISTINCT ON (domain_id) domain_id::text AS domain_id, content FROM gov_activation_policies
                   WHERE scope_id=%s ORDER BY domain_id, policy_seq DESC""")}
    assert activation == {domain_id: upgrade.activation_policy() for domain_id in world.ids["domains"].values()}
    assert sorted(item["domain_id"] for item in report["activation_policies"]) == sorted(world.ids["domains"].values())
    assert support_03 == upgrade.support_content()
    installed_02 = json.loads((DOCS / "runtime-world-support-0.2.json").read_text(encoding="utf-8"))
    assert support_02 == {**installed_02, "can_write": False}  # 照旧列出动作，只关掉写开关
    assert report["registries"] == {V03: 2, V02: 3}


def test_a_second_upgrade_is_refused_and_writes_nothing(world):
    before = _footprint(world.scope)
    for dry_run in (True, False):
        with pytest.raises(control.ControlError) as refused:
            _upgrade(world.scope, dry_run=dry_run)
        assert refused.value.code == "WORLD_ALREADY_UPGRADED"
        assert world.report["control_event_id"] in refused.value.message
    assert _footprint(world.scope) == before


def test_a_scope_that_is_not_on_0_2_is_refused(monkeypatch):
    monkeypatch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    label = uuid4().hex[:12]
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:  # 旧内核的 scope：创建策略默认 legacy
        scope = bootstrap.seed_scope(conn, f"runtime-acceptance-world-03-legacy-{label}",
                                     f"runtime-acceptance-world-03-legacy-company-{label}")["scope_id"]
    before = _footprint(scope)
    for dry_run in (True, False):
        with pytest.raises(control.ControlError) as refused:
            _upgrade(scope, dry_run=dry_run)
        assert refused.value.code == "PROTOCOL_NOT_SUPPORTED" and "tkos.legacy-governed" in refused.value.message
    assert _footprint(scope) == before


# ------------------------------------------------------------------ 升级之后
def test_0_3_writes_and_reads_work_after_the_upgrade(world):
    w, made = world.w, world.made
    done = w.act("ic", "world_confirm_completion", made["T_adj"], {"content": EVIDENCE})
    assert done["contract_version"] == V03
    assert w.read(made["T_adj"])["records"]["lifecycle"] == {
        "status": "closed", "display_name": "已关闭", "event_id": done["event_id"], "upgraded_from": None}
    upgraded = w.read(made["M_deliv"])["records"]["lifecycle"]
    assert (upgraded["status"], upgraded["upgraded_from"]["status"]) == ("in_progress", "delivered")
    created = w.act("owner", "world_create_object", params={
        "domain_id": world.ids["domains"]["eo"], "object_type": "Task",
        "payload": {"blocks": {}, "title": "合成 Task（升级后新建）", "parent_ref": w.ref(made["M_est"])}})
    assert _owner_rows(world.scope, """SELECT contract_version, binding_version FROM gov_object_protocol_bindings
                                        WHERE scope_id=%s AND object_id=%s""", created["object_id"]) == [
        {"contract_version": V03, "binding_version": 1}]
    listed = w.clients["ceo"].get("/v1/world/objects", params={"type": "Task", "limit": 100})
    assert listed.status_code == 200 and {item["contract_version"] for item in listed.json()["items"]} == {V03}


def test_an_unswitched_0_2_client_gets_the_documented_error_per_path(world):
    """契约 0.3 第 1.2 节、ADR-0011 决定 4：判权在协议检查之前，错误码因路径而异。"""
    w, made, pid, eo = world.w, world.made, world.pid, world.ids["domains"]["eo"]
    issue = {"issue_ref": f"{w.ref(made['M_prog'])}#issues/iss-x"}
    cases = [
        # 有目标的动作：0.3 已去掉的判权时就是 FORBIDDEN，其余到目标动作闸门 PROTOCOL_BINDING_CONFLICT
        ("FORBIDDEN", "dri", "world_accept", made["M_deliv"], {}),
        ("FORBIDDEN", "dri", "world_reject", made["M_deliv"], {}),
        ("PROTOCOL_BINDING_CONFLICT", "owner", "world_start", made["M_est"], {}),
        ("PROTOCOL_BINDING_CONFLICT", "owner", "world_assign", made["T_unassigned"], {"principal_id": pid["ic"]}),
        ("PROTOCOL_BINDING_CONFLICT", "ic", "world_revise_object", made["T_prog"], {"payload": {"title": "改名"}}),
        ("PROTOCOL_BINDING_CONFLICT", "dri", "world_confirm_mission", made["M_cand"], {"outcome": "accepted"}),
        ("PROTOCOL_BINDING_CONFLICT", "ceo", "world_mark_core_battle", made["M_est"], {}),
        # 建对象、写快照：所在域的默认契约已是 0.3
        ("PROTOCOL_NOT_SUPPORTED", "owner", "world_create_object", None, {
            "domain_id": eo, "object_type": "Task",
            "payload": {"blocks": {}, "title": "合成 Task", "parent_ref": w.ref(made["M_est"])}}),
        ("PROTOCOL_NOT_SUPPORTED", "ceo", "world_refresh_state", None, {"payload": {
            "title": "合成：周检", "subject_ref": w.ref(made["M_prog"]), "as_of": _moment(hours=-1),
            "payload_type": "execution_state", "source_event_refs": [], "blocks": {}}}),
        # 记外部事件、委托、问题：0.2 的支持登记照旧列出动作，写开关关了
        ("PROTOCOL_WRITE_DISABLED", "ceo", "world_record_event", None, {
            "category": "meeting", "subject_refs": [w.ref(made["T_prog"])], "occurred_at": _moment(hours=-1),
            "content": {"text": "合成：没切的客户端"}}),
        ("PROTOCOL_WRITE_DISABLED", "ic", "world_grant_delegation", None, {
            "delegate_principal_id": pid["agent"], "families": ["lifecycle"], "domain_ids": [eo],
            "valid_until": _moment(days=1)}),
        ("PROTOCOL_WRITE_DISABLED", "ic", "world_revoke_delegation", None, {"delegation_event_id": str(uuid4())}),
        ("PROTOCOL_WRITE_DISABLED", "ceo", "world_raise_issue", None, issue),
        ("PROTOCOL_WRITE_DISABLED", "ceo", "world_route_issue", None, {**issue, "to_principal_id": pid["dri"]}),
        ("PROTOCOL_WRITE_DISABLED", "dri", "world_own_issue", None, issue),
        ("PROTOCOL_WRITE_DISABLED", "dri", "world_dispose_issue", None, {
            **issue, "disposition": "no_action_close", "content": {"text": "合成：不处理"}}),
        ("PROTOCOL_WRITE_DISABLED", "dri", "world_return_issue", None, issue),
    ]
    found = {action: w.attempt(who, action, oid, params, contract=V02).json()["error"]["code"]
             for _, who, action, oid, params in cases}
    assert found == {action: code for code, _, action, _, _ in cases}


@pytest.mark.parametrize("name", ["accept", "reject", "start", "record"])
def test_a_0_2_command_sent_before_the_upgrade_replays_with_its_original_receipt(world, name):
    """同一个幂等键、同一个请求：返回原来的 0.2 回执，不写第二条。验收通过、退回已不在 0.3 的激活策略里，重放按回执
    里的契约版本取升级前那一版判权（新提交的同类 0.2 请求是 FORBIDDEN，见上一条）。"""
    sent = world.sent[name]
    assert sent["receipt"]["result"]["contract_version"] == V02
    counted = "SELECT (SELECT count(*) FROM gov_world_events WHERE scope_id=%s) AS events, " \
              "(SELECT count(*) FROM gov_action_receipts WHERE scope_id=%s) AS receipts"
    before = _owner_rows(world.scope, counted, world.scope)
    again = world.w.clients[sent["who"]].post("/v1/actions", json=sent["body"])
    assert again.status_code == 200, again.text
    assert again.json() == sent["receipt"]
    assert _owner_rows(world.scope, counted, world.scope) == before


def test_a_0_2_command_recorded_on_behalf_replays_until_its_delegation_is_revoked_after_the_upgrade(world):
    """升级前执行 Agent 按 Mission DRI 的委托代记了一条取消：升级后重试照样拿到原回执；Mission DRI 用 0.3 撤销这条委托以后，
    重放被拒（冻结的 0.2 读侧看不见 0.3 的撤销，由内核补这一步，ADR-0011 决定 4）。"""
    sent = world.sent["on_behalf"]
    assert sent["receipt"]["result"]["on_behalf_of"]["delegation_event_id"] == world.grant
    again = world.w.clients["agent"].post("/v1/actions", json=sent["body"])
    assert again.status_code == 200 and again.json() == sent["receipt"], again.text
    world.w.act("owner", "world_revoke_delegation", params={"delegation_event_id": world.grant})
    refused = world.w.clients["agent"].post("/v1/actions", json=sent["body"])
    assert refused.status_code == 403 and "no longer in force" in refused.json()["error"]["message"], refused.text
