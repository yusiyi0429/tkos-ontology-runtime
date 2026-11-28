"""tkos.world/0.3 的读投影与回执授权。

照 0.2 的读侧（world_v02_readers）复制，0.2 的模块一行不改（ADR-0011 决定 1）；与 0.2 的差别（逐处由
tests/test_world_v03_copies.py 核对，其余与 0.2 相同）：

- 生命周期按事件记录时的契约版本分段推导（契约 0.3 第 1.2 节，world_v03_lifecycle）：升级过的对象先按冻结的 0.2
  状态表重放它的 0.2 行，映射一次，再按 0.3 的状态表重放 0.3 行；读投影的生命周期另带 ``upgraded_from``（第 1.3 节）。
- 0.2 里只查 0.2 行的查询改成两段都读（ADR-0011「后果」）：委托的登记与撤销、问题事件、生效中的复盘；取事件时事件
  种类按这一行记录时的版本查登记。
- 守卫要的两项事实（契约 0.3 第 10.5、12 节）：Task 计划确认过没有（``task_plan_confirmed``），Task 计划确认之后工作
  结果、验收标准有没有还没经 Mission DRI 确认的改动（``pending_task_change``）。修订守卫：删治理点、改判断人的修订有没有
  可用的治理点变更确认（``unconfirmed_checkpoint_changes``，#171）。
- 读投影的 ``business`` 另给 Mission 的基线（``baseline``，#170）与 Task 的计划确认、待 Mission DRI 确认的改动
  （``plan_confirmation``、``pending_change``，#171），第 15.1 节，决 0.3-6；其余类型为 None，列对象不给。两版之间改了
  哪些组件由 ``component_changes`` 一处算。
- 取事件拆成 ``event_rows`` 与 ``event_views`` 两段，事件检索（world_event_search，#201，锁版契约之外，ADR-0012）共用
  同一份投影；取事件的行为不变。
- 取上下文在 world_v03_context。

读权限同 0.1（契约第 15.1 节）：scope 内有任一生效角色指派的责任主体可读该 scope 的全部
world 对象，不走域级 read 策略；非 world 对象一律 NOT_FOUND，授权先于任何协议错误。
读投影按三层分组：``business``、``identity``、``records``。``business`` 给块、组件、组件台账与关系，另给指向它的
跨链关系与修订链（票 #93），引用同时给钉定结构与业务形式，另给正式内容指针与进行中的一轮（票 #54），以及读取时从
下级对象投影的投影项（票 #79）；``identity`` 给责任人与委托范围覆盖
对象所在域的当前有效委托（票 #62）；``records`` 给生命周期与推出它的事件（按登记的状态表推导，ADR-0002）、最新
状态快照（标明未经确认）、最近的已确认复盘（票 #60）与主受影响对象是它、还没处置的问题（票 #61）。状态快照是时间
记录，按 id 读回的是快照视图，不分三组；复盘确认不改快照本身（契约第 7 节）。Strategy 的一轮另给被指定的人、
Agreement 与还差谁（票 #59）。
"""
from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from psycopg.types.json import Jsonb

from . import db, protocol
from . import world_v02_registry
from . import world_v03_lifecycle as world_lifecycle
from . import world_v03_registry as world_registry
from . import world_v03_strategy as world_strategy
from .errors import GovernedError
from .world_event_subjects import mentions
from .world_common import holds_role, utc_text
from .world_v03_lifecycle import V02, V03
from .world_v03_models import CONTRACT_VERSION, citation, cite, payload_spec

ERAS = [V02, V03]  # 升级过的 scope 里事件跨两个版本，0.2 里只查 0.2 行的查询改成两段都读（ADR-0011「后果」）

# 空块的标准句在投影层配置（契约第 4 节）。
EMPTY_BLOCK_SENTENCE = "{name}：暂无"


