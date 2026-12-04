"""#168、#169：共享代码显式认出 world/0.3，0.3 的绑定与请求不落到 0.1、0.2 的分支（不连数据库）。

逐条路径：协议的支持集合、解释标签、请求模型表与追加绑定；请求信封；执行分派；回执授权（读回执与重放）；
五个读端点与列对象的分派；profile 校验。测试钉的是「到了 0.3 的入口」，不是 0.1、0.2 的输出；0.3 入口本身的行为
在真实库上测（tests/test_world_v03_dispatch_db.py、tests/test_world_v03_actions_db.py）。
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from memory_service_runtime.governed import (db, models, profile, protocol, readers, routes, service,
                                             world_v01_models, world_v01_readers, world_v02_list, world_v02_models,
                                             world_v02_readers, world_v03, world_v03_list, world_v03_models,
                                             world_v03_profile, world_v03_readers)
from memory_service_runtime.governed.errors import GovernedError
from tests import world_read_shapes as shapes

V01, V02, V03 = "world/0.1", "world/0.2", "world/0.3"
ROOT = Path(__file__).resolve().parents[1]
SUPPORT = json.loads((ROOT / "docs/runtime-world-support-0.3.json").read_text(encoding="utf-8"))
# 0.1 与 0.2 都有的同名动作：0.3 的请求按声明的版本认领，不按动作名落到别的版本
SHARED = sorted(set(world_v01_models.ACTION_PARAMS) & set(world_v02_models.ACTION_PARAMS))


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def refused(code, call):
    with pytest.raises(GovernedError) as caught:
        call()
    assert caught.value.code == code, caught.value
    return caught.value


# ------------------------------------------------------------------ protocol
def test_0_3_is_compiled_in_beside_0_2():
    assert {("world", V02), ("world", V03)} <= protocol.SUPPORTED_PROTOCOL_CONTRACTS


def test_world_models_names_each_version_and_refuses_an_unknown_one():
    assert protocol.world_models(V03) is world_v03_models
    assert protocol.world_models(V02) is world_v02_models
    for unknown in (V01, "world/0.4"):
        refused("PROTOCOL_NOT_SUPPORTED", lambda: protocol.world_models(unknown))


def _interpretation(contract_version, content, support):
    installed = {"canonical_hash": content["canonical_hash"], "schema_version": content["profile_core_schema_version"],
                 "content": content}
    binding = {"protocol_id": "world", "contract_version": contract_version,
               "profile_canonical_hash": content["canonical_hash"]}
    return protocol._binding_interpretation(installed, {"contract_version": contract_version, "content": support},
                                            binding)[0]


def test_a_0_3_binding_is_interpreted_as_0_3_and_never_as_0_1():
    assert _interpretation(V03, world_v03_profile.content(), SUPPORT) == "world_v0_3"
    # 一个本进程不认识的 world 版本：拿 0.3 的 profile 冒充，也不会被当成 0.1
    assert _interpretation("world/0.4", world_v03_profile.content(),
                           {**SUPPORT, "readonly_compat": ["world/0.4"]}) != "world_v0_1"
    assert _interpretation(V03, world_v03_profile.content(), {**SUPPORT, "can_read": False}) == "read_unsupported"


def test_the_0_3_profile_is_validated_and_implies_0_3():
    content = world_v03_profile.content()
    assert profile.validate_profile_core(content).revision == "0.3.0"
    assert profile.implied_protocol(world_v03_profile.SCHEMA_VERSION, content) == ("world", V03)
    tampered = {**content, "display_name": "World 0.3 something else"}
    assert profile.implied_protocol(world_v03_profile.SCHEMA_VERSION, tampered) is None


class _Capture:
    def __init__(self):
        self.args = None

    def execute(self, sql, args):
        self.sql, self.args = sql, args
        return SimpleNamespace(fetchone=lambda: {"binding_id": uid(7)})


@pytest.mark.parametrize("version", [None, 2])
def test_insert_binding_writes_the_binding_version_it_is_given(version):
    conn = _Capture()
    fields = {"protocol_id": "world", "contract_version": V03, "profile_id": "urn:world",
              "profile_revision": "0.3.0", "profile_canonical_hash": "a" * 64, "record_origin": "synthetic"}
    extra = {} if version is None else {"binding_version": version}
    protocol.insert_binding(conn, uid(0), uid(1), fields, registered_by="test", **extra)
    assert "VALUES (%s,%s,%s," in conn.sql and conn.args[2] == (version or 1)


# ------------------------------------------------------------------ request envelope and execution
def _request(action, contract_version, *, target=True):
    return {"action_type": action, "contract_version": contract_version, "expected_versions": [],
            "idempotency_key": "world-0.3-dispatch-0001", "reason": "dispatch test", "params": {},
            "target": {"object_id": uid(1), "revision_id": uid(2), "expected_version": 1} if target else None}


def test_the_0_3_action_table_feeds_the_envelope_and_the_target_table():
    assert models.WORLD_TARGETS[V03] is world_v03_models.ACTION_TARGETS
    assert models._WORLD_V03_TYPES and set(world_v03_models.ACTION_PARAMS) == set(world_v03_models.ACTION_TARGETS)


def test_a_0_3_request_takes_the_0_3_params_and_refuses_what_0_3_dropped():
    """同名动作按声明的版本取参数模型；0.3 去掉的验收通过由 0.3 那一行拒，不按动作名落到 0.2 或 0.1。"""
    started = models.ActionRequest.model_validate(_request("world_start", V03))
    assert type(started.params) is world_v03_models.WorldV03LifecycleParams
    assert type(models.ActionRequest.model_validate(_request("world_start", V02)).params) is \
        world_v02_models.WorldV02LifecycleParams
    for dropped in ("world_accept", "world_reject"):
        assert dropped in world_v02_models.ACTION_PARAMS and dropped not in world_v03_models.ACTION_PARAMS
        with pytest.raises(ValueError):
            models.ActionRequest.model_validate(_request(dropped, V03))


def _fake_request(action):
    return SimpleNamespace(action_type=action, contract_version=V03, target=None,
                           params=SimpleNamespace(model_dump=lambda **kwargs: {}))


@pytest.mark.parametrize("action", SHARED)
def test_a_0_3_request_reaches_the_0_3_execution(action):
    request = _fake_request(action)
    assert world_v03.claims(request)
    if action in world_v03_models.ACTION_PARAMS:
        assert type(service._execution_factory(None, None, request)) is world_v03.WorldExecution
    else:  # 0.3 去掉的动作：信封先拒，执行分派这一层兜底再拒
        refused("ACTION_NOT_SUPPORTED_FOR_PROTOCOL", lambda: service._execution_factory(None, None, request))


# ------------------------------------------------------------------ receipts
class Reached(Exception):
    pass


def _receipt(contract_version, action="world_record_event"):
    return {"receipt_id": uid(5), "action_type": action, "result": {"contract_version": contract_version},
            "object_versions": [], "target_object_id": None, "request_hash": "b" * 64}


def _only_0_3(monkeypatch):
    def reached(conn, ctx, row, **kwargs):
        raise Reached(kwargs.get("replay", False))

    def wrong(*args, **kwargs):
        raise AssertionError("a 0.3 receipt went to the 0.1 or 0.2 readers")

    monkeypatch.setattr(world_v03_readers, "authorize_receipt", reached)
    for module in (world_v01_readers, world_v02_readers):
        monkeypatch.setattr(module, "authorize_receipt", wrong)


def test_reading_a_0_3_receipt_is_authorized_by_the_0_3_readers(monkeypatch):
    _only_0_3(monkeypatch)
    assert world_v01_readers.is_receipt(_receipt(V03))  # 0.1 只看动作名
    with pytest.raises(Reached) as caught:
        readers.authorize_receipt(None, None, _receipt(V03))
    assert caught.value.args == (False,)


def test_replaying_a_0_3_receipt_is_authorized_by_the_0_3_readers(monkeypatch):
    _only_0_3(monkeypatch)
    row = _receipt(V03)
    conn = SimpleNamespace(execute=lambda sql, args: SimpleNamespace(fetchone=lambda: row))
    ctx = db.AuthContext(uid(0), "tenant", "company", uid(9), "human", 1, [])  # 重放换上回执版本的判权上下文（#174）
    request = SimpleNamespace(idempotency_key="world-0.3-dispatch-0001", action_type=row["action_type"])
    with pytest.raises(Reached) as caught:
        service._replay(conn, ctx, request, row["request_hash"])
    assert caught.value.args == (True,)


def test_the_0_3_receipt_rules_read_like_0_2_and_replay_only_for_the_original_caller(monkeypatch):
    checked = []
    monkeypatch.setattr(world_v03_readers, "head_and_binding", lambda conn, ctx, oid: checked.append(oid))
    row = {**_receipt(V03), "object_versions": [{"object_id": uid(1)}], "target_object_id": uid(2),
           "principal_id": uid(8), "result": {"contract_version": V03, "subject_refs": [{"object_id": uid(3)}]}}
    assert world_v03_readers.authorize_receipt(None, None, row) is None
    assert sorted(checked) == [uid(1), uid(2), uid(3)]
    # 重放按当前权限复核（同 0.2，真实库上的复核见 test_world_v03_actions_db）：先要是原调用者
    refused("FORBIDDEN", lambda: world_v03_readers.authorize_receipt(
        None, SimpleNamespace(principal_id=uid(9)), row, replay=True))
    assert not world_v03_readers.is_receipt(_receipt(V02)) and world_v03_readers.is_receipt(_receipt(V03))


# ------------------------------------------------------------------ read endpoints and the list
READS = {"read_object": ("get", ""), "state": ("get", "/state"), "events": ("get", "/events"),
         "children": ("get", "/children"), "context": ("post", "/context")}
# 0.3 入口的假读侧返回的最小合法响应（路由带响应模型）；被谁调用看 seen。
SHAPES = {"read_object": shapes.object_view, "state": shapes.state, "events": shapes.events, "children": shapes.children}


@pytest.fixture
def api(monkeypatch):
    """路由挂在假事务上；对象 uid(3) 绑定在 0.3，scope 没有读策略。0.3 的入口记下被谁调用，0.1、0.2 的入口一被调用就失败。"""
    from memory_service_runtime.governed import (db, world_read_policy, world_v01_context, world_v02_context,
                                                 world_v02_legacy)
    seen = []

    @contextmanager
    def transaction(token):
        yield "conn", SimpleNamespace(scope_id=uid(0), principal_id=uid(9))

    def entry(name):
        def fake(conn, ctx, object_id, *rest, **options):
            seen.append((name, object_id))
            return shapes.context(object_id, rest[0].question) if name == "context" else SHAPES[name](object_id)
        return fake

    def wrong(*args, **kwargs):
        raise AssertionError("a 0.3 object went to the 0.1 or 0.2 read side")

    def listed(conn, ctx, given, limit, cursor, *, reading):
        seen.append(("list", limit))
        return {"items": [], "next_cursor": None}

    monkeypatch.setattr(db, "transaction", transaction)
    monkeypatch.setattr(world_v03_readers, "head_and_binding",
                        lambda conn, ctx, object_id: ({"object_id": object_id}, {"contract_version": V03}))
    monkeypatch.setattr(world_read_policy, "load", lambda conn, ctx: None)
    for name in READS:
        monkeypatch.setattr(world_v03_readers, name, entry(name))
    for module in (world_v01_readers, world_v02_readers, world_v02_legacy):
        for name in ("read_object", "state", "events", "children"):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, wrong)
    for module in (world_v01_context, world_v02_context):
        monkeypatch.setattr(module, "build", wrong)
    monkeypatch.setattr(world_v03_list, "applies", lambda conn, ctx: True)
    monkeypatch.setattr(world_v03_list, "list_objects", listed)
    monkeypatch.setattr(world_v02_list, "list_objects", wrong)
    app = FastAPI()
    app.include_router(routes.router)
    routes.install_errors(app)
    return TestClient(app, headers={"Authorization": "Bearer synthetic"}), seen


@pytest.mark.parametrize("name", list(READS))
def test_each_read_endpoint_sends_a_0_3_object_to_the_0_3_read_side(api, name):
    client, seen = api
    method, suffix = READS[name]
    url = f"/v1/world/objects/{uid(3)}{suffix}"
    response = client.post(url, json={"question": "进展到哪了"}) if method == "post" else client.get(url)
    assert response.status_code == 200
    assert seen == [(name, uid(3))]


def test_a_0_3_object_ignores_the_0_2_view_of_0_1_objects(api):
    client, seen = api
    assert client.get(f"/v1/world/objects/{uid(3)}", params={"view": V02}).status_code == 200
    assert seen == [("read_object", uid(3))]


def test_the_list_of_a_scope_bound_to_0_3_goes_to_the_0_3_module(api):
    client, seen = api
    assert client.get("/v1/world/objects", params={"limit": 5}).json() == {"items": [], "next_cursor": None}
    assert seen == [("list", 5)]


def test_the_0_3_list_derives_and_names_each_object_by_its_own_version():
    from memory_service_runtime.governed import world_v01_registry, world_v02_registry, world_v03_registry
    assert set(world_v03_list._LIFECYCLE) == set(world_v03_list._REGISTRY) == {V01, V02, V03}
    assert world_v03_list._LIFECYCLE[V03] is world_v03_readers.lifecycle
    assert world_v03_list._LIFECYCLE[V02] is world_v02_readers.lifecycle
    assert world_v03_list._LIFECYCLE[V01] is world_v01_readers.lifecycle
    assert world_v03_list._REGISTRY == {V01: world_v01_registry, V02: world_v02_registry, V03: world_v03_registry}
    row = {"object_id": uid(1), "object_type": "Task", "title": "t", "version": 1, "revision_id": uid(2),
           "object_version": 1, "domain_id": uid(4), "external_refs": None, "contract_version": V03}
    upgraded = {"contract_version": V02, "status": "delivered", "display_name": "已交付", "event_id": uid(6)}
    head = world_v03_list.header(row, {"status": "in_progress", "display_name": "进行中", "event_id": uid(5),
                                       "formal_event_id": None, "round": None, "upgraded_from": upgraded})
    assert head["contract_version"] == V03 and head["lifecycle"] == {
        "status": "in_progress", "display_name": "进行中", "event_id": uid(5), "upgraded_from": upgraded}
    # 0.2 对象照 0.2 的生命周期视图，没有 upgraded_from
    head = world_v03_list.header({**row, "contract_version": V02},
                                 {"status": "delivered", "display_name": "已交付", "event_id": uid(6),
                                  "formal_event_id": None, "round": None})
    assert head["lifecycle"] == {"status": "delivered", "display_name": "已交付", "event_id": uid(6)}
