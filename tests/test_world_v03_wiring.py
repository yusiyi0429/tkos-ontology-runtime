"""tkos.world/0.3 的内核接线：profile 钉定、随包登记、支持登记与镜像里的安装材料、迁移 0041（不连数据库）。
迁移在真库上的行为见 tests/test_migrations.py，共享代码的分派见 tests/test_world_v03_dispatch.py。"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re

import pytest

from memory_service_runtime.governed import world_v03_profile as profile

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "docs/contracts/tkos-world-0.3.md"
REGISTRY = ROOT / "docs/contracts/world-registry-0.3.json"
REGISTRY_02 = ROOT / "docs/contracts/world-registry-0.2.json"
PROFILE = ROOT / "docs/contracts/world-profile-0.3.json"
MIGRATION = ROOT / "src/memory_service_app/migrations/0041_world_v03.sql"
MIGRATION_02 = ROOT / "src/memory_service_app/migrations/0039_world_v02.sql"


# ------------------------------------------------------------------ pins
def test_the_profile_pins_the_current_contract_and_registry_bytes():
    """改了契约或登记没重钉，这条先失败：重钉 world_v03_profile、profile JSON 与迁移 0041（ADR-0009）。"""
    assert hashlib.sha256(CONTRACT.read_bytes()).hexdigest() == profile.CONTRACT_SHA256
    assert hashlib.sha256(REGISTRY.read_bytes()).hexdigest() == profile.REGISTRY_SHA256
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    assert (registry["registry_id"], registry["contract_version"], registry["revision"]) == (
        profile.REGISTRY_ID, profile.CONTRACT_VERSION, profile.REGISTRY_REVISION)
    assert json.loads(PROFILE.read_text(encoding="utf-8")) == profile.content()
    assert profile.validate(profile.content()).revision == "0.3.0"


def test_a_profile_that_does_not_match_its_pins_is_refused():
    value = profile.content()
    with pytest.raises(ValueError, match="canonical_hash"):
        profile.validate({**value, "canonical_hash": "0" * 64})
    with pytest.raises(ValueError):
        profile.validate({**value, "world_registry_ref": {**value["world_registry_ref"], "content_sha256": "0" * 64}})


def test_the_runtime_loads_a_bundled_registry_byte_identical_to_the_contract_copy():
    from memory_service_runtime.governed import world_v03_registry
    assert world_v03_registry.registry_bytes() == REGISTRY.read_bytes()
    assert world_v03_registry.registry()["revision"] == profile.REGISTRY_REVISION


def test_a_bundled_registry_that_does_not_match_the_pin_fails_closed(monkeypatch):
    from memory_service_runtime.governed import world_v03_registry
    monkeypatch.setattr(world_v03_registry.profile, "REGISTRY_SHA256", "0" * 64)
    world_v03_registry.registry.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="hash mismatch"):
            world_v03_registry.registry()
    finally:
        world_v03_registry.registry.cache_clear()


def test_the_support_registry_lists_only_what_is_implemented():
    from memory_service_runtime.governed import world_v03_models as models
    support = json.loads((ROOT / "docs/runtime-world-support-0.3.json").read_text(encoding="utf-8"))
    assert support["actions"] == sorted(models.ACTION_PARAMS)
    assert support["object_types"] == sorted(models.CREATABLE)
    assert support["readonly_compat"] == ["tkos.world/0.3"] and support["can_read"] is True
    assert support["evidence_upload"] is False
    assert support["can_write"] is bool(models.ACTION_PARAMS) and support["can_create"] is bool(models.CREATABLE)


def test_the_list_filters_checked_against_0_2_hold_for_0_3():
    """路由按 world_v02_list.filters 校验 type 再交给 0.3 的列对象：两版登记的对象类型必须相同。"""
    r02, r03 = (json.loads(path.read_text(encoding="utf-8")) for path in (REGISTRY_02, REGISTRY))
    assert {item["type"] for item in r03["objects"]} == {item["type"] for item in r02["objects"]}


def test_the_image_ships_the_world_0_3_installation_material():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    for name in ("docs/contracts/world-profile-0.3.json", "docs/contracts/tkos-world-0.3.md",
                 "docs/contracts/world-registry-0.3.json", "docs/runtime-world-support-0.3.json"):
        assert name in dockerfile


# ------------------------------------------------------------------ migration 0041: the binding gate
def _gate(text):
    start = text.index("CREATE OR REPLACE FUNCTION gov_binding_insert_gate()")
    return text[start:text.index("$gov_binding_insert_gate$;", start)]


def _cut(text, start, end):
    """去掉从 start 起到 end 之前的一段（start 必须恰好出现一次）。"""
    assert text.count(start) == 1, start
    begin = text.index(start)
    return text[:begin] + text[text.index(end, begin):]


def test_migration_0041_pins_the_same_bytes_as_the_profile():
    gate = _gate(MIGRATION.read_text(encoding="utf-8"))
    start = gate.index(f"NEW.contract_version = '{profile.CONTRACT_VERSION}' THEN")
    branch = gate[start:gate.index("END IF;", start)]
    assert f"prow.schema_version = '{profile.SCHEMA_VERSION}'" in branch
    assert f"'action_contract_ref'->>'revision' = '{profile.CONTRACT_REVISION}'" in branch
    assert f"'action_contract_ref'->>'content_sha256' = '{profile.CONTRACT_SHA256}'" in branch
    assert f"'world_registry_ref'->>'registry_id' = '{profile.REGISTRY_ID}'" in branch
    assert f"'world_registry_ref'->>'revision' = '{profile.REGISTRY_REVISION}'" in branch
    assert f"'world_registry_ref'->>'content_sha256' = '{profile.REGISTRY_SHA256}'" in branch


def test_migration_0041_keeps_the_0039_gate_apart_from_the_0_3_branch_and_the_rebinding_rule():
    """0041 的绑定门去掉新增的三段（一个变量、重绑规则、0.3 分支）后与 0039 逐字相同：此前的每个身份原样保留。"""
    gate = _gate(MIGRATION.read_text(encoding="utf-8"))
    gate = _cut(gate, "    prev record;\n", "BEGIN")
    gate = _cut(gate, "        -- 0041: a rebinding", "    ELSIF EXISTS (")
    gate = _cut(gate, "    ELSIF NEW.protocol_id = 'tkos.world' AND NEW.contract_version = 'tkos.world/0.3' THEN",
                "    ELSE\n")
    assert gate == _gate(MIGRATION_02.read_text(encoding="utf-8"))


def test_the_rebinding_rule_allows_only_world_0_2_to_0_3_at_the_next_version():
    gate = _gate(MIGRATION.read_text(encoding="utf-8"))
    rule = gate[gate.index("-- 0041: a rebinding"):gate.index("    ELSIF EXISTS (")]
    assert "NEW.binding_version <> prev.binding_version + 1" in rule
    assert re.findall(r"(prev|NEW)\.contract_version = '([^']+)'", rule) == [
        ("prev", "tkos.world/0.2"), ("NEW", "tkos.world/0.3")]
    assert rule.count("RAISE EXCEPTION") == 2


# ------------------------------------------------------------------ migration 0041: the event log
def _listed(text):
    return re.findall(r"'([^']+)'", text)


def test_migration_0041_allows_every_0_3_event_kind_and_value_and_holds_0_2_rows_to_their_kinds():
    sql = MIGRATION.read_text(encoding="utf-8")
    r02, r03 = (json.loads(path.read_text(encoding="utf-8")) for path in (REGISTRY_02, REGISTRY))
    kinds02, kinds03 = ({item["kind"] for item in registry["event_kinds"]} for registry in (r02, r03))
    assert sorted(re.findall(r"DROP CONSTRAINT (\w+)", sql)) == ["ck_gov_world_event_contract", "ck_gov_world_event_kind"]
    contract = re.search(r"ck_gov_world_event_contract\s+CHECK \(contract_version IN \((.*?)\)\)", sql, re.S)[1]
    assert _listed(contract) == ["tkos.world/0.1", "tkos.world/0.2", "tkos.world/0.3"]
    shared = re.search(r"ck_gov_world_event_kind CHECK \(kind IN \((.*?)\)\)", sql, re.S)[1]
    assert set(_listed(shared)) == kinds02 | kinds03
    only02 = re.search(r"ck_gov_world_event_v02_kind CHECK \(contract_version <> 'tkos.world/0.2' OR kind IN \((.*?)\)\)",
                       sql, re.S)[1]
    assert set(_listed(only02)) == kinds02
    for field in ("category", "outcome", "disposition"):  # 0041 不动这三条约束，0039 按 0.2 登记核过
        assert r03["event_attribute_values"][field] == r02["event_attribute_values"][field]


def test_the_0_3_row_check_follows_the_0_3_registry():
    sql = MIGRATION.read_text(encoding="utf-8")
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    check = re.search(r"ck_gov_world_event_v03 CHECK \(contract_version <> 'tkos.world/0.3' OR \((.*?)\)\)\);", sql, re.S)[1]
    outcomes = defaultdict(set)
    for action in registry["actions"]:
        outcomes[action["event_kind"]] |= set(action["outcomes"])
    assert set(_listed(re.search(r"kind IN \((.*?)\)\s+AND phase IS NULL", check, re.S)[1])) == set(outcomes)
    assert {kind for kind, values in outcomes.items() if values - {"withdrawn"}} == {"confirm"}
    assert "WHEN kind = 'confirm' THEN outcome IS NOT NULL" in check
    withdrawn_only = re.search(r"WHEN kind IN \((.*?)\) THEN outcome IS NULL OR outcome = 'withdrawn'", check, re.S)[1]
    assert set(_listed(withdrawn_only)) == {kind for kind, values in outcomes.items() if values == {"withdrawn"}}
    on_behalf = re.search(r"on_behalf_of IS NULL OR kind IN \((.*?)\)\)", check, re.S)[1]
    assert set(_listed(on_behalf)) == {action["event_kind"] for action in registry["actions"] if action["delegable"]}
    backdated = re.search(r"AND \(kind IN \((.*?)\) OR occurred_at = recorded_at$", check, re.S)[1]
    assert _listed(backdated) == registry["rules"]["ordering"]["backdated_kinds"]