def head_and_binding(conn: Any, ctx: Any, object_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """本 scope 的 world 对象行与它当前的绑定；调用者没有任何生效指派是 403，找不到或不是 world 对象是 404。"""
    db._assignments(conn, ctx)
    object_id = db._uuid(object_id)
    row = conn.execute("SELECT * FROM gov_objects WHERE scope_id=%s AND object_id=%s",
                       (ctx.scope_id, object_id)).fetchone()
    binding = protocol.current_binding(conn, ctx.scope_id, object_id) if row is not None else None
    if row is None or binding is None or binding["protocol_id"] != "tkos.world":
        raise GovernedError("NOT_FOUND")
    return db.jsonable(row), binding


def bound_contract(conn: Any, ctx: Any, object_id: str) -> str:
    """读端点按对象绑定的契约版本分派；判权与找不到的规则同取对象。"""
    return head_and_binding(conn, ctx, object_id)[1]["contract_version"]


def readable(conn: Any, ctx: Any, object_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    head, binding = head_and_binding(conn, ctx, object_id)
    metadata = protocol.read_metadata(conn, ctx.scope_id, head["object_id"])
    if binding["contract_version"] != CONTRACT_VERSION or metadata["interpretation_status"] != "world_v0_3":
        raise GovernedError("PROTOCOL_NOT_SUPPORTED", "The object is not read under tkos.world/0.3.", status=409)
    return head, metadata


def cited(pinned: Any) -> Any:
    """钉定引用读回时同时给出钉定结构与业务形式（契约第 5 节）；列表逐项处理，空值原样。"""
    if isinstance(pinned, list):
        return [cited(item) for item in pinned]
    if pinned is None:
        return None
    return {**pinned, "ref": cite(pinned)}


def block_view(object_id: str, version: int, spec: dict[str, Any], value: dict[str, Any] | None) -> dict[str, Any]:
    """一个块读回的样子：带块类别；块内与组件里的引用同时给出两种形式，组件另给自己的组件引用；
    空块渲染标准句（契约第 3.2、4、5 节）。"""
    components = [{**item, "scope": cited(item["scope"]), "refs": cited(item["refs"]),
                   "ref": citation(object_id, version, spec["id"], item["id"])}
                  for item in (value["components"] if value is not None else [])]
    return {"id": spec["id"], "display_name": spec["display_name"], "kind": spec["kind"], "class": spec["class"],
            "value": value and {**value, "components": components, "refs": cited(value["refs"])},
            "empty": value is None,
            "text": EMPTY_BLOCK_SENTENCE.format(name=spec["display_name"]) if value is None else value["text"],
            "components": components, "ref": citation(object_id, version, spec["id"])}


# 投影项（契约第 3.2、15.1 节，映射表对齐点 5）：Content Pact 里由下级对象给出的内容，读取时投影，不存第二份。
# 出发类型 -> (投影 id, 显示名, 下级类型, 下级怎样挂到它上面, 下级的块, 取的组件类型)。
PROJECTIONS = {
    "Mission": ("task_expectations", "Task 预期结果与质量标准", "Task", "parent_ref", "definition",
                ("outcome", "acceptance_criterion")),
    "ResponsibilityUnit": ("mission_refs", "战役引用", "Mission", "domain", None, ()),
}


def projections(conn: Any, ctx: Any, head: dict[str, Any]) -> dict[str, Any] | None:
    """一个对象的投影项，没有投影项的类型为 None。下级各取最新修订，按建立先后：
    - Mission 的「Task 预期结果与质量标准」：parent_ref 指向它的 Task，各给任务定义块里的工作结果与成功 / 验收标准
      组件（组件引用钉到那个 Task 的最新修订）；
    - 责任单元的「战役引用」：本单元域里的 Mission，只给引用与标题，只作导航。"""
    if head["object_type"] not in PROJECTIONS:
        return None
    projection_id, display_name, child, via, block_id, kinds = PROJECTIONS[head["object_type"]]
    where = ("r.payload->'parent_ref'->>'object_id'=%s" if via == "parent_ref" else "o.domain_id::text=%s")
    rows = [db.jsonable(row) for row in conn.execute(
        """SELECT o.object_id, r.object_version, r.revision_id, r.payload
             FROM gov_objects o JOIN gov_object_revisions r
               ON r.scope_id=o.scope_id AND r.revision_id=o.latest_revision_id
            WHERE o.scope_id=%s AND o.object_type=%s AND """ + where + """
            ORDER BY o.created_at, o.object_id""",
        (ctx.scope_id, child, head["object_id"] if via == "parent_ref" else str(head["domain_id"]))).fetchall()]
    spec = world_registry.object_spec(child)
    block = next((item for item in spec["blocks"] if item["id"] == block_id), None)
    items = []
    for row in rows:
        pin = {"object_id": row["object_id"], "object_version": row["object_version"],
               "revision_id": row["revision_id"], "block": None, "component": None}
        item = {"object_id": row["object_id"], "object_type": child, "type_display_name": spec["display_name"],
                "title": row["payload"]["title"], "ref": cite(pin), "pinned": cited(pin)}
        if block is not None:
            view = block_view(row["object_id"], row["object_version"], block, row["payload"]["blocks"].get(block_id))
            item["components"] = [{**component, "pinned": cited({**pin, "block": block_id, "component": component["id"]})}
                                  for component in view["components"] if component["type"] in kinds]
        items.append(item)
    return {"id": projection_id, "display_name": display_name, "items": items}


def responsible_principals(conn: Any, ctx: Any, head: dict[str, Any], payload: dict[str, Any],
                           rule: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """责任人（契约第 3.3 节，同 0.1 第 4 节）：按角色解析的是当前在对象所在域持该角色、启用的人；按属性解析的是
    responsible 属性上的身份，还须启用、当前在对象所在域持登记 ``roles`` 按身份类型给的角色才算，还没指派或不持
    角色时为空。只用于读侧，写侧授权另判。规则默认取 0.2 登记；读 0.1 对象时给 0.1 登记的规则，角色由调用方按 0.1
    的规定补进 ``roles``（票 #63、#93）。"""
    rule = rule or world_registry.object_spec(head["object_type"])["responsible"]
    if rule["source"] == "attribute":
        person = payload.get("responsible")
        found = person and conn.execute(
            """SELECT principal_id, principal_type, display_name FROM gov_principals
                WHERE scope_id=%s AND principal_id=%s AND active""", (ctx.scope_id, person)).fetchone()
        role = found and rule["roles"].get(found["principal_type"])
        if not role or not holds_role(conn, ctx, person, head["domain_id"], role):
            return []
        return [db.jsonable(found)]
    return [db.jsonable(row) for row in conn.execute(
        """SELECT DISTINCT p.principal_id, p.principal_type, p.display_name
             FROM gov_role_assignments a JOIN gov_principals p
               ON p.scope_id=a.scope_id AND p.principal_id=a.principal_id
            WHERE a.scope_id=%s AND a.domain_id=%s AND a.role=%s AND a.active AND p.active
              AND p.principal_type='human'
              AND a.valid_from<=clock_timestamp() AND (a.valid_to IS NULL OR clock_timestamp()<a.valid_to)
            ORDER BY p.principal_id""",
        (ctx.scope_id, head["domain_id"], rule["role"])).fetchall()]


def lifecycle_events(conn: Any, ctx: Any, object_id: str) -> list[dict[str, Any]]:
    """推导生命周期的输入：以该对象为目标（subject_refs 的第一项）的事件，另加确认以它为主体的快照的复盘确认——
    目标是快照，主体钉在 subject_refs 的第二项（登记 via snapshot_subject，票 #60）；按记录顺序，带取自回执的产生它的
    动作，是否带候选（候选随门事件的 detail 留存，契约第 12 节），以及 Strategy 的 Agreement 记下时是否补齐本轮
    （detail 的 round_complete，引擎按它在本轮未齐与本轮补齐两条转移里选，票 #59）。取法同 0.2，但不按版本筛：每行
    带记录时的契约版本，交给引擎分段（契约 0.3 第 1.2 节）；不该出现的版本由引擎拒绝（fail closed），不在这里静默丢掉。"""
    # 两路各走 gov_world_event_subjects 的索引再并起来：写成 OR 的话，数据库只能扫全 scope 的事件逐行判。
    return [db.jsonable(row) for row in conn.execute(
        """SELECT e.event_id, e.contract_version, r.action_type AS action, e.outcome, e.disposition,
                  e.supersedes_event_id, COALESCE(e.detail ? 'candidate', false) AS candidate,
                  CASE WHEN e.detail ? 'round_complete'
                       THEN jsonb_build_object('round_complete', e.detail->'round_complete') END AS guards
             FROM (SELECT s.event_id FROM gov_world_event_subjects s
                    WHERE s.scope_id=%s AND s.object_id=%s AND s.ordinal=0
                   UNION
                   SELECT s.event_id FROM gov_world_event_subjects s
                     JOIN gov_world_events k ON k.scope_id=s.scope_id AND k.event_id=s.event_id
                    WHERE s.scope_id=%s AND s.object_id=%s AND s.ordinal=1 AND k.kind='review.confirmed') hit
             JOIN gov_world_events e ON e.scope_id=%s AND e.event_id=hit.event_id
             JOIN gov_action_receipts r ON r.scope_id=e.scope_id AND r.receipt_id=e.action_id
            ORDER BY e.recorded_at, e.event_id""",
        (ctx.scope_id, object_id, ctx.scope_id, object_id, ctx.scope_id)).fetchall()]


def lifecycle(conn: Any, ctx: Any, head: dict[str, Any]) -> dict[str, Any] | None:
    """按事件的记录顺序推导生命周期（契约第 10 节）：升级过的对象先按冻结的 0.2 状态表重放 0.2 行、映射一次，再按 0.3
    的状态表重放 0.3 行（契约 0.3 第 1.2 节），结果带 ``upgraded_from``；没有生命周期的类型为 None。"""
    return world_lifecycle.derive(world_registry.registry(), head["object_type"],
                                  lifecycle_events(conn, ctx, head["object_id"]),
                                  registry_02=world_v02_registry.registry())


def round_view(conn: Any, ctx: Any, head: dict[str, Any], current: dict[str, Any] | None) -> dict[str, Any] | None:
    """进行中的一轮（契约第 12、15.1 节）：开轮的事件、这一轮走到哪一段、候选来自哪条事件与候选本身（合并补丁）；
    没有进行中的一轮为 None。"""
    if current is None:
        return None
    names = {state["id"]: state["display_name"]
             for state in world_registry.registry()["lifecycles"][head["object_type"]]["states"]}
    candidate = current["candidate_event_id"] and conn.execute(
        "SELECT detail->'candidate' AS candidate FROM gov_world_events WHERE scope_id=%s AND event_id=%s",
        (ctx.scope_id, current["candidate_event_id"])).fetchone()["candidate"]
    return {**current, "display_name": names[current["stage"]], "candidate": candidate}


# ------------------------------------------------------------ Task 计划与改动（契约 0.3 第 10.5、12 节）
def _gate_events(conn: Any, ctx: Any, object_id: str, actions: list[str]) -> list[dict[str, Any]]:
    """以该对象为目标的这几种门事件（事件种类按 0.3 登记，0.2 没有这几种），按记录顺序：钉住的版本与修订，以及第二项
    主体钉的组件 id（治理点变更确认钉的治理点，其余为 None）。"""
    kinds = [world_registry.action_spec(action)["event_kind"] for action in actions]
    target, target_params = mentions(ctx, object_id, ordinal=0)
    return [db.jsonable(row) for row in conn.execute(
        f"""SELECT e.event_id, e.kind, (e.subject_refs->0->>'object_version')::int AS object_version,
                  e.subject_refs->0->>'revision_id' AS revision_id, e.subject_refs->1->>'component' AS component
             FROM gov_world_events e
            WHERE e.scope_id=%s AND e.contract_version=%s AND e.kind = ANY(%s) AND {target}
            ORDER BY e.recorded_at, e.event_id""", (ctx.scope_id, CONTRACT_VERSION, kinds, *target_params)).fetchall()]


def _revision(conn: Any, ctx: Any, revision_id: str) -> dict[str, Any]:
    """一个修订的版本号与载荷。"""
    return db.jsonable(conn.execute(
        "SELECT object_version, payload FROM gov_object_revisions WHERE scope_id=%s AND revision_id=%s",
        (ctx.scope_id, revision_id)).fetchone())


def task_plan_confirmed(conn: Any, ctx: Any, object_id: str) -> bool:
    """守卫 task_plan_confirmed：这个 Task 的 Task 计划至少确认过一次。Task 计划确认不撤回（自环），记过就算。"""
    return bool(_gate_events(conn, ctx, object_id, ["world_confirm_task_plan"]))


def pending_task_change(conn: Any, ctx: Any, head: dict[str, Any]) -> dict[str, Any] | None:
    """Task 计划确认之后，任务定义里工作结果、验收标准还没经 Mission DRI 确认的改动（登记 pending_changes 的
    task_change）：对照的是最近一条 Task 改动确认钉住的修订，没有时是第一次 Task 计划确认钉住的修订；最新修订里这两类
    组件与它不同（新增、删除或改写）就待确认。Task 计划没确认过、或没有这样的改动时为 None；否则给
    ``{since_version, components}``：对照的版本，与变了的组件 id（按最新修订里的顺序，删掉的排在后面）。
    守卫 task_change_confirmed 是它为 None。"""
    rule = next(item for item in world_registry.registry()["pending_changes"] if item["object"] == head["object_type"])
    found = _gate_events(conn, ctx, head["object_id"], ["world_confirm_task_plan", rule["confirmed_by"]])
    plans = [row for row in found if row["kind"] != world_registry.action_spec(rule["confirmed_by"])["event_kind"]]
    if not plans:
        return None
    confirmed = [row for row in found if row not in plans]
    base = confirmed[-1] if confirmed else plans[0]

    def components(revision_id: str) -> dict[str, Any]:
        payload = conn.execute("SELECT payload FROM gov_object_revisions WHERE scope_id=%s AND revision_id=%s",
                               (ctx.scope_id, revision_id)).fetchone()["payload"]
        block = payload["blocks"].get(rule["block"])
        return {item["id"]: item for item in (block["components"] if block else []) if item["type"] in rule["components"]}
    before, now = components(base["revision_id"]), components(head["latest_revision_id"])
    changed = [cid for cid in [*now, *(cid for cid in before if cid not in now)] if before.get(cid) != now.get(cid)]
    return {"since_version": base["object_version"], "components": changed} if changed else None


def unconfirmed_checkpoint_changes(conn: Any, ctx: Any, head: dict[str, Any], before: dict[str, Any],
                                   after: dict[str, Any]) -> list[str]:
    """修订守卫 checkpoint_change_confirmed（登记 revision_guards，契约 0.3 第 10.5、12 节，决 0.3-4）：一次修订把最新修订
    的载荷 before 改成 after，它触发守卫的组件——删掉的治理点、改了判断人的治理点（从没有判断人到有、从有到没有也算）——里
    还没有可用确认的那些，按 before 里的顺序给组件 id。对象类型没有修订守卫、没有触发，或 Task 计划还没确认过（守卫只在
    确认之后）时为空。按登记的那个属性比，不比整个 attributes：0.2 存的治理点没有 judge 键，经 0.3 的修订重存后是 null，
    都是没写判断人。

    「在先」：一条治理点变更确认放行它之后对这个治理点的一次删改。可用的确认是对这个治理点最近的那一条，并且从它钉住的
    修订到 before，这个治理点没有再触发过守卫——判断人改过就是用掉了，删掉的组件 id 不会再出现（契约第 4 节）。确认只在
    Task 计划确认之后、由有权 DRI 记（守卫 checkpoint_authority），这里只看有没有、用没用过。"""
    rule = next((item for item in world_registry.registry()["revision_guards"]
                 if item["object"] == head["object_type"]), None)
    if rule is None:
        return []

    def guarded(payload: dict[str, Any]) -> dict[str, Any]:
        block = payload["blocks"].get(rule["block"])
        return {item["id"]: item for item in (block["components"] if block else [])
                if item["type"] == rule["component"]}

    def triggered(old: dict[str, Any], new: dict[str, Any] | None) -> bool:
        """登记的触发条件：removed 是删掉了，attribute:<属性 id> 是这个属性的值变了。"""
        return any(new is None if trigger == "removed" else new is not None and (
            old["attributes"].get(trigger.removeprefix("attribute:"))
            != new["attributes"].get(trigger.removeprefix("attribute:"))) for trigger in rule["triggers"])
    old, new = guarded(before), guarded(after)
    changed = [cid for cid, item in old.items() if triggered(item, new.get(cid))]
    if not changed or not task_plan_confirmed(conn, ctx, head["object_id"]):
        return []
    last = {row["component"]: row for row in _gate_events(conn, ctx, head["object_id"],
                                                          ["world_confirm_checkpoint_change"])}
    return [cid for cid in changed if cid not in last
            or triggered(guarded(_revision(conn, ctx, last[cid]["revision_id"])["payload"])[cid], old[cid])]


def component_changes(before: dict[str, Any], after: dict[str, Any], blocks: tuple[str, ...]) -> list[dict[str, Any]]:
    """两版载荷之间这几块里新增、删除、改写的组件（契约 0.3 第 15.1 节，决 0.3-6）：逐块给
    ``{block, component_id, change}``，change 取 ``added``、``removed``、``rewritten``（组件有任何不同即改写，同
    pending_task_change）；块按给的顺序，块内按后一版的顺序，删掉的排在后面。只比组件，块的文字、引用与文档链接不列。
    比之前去掉属性里值为空的键：0.2 写下的组件没有 0.3 加的属性键（#172），经 0.3 的修订重存后这些键值为 null，不是改写
    （第 1.4 节：0.3 只加可选项）。"""
    def components(payload: dict[str, Any], block_id: str) -> dict[str, Any]:
        block = payload["blocks"].get(block_id)
        return {item["id"]: {**item, "attributes": {key: value for key, value in item["attributes"].items()
                                                     if value is not None}}
                for item in (block["components"] if block else [])}
    found = []
    for block_id in blocks:
        old, new = components(before, block_id), components(after, block_id)
        found.extend({"block": block_id, "component_id": cid,
                      "change": "added" if cid not in old else "removed" if cid not in new else "rewritten"}
                     for cid in [*new, *(cid for cid in old if cid not in new)] if old.get(cid) != new.get(cid))
    return found


def plan_confirmation(conn: Any, ctx: Any, head: dict[str, Any]) -> dict[str, Any]:
    """Task 计划确认的读侧（契约 0.3 第 10.5、15.1 节，决 0.3-6）：status 是「草稿」（还没确认过）或「已确认」；已确认时
    confirmed_event_id、confirmed_version 是最近一条 Task 计划确认与它钉住的版本，changes 是 Task 计划与 Activity 全景相对
    那一版的变化（见 component_changes），草稿时为空列表。current_version 是当前最新版本：按对象现在的样子算，取对象时
    指定了 version 也一样（同生命周期）。"""
    latest = _revision(conn, ctx, head["latest_revision_id"])
    found = _gate_events(conn, ctx, head["object_id"], ["world_confirm_task_plan"])
    if not found:
        return {"status": "草稿", "confirmed_event_id": None, "confirmed_version": None,
                "current_version": latest["object_version"], "changes": []}
    confirmed = found[-1]
    return {"status": "已确认", "confirmed_event_id": confirmed["event_id"],
            "confirmed_version": confirmed["object_version"], "current_version": latest["object_version"],
            "changes": component_changes(_revision(conn, ctx, confirmed["revision_id"])["payload"], latest["payload"],
                                         ("task_plan", "plan"))}


# ------------------------------------------------------------ Mission 的基线（契约 0.3 第 10.4、15.1 节，决 0.3-6）
def mission_baseline(conn: Any, ctx: Any, head: dict[str, Any]) -> dict[str, Any] | None:
    """Mission 的基线 ``{confirmed_event_id, confirmed_version, current_version, changes}``：基线是最近一次立项确认
    （接受）、再确认 Mission 或一轮写回钉住的版本——立项确认与写回钉写回后的那一版（没带候选的立项确认钉当时的最新
    修订），再确认钉当时的最新修订；升级前的 0.2 行（立项确认与写回，0.2 没有 Mission 的再确认）也算。还没成立、没有
    正式内容（正式内容指针）的 Mission 没有基线，为 None；撤回立项确认会收回正式内容，所以有正式内容时最近的这类事件
    都没被撤回。``changes`` 列 Mission 计划与 Task 全景（不经门改的块，登记里不是正式块的那两块）里最新修订相对基线
    新增、删除、改写的组件 ``{block, component_id, change}``（见 component_changes，同 Task 的 plan_confirmation）；块按登记
    的顺序。块自己的文字、引用与链接不在其中。基线与差异是对象当前
    的事实，取指定版本时也按最新修订算（``current_version`` 是最新修订的版本，同读投影里的生命周期与进行中的一轮）。"""
    if head["lifecycle_status"] != "confirmed":
        return None
    confirm, reconfirm = (world_registry.action_spec(action)["event_kind"]
                          for action in ("world_confirm_mission", "world_reconfirm_mission"))
    target, target_params = mentions(ctx, head["object_id"], ordinal=0)
    base = db.jsonable(conn.execute(
        f"""SELECT e.event_id, r.object_version, r.payload FROM gov_world_events e
             JOIN gov_object_revisions r
               ON r.scope_id=e.scope_id AND r.revision_id=(e.subject_refs->0->>'revision_id')::uuid
            WHERE e.scope_id=%s AND e.contract_version = ANY(%s) AND {target}
              AND ((e.kind=%s AND e.outcome='accepted') OR e.kind=%s)
            ORDER BY e.recorded_at DESC, e.event_id DESC LIMIT 1""",
        (ctx.scope_id, ERAS, *target_params, confirm, reconfirm)).fetchone())
    latest = db.jsonable(conn.execute(
        "SELECT object_version, payload FROM gov_object_revisions WHERE scope_id=%s AND revision_id=%s",
        (ctx.scope_id, head["latest_revision_id"])).fetchone())
    blocks = tuple(block["id"] for block in world_registry.object_spec(head["object_type"])["blocks"]
                   if block["class"] != "formal")
    return {"confirmed_event_id": base["event_id"], "confirmed_version": base["object_version"],
            "current_version": latest["object_version"],
            "changes": component_changes(base["payload"], latest["payload"], blocks)}


def object_view(head: dict[str, Any], revision: dict[str, Any], metadata: dict[str, Any], *,
                responsible: list[dict[str, Any]], latest_state: dict[str, Any] | None = None,
                lifecycle: dict[str, Any] | None = None, current_round: dict[str, Any] | None = None,
                delegations: list[dict[str, Any]] | None = None,
                open_issues: list[dict[str, Any]] | None = None,
                confirmed_review: dict[str, Any] | None = None,
                projection: dict[str, Any] | None = None, supersedes: dict[str, Any] | None = None,
                referenced_by: list[dict[str, Any]] | None = None, baseline: dict[str, Any] | None = None,
                plan_confirmation: dict[str, Any] | None = None,
                pending_change: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = world_registry.object_spec(head["object_type"])
    payload, version = revision["payload"], revision["object_version"]
    category = world_registry.category(spec["category"])
    business = {
        "object_id": head["object_id"], "object_type": head["object_type"], "type_display_name": spec["display_name"],
        "category": {"id": category["id"], "display_name": category["display_name"]}, "candidate": spec["candidate"],
        "version": version, "revision_id": revision["revision_id"],
        # 对象行的并发版本：之后修订时作为 target.expected_version，与修订序号 version 不必相等。
        "object_version": head["object_version"], "title": payload["title"],
        "attributes": {attribute["id"]: payload.get(attribute["id"]) for attribute in spec["attributes"]
                       if attribute["id"] != "title"},
        "relations": [{"field": field["field"], "relation": field["relation"], "value": cited(payload.get(field["field"]))}
                      for field in spec["relation_fields"]],
        # 被指向的一端列出指向它的跨链关系，修订链指向所读修订取代的上一修订（契约第 6 节沿用 0.1，票 #93）。
        "referenced_by": referenced_by or [], "supersedes": supersedes,
        # 登记后加的块在此前存的载荷里没有键，读作空块（契约第 4 节）。
        "blocks": [block_view(head["object_id"], version, block, payload["blocks"].get(block["id"]))
                   for block in spec["blocks"]],
        "component_ledger": payload.get("component_ledger", []),
        "projection": projection,
        "formal": {"lifecycle_status": head["lifecycle_status"], "effective_revision_id": head["effective_revision_id"]},
        "round": current_round,
        # Mission 的基线与差异，Task 的计划确认与待 Mission DRI 确认的改动（契约 0.3 第 15.1 节，决 0.3-6）；其余类型为 None。
        "baseline": baseline, "plan_confirmation": plan_confirmation, "pending_change": pending_change,
    }
    identity = {"responsible": {**spec["responsible"], "principals": responsible}, "delegations": delegations or []}
    records = {"lifecycle": lifecycle and {key: lifecycle[key]
                                           for key in ("status", "display_name", "event_id", "upgraded_from")},
               "latest_state": latest_state, "confirmed_review": confirmed_review, "open_issues": open_issues or []}
    return {"object_id": head["object_id"], "business": business, "identity": identity, "records": records,
            "protocol": metadata}


def read_object(conn: Any, ctx: Any, object_id: str, version: int | None = None) -> dict[str, Any]:
    """取对象：默认最新修订，给 version 取该修订序号。业务对象附最新状态快照、修订链与指向它的跨链关系；状态快照读回
    快照视图。"""
    head, metadata = readable(conn, ctx, object_id)
    if version is None:
        row = conn.execute("SELECT * FROM gov_object_revisions WHERE scope_id=%s AND revision_id=%s",
                           (ctx.scope_id, head["latest_revision_id"])).fetchone()
    else:
        row = conn.execute("SELECT * FROM gov_object_revisions WHERE scope_id=%s AND object_id=%s AND object_version=%s",
                           (ctx.scope_id, head["object_id"], version)).fetchone()
    if row is None:
        raise GovernedError("NOT_FOUND")
    revision = db.jsonable(row)
    if head["object_type"] == "StateSnapshot":
        return {**snapshot_view(head, revision, generator=principal(conn, ctx, revision["payload"]["generator"])),
                "protocol": metadata}
    derived = lifecycle(conn, ctx, head)
    # Strategy 在草稿里也有一轮（指定本轮责任人），另给被指定的人与 Agreement（票 #59）。
    current_round = (world_strategy.round_view(conn, ctx, head, derived) if head["object_type"] == "Strategy"
                     else round_view(conn, ctx, head, derived and derived["round"]))
    task = head["object_type"] == "Task"
    return object_view(head, revision, metadata, responsible=responsible_principals(conn, ctx, head, revision["payload"]),
                       latest_state=latest_snapshot(conn, ctx, head["object_id"]), lifecycle=derived,
                       current_round=current_round,
                       delegations=[delegation_view(conn, ctx, row) for row in
                                    delegations_in_force(conn, ctx, domain_id=head["domain_id"])],
                       open_issues=open_issues(conn, ctx, head["object_id"]),
                       confirmed_review=confirmed_review(conn, ctx, head["object_id"]),
                       projection=projections(conn, ctx, head),
                       supersedes=supersedes(conn, ctx, head["object_id"], revision["object_version"]),
                       referenced_by=referenced_by(conn, ctx, head["object_id"]),
                       baseline=mission_baseline(conn, ctx, head) if head["object_type"] == "Mission" else None,
                       plan_confirmation=plan_confirmation(conn, ctx, head) if task else None,
                       pending_change=pending_task_change(conn, ctx, head) if task else None)


# ------------------------------------------------------------ relations read back (契约第 6、15.1 节，票 #93)
def supersedes(conn: Any, ctx: Any, object_id: str, version: int) -> dict[str, Any] | None:
    """修订链（同 0.1）：所读修订取代的上一修订的钉定引用，两种形式都给；第一个修订为 None。修订序号从 1 连续递增。"""
    row = conn.execute(
        "SELECT revision_id FROM gov_object_revisions WHERE scope_id=%s AND object_id=%s AND object_version=%s",
        (ctx.scope_id, object_id, version - 1)).fetchone()
    return row and cited({"object_id": object_id, "object_version": version - 1,
                          "revision_id": db.jsonable(row)["revision_id"], "block": None, "component": None})


def referenced_by(conn: Any, ctx: Any, object_id: str) -> list[dict[str, Any]]:
    """最新修订的跨链关系列表里钉着该对象（任一版本）的对象，逐条列出（同 0.1，关系字段取 0.2 登记里由建关系写的）：
    哪个字段、什么关系、源（指向它的那个对象的最新修订）与那条钉定引用，都给两种形式。"""
    fields = {field["field"]: field["relation"] for item in world_registry.registry()["objects"]
              for field in item["relation_fields"] if field["written_by"] == "world_relate"}
    probe = Jsonb([{"object_id": object_id}])
    rows = conn.execute(
        """SELECT o.object_id, r.object_version, r.revision_id, r.payload
             FROM gov_object_revisions r JOIN gov_objects o
               ON o.scope_id=r.scope_id AND o.object_id=r.object_id AND o.latest_revision_id=r.revision_id
            WHERE r.scope_id=%s AND (""" + " OR ".join(["r.payload->%s @> %s"] * len(fields)) + """)
            ORDER BY o.created_at, o.object_id""",
        (ctx.scope_id, *[value for field in fields for value in (field, probe)])).fetchall()
    found = []
    for row in map(db.jsonable, rows):
        source = cited({"object_id": row["object_id"], "object_version": row["object_version"],
                        "revision_id": row["revision_id"], "block": None, "component": None})
        found.extend({"field": field, "relation": relation, "source": source, "target": cited(pin)}
                     for field, relation in fields.items() for pin in row["payload"].get(field, [])
                     if pin["object_id"] == object_id)
    return found


def children(conn: Any, ctx: Any, object_id: str) -> dict[str, Any]:
    """取子对象（契约第 15.1 节，同 0.1）：本 scope 最新修订的 parent_ref 指向该对象（任一版本）的对象，按建立先后；
    只看 parent_ref（Mission 挂周期目标走 goal_ref，不在其中）。形状同 0.1，引用给 0.2 的两种形式。"""
    head, _ = readable(conn, ctx, object_id)
    rows = conn.execute(
        """SELECT o.object_id, o.object_type, r.object_version, r.revision_id, r.payload
             FROM gov_object_revisions r JOIN gov_objects o
               ON o.scope_id=r.scope_id AND o.object_id=r.object_id AND o.latest_revision_id=r.revision_id
            WHERE r.scope_id=%s AND r.payload ? 'parent_ref' AND r.payload->'parent_ref' ? 'object_version'
              AND r.payload->'parent_ref'->>'object_id'=%s
            ORDER BY o.created_at, o.object_id""", (ctx.scope_id, head["object_id"])).fetchall()
    return {"object_id": head["object_id"], "children": [
        {"object_id": row["object_id"], "object_type": row["object_type"], "title": row["payload"]["title"],
         "version": row["object_version"], "revision_id": row["revision_id"],
         "ref": citation(row["object_id"], row["object_version"]), "parent_ref": cited(row["payload"]["parent_ref"])}
        for row in map(db.jsonable, rows)]}


# ------------------------------------------------------------ issues
ISSUE_KINDS = ["issue.raised", "issue.routed", "issue.owned", "issue.disposed", "issue.returned"]


def issue_events(conn: Any, ctx: Any, primary_id: str, component_id: str | None = None) -> list[dict[str, Any]]:
    """Issue 事件（契约第 13 节）：subject_refs 的第一项是问题组件的组件引用，第二项是主受影响对象。给组件 id 时取这一
    个问题（身份是主受影响对象与组件 id，跨快照延续），不给时取主受影响对象的全部问题；按记录顺序，带产生它的动作
    （推导 Issue 状态的输入）、记录者、被代记的人（补 49）与 detail。升级前的 0.2 行与 0.3 行都读，每行带记录时的契约
    版本，Issue 的状态表 0.3 没改，按引擎分段推导。"""
    primary, primary_params = mentions(ctx, primary_id, ordinal=1)
    return [db.jsonable(row) for row in conn.execute(
        f"""SELECT e.event_id, e.contract_version, r.action_type AS action, e.outcome, e.disposition,
                  e.supersedes_event_id, e.principal_id, e.on_behalf_of, e.detail,
                  e.subject_refs->0->>'component' AS component_id
             FROM gov_world_events e JOIN gov_action_receipts r ON r.scope_id=e.scope_id AND r.receipt_id=e.action_id
            WHERE e.scope_id=%s AND e.contract_version = ANY(%s) AND e.kind = ANY(%s)
              AND {primary}
              AND (%s::text IS NULL OR e.subject_refs->0->>'component'=%s::text)
            ORDER BY e.recorded_at, e.event_id""",
        (ctx.scope_id, ERAS, ISSUE_KINDS, *primary_params, component_id, component_id)).fetchall()]


def issue_holders(events: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    """当前路由指定的承接人（最近一条路由事件的 to_principal_id）与已承接的承接人（这次路由之后承接事件的记录者；
    代记的承接是被代记的人，补 49）：每次路由都换一轮，此前的承接人不再算。只在状态表允许的段里有意义——承接只从
    已路由起，处置只从已承接起，由状态表先判。"""
    route_target = owner = None
    for event in events:
        if event["action"] == "world_route_issue":
            route_target, owner = event["detail"]["to_principal_id"], None
        elif event["action"] == "world_own_issue":
            owner = str(event.get("on_behalf_of") or event["principal_id"])
    return route_target, owner


def open_issues(conn: Any, ctx: Any, object_id: str) -> list[dict[str, Any]]:
    """主受影响对象是它、还没处置的问题（契约第 15.1 节）：提出过（有 Issue 事件）且当前不在已处置的问题，按第一条
    Issue 事件的记录顺序。每条给问题组件在最新一条带它的快照里的样子（组件引用两种形式都给）、Issue 的状态与推出它的
    事件；已路由、已承接时给当前路由的承接人，已承接时另给承接人。只记在快照里、从没提出的问题组件不在其中。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for event in issue_events(conn, ctx, object_id):
        grouped.setdefault(event["component_id"], []).append(event)
    registry = world_registry.registry()
    found = []
    for component_id, events in grouped.items():
        derived = world_lifecycle.derive(registry, "Issue", events, registry_02=world_v02_registry.registry())
        if derived["status"] in registry["issue"]["lifecycle"]["terminal"]:
            continue
        row = db.jsonable(conn.execute(
            """SELECT r.object_id, r.object_version, r.revision_id, r.payload->>'as_of' AS as_of, c.value AS component
                 FROM gov_object_revisions r JOIN gov_objects o ON o.scope_id=r.scope_id AND o.object_id=r.object_id
                 CROSS JOIN LATERAL jsonb_array_elements(
                     CASE jsonb_typeof(r.payload->'blocks'->'issues') WHEN 'object'
                          THEN r.payload->'blocks'->'issues'->'components' ELSE '[]'::jsonb END) c
                WHERE """ + SNAPSHOTS_OF_SUBJECT + """ AND c.value->>'id'=%s
                ORDER BY (r.payload->>'as_of')::timestamptz DESC LIMIT 1""",
            (ctx.scope_id, object_id, component_id)).fetchone())
        component = row["component"]
        route_target, owner = issue_holders(events)
        status = derived["status"]
        found.append({
            "component_id": component_id,
            "issue_ref": cited({"object_id": row["object_id"], "object_version": row["object_version"],
                                "revision_id": row["revision_id"], "block": "issues", "component": component_id}),
            "text": component["text"], "core_question": component["attributes"]["core_question"],
            "responsible_hint": component["attributes"].get("responsible_hint"), "as_of": row["as_of"],
            "lifecycle": {key: derived[key] for key in ("status", "display_name", "event_id")},
            "route_target": principal(conn, ctx, route_target) if status in {"routed", "owned"} else None,
            "owner": principal(conn, ctx, owner) if status == "owned" else None})
    return found


# ------------------------------------------------------------ delegations
def delegations_in_force(conn: Any, ctx: Any, *, grantor: str | None = None, delegate: str | None = None,
                         family: str | None = None, domain_id: str | None = None) -> list[dict[str, Any]]:
    """当前有效的代记委托（契约第 2、14 节）：身份投影，由委托事件投影、不建表——已登记、未撤销、未过期，且委托人
    仍是 scope 内有效的人（启用的人，当前有任一生效的角色指派）。可按委托人、受托的服务主体、动作族与域筛选，
    按登记顺序。升级前登记的委托照常有效（契约 0.3 第 1.4 节）：登记与撤销都按两段读，0.3 的撤销可以撤 0.2 的登记。"""
    return [db.jsonable(row) for row in conn.execute(
        """SELECT g.event_id, g.principal_id, g.detail, g.recorded_at FROM gov_world_events g
            WHERE g.scope_id=%s AND g.contract_version = ANY(%s) AND g.kind='delegation.granted'
              AND (g.detail->>'valid_until')::timestamptz > clock_timestamp()
              AND NOT EXISTS (SELECT 1 FROM gov_world_events r
                               WHERE r.scope_id=g.scope_id AND r.contract_version = ANY(%s)
                                 AND r.kind='delegation.revoked' AND r.detail->>'delegation_event_id'=g.event_id::text)
              AND EXISTS (SELECT 1 FROM gov_principals p
                           WHERE p.scope_id=g.scope_id AND p.principal_id=g.principal_id AND p.active
                             AND p.principal_type='human'
                             AND EXISTS (SELECT 1 FROM gov_role_assignments a
                                          WHERE a.scope_id=p.scope_id AND a.principal_id=p.principal_id AND a.active
                                            AND a.valid_from<=clock_timestamp()
                                            AND (a.valid_to IS NULL OR clock_timestamp()<a.valid_to)))
              AND (%s::uuid IS NULL OR g.principal_id=%s::uuid)
              AND (%s::text IS NULL OR g.detail->>'delegate_principal_id'=%s::text)
              AND (%s::text IS NULL OR g.detail->'families' ? %s::text)
              AND (%s::text IS NULL OR g.detail->'domain_ids' ? %s::text)
            ORDER BY g.recorded_at, g.event_id""",
        (ctx.scope_id, ERAS, ERAS, grantor, grantor, delegate, delegate, family, family,
         domain_id, domain_id)).fetchall()]


def delegation_view(conn: Any, ctx: Any, row: dict[str, Any]) -> dict[str, Any]:
    """一条当前有效的委托读回的样子：登记事件（及其事件引用）、委托人、受托的服务主体、动作族、域与有效期。"""
    detail = row["detail"]
    return {"event_id": row["event_id"], "ref": f"event:{row['event_id']}",
            "grantor": principal(conn, ctx, row["principal_id"]),
            "delegate": principal(conn, ctx, detail["delegate_principal_id"]),
            "families": detail["families"], "domain_ids": detail["domain_ids"], "valid_until": detail["valid_until"],
            "granted_at": utc_text(row["recorded_at"])}


def judged_context(ctx: Any, principal_id: str) -> Any:
    """代记时判权用的身份上下文（契约第 14 节）：同一 scope、同一授权纪元，身份换成被代记的人（委托人只能是人）；
    指派留空，由 db._assignments 按他当前的取。"""
    return replace(ctx, principal_id=principal_id, principal_type="human", assignments=[])


# ------------------------------------------------------------ state snapshots
def principal(conn: Any, ctx: Any, principal_id: str) -> dict[str, Any]:
    return db.jsonable(conn.execute(
        "SELECT principal_id, principal_type, display_name FROM gov_principals WHERE scope_id=%s AND principal_id=%s",
        (ctx.scope_id, principal_id)).fetchone())


def snapshot_view(head: dict[str, Any], revision: dict[str, Any], *, generator: dict[str, Any]) -> dict[str, Any]:
    """一条状态快照读回的样子（契约第 7 节）：统一外壳、payload 类型与它的块，引用两种形式都给；
    快照写入即生效、无人确认，读侧标明未经确认。"""
    payload, version = revision["payload"], revision["object_version"]
    spec = payload_spec(payload["payload_type"])
    category = world_registry.category("time_record")
    return {"object_id": head["object_id"], "object_type": "StateSnapshot",
            "category": {"id": category["id"], "display_name": category["display_name"]},
            "version": version, "revision_id": revision["revision_id"], "ref": citation(head["object_id"], version),
            "title": payload["title"], "subject_ref": cited(payload["subject_ref"]), "as_of": payload["as_of"],
            "period": payload["period"], "generator": generator,
            "source_event_refs": cited(payload["source_event_refs"]),
            "payload_type": {"id": spec["id"], "display_name": spec["display_name"]},
            # 快照的块都可以缺省（契约第 7 节）：没写或登记后加的块读作空块，给标准句。
            "blocks": [block_view(head["object_id"], version, block, payload["blocks"].get(block["id"]))
                       for block in spec["blocks"]],
            "unconfirmed": True}


# 本 scope 里以某对象为主体的 0.2 状态快照（主体引用带版本号的才是 world 快照，同迁移 0030 的唯一索引）。
SNAPSHOTS_OF_SUBJECT = """r.scope_id=%s AND o.object_type='StateSnapshot'
      AND r.payload->'subject_ref' ? 'object_version' AND r.payload->'subject_ref'->>'object_id'=%s"""


def latest_snapshot(conn: Any, ctx: Any, subject_id: str, as_of: Any = None) -> dict[str, Any] | None:
    """主体 as_of 不晚于该时点（不给即最新）的那条状态快照。"""
    row = conn.execute(
        """SELECT r.*, o.domain_id FROM gov_object_revisions r
             JOIN gov_objects o ON o.scope_id=r.scope_id AND o.object_id=r.object_id
            WHERE """ + SNAPSHOTS_OF_SUBJECT + """
              AND (%s::timestamptz IS NULL OR (r.payload->>'as_of')::timestamptz <= %s::timestamptz)
            ORDER BY (r.payload->>'as_of')::timestamptz DESC LIMIT 1""",
        (ctx.scope_id, subject_id, as_of, as_of)).fetchone()
    if row is None:
        return None
    revision = db.jsonable(row)
    return snapshot_view(revision, revision, generator=principal(conn, ctx, revision["payload"]["generator"]))


# ------------------------------------------------------------ confirmed reviews (契约第 7 节，票 #60)
# 生效的复盘确认：一条没被撤回的 review.confirmed。事件的 subject_refs 第一项是被确认的快照，第二项是快照的主体。
# 公司复盘的确认不撤回（登记 rules.withdrawal.never），以周期目标为主体的可以撤回，撤回之后那条快照不再是已确认复盘。
# 升级前确认的复盘照样算数：0.2 行与 0.3 行都读。
_IN_FORCE_REVIEW = """e.scope_id=%s AND e.contract_version = ANY(%s) AND e.kind='review.confirmed' AND e.outcome IS NULL
      AND NOT EXISTS (SELECT 1 FROM gov_world_events w WHERE w.scope_id=e.scope_id AND w.supersedes_event_id=e.event_id)"""


def review_confirmed(conn: Any, ctx: Any, snapshot_id: str) -> bool:
    """这条快照当前是不是已确认复盘：有一条确认它、没被撤回的复盘确认。"""
    snapshot, snapshot_params = mentions(ctx, snapshot_id, ordinal=0)
    return conn.execute("SELECT 1 FROM gov_world_events e WHERE " + _IN_FORCE_REVIEW + " AND " + snapshot + " LIMIT 1",
                        (ctx.scope_id, ERAS, *snapshot_params)).fetchone() is not None


def confirmed_review(conn: Any, ctx: Any, subject_id: str) -> dict[str, Any] | None:
    """主体最近的已确认复盘（契约第 7、15.1 节）：以它为主体、当前已确认的快照里 as_of 最新的那条（同一主体多条时以
    as_of 最新为准，不看确认的先后）；没有为 None。给让它成为已确认复盘的那条事件（事件引用、确认时刻、记录者与被
    代记的人）与快照视图——快照本身不因确认而改变，视图同取对象读快照时一样。Company 上取到的就是本 scope 最近的
    已确认公司复盘，周期目标上取到的是关闭它的那条期末快照。"""
    subject, subject_params = mentions(ctx, subject_id, ordinal=1)
    row = conn.execute(
        """SELECT e.event_id, e.principal_id AS confirmed_by, e.on_behalf_of, e.recorded_at AS confirmed_at,
                  r.object_id, r.object_version, r.revision_id, r.payload
             FROM gov_world_events e
             JOIN gov_object_revisions r
               ON r.scope_id=e.scope_id AND r.revision_id=(e.subject_refs->0->>'revision_id')::uuid
            WHERE """ + _IN_FORCE_REVIEW + " AND " + subject + """
            ORDER BY (r.payload->>'as_of')::timestamptz DESC, e.recorded_at DESC, e.event_id LIMIT 1""",
        (ctx.scope_id, ERAS, *subject_params)).fetchone()
    if row is None:
        return None
    row = db.jsonable(row)
    return {"event_id": row["event_id"], "ref": f"event:{row['event_id']}", "confirmed_at": utc_text(row["confirmed_at"]),
            "principal": principal(conn, ctx, row["confirmed_by"]),
            "on_behalf_of": row["on_behalf_of"] and principal(conn, ctx, row["on_behalf_of"]),
            "snapshot": snapshot_view(row, row, generator=principal(conn, ctx, row["payload"]["generator"]))}


def confirmed_company_review(conn: Any, ctx: Any) -> dict[str, Any] | None:
    """本 scope 最近的已确认公司复盘（形如 confirmed_review）；scope 里还没有 Company 或没有已确认的公司复盘为 None。"""
    company = conn.execute("SELECT object_id FROM gov_objects WHERE scope_id=%s AND object_type='Company'",
                           (ctx.scope_id,)).fetchone()
    return company and confirmed_review(conn, ctx, str(company["object_id"]))


def state(conn: Any, ctx: Any, object_id: str, as_of: Any = None) -> dict[str, Any]:
    """取状态：按主体与时点（契约第 15.1 节）。"""
    head, _ = readable(conn, ctx, object_id)
    return {"object_id": head["object_id"], "as_of": as_of and utc_text(as_of.isoformat()),
            "snapshot": latest_snapshot(conn, ctx, head["object_id"], as_of)}


# ------------------------------------------------------------ events
EVENT_KIND_REGISTRIES = {V02: world_v02_registry.registry, V03: world_registry.registry}
SOURCE_EVIDENCE_LABELS = {"fact": "事实", "decision": "决定", "suggestion": "建议", "question": "问题", "unknown": "待定"}


def readable_text(content: dict[str, Any] | None) -> str | None:
    """来源写入的事件（World Capture 与服务来源）正文是 world-source-evidence/0.1 的 JSON 字符串，读的一方截前几百字时
    结论常被截掉（需求 A15）。读侧给一句「类别：结论」，原话另起一行；不是这种正文的为 None，照读 content.text。"""
    text = (content or {}).get("text") or ""
    if not text.startswith("{"):
        return None
    try:
        evidence = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(evidence, dict) or evidence.get("format") != "world-source-evidence/0.1":
        return None
    # 正文只要求是字符串，谁都能写一段同 format 的 JSON：类型不对的项当作没有，读事件不能因此失败。
    value, quote, classification = evidence.get("value"), evidence.get("quote"), evidence.get("classification")
    if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        value = "；".join(value)
    conclusion = value if isinstance(value, str) else None
    quote = quote if isinstance(quote, str) else None
    label = SOURCE_EVIDENCE_LABELS.get(classification, "待定") if isinstance(classification, str) else "待定"
    lines = [f"{label}：{conclusion or quote or ''}"]
    if quote and quote != conclusion and conclusion:
        lines.append(f"原话：{quote}")
    return "\n".join(lines)


def event_view(row: dict[str, Any], *, corrected_by: list[str], withdrawn_by: list[str],
               cited_by: list[dict[str, Any]]) -> dict[str, Any]:
    """一条事件读回的样子（契约第 8.1 节）：类、记录者、代记信息、迟记、被更正与被撤回、被引用的关系、产生它的动作；
    时刻为 UTC 规范文本，引用两种形式都给。事件种类按这一行记录时的版本查登记：升级前的验收通过、退回只在 0.2 的登记里。"""
    kind = next(item for item in EVENT_KIND_REGISTRIES[row["contract_version"]]()["event_kinds"]
                if item["kind"] == row["kind"])
    content = row["content"]
    return {"event_id": row["event_id"], "scope_id": row["scope_id"], "kind": row["kind"], "class": kind["class"],
            "category": row["category"], "outcome": row["outcome"], "disposition": row["disposition"],
            "subject_refs": cited(row["subject_refs"]),
            "principal": {"principal_id": row["principal_id"], "principal_type": row["principal_type"],
                          "display_name": row["principal_name"]},
            "on_behalf_of": row["on_behalf_of"] and {"principal_id": row["on_behalf_of"],
                                                     "display_name": row["on_behalf_of_name"]},
            "external_confirmation": row["external_record_id"] and {
                "external_record_id": row["external_record_id"],
                "external_confirmed_at": utc_text(row["external_confirmed_at"])},
            "occurred_at": utc_text(row["occurred_at"]), "recorded_at": utc_text(row["recorded_at"]),
            "late": row["late"],
            "content": content and {**content, "refs": cited(content.get("refs", []))},
            "readable_text": readable_text(content),
            "detail": row["detail"], "action": row["action"], "action_id": row["action_id"],
            "supersedes_event_id": row["supersedes_event_id"],
            "corrected_by": corrected_by, "withdrawn_by": withdrawn_by, "cited_by": cited_by}


def event_rows(conn: Any, ctx: Any, where: str, params: list[Any], *, about: str | None,
               limit: int | None = None, late_among: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """事件读回要的行，取事件与事件检索共用（#201，ADR-0012）：本 scope 里满足 where 的事件，带产生它的动作、记录者与
    被代记的人，按发生时刻、记录时刻、事件 id 升序；给了 limit 只取前这么多条。迟记（契约第 11 节）：这条事件记下时，
    同一主体已有发生时刻晚于它的事件；「同一主体」只比对象 id（含其组件）。about 给了就按这个对象比（取事件按所取的
    对象，检索给了 subject 时同取事件），没给就按这条事件自己挂的任一对象比。late_among 是比的事件 x 另要满足的 SQL 条件
    与参数（读策略的可见事件，world_read_policy.Reading.events_condition("x")），None 是不加。"""
    among, among_params = (f" AND {late_among[0]}", list(late_among[1])) if late_among else ("", [])
    if about is not None:
        late = f"""EXISTS (SELECT 1 FROM gov_world_event_subjects s
                           JOIN gov_world_events x ON x.scope_id=s.scope_id AND x.event_id=s.event_id
                           WHERE s.scope_id=e.scope_id AND s.object_id=%s
                             AND x.recorded_at < e.recorded_at AND x.occurred_at > e.occurred_at{among})"""
        params = [about, *among_params, ctx.scope_id, *params]
    else:
        late = f"""EXISTS (SELECT 1 FROM gov_world_event_subjects s
                           JOIN gov_world_event_subjects t ON t.scope_id=s.scope_id AND t.object_id=s.object_id
                           JOIN gov_world_events x ON x.scope_id=t.scope_id AND x.event_id=t.event_id
                           WHERE s.scope_id=e.scope_id AND s.event_id=e.event_id
                             AND x.recorded_at < e.recorded_at AND x.occurred_at > e.occurred_at{among})"""
        params = [*among_params, ctx.scope_id, *params]
    sql = f"""SELECT e.*, r.action_type AS action, p.principal_type, p.display_name AS principal_name,
                  b.display_name AS on_behalf_of_name, {late} AS late
             FROM gov_world_events e
             JOIN gov_action_receipts r ON r.scope_id=e.scope_id AND r.receipt_id=e.action_id
             JOIN gov_principals p ON p.scope_id=e.scope_id AND p.principal_id=e.principal_id
             LEFT JOIN gov_principals b ON b.scope_id=e.scope_id AND b.principal_id=e.on_behalf_of
            WHERE e.scope_id=%s AND {where}
            ORDER BY e.occurred_at, e.recorded_at, e.event_id"""
    if limit is not None:
        sql, params = sql + " LIMIT %s", [*params, limit]
    return [db.jsonable(row) for row in conn.execute(sql, params).fetchall()]


CITING_TEXT_LIMIT = 300


def event_views(conn: Any, ctx: Any, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """这些事件行读回的样子（event_view），取事件与事件检索共用。被更正、被撤回的列出更正、撤回它的事件；被引用的列出
    content.refs 引用它的事件（只一层），带记录者、记录时刻与正文首行（迁移 0064，需求 A15）：代录说明就这样挂在原事件上，
    不解析说明里写的是替谁录。都按记录先后。"""
    later: dict[str, dict[str, list[Any]]] = {
        row["event_id"]: {"corrected_by": [], "withdrawn_by": [], "cited_by": []} for row in rows}
    for row in conn.execute(
            """SELECT supersedes_event_id, event_id, category FROM gov_world_events
                WHERE scope_id=%s AND supersedes_event_id = ANY(%s::uuid[]) ORDER BY recorded_at, event_id""",
            (ctx.scope_id, list(later))).fetchall():
        relation = "corrected_by" if row["category"] == "correction" else "withdrawn_by"
        later[str(row["supersedes_event_id"])][relation].append(str(row["event_id"]))
    for row in conn.execute(
            """SELECT c.cited_event_id, e.event_id, e.principal_id, p.principal_type, p.display_name,
                      e.recorded_at, e.content->>'text' AS text
                 FROM gov_world_event_citations c
                 JOIN gov_world_events e ON e.scope_id=c.scope_id AND e.event_id=c.event_id
                 JOIN gov_principals p ON p.scope_id=e.scope_id AND p.principal_id=e.principal_id
                WHERE c.scope_id=%s AND c.cited_event_id = ANY(%s::text[])
                ORDER BY e.recorded_at, e.event_id""",
            (ctx.scope_id, list(later))).fetchall():
        text = row["text"]
        later[row["cited_event_id"]]["cited_by"].append({
            "event_id": str(row["event_id"]),
            "principal": {"principal_id": str(row["principal_id"]), "principal_type": row["principal_type"],
                          "display_name": row["display_name"]},
            "recorded_at": utc_text(row["recorded_at"].isoformat()),
            "text": ((text or "").splitlines() or [""])[0][:CITING_TEXT_LIMIT] or None})
    return [event_view(row, **later[row["event_id"]]) for row in rows]


def events(conn: Any, ctx: Any, object_id: str, since: Any = None) -> dict[str, Any]:
    """取事件（契约第 11、15.1 节）：subject_refs 含该对象或其组件、发生时刻不早于起始时间的事件，按发生时刻
    升序。迟记：这条事件记下时，同一主体已有发生时刻晚于它的事件（不看起始时间）。被更正、被撤回的事件
    列出更正、撤回它的事件。"""
    head, _ = readable(conn, ctx, object_id)
    mention, mention_params = mentions(ctx, head["object_id"])
    rows = event_rows(conn, ctx, mention + " AND (%s::timestamptz IS NULL OR e.occurred_at >= %s::timestamptz)",
                      [*mention_params, since, since], about=head["object_id"])
    return {"object_id": head["object_id"], "since": since and utc_text(since.isoformat()),
            "events": event_views(conn, ctx, rows)}


def is_receipt(row: dict[str, Any]) -> bool:
    """0.3 的回执在结果里写明契约版本；各版本的动作同名，只按动作名分不开。"""
    return (row.get("result") or {}).get("contract_version") == CONTRACT_VERSION


def authorize_receipt(conn: Any, ctx: Any, row: dict[str, Any], *, replay: bool = False) -> None:
    """读 0.3 回执按 world 读规则（同 0.2）：调用者在 scope 内有生效指派，回执涉及的对象仍是 world 对象。

    重放是再次执行成功，另按当前权限复核：必须是原调用者，动作当时用到的指派仍然有效，
    且调用者在该域仍有这个动作的角色；经某对象的 responsible 属性成为责任人的，该属性仍须指向他。
    代记的回执另要委托仍有效，指派、角色与责任关系按被代记的人复核。
    """
    ids = {str(item["object_id"]) for item in row["object_versions"]}
    ids.update(str(item["object_id"]) for item in row["result"].get("subject_refs", []))
    if row["target_object_id"]:
        ids.add(str(row["target_object_id"]))
    for object_id in ids:
        head_and_binding(conn, ctx, object_id)
    if not replay:
        return
    if str(row["principal_id"]) != ctx.principal_id:
        raise GovernedError("FORBIDDEN")
    judged = ctx
    represented = (row["result"].get("on_behalf_of") or {}).get("principal_id")
    if represented is not None:  # 代记：委托仍有效，指派与责任关系按被代记的人复核（契约第 14 节）
        if not delegations_in_force(conn, ctx, grantor=represented, delegate=ctx.principal_id,
                                    family=world_registry.action_spec(row["action_type"])["delegable"],
                                    domain_id=row["result"]["domain_id"]):
            raise GovernedError("FORBIDDEN", "The delegation this command relied on is no longer in force.")
        judged = judged_context(ctx, represented)
    current = {item["assignment_id"] for item in db._assignments(conn, judged)}
    if any(aid not in current for aid in row["result"].get("required_assignment_ids", [])):
        raise GovernedError("FORBIDDEN", "An assignment this command relied on is no longer valid.")
    # 外部事件、委托按 scope 判权；Agreement 按 scope 与本轮指定（决 13），都不看该域策略的角色表。
    if world_registry.action_spec(row["action_type"])["authorization"] not in {"scope", "scope_and_designation"}:
        db.authorize_domain(conn, judged, row["result"]["domain_id"], row["action_type"])
    through = row["result"].get("responsible_through")
    if through is not None and db.jsonable(conn.execute(
            """SELECT r.payload->>'responsible' AS responsible FROM gov_objects o JOIN gov_object_revisions r
                 ON r.scope_id=o.scope_id AND r.revision_id=o.latest_revision_id
                WHERE o.scope_id=%s AND o.object_id=%s""", (ctx.scope_id, through)).fetchone())["responsible"] != judged.principal_id:
        raise GovernedError("FORBIDDEN", "The responsibility this command relied on has moved to someone else.")


def refuse_replay_if_revoked_after_upgrade(conn: Any, ctx: Any, row: dict[str, Any]) -> None:
    """重放一张升级前代记的 0.2 回执（ADR-0011 决定 4）：它用到的委托在升级后由 0.3 的撤销事件撤了，就拒绝。冻结的 0.2
    读侧只看 0.2 行，看不见 0.3 的撤销；按 0.2 的规则，委托撤了，代记的命令就不能再以成功重放。没升级的 scope 里没有
    0.3 的行，这一步不起作用。"""
    delegation = (row["result"].get("on_behalf_of") or {}).get("delegation_event_id")
    if delegation is not None and conn.execute(
            """SELECT 1 FROM gov_world_events WHERE scope_id=%s AND contract_version=%s AND kind='delegation.revoked'
                 AND detail->>'delegation_event_id'=%s LIMIT 1""", (ctx.scope_id, CONTRACT_VERSION, delegation)).fetchone():
        raise GovernedError("FORBIDDEN", "The delegation this command relied on is no longer in force.")


def context(conn: Any, ctx: Any, object_id: str, body: Any, *, reading: Any = None) -> dict[str, Any]:
    """取上下文（契约第 15.3 节）：路由按对象绑定的版本分派到这里，组装在 world_v03_context（它导入本模块）；reading 是路由
    开的那次读（world_read_policy.Reading）。"""
    from . import world_v03_context
    return world_v03_context.build(conn, ctx, object_id, body, reading=reading)
