"""tkos.world/0.1 的内核接线：迁移钉定、请求信封、写入退役后的拒绝（#245）、读解释与取对象投影（不连数据库）。"""
from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from memory_service_runtime.governed import control
from memory_service_runtime.governed import world_v01_profile as profile

ROOT = Path(__file__).resolve().parents[1]
# 契约或登记每改一次就追加一个重钉迁移；当前的绑定门以最新那个为准。
MIGRATION = ROOT / "src/memory_service_app/migrations/0035_world_v01_gates_repin.sql"


def test_world_migration_pins_the_same_contract_and_registry_bytes_as_the_profile():
    sql = MIGRATION.read_text(encoding="utf-8")
    assert "NEW.protocol_id = 'tkos.world' AND NEW.contract_version = 'tkos.world/0.1'" in sql
    assert profile.CONTRACT_SHA256 in sql and profile.REGISTRY_SHA256 in sql
    assert f"prow.content->'world_registry_ref'->>'revision' = '{profile.REGISTRY_REVISION}'" in sql
    assert f"prow.schema_version = '{profile.SCHEMA_VERSION}'" in sql


def test_the_runtime_loads_a_bundled_registry_byte_identical_to_the_contract_copy():
    from memory_service_runtime.governed import world_v01_registry
    assert world_v01_registry.registry_bytes() == (ROOT / "docs/contracts/world-registry-0.1.json").read_bytes()
    assert world_v01_registry.registry()["revision"] == profile.REGISTRY_REVISION


def test_a_bundled_registry_that_does_not_match_the_pin_fails_closed(monkeypatch):
    from memory_service_runtime.governed import world_v01_registry
    monkeypatch.setattr(world_v01_registry.profile, "REGISTRY_SHA256", "0" * 64)
    world_v01_registry.registry.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="hash mismatch"):
            world_v01_registry.registry()
    finally:
        world_v01_registry.registry.cache_clear()


def test_a_company_payload_keeps_every_block_and_stores_empty_blocks_as_null():
    from memory_service_runtime.governed import world_v01_models as models
    assert models.validate_input("Company", {"title": "E&O 公司"}) == {
        "title": "E&O 公司", "blocks": {"identity": None, "constraint": None}}
    identity = {"text": "一家做企业经营系统的公司。", "artifacts": ["https://example.test/brief"]}
    assert models.validate_input("Company", {"title": "E&O 公司", "blocks": {"identity": identity}}) == {
        "title": "E&O 公司",
        "blocks": {"identity": {"text": "一家做企业经营系统的公司。", "refs": [],
                                "artifacts": ["https://example.test/brief"]},
                   "constraint": None}}


@pytest.mark.parametrize("payload", [
    {},                                                                   # 标题必填
    {"title": "   "},                                                     # 标题不能只有空白
    {"title": "E&O", "owner": "x"},                                       # 多余字段
    {"title": "E&O", "blocks": {"choices": {"text": "x"}}},               # 不是 Company 的块
    {"title": "E&O", "blocks": {"identity": {"text": "x", "note": "y"}}},  # 块只有三件套
    {"title": "E&O", "blocks": {"identity": {"text": "   "}}},             # 空内容不能冒充非空块
    {"title": "E&O", "blocks": {"identity": {"text": "x", "artifacts": ["ftp://example.test/a"]}}},
])
def test_a_company_payload_that_breaks_the_contract_is_refused(payload):
    from memory_service_runtime.governed import world_v01_models as models
    with pytest.raises(ValueError):
        models.validate_input("Company", payload)


def _create_company(**overrides):
    body = {"action_type": "world_create_object", "target": None, "expected_versions": [],
            "idempotency_key": "world-create-company-0001", "reason": "Synthetic world company root",
            "contract_version": "tkos.world/0.1",
            "params": {"domain_id": "0b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e01", "object_type": "Company",
                       "payload": {"title": "E&O 公司"}}}
    body.update(overrides)
    return body


def test_a_world_create_request_parses_under_the_world_contract_only():
    from memory_service_runtime.governed.models import ActionRequest
    from memory_service_runtime.governed.world_v01_models import WorldCreateObjectParams
    request = ActionRequest.model_validate(_create_company())
    assert isinstance(request.params, WorldCreateObjectParams)
    assert request.params.object_type == "Company"


