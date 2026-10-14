"""#174：原地升级的材料、计数与命令行（不连数据库）。命令在真实库上的行为见 tests/test_world_v03_upgrade_db.py。

- 材料随包、命令不带文件参数：profile、登记与支持登记和镜像里 /opt/tkos/docs 的那几份文件相同（Dockerfile 从 docs/ 拷）；
- 激活策略同 world-02 供给（deploy/world-02/provision.py 的 activation_policy）的规则，写明给 0.3；
- 创建策略只换默认契约与默认 profile；计数按（类型、0.2 状态、0.3 状态）；命令行的参数照契约 0.3 第 19.2 节决 0.3-7。
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from memory_service_runtime.governed import control, protocol, world_v03_profile, world_v03_registry
from memory_service_runtime.governed import world_v03_upgrade as upgrade

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
V02, V03 = "tkos.world/0.2", "tkos.world/0.3"
_spec = importlib.util.spec_from_file_location("world_02_provision", ROOT / "deploy" / "world-02" / "provision.py")
provision = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(provision)


def _json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ 材料
def test_the_bundled_material_is_the_image_material():
    assert world_v03_registry.registry_bytes() == (DOCS / "contracts/world-registry-0.3.json").read_bytes()
    assert world_v03_profile.content() == _json(DOCS / "contracts/world-profile-0.3.json")
    assert upgrade.support_content() == _json(DOCS / "runtime-world-support-0.3.json")
    protocol.RegistryContent.model_validate(upgrade.support_content())


def test_the_activation_policy_follows_the_provisioning_rule_and_names_0_3():
    registry, support = _json(DOCS / "contracts/world-registry-0.3.json"), _json(DOCS / "runtime-world-support-0.3.json")
    policy = upgrade.activation_policy()
    assert upgrade.WORLD_ROLES == provision.WORLD_ROLES
    assert policy["action_roles"] == provision.activation_policy(registry, support, "")["action_roles"]
    assert set(policy["action_roles"]) == set(support["actions"])
    assert policy["contract_version"] == V03
    assert {"world_accept", "world_reject"}.isdisjoint(policy["action_roles"])  # 0.3 去掉的两个动作
    assert policy["action_roles"]["world_confirm_task_plan"] == ["IC"]  # 门动作按登记的门表
    assert policy["action_roles"]["world_confirm_completion"] == upgrade.WORLD_ROLES  # 生命周期动作对全部角色开放


def test_a_creation_policy_switches_only_its_default_contract_and_profile():
    previous = {"default_protocol": "tkos.world", "default_contract_version": V02, "allow_legacy_create": False,
                "record_origin": "synthetic", "experimental": True, "notes": "world-02",
                "default_profile_ref": {"profile_id": "urn:tkos:world", "revision": "0.2.0"}}
    switched = upgrade.creation_policy(previous)
    assert {key for key in previous if switched[key] != previous[key]} == {
        "default_contract_version", "default_profile_ref", "notes"}
    assert switched["default_contract_version"] == V03
    assert switched["default_profile_ref"] == {"profile_id": "urn:tkos:world", "revision": "0.3.0"}
    assert switched["notes"].startswith("world-02；")
    assert upgrade.creation_policy({**previous, "notes": ""})["notes"] == f"upgrade-world 原地升级到 {V03}"
    protocol.PolicyContent.model_validate(switched)


# ------------------------------------------------------------------ 计数
def test_the_counts_are_per_type_and_state_with_null_states_for_types_without_a_lifecycle():
    def item(object_type, before, after, *, round_=False, candidate=False):
        return {"object_id": object_type + (before or ""), "object_type": object_type, "from_status": before,
                "to_status": after, "open_round": round_, "formation_candidate": candidate,
                "binding_version": 1, "record_origin": "synthetic"}

    objects = [item("Task", "delivered", "in_progress"), item("Company", None, None),
               item("Mission", "committed", "committed", candidate=True), item("Task", "adjusting", "in_progress"),
               item("PeriodGoal", "confirmed", "confirmed", round_=True)]
    assert upgrade.summary(objects) == {"objects": 5, "open_rounds": 1, "formation_candidates": 1, "states": [
        {"object_type": "Company", "from_status": None, "to_status": None, "count": 1},
        {"object_type": "Mission", "from_status": "committed", "to_status": "committed", "count": 1},
        {"object_type": "PeriodGoal", "from_status": "confirmed", "to_status": "confirmed", "count": 1},
        {"object_type": "Task", "from_status": "adjusting", "to_status": "in_progress", "count": 1},
        {"object_type": "Task", "from_status": "delivered", "to_status": "in_progress", "count": 1}]}
    assert set(upgrade.mapping(objects)[0]) == set(upgrade.MAPPING_FIELDS)  # 不列追加绑定用的内部字段


# ------------------------------------------------------------------ 命令行
def test_the_command_line_is_the_one_fixed_by_the_contract(monkeypatch, capsys):
    seen = {}

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def handler(conn, args):
        seen.update(vars(args))
        return {"scope_id": args.scope_id}

    monkeypatch.setattr(control, "_connect", Connection)
    monkeypatch.setattr(control, "upgrade_world", handler)
    monkeypatch.setattr(sys, "argv", ["tkos-governed-control", "upgrade-world", "--scope", "s-1", "--to", V03,
                                      "--dry-run"])
    control.main()
    assert (seen["scope_id"], seen["to"], seen["dry_run"]) == ("s-1", V03, True)
    assert json.loads(capsys.readouterr().out) == {"ok": True, "command": "upgrade-world", "scope_id": "s-1"}
    monkeypatch.setattr(sys, "argv", ["tkos-governed-control", "upgrade-world", "--scope", "s-1", "--to", V03])
    control.main()
    assert seen["dry_run"] is False


def test_only_0_3_is_a_target():
    with pytest.raises(control.ControlError) as refused:
        control.upgrade_world(None, SimpleNamespace(scope_id="s-1", to="tkos.world/0.4", dry_run=True, actor="test"))
    assert refused.value.code == "PROTOCOL_NOT_SUPPORTED"
