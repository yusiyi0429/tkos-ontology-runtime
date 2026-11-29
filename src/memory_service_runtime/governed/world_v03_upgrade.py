"""tkos.world/0.3 的原地升级（契约 0.3 第 1.1–1.4、1.6 节，第 19.2 节决 0.3-7，ADR-0011 决定 2）：升级装的材料，与一个
0.2 scope 里每个对象带进 0.3 的起点。控制面命令 ``world-control upgrade-world``（control.upgrade_world）用它们，
写库都在那里，一个 scope 一个事务；本模块不写库。

- 材料随包，命令不带文件参数：0.3 的 profile 由 world_v03_profile 编译进来，登记是随包的逐字节副本（world_v03_registry
  按钉定的 SHA256 核对），支持登记由 0.3 已实现的动作与可建类型（world_v03_models）生成。三者与镜像里 /opt/world-ontology/docs
  的那几份文件相同，由 tests/test_world_v03_upgrade.py 逐项核对。
- 激活策略：0.3 已实现的动作（以支持登记为准），门动作取登记的 gate_roles，其余对全部 world 角色开放，所以 0.2 的
  验收通过、退回不在里面；同 world-02 供给（deploy/world-02/provision.py 的 activation_policy）的规则。策略写明是给
  0.3 写的（``contract_version``）：重放升级前的 0.2 回执时，内核据此取回升级前的那一版判权（db.authorize_domain）。
- 起点：绑定在 0.2 的对象，取它的事件行（同读侧 world_v03_readers.lifecycle_events），0.2 行交给
  world_v03_lifecycle.seed（冻结的 0.2 引擎推导，按对照表映射一次），得到 0.2 状态、0.3 状态、带过去的一轮与形成期
  候选（第 1.3、1.4 节）。干跑与升级用同一份计算。
"""
from __future__ import annotations

from collections import Counter
from types import SimpleNamespace
from typing import Any

from . import world_v02_registry, world_v03_lifecycle as lifecycle, world_v03_models as models
from . import world_v03_profile, world_v03_readers, world_v03_registry, world_v03_strategy
from .world_v03_lifecycle import V02, V03

V01 = "tkos.world/0.1"
# 全部 world 角色：激活策略里不是门动作的都对它们开放（同 world-02 供给与 world 各版验收）
WORLD_ROLES = ["AGENT", "CEO", "DOMAIN_DRI", "IC", "MISSION_DRI", "OWNER", "VERIFIER"]
# 升级在策略与 profile 上记的原因
REASON = f"upgrade-world：{V02} 原地升级到 {V03}（契约 0.3 第 1.1 节，ADR-0011）"
MAPPING_FIELDS = ("object_id", "object_type", "from_status", "to_status", "open_round", "formation_candidate")


def support_content() -> dict[str, Any]:
    """0.3 的支持登记：只列已实现的动作与可建类型（docs/runtime-world-support-0.3.json 同一份内容）。"""
    return {"can_read": True, "can_create": bool(models.CREATABLE), "can_write": bool(models.ACTION_PARAMS),
            "evidence_upload": False, "actions": sorted(models.ACTION_PARAMS), "object_types": sorted(models.CREATABLE),
            "readonly_compat": [V03],
            "notes": "World 0.3 support registry content; lists only the actions and object types implemented so far."}


def activation_policy() -> dict[str, Any]:
    """各域换上的 0.3 激活策略：支持登记里的动作，门动作取登记的 gate_roles，其余对全部 world 角色开放；写明给 0.3。"""
    implemented = set(support_content()["actions"])
    return {"action_roles": {item["action"]: list(item["gate_roles"] or WORLD_ROLES)
                             for item in world_v03_registry.registry()["actions"] if item["action"] in implemented},
            "contract_version": V03,
            "notes": f"{V03}：已实现的动作，门动作按登记的门表，其余对全部 world 角色开放（upgrade-world）"}