@pytest.mark.parametrize("overrides", [
    {"contract_version": None},
    {"contract_version": "tkos.method/0.5"},
    {"target": {"object_id": "0b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e01", "revision_id": "0b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e02",
                "expected_version": 1}},
    {"params": {"domain_id": "0b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e01", "object_type": "Company",
                "payload": {"title": "E&O"}, "extra": 1}},
    {"params": {"domain_id": "0b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e01", "object_type": "Constraint",
                "payload": {"title": "E&O"}}},
])
def test_a_world_create_request_outside_its_envelope_is_refused(overrides):
    from memory_service_runtime.governed.models import ActionRequest
    with pytest.raises(ValueError):
        ActionRequest.model_validate(_create_company(**overrides))


def _assert_retired(error):
    assert error.value.code == "PROTOCOL_NOT_SUPPORTED" and error.value.status == 409
    assert "tkos.world/0.1 is retired" in error.value.message and "tkos.world/0.3" in error.value.message


def _revise_company():
    return _create_company(action_type="world_revise_object", params={"payload": {"title": "E&O"}},
                           target={"object_id": "0b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e03",
                                   "revision_id": "0b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e04", "expected_version": 1})


@pytest.mark.parametrize("body", [_create_company(), _revise_company()])
def test_a_request_declaring_0_1_is_refused_before_any_object_is_read(body):
    """不带连接也拒：拒绝只看请求声明的版本，目标对象在不在都一样，不泄漏。"""
    from types import SimpleNamespace
    from memory_service_runtime.governed import service
    from memory_service_runtime.governed.errors import GovernedError
    from memory_service_runtime.governed.models import ActionRequest
    with pytest.raises(GovernedError) as error:
        service._execution_factory(None, SimpleNamespace(scope_id="s"), ActionRequest.model_validate(body))
    _assert_retired(error)


WORLD = ("tkos.world", "tkos.world/0.1")


def test_0_1_is_retired_for_writes_and_its_profile_still_names_its_bindings():
    from memory_service_runtime.governed import profile as core
    from memory_service_runtime.governed import protocol
    assert WORLD not in protocol.SUPPORTED_PROTOCOL_CONTRACTS
    assert WORLD in protocol.RETIRED_PROTOCOL_CONTRACTS and WORLD in protocol.READ_ONLY_PROTOCOL_CONTRACTS
    assert core.implied_protocol(profile.SCHEMA_VERSION, profile.content()) == WORLD
    assert core.implied_protocol(profile.SCHEMA_VERSION, {**profile.content(), "display_name": "x"}) is None
    with pytest.raises(ValueError):
        core.validate_profile_core(profile.content())


def _world_binding_rows(can_read=True):
    content = profile.content()
    installed = {"schema_version": profile.SCHEMA_VERSION, "content": content,
                 "canonical_hash": content["canonical_hash"]}
    registry_row = {"contract_version": "tkos.world/0.1", "content": {
        "can_read": can_read, "can_create": True, "can_write": True, "evidence_upload": False,
        "actions": ["world_create_object"], "object_types": ["Company"],
        "readonly_compat": ["tkos.world/0.1"], "notes": "synthetic"}}
    binding = {"protocol_id": "tkos.world", "contract_version": "tkos.world/0.1",
               "profile_id": profile.PROFILE_ID, "profile_revision": profile.PROFILE_REVISION,
               "profile_canonical_hash": content["canonical_hash"]}
    return installed, registry_row, binding


def test_a_world_binding_is_interpreted_only_under_a_read_grant(monkeypatch):
    from memory_service_runtime.governed import protocol
    assert protocol._binding_interpretation(*_world_binding_rows())[0] == "world_v0_1"
    assert protocol._binding_interpretation(*_world_binding_rows(can_read=False))[0] == "read_unsupported"


