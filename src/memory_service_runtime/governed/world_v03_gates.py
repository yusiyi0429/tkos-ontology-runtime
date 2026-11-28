"""「等我记的门」清单（#204，ADR-0013）：锁版契约之外的读侧接口，第一版只算人主体。

GET /v1/world/gates/pending?principal=<人主体 id>：这个人在本 scope 里现在等他记的门——能记的，和被守卫拦着的
（哪条守卫、等谁的哪道门）——另列可记但不改状态的再确认与关注标记。不给 principal 时算调用者本人，调用者要是人；给了
就算那个人（scope 内有效的人）。world 读按 scope 全读、不另开权限，Agent 与只读凭证也能读任何人的清单（#204 triage，
本人 2026-10-20 定）。装了读策略的 scope（ADR-0029）：清单算完后去掉调用者（不是被算的人）不能 full 读的对象上的门，
enforce 时只给去掉的条数（world_read_policy）。

判定与提交一致（ADR-0013，#204 的做法乙）：对每道候选门，以那个人的身份走一遍 0.3 执行类真实的判权——prepare 里的
authorize（world_v03.WorldExecution），不经 require_write、不核期望版本、不写——收它的结果：

- 判权通过：可记，就是他现在 prepare 会通过的那一次。
- 被拒但不是 INVALID_STATE（不持策略角色、不是记录者，以及协议、参数错误）：不是他的门，不列。
- INVALID_STATE：生命周期引擎先判守卫、后判记录者，单看这一次分不清「他是记录者但守卫不成立」与「这不是他的门」。
  同一道门再判一遍，这次交给引擎的守卫事实全当成立（只覆盖 guard_facts，判权的其余部分照原样走）：引擎放行，他就是
  记录者，拦着他的是第一遍算出不成立、这道门的转移要求的守卫；仍被拒的是状态不允许或不是他的，不列。
- 被守卫拦着的只在这道门会推动对象（改状态，或成为正式、开轮、写回、结束一轮）时列：「每个 Mission 只标一次」「有待
  确认的改动」这类守卫不成立，说的是没有要记的。引擎放行之后才被拒的（同一内容已记过 Agreement、留存的候选写不回去）
  也不列。

候选门：本 scope 绑定在 0.3 的有门对象，按推导出的生命周期，登记的状态表里从当前状态（或进行中一轮的阶段）出发、
目标是这类对象的门动作与结果（撤回不算），另加还没确认的公司复盘。不判：指定 Strategy 本轮与确认治理点变更（要调用方
给出被指定的人、治理点，读面编不出来），以周期目标为主体的复盘确认（关闭周期目标，没有「待记」可判）。判定按对象当前
最新修订、不带候选；带候选的承诺按候选判（例如 Task 全景），可能和这里不同。

另列可记但不改状态的：再确认与关注标记；确认 Task 计划在第一次之前算等他记的门（Task 开始要它），之后再记一次也另列。
另列的只在能记时列出。等待起算（产品标准 P6）取对象进入当前状态的事件、进行中一轮的开轮事件与 Strategy 当前一轮的
指定里记录得最晚的那条。

只读：先把事务设成只读，之后任何写入都由数据库拒绝；只调 authorize，不调 collect_dependencies、check_versions、
run_action、finish，不落回执、事件与上下文包。换成那个人的身份上下文只用在本模块的判权里，写路径不经过这里，所以它不是
代人写入的通道。
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import uuid4

from . import db, world_read_policy, world_v03
from . import world_v03_registry as world_registry
from . import world_v03_strategy as world_strategy
from .errors import GovernedError
from .models import ActionRequest
from .world_common import utc_text
from .world_v03_list import header
from .world_v03_models import CONTRACT_VERSION, GATE_ACTIONS, citation
from .world_v03_readers import (confirmed_company_review, judged_context, latest_snapshot, lifecycle, mentions,
                                principal, review_confirmed, task_plan_confirmed)

# 可记但不改状态，另列（按事件种类）：再确认与关注标记。
OPTIONAL_KINDS = frozenset({"reconfirm", "core_battle.marked"})
# 第一版不判的门：要调用方给出读面编不出来的参数（被指定的人、治理点）。
NOT_JUDGED = frozenset({"world_assign_strategy_round", "world_confirm_checkpoint_change"})
# 门对正式内容指针的作用（world_v03_lifecycle.admit）：有一项即推动对象。
MOVES = ("makes_formal", "unmakes_formal", "opens_round", "writes_back", "ends_round")
REASON = "等我记的门（#204）：只读判权，不提交"


class _Held(dict):
    """全当成立的守卫事实：引擎问哪一项都答成立。第二遍判权用，只为看引擎是否放行这个记录者。"""

    def get(self, key: Any, default: Any = None) -> bool:
        return True

    def __bool__(self) -> bool:
        return True


class _Probe(world_v03.WorldExecution):
    """只判权的 0.3 执行类：覆盖 guard_facts，记下真实路径算出的守卫事实；forced 时交给引擎的是全成立的事实。"""

    forced = False
    observed: dict[str, Any] | None = None

    def guard_facts(self, object_type: str, proposed: dict[str, Any] | None = None) -> dict[str, bool]:
        facts = super().guard_facts(object_type, proposed)
        self.observed = dict(facts)
        return _Held(facts) if self.forced else facts


def pending(conn: Any, ctx: Any, principal_id: str | None, *, reading: world_read_policy.Reading) -> dict[str, Any]:
    """这个人（不给是调用者）现在等他记的门。调用者在 scope 内没有生效指派是 403；算谁不是 scope 内有效的人是 422。"""
    db._assignments(conn, ctx)
    person = _person(conn, ctx, principal_id)
    _require_v03(conn, ctx)
    conn.execute("SET TRANSACTION READ ONLY")
    judged = judged_context(ctx, person)
    judged = replace(judged, assignments=db._assignments(conn, judged))
    gates: list[dict[str, Any]] = []
    optional: list[dict[str, Any]] = []
    for row in _objects(conn, ctx):
        for item in _object_gates(conn, ctx, judged, row):
            (optional if item.pop("optional") else gates).append(item)

    def order(item: dict[str, Any]) -> tuple[datetime, str, str]:
        moment = datetime.fromisoformat(item["waiting_since"]["recorded_at"].replace("Z", "+00:00"))
        return moment, item["object"]["object_id"], item["gate"]["action"]

    return reading.pending_gates({"contract_version": CONTRACT_VERSION, "principal": principal(conn, ctx, person),
                                  "gates": sorted(gates, key=order), "optional": sorted(optional, key=order)})


def _person(conn: Any, ctx: Any, principal_id: str | None) -> str:
    """算谁：给了是那个人，不给是调用者本人（要是人）；须是 scope 内有效的人——启用的人类身份，当前有任一生效的角色
    指派——否则 INVALID_REQUEST。"""
    if principal_id is None and ctx.principal_type != "human":
        raise GovernedError("INVALID_REQUEST", "An Agent names the person whose gates it reads: principal=<person id>.",
                            status=422)
    person = principal_id or ctx.principal_id
    if conn.execute(
            """SELECT 1 FROM gov_principals p
                WHERE p.scope_id=%s AND p.principal_id=%s AND p.active AND p.principal_type='human'
                  AND EXISTS (SELECT 1 FROM gov_role_assignments a
                               WHERE a.scope_id=p.scope_id AND a.principal_id=p.principal_id AND a.active
                                 AND a.valid_from<=clock_timestamp()
                                 AND (a.valid_to IS NULL OR clock_timestamp()<a.valid_to))""",
            (ctx.scope_id, person)).fetchone() is None:
        raise GovernedError("INVALID_REQUEST", "principal is an active person of this scope.", status=422)
    return person


_BINDING = """JOIN LATERAL (SELECT protocol_id, contract_version FROM gov_object_protocol_bindings
                            WHERE scope_id=o.scope_id AND object_id=o.object_id
                            ORDER BY binding_version DESC, recorded_at DESC, binding_id DESC LIMIT 1) b ON true"""


def _require_v03(conn: Any, ctx: Any) -> None:
    """只认已在 0.3 的 scope（原地升级一次切换整个 scope，ADR-0011）：还有 world 对象绑在 0.1、0.2 的，门按旧版本判，
    这里不判，是 409 PROTOCOL_NOT_SUPPORTED，不给一张看似为空的清单。"""
    if conn.execute(
            "SELECT 1 FROM gov_objects o " + _BINDING
            + " WHERE o.scope_id=%s AND b.protocol_id='tkos.world' AND b.contract_version<>%s LIMIT 1",
            (ctx.scope_id, CONTRACT_VERSION)).fetchone() is not None:
        raise GovernedError("PROTOCOL_NOT_SUPPORTED", "Pending gates are read in a scope on tkos.world/0.3.",
                            status=409)


def _objects(conn: Any, ctx: Any) -> list[dict[str, Any]]:
    """本 scope 绑定在 0.3、有门动作的对象，按建立先后；状态快照只取还没确认的公司复盘（其余快照的复盘确认不判）。"""
    rows = [db.jsonable(row) for row in conn.execute(
        """SELECT o.object_id, o.object_type, o.domain_id, o.created_at, o.object_version,
                  r.object_version AS version, r.revision_id, r.payload->>'title' AS title,
                  r.payload->'external_refs' AS external_refs, r.payload->>'payload_type' AS payload_type,
                  b.contract_version
             FROM gov_objects o
             JOIN gov_object_revisions r ON r.scope_id=o.scope_id AND r.revision_id=o.latest_revision_id
             """ + _BINDING + """
            WHERE o.scope_id=%s AND b.protocol_id='tkos.world' AND b.contract_version=%s AND o.object_type = ANY(%s)
              AND (o.object_type <> 'StateSnapshot' OR r.payload->>'payload_type' = 'company_review')
            ORDER BY o.created_at, o.object_id""",
        (ctx.scope_id, CONTRACT_VERSION, sorted(set(GATE_ACTIONS.values())))).fetchall()]
    return [row for row in rows if row["object_type"] != "StateSnapshot"
            or not review_confirmed(conn, ctx, row["object_id"])]


def _object_gates(conn: Any, ctx: Any, judged: Any, row: dict[str, Any]) -> list[dict[str, Any]]:
    """一个对象上等这个人记的门，每道门一项。"""
    if row["object_type"] == "StateSnapshot":
        current, candidates = None, [("world_confirm_review", None)]
    else:
        current = lifecycle(conn, ctx, row)
        stages = {current["status"], *([current["round"]["stage"]] if current["round"] else [])}
        candidates = sorted({(item["action"], item["outcome"]) for item in _transitions(row["object_type"])
                             if item["from"] in stages and item["action"] not in NOT_JUDGED
                             and GATE_ACTIONS.get(item["action"]) == row["object_type"]},
                            key=lambda pair: (pair[0], pair[1] or ""))
    outcomes: dict[str, list[str | None]] = {}
    for action, outcome in candidates:
        outcomes.setdefault(action, []).append(outcome)
    found = []
    for action, listed in outcomes.items():
        optional = _optional(conn, ctx, row, action)
        judged_outcomes = [entry for entry in (_judge(conn, judged, row, current, action, outcome) for outcome in listed)
                           if entry is not None and (entry["recordable"] or not optional)]
        if judged_outcomes:
            found.append({**_item(conn, ctx, row, current, action, judged_outcomes), "optional": optional})
    return found


def _optional(conn: Any, ctx: Any, row: dict[str, Any], action: str) -> bool:
    """可记但不改状态、另列的：再确认与关注标记；确认 Task 计划第一次之前是等他记的门（Task 开始要它），之后再记一次
    同样另列。另列的只在能记时列出。"""
    if action == "world_confirm_task_plan":
        return task_plan_confirmed(conn, ctx, row["object_id"])
    return world_registry.action_spec(action)["event_kind"] in OPTIONAL_KINDS


def _transitions(object_type: str) -> list[dict[str, Any]]:
    return world_registry.registry()["lifecycles"][object_type]["transitions"]


def _judge(conn: Any, judged: Any, row: dict[str, Any], current: dict[str, Any] | None, action: str,
           outcome: str | None) -> dict[str, Any] | None:
    """一道门的一个结果按这个人判：能记、被哪几条守卫拦着，或 None（不是他的、现在不能记、没有要记的）。"""
    first, refused = _attempt(conn, judged, row, action, outcome, forced=False)
    if refused is None:
        return {"outcome": outcome, "recordable": True, "blocked_by": [], "effect": getattr(first, "effect", None)}
    if refused.code != "INVALID_STATE" or getattr(first, "effect", None) is not None:
        return None
    second, _ = _attempt(conn, judged, row, action, outcome, forced=True)
    effect = getattr(second, "effect", None)
    if effect is None or current is None or not (effect["status"] != current["status"]
                                                 or any(effect[key] for key in MOVES)):
        return None
    stages = {current["status"], *([current["round"]["stage"]] if current["round"] else [])}
    required = [guard for item in _transitions(row["object_type"])
                if item["action"] == action and item["outcome"] == outcome and item["from"] in stages
                for guard in item["guards"]]
    unmet = list(dict.fromkeys(guard for guard in required if (first.observed or {}).get(guard) is not True))
    if not unmet:
        return None
    return {"outcome": outcome, "recordable": False, "blocked_by": unmet, "effect": effect}


def _attempt(conn: Any, judged: Any, row: dict[str, Any], action: str, outcome: str | None, *,
             forced: bool) -> tuple[_Probe, GovernedError | None]:
    """以这个人的身份走一遍这道门的判权（prepare 的 authorize），不写；返回执行对象与拒绝（通过为 None）。"""
    request = ActionRequest.model_validate({
        "action_type": action, "contract_version": CONTRACT_VERSION,
        "target": {"object_id": row["object_id"], "revision_id": row["revision_id"],
                   "expected_version": row["object_version"]},
        "expected_versions": [], "idempotency_key": f"world-pending-gates-{uuid4()}", "reason": REASON,
        "params": {"outcome": outcome} if outcome is not None else {}})
    probe = _Probe(conn, judged, request)
    probe.forced = forced
    try:
        probe.authorize()
    except GovernedError as exc:
        return probe, exc
    return probe, None


def _item(conn: Any, ctx: Any, row: dict[str, Any], current: dict[str, Any] | None, action: str,
          judged_outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    """清单里的一项：对象头、门、各结果的判定（被拦的给守卫与等谁的哪道门）、候选来源与等待起算时刻。"""
    spec = world_registry.action_spec(action)
    carried = next((entry["effect"]["candidate_event_id"] for entry in judged_outcomes
                    if entry["effect"] and entry["effect"].get("candidate_event_id") not in (None, "pending")), None)
    snapshot = latest_snapshot(conn, ctx, row["object_id"]) if current is not None else None
    return {
        "object": header(row, current),
        "gate": {"action": action, "display_name": spec["display_name"], "event_kind": spec["event_kind"],
                 "recorded_by": spec["recorded_by"]},
        "recordable": any(entry["recordable"] for entry in judged_outcomes),
        "outcomes": [{"outcome": entry["outcome"], "recordable": entry["recordable"],
                      "blocked_by": [_blocked(conn, ctx, row, guard) for guard in entry["blocked_by"]]}
                     for entry in judged_outcomes],
        "candidate_source": {"pins": citation(row["object_id"], row["version"]), "event_id": carried,
                      "snapshot": snapshot and snapshot["ref"]},
        "waiting_since": _since(conn, ctx, row, current)}


def _blocked(conn: Any, ctx: Any, row: dict[str, Any], guard: str) -> dict[str, Any]:
    """一条拦着他的守卫：登记的说明，与它在等谁的哪道门。"""
    spec = next(item for item in world_registry.registry()["guards"] if item["id"] == guard)
    return {"guard": guard, "description": spec["description"], "waiting_on": _waiting_on(conn, ctx, row, guard)}


def _waiting_on(conn: Any, ctx: Any, row: dict[str, Any], guard: str) -> list[dict[str, Any]]:
    """守卫在等的上游：形成锚定等长期目标的确认、引用的公司复盘的复盘确认（没引用而 scope 里已有已确认的公司复盘时，
    要在周期目标里引用它，没有门可等）；父周期目标已确认等周期目标的承诺或确认。其余守卫在这个人自己手里（例如承诺带
    Task 全景），为空。读的是对象的最新修订，一轮进行中留存的候选改指的复盘不在这里。"""
    payload = conn.execute(
        "SELECT payload FROM gov_object_revisions WHERE scope_id=%s AND revision_id=%s",
        (ctx.scope_id, row["revision_id"])).fetchone()["payload"]
    if guard == "formation_anchors":
        found = []
        goal = _brief(conn, ctx, payload["goal_ref"]["object_id"])
        if goal["lifecycle"]["status"] != "confirmed":
            found.append(_upstream(goal, "world_confirm_long_term_goal" if goal["lifecycle"]["status"] == "draft"
                                   else None))
        review = payload.get("review_ref")
        if review is not None and not review_confirmed(conn, ctx, review["object_id"]):
            found.append(_upstream(_brief(conn, ctx, review["object_id"]), "world_confirm_review"))
        latest = confirmed_company_review(conn, ctx) if review is None else None
        if latest is not None:
            found.append(_upstream(_brief(conn, ctx, latest["snapshot"]["object_id"]), None))
        return found
    if guard == "parent_goal_confirmed":
        goal = _brief(conn, ctx, payload["goal_ref"]["object_id"])
        action = {"draft": "world_commit_period_goal", "committed": "world_confirm_period_goal"}.get(
            goal["lifecycle"]["status"])
        return [_upstream(goal, action)]
    return []


def _upstream(brief: dict[str, Any], action: str | None) -> dict[str, Any]:
    """上游对象与它在等的那道门（谁记取登记的 recorded_by）；没有可等的门为 None。"""
    spec = action and world_registry.action_spec(action)
    return {"object": brief, "gate": spec and {"action": action, "display_name": spec["display_name"],
                                               "recorded_by": spec["recorded_by"]}}


def _brief(conn: Any, ctx: Any, object_id: str) -> dict[str, Any]:
    """上游对象的简头（同列对象的对象头，不带内容）：id、类型、标题、版本、生命周期（状态快照没有，为 None）。"""
    row = db.jsonable(conn.execute(
        """SELECT o.object_id, o.object_type, r.object_version AS version, r.payload->>'title' AS title
             FROM gov_objects o JOIN gov_object_revisions r
               ON r.scope_id=o.scope_id AND r.revision_id=o.latest_revision_id
            WHERE o.scope_id=%s AND o.object_id=%s""", (ctx.scope_id, object_id)).fetchone())
    derived = None if row["object_type"] == "StateSnapshot" else lifecycle(conn, ctx, row)
    return {**row, "lifecycle": derived and {"status": derived["status"], "display_name": derived["display_name"]}}


def _since(conn: Any, ctx: Any, row: dict[str, Any], current: dict[str, Any] | None) -> dict[str, Any]:
    """等待起算（产品标准 P6）：对象进入当前状态的事件、进行中一轮的开轮事件、Strategy 当前一轮的指定（草稿里的指定是
    自环，不推出状态），取记录得最晚的那条；状态快照取写它的那条事件。"""
    if current is None:
        return _event_time(conn, ctx, [_created(conn, ctx, row["object_id"])])
    found = [current["event_id"], current["round"] and current["round"]["opened_by_event_id"]]
    if row["object_type"] == "Strategy":
        designated = world_strategy.current_round(world_strategy.events(conn, ctx, row["object_id"]))
        found.append(designated and designated["event_id"])
    return _event_time(conn, ctx, [event_id for event_id in found if event_id])


def _created(conn: Any, ctx: Any, object_id: str) -> str:
    """对象的第一条事件（建对象或写快照）。"""
    target, target_params = mentions(ctx, object_id, alias="e", ordinal=0)
    return str(conn.execute(
        f"""SELECT e.event_id FROM gov_world_events e WHERE e.scope_id=%s AND {target}
            ORDER BY e.recorded_at, e.event_id LIMIT 1""", (ctx.scope_id, *target_params)).fetchone()["event_id"])


def _event_time(conn: Any, ctx: Any, event_ids: list[str]) -> dict[str, Any]:
    """这几条事件里记录得最晚的那条与它的记录时刻。"""
    row = db.jsonable(conn.execute(
        """SELECT event_id, recorded_at FROM gov_world_events WHERE scope_id=%s AND event_id = ANY(%s::uuid[])
            ORDER BY recorded_at DESC, event_id DESC LIMIT 1""", (ctx.scope_id, event_ids)).fetchone())
    return {"event_id": row["event_id"], "recorded_at": utc_text(row["recorded_at"])}
