"""#168、#169：共享代码显式认出 tkos.world/0.3，真实库（隔离栈）。

供给与播种同 tests/test_world_v03_lifecycle_db.py：一个随机 tenant 的 0.2 scope，经 HTTP 推出各状态的对象。然后照原地
升级的做法动其中两个 Task（升级命令在 #174）：控制面装 0.3 的 profile（CLI 的 install_profile，核契约与登记字节）与
0.3 的支持登记，把这两个 Task 追加绑定到 0.3（第 2 版，0041 的绑定门放行 0.2→0.3）；其中一个另记一条 0.3 的确认完成
（0.3 的执行类还没有，直接写回执与事件行）。断言：

1. 0.3 的 profile 经控制面装得进去，登记字节不对就装不进去；
2. 内核取对象给 0.3 对象的解释标签是 world_v0_3，0.2 对象照旧 world_v0_2；
3. 读端点对 0.3 对象给出 0.3 的读投影（#169 起；升级前已交付的带 upgraded_from），0.2 对象照旧按 0.2 读；
4. 列对象分派到 0.3 的模块：0.3 对象的生命周期按跨版本推导（0.2 已交付 → 映射成进行中；0.2 调整中 → 进行中，再接
   0.3 的确认完成 → 已关闭），0.2 对象照旧。
5. 0.1 的写入已退役（#245）：声明 0.1 的写入认证之后被拒，拒绝里说改用 0.3；控制面也装不进 0.1 的 profile。
6. Method 0.1–0.5 已退役（#245）：声明 Method 版本的通用动作认证之后被拒，拒绝里说改用 0.3。
"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from uuid import uuid4
import json

import pytest
from psycopg.types.json import Jsonb

from memory_service_runtime.governed import control, db, protocol, world_v03_profile
from tests.test_world_v03_lifecycle_db import DOCS, SPEC, World, _install, _run, _seed, provision

pytestmark = [pytest.mark.db, pytest.mark.owner]
V02, V03 = "tkos.world/0.2", "tkos.world/0.3"
CONTRACTS = DOCS / "contracts"
UPGRADED = ("T_deliv", "T_adj")


def _upgrade_two_tasks(scope: str, made: dict[str, str], ic: str) -> str:
    """装 0.3 的 profile 与支持登记，把两个 Task 追加绑定到 0.3；给 T_adj 记一条 0.3 的确认完成，返回事件 id。"""
    _run(control.install_profile, scope_id=scope, profile_json=str(CONTRACTS / "world-profile-0.3.json"),
         contract_file=str(CONTRACTS / "tkos-world-0.3.md"), world_registry_file=str(CONTRACTS / "world-registry-0.3.json"))
    _run(control.set_registry, scope_id=scope, protocol_id="tkos.world", contract_version=V03,
         content_json=str(DOCS / "runtime-world-support-0.3.json"))
    content = world_v03_profile.content()
    fields = {"protocol_id": "tkos.world", "contract_version": V03, "profile_id": content["profile_id"],
              "profile_revision": content["revision"], "profile_canonical_hash": content["canonical_hash"],
              "record_origin": "synthetic"}
    with control._connect() as conn:
        control._begin(conn, scope)
        for key in UPGRADED:
            protocol.insert_binding(conn, scope, made[key], fields, registered_by="world-03-dispatch-test",
                                    binding_version=2)
        receipt = str(uuid4())
        conn.execute("""INSERT INTO gov_action_receipts (receipt_id, scope_id, principal_id, idempotency_key,
                                                          request_hash, action_type, auth_epoch, result,
                                                          object_versions, target_object_id)
                        VALUES (%s,%s,%s,%s,%s,'world_confirm_completion',1,%s,'[]',%s)""",
                     (receipt, scope, ic, f"world-03-dispatch-{uuid4().hex[:12]}", "c" * 64,
                      Jsonb({"contract_version": V03}), made["T_adj"]))
        latest = conn.execute(
            """SELECT r.object_version, r.revision_id::text AS revision_id FROM gov_objects o
                 JOIN gov_object_revisions r ON r.scope_id=o.scope_id AND r.revision_id=o.latest_revision_id
                WHERE o.scope_id=%s AND o.object_id=%s""", (scope, made["T_adj"])).fetchone()
        pinned = {"object_id": made["T_adj"], "object_version": latest["object_version"],
                  "revision_id": latest["revision_id"], "block": None, "component": None}
        return str(conn.execute(
            """INSERT INTO gov_world_events (scope_id, kind, subject_refs, principal_id, occurred_at, recorded_at,
                                             content, action_id, contract_version)
               VALUES (%s,'complete',%s,%s,now(),now(),%s,%s,%s) RETURNING event_id""",
            (scope, Jsonb([pinned]), ic, Jsonb({"text": "合成：带证据确认完成"}), receipt, V03)).fetchone()["event_id"])


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-03-dispatch")
    spec = {**SPEC, "tenant_id": f"runtime-acceptance-world-03-dispatch-{uuid4().hex[:12]}"}
    (tmp / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    patch.setattr(provision, "DOCS", DOCS)
    patch.setattr(sys, "argv", ["provision.py", str(tmp / "spec.json"), str(tmp / "out")])
    try:
        provision.main()
        ids, tokens = _install(tmp / "out", tmp)
        client = World(ids, tokens)
        made, at = _seed(client)
        completed = _upgrade_two_tasks(ids["scope_id"], made, ids["principals"]["ic"]["principal_id"])
        yield SimpleNamespace(ids=ids, made=made, at=at, completed=completed, ceo=client.clients["ceo"],
                              session=lambda: db.transaction(tokens["ceo"]))
    finally:
        db._close_pool()
        patch.undo()


def test_the_0_3_profile_installs_through_the_control_plane_only_with_the_pinned_bytes(world):
    with control._connect() as conn:
        control._begin(conn, world.ids["scope_id"])
        row = conn.execute("""SELECT canonical_hash FROM gov_method_profile_revisions
                               WHERE scope_id=%s AND profile_id='urn:tkos:world' AND revision='0.3.0'""",
                           (world.ids["scope_id"],)).fetchone()
    assert row["canonical_hash"] == world_v03_profile.content()["canonical_hash"]
    with pytest.raises(control.ControlError) as refused:
        _run(control.install_profile, scope_id=world.ids["scope_id"], profile_json=str(CONTRACTS / "world-profile-0.3.json"),
             contract_file=str(CONTRACTS / "tkos-world-0.3.md"), world_registry_file=str(CONTRACTS / "world-registry-0.2.json"))
    assert refused.value.code == "PROFILE_CONTENT_CONFLICT"


def test_the_kernel_read_labels_a_0_3_object_world_v0_3(world):
    with world.session() as (conn, ctx):
        labels = {key: protocol.read_metadata(conn, ctx.scope_id, world.made[key])["interpretation_status"]
                  for key in ("T_deliv", "T_adj", "T_prog")}
    assert labels == {"T_deliv": "world_v0_3", "T_adj": "world_v0_3", "T_prog": "world_v0_2"}


def test_the_read_endpoints_answer_for_a_0_3_object_from_the_0_3_read_side(world):
    """#169 起五个读端点对 0.3 对象给出 0.3 的读投影。取上下文要沿主干读到 Company，主干上还绑在 0.2 的对象读不了，
    这个只切了两个 Task 的 scope 里不测；整个 scope 切过去之后的取上下文见 tests/test_world_v03_actions_db.py。"""
    made, at = world.made, world.at
    lifecycle = {}
    for key in UPGRADED:
        base = f"/v1/world/objects/{made[key]}"
        view = world.ceo.get(base)
        assert view.status_code == 200, view.text
        assert view.json()["protocol"]["interpretation_status"] == "world_v0_3"
        lifecycle[key] = view.json()["records"]["lifecycle"]
        for suffix in ("/state", "/events", "/children"):
            assert world.ceo.get(base + suffix).status_code == 200
    assert lifecycle["T_deliv"]["upgraded_from"] == {"contract_version": V02, "status": "delivered",
                                                     "display_name": "已交付", "event_id": at["T_deliv.deliver"]}
    assert (lifecycle["T_adj"]["status"], lifecycle["T_adj"]["event_id"], lifecycle["T_adj"]["upgraded_from"]) == (
        "closed", world.completed, None)
    events = {event["event_id"]: event for event in world.ceo.get(f"/v1/world/objects/{made['T_adj']}/events").json()[
        "events"]}
    assert (events[at["T_adj.reject"]]["kind"], events[world.completed]["kind"]) == ("reject", "complete")


def test_a_0_2_object_in_the_same_scope_is_still_read_under_0_2(world):
    body = world.ceo.get(f"/v1/world/objects/{world.made['T_prog']}").json()
    assert set(body) >= {"business", "identity", "records"}
    assert body["records"]["lifecycle"]["status"] == "in_progress"


def test_the_list_derives_0_3_objects_across_versions_and_0_2_objects_as_before(world):
    made, at = world.made, world.at
    response = world.ceo.get("/v1/world/objects", params={"type": "Task", "limit": 100})
    assert response.status_code == 200, response.text
    items = {item["object_id"]: item for item in response.json()["items"]}
    lifecycle = {key: (items[made[key]]["contract_version"], items[made[key]]["lifecycle"]["status"],
                       items[made[key]]["lifecycle"]["event_id"]) for key in ("T_deliv", "T_adj", "T_prog", "T_closed")}
    assert lifecycle == {
        "T_deliv": (V03, "in_progress", at["T_deliv.deliver"]),  # 0.2 已交付，映射成进行中，仍由那条交付推出
        "T_adj": (V03, "closed", world.completed),  # 0.2 调整中 → 进行中，再接 0.3 的确认完成
        "T_prog": (V02, "in_progress", at["T_prog.start"]),
        "T_closed": (V02, "closed", at["T_closed.accept"]),
    }
    assert items[made["T_adj"]]["lifecycle"]["display_name"] == "已关闭"


def _receipts(world) -> int:
    with world.session() as (conn, ctx):
        return conn.execute("SELECT count(*) AS n FROM gov_action_receipts WHERE scope_id=%s",
                            (ctx.scope_id,)).fetchone()["n"]


def test_a_write_declaring_0_1_is_refused_after_authentication_and_says_to_use_0_3(world):
    """拒绝只看声明的版本：目标在不在，答复都一样，什么都不写；没认证的照旧先拿 401。"""
    from fastapi.testclient import TestClient
    from memory_service_app.main import app
    V01 = "tkos.world/0.1"

    def body(action, params, target=None):
        return {"action_type": action, "contract_version": V01, "target": target, "expected_versions": [],
                "idempotency_key": f"world-01-retired-{uuid4()}", "reason": "world 0.1 退役后的拒绝（合成数据）",
                "params": params}

    task = world.ceo.get(f"/v1/world/objects/{world.made['T_prog']}").json()["business"]
    bodies = [
        body("world_create_object", {"domain_id": world.ids["domains"]["company"], "object_type": "Company",
                                     "payload": {"title": "0.1 请求"}}),
        body("world_revise_object", {"payload": {"title": "0.1 请求"}},
             {"object_id": world.made["T_prog"], "revision_id": task["revision_id"],
              "expected_version": task["object_version"]}),
        body("world_revise_object", {"payload": {"title": "0.1 请求"}},
             {"object_id": str(uuid4()), "revision_id": str(uuid4()), "expected_version": 1}),
    ]
    before = _receipts(world)
    answers = set()
    for request in bodies:
        for path in ("/v1/actions/prepare", "/v1/actions"):
            response = world.ceo.post(path, json=request)
            assert response.status_code == 409, (path, response.text)
            error = response.json()["error"]
            assert error["code"] == "PROTOCOL_NOT_SUPPORTED"
            answers.add(error["message"])
    assert answers == {protocol.RETIRED_PROTOCOL_CONTRACTS[("tkos.world", V01)]}
    assert "tkos.world/0.3" in answers.pop()
    assert _receipts(world) == before
    for headers in ({}, {"Authorization": "Bearer not-a-credential"}):
        response = TestClient(app, headers=headers).post("/v1/actions", json=bodies[0])
        assert response.status_code == 401, response.text


def test_the_control_plane_no_longer_installs_a_0_1_profile(world):
    with pytest.raises(control.ControlError) as refused:
        _run(control.install_profile, scope_id=world.ids["scope_id"], profile_json=str(CONTRACTS / "world-profile-0.1.json"),
             contract_file=str(CONTRACTS / "tkos-world-0.1.md"), world_registry_file=str(CONTRACTS / "world-registry-0.1.json"))
    assert refused.value.code == "PROTOCOL_NOT_SUPPORTED"
    assert "tkos.world/0.3" in refused.value.message


@pytest.mark.parametrize("version", ["tkos.method/0.1", "tkos.method/0.2", "tkos.method/0.3", "tkos.method/0.4",
                                     "tkos.method/0.5"])
def test_a_write_declaring_a_method_version_is_refused_after_authentication_and_says_to_use_0_3(world, version):
    """拒绝只看声明的版本：目标是 world 对象、不存在，答复都一样，什么都不写；没认证的照旧先拿 401。"""
    from fastapi.testclient import TestClient
    from memory_service_app.main import app

    def body(action, params, target=None):
        return {"action_type": action, "contract_version": version, "target": target, "expected_versions": [],
                "idempotency_key": f"method-retired-{uuid4()}", "reason": "Method 退役后的拒绝（合成数据）",
                "params": params}

    task = world.ceo.get(f"/v1/world/objects/{world.made['T_prog']}").json()["business"]
    bodies = [
        body("create_object", {"domain_id": world.ids["domains"]["company"], "object_type": "CompanyOutcome",
                               "payload": {"title": "Method 请求"}}),
        body("propose_revision", {"payload": {"title": "Method 请求"}},
             {"object_id": world.made["T_prog"], "revision_id": task["revision_id"],
              "expected_version": task["object_version"]}),
        body("propose_revision", {"payload": {"title": "Method 请求"}},
             {"object_id": str(uuid4()), "revision_id": str(uuid4()), "expected_version": 1}),
    ]
    before = _receipts(world)
    answers = set()
    for request in bodies:
        for path in ("/v1/actions/prepare", "/v1/actions"):
            response = world.ceo.post(path, json=request)
            assert response.status_code == 409, (path, response.text)
            error = response.json()["error"]
            assert error["code"] == "PROTOCOL_NOT_SUPPORTED"
            answers.add(error["message"])
    assert answers == {protocol.RETIRED_PROTOCOL_CONTRACTS[("tkos.method", version)]}
    assert f"{version} is retired" in next(iter(answers)) and "tkos.world/0.3" in next(iter(answers))
    assert _receipts(world) == before
    for headers in ({}, {"Authorization": "Bearer not-a-credential"}):
        response = TestClient(app, headers=headers).post("/v1/actions", json=bodies[0])
        assert response.status_code == 401, response.text