def test_other_protocols_read_gate_never_interprets_a_world_object(monkeypatch):
    """共享的读支持闸门是 Method、A2、legacy 读取器的闸门；world 对象经它一律被拒。"""
    from memory_service_runtime.governed import protocol
    from memory_service_runtime.governed.errors import GovernedError
    monkeypatch.setattr(protocol, "read_metadata", lambda conn, scope, oid: {
        "registration_status": "registered", "interpretation_status": "world_v0_1"})
    with pytest.raises(GovernedError) as error:
        protocol.require_read_support(None, "s", "o")
    assert error.value.code == "PROTOCOL_NOT_SUPPORTED"


@pytest.mark.parametrize("declared", [None, "tkos.method/0.5", "tkos.world/0.1", "tkos.world/0.2", "tkos.world/0.3"])
def test_a_write_touching_a_0_1_bound_object_is_refused_whatever_it_declares(declared, monkeypatch):
    """目标或依赖绑定在 0.1 上：不论声明哪个版本都拒，拒绝里说改用 0.3；绑定之外的行不读。"""
    from memory_service_runtime.governed import protocol
    from memory_service_runtime.governed.errors import GovernedError
    binding = _world_binding_rows()[2]
    monkeypatch.setattr(protocol, "current_binding", lambda conn, scope, oid: binding)
    with pytest.raises(GovernedError) as error:
        protocol.gate_target_action(None, "s", "o", "world_revise_object", declared)
    _assert_retired(error)
    with pytest.raises(GovernedError) as error:
        protocol.gate_dependency(None, "s", "o", declared or "tkos.world/0.3")
    _assert_retired(error)


@pytest.mark.parametrize("declared", ["tkos.world/0.1", "tkos.world/0.3"])
def test_creating_in_a_domain_whose_policy_defaults_to_0_1_is_refused(declared, monkeypatch):
    from memory_service_runtime.governed import protocol
    from memory_service_runtime.governed.errors import GovernedError
    content = profile.content()
    policy = {"content": {"default_protocol": "tkos.world", "default_contract_version": "tkos.world/0.1",
                          "allow_legacy_create": False, "record_origin": "synthetic",
                          "default_profile_ref": {"profile_id": profile.PROFILE_ID, "revision": content["revision"]},
                          "experimental": True, "notes": "synthetic"}}
    monkeypatch.setattr(protocol, "creation_policy", lambda conn, scope, domain: policy)
    with pytest.raises(GovernedError) as error:
        protocol.resolve_creation(None, "s", "d", "Company", declared, action_type="world_create_object")
    _assert_retired(error)


def test_the_object_view_renders_every_block_with_its_citation_and_empty_ones_as_the_standard_sentence():
    from memory_service_runtime.governed import world_v01_readers as readers
    oid, rid = "0b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e01", "0b5a7e2c-7d4f-4c1e-9a55-3a4f1c2d9e02"
    head = {"object_id": oid, "object_type": "Company", "object_version": 1, "lifecycle_status": "recorded",
            "latest_revision_id": rid, "effective_revision_id": rid, "domain_id": "d"}
    revision = {"revision_id": rid, "object_version": 1, "payload": {
        "title": "E&O 公司", "blocks": {"identity": {"text": "做企业经营系统。", "refs": [], "artifacts": []},
                                       "constraint": None}}}
    view = readers.object_view(head, revision, {"interpretation_status": "world_v0_1"})
    assert (view["object_type"], view["type_display_name"], view["version"], view["title"]) == (
        "Company", "公司", 1, "E&O 公司")
    assert [(b["id"], b["display_name"], b["empty"], b["text"], b["ref"]) for b in view["blocks"]] == [
        ("identity", "身份", False, "做企业经营系统。", f"{oid}@1#identity"),
        ("constraint", "约束", True, "当前没有约束", f"{oid}@1#constraint"),
    ]
    assert view["attributes"] == {} and view["relations"] == []
    assert view["protocol"]["interpretation_status"] == "world_v0_1"


def test_installing_the_retired_0_1_profile_says_so_before_any_database_work():
    fixture = ROOT / "docs/contracts/world-profile-0.1.json"
    with pytest.raises(control.ControlError) as caught:
        control.install_profile(None, argparse.Namespace(profile_json=str(fixture)))
    assert caught.value.code == "PROTOCOL_NOT_SUPPORTED"
    assert "tkos.world/0.1 is retired" in caught.value.message and "tkos.world/0.3" in caught.value.message