def creation_policy(previous: dict[str, Any]) -> dict[str, Any]:
    """一条默认 0.2 的创建策略换成 0.3：默认契约与默认 profile 换成 0.3 的，记录来源、实验标记与旧数据开关照旧。"""
    content = world_v03_profile.content()
    return {**previous, "default_contract_version": V03,
            "default_profile_ref": {"profile_id": content["profile_id"], "revision": content["revision"]},
            "notes": "；".join(filter(None, [previous["notes"], f"upgrade-world 原地升级到 {V03}"]))}


def survey(conn: Any, scope_id: str) -> dict[str, Any]:
    """scope 里的 world 对象按当前绑定的版本分开（契约 0.3 第 1.1 节）：绑定在 0.2 的按建立先后逐个给出升级时带进 0.3
    的起点——0.2 状态与 0.3 状态（没有生命周期的类型都为 None）、有没有带过去的一轮与形成期候选，另带追加绑定要的
    当前绑定版本与记录来源；0.1 的不动、已在 0.3 的跳过，只计数。调用者已在这个 scope 的控制面事务里。

    带过去的一轮按读侧的 ``business.round`` 算：Strategy 在草稿与已达成判断时也可以有进行中的一轮（指定本轮，契约 0.3
    第 10.1 节；第 1.4 节「0.2 开的一轮，不论开在哪个状态，都原样延续」），由 world_v03_strategy 按事件重放得出，冻结
    0.2 引擎推导里的 round 只有已生效时重走的那一种；其余类型取引擎推导里的 round。"""
    rows = conn.execute(
        """SELECT o.object_id::text AS object_id, o.object_type, b.contract_version, b.binding_version, b.record_origin
             FROM gov_objects o
             JOIN LATERAL (SELECT x.protocol_id, x.contract_version, x.binding_version, x.record_origin
                             FROM gov_object_protocol_bindings x WHERE x.scope_id=o.scope_id AND x.object_id=o.object_id
                            ORDER BY x.binding_version DESC LIMIT 1) b ON b.protocol_id='tkos.world'
            WHERE o.scope_id=%s ORDER BY o.created_at, o.object_id""", (scope_id,)).fetchall()
    registry_02 = world_v02_registry.registry()
    scope = SimpleNamespace(scope_id=scope_id)  # 取事件行只用到 scope
    objects = []
    for row in rows:
        if row["contract_version"] != V02:
            continue
        start = None
        if row["object_type"] in registry_02["lifecycles"]:
            events_02, _ = lifecycle.split_eras(world_v03_readers.lifecycle_events(conn, scope, row["object_id"]))
            start = lifecycle.seed(registry_02, row["object_type"], events_02)
        if row["object_type"] == "Strategy":
            open_round = world_v03_strategy.current_round(world_v03_strategy.events(conn, scope, row["object_id"])) is not None
        else:
            open_round = bool(start and start["round"])
        objects.append({"object_id": row["object_id"], "object_type": row["object_type"],
                        "from_status": start and start["v02"]["status"], "to_status": start and start["status"],
                        "open_round": open_round,
                        "formation_candidate": bool(start and start["candidate_event_id"]),
                        "binding_version": row["binding_version"], "record_origin": row["record_origin"]})
    others = Counter(row["contract_version"] for row in rows)
    return {"objects": objects, "not_rebound": {V01: others[V01], V03: others[V03]}}


def summary(objects: list[dict[str, Any]]) -> dict[str, Any]:
    """升级的计数（决 0.3-7）：对象数，各（类型、0.2 状态、0.3 状态）的个数，带过去的一轮与形成期候选的个数。"""
    states = Counter((item["object_type"], item["from_status"], item["to_status"]) for item in objects)
    return {"objects": len(objects),
            "states": [{"object_type": object_type, "from_status": before, "to_status": after, "count": count}
                       for (object_type, before, after), count in sorted(
                           states.items(), key=lambda item: (item[0][0], item[0][1] or "", item[0][2] or ""))],
            "open_rounds": sum(item["open_round"] for item in objects),
            "formation_candidates": sum(item["formation_candidate"] for item in objects)}


def mapping(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """干跑另列的每个对象会映射成什么。"""
    return [{key: item[key] for key in MAPPING_FIELDS} for item in objects]
