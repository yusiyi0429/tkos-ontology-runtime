"""tkos.world/0.3 生命周期引擎（world_v03_lifecycle）的纯函数测试，不连数据库：多守卫、合成记录者、分段重放（ADR-0011）。

由原地升级的可行性验证迁来（原型已删），引擎与登记都换成正式的：0.3 登记取 ``docs/contracts/world-registry-0.3.json``。
事件带 ``contract_version``；0.2 段由冻结的 0.2 引擎推导，结果按契约 0.3 第 1.3 节映射一次作种子，再按 0.3 登记重放
0.3 段。期望值的来处：

- P1 恒等性质：0.3 登记取 0.2 登记（只把守卫改写成列表）、对照表取空，则每条历史在每个分界点上，推导与对下一条事件
  的准入都必须与冻结的 0.2 引擎在同一历史上的结果相同；唯一的差别是分界后撤回分界前的事件一律被拒（``state``），
  所以期望值按「去掉这些撤回行」的历史算。历史由固定种子的随机游走生成，起点是走到每个 0.2 状态的梯子，外加在每个
  允许一轮的状态里开一轮、Mission 与周期目标带候选的承诺。分界点 k=0 即没有 0.2 段（0.3 新建的对象），同时证明复制
  过来的重放与 0.2 引擎一致。覆盖下限在测试里断言：七类（含 Issue）的每个 0.2 状态都在分界点上出现过（Issue 的
  「未提出」除外：有 0.2 行的问题都提出过）；Mission 在 0.2 允许一轮的四个状态里都有开着的一轮；Mission、周期目标都有
  待写回的形成期候选；除 Issue（问题的动作不能撤回）外，每类都有 0.2 本会接下、分段后被拒的跨分界撤回。
  规模钉在 ``RECORDED_SCALE``（2026-10-14 实测，每类一个固定种子；前六类的种子、步数与可行性验证相同，数目逐个相同，
  Issue 是新加的），本文件的恒等性质约 9 s。
- P2 对照表：逐格抄自契约 0.3 第 1.3 节（不从 ``STATE_MAP`` 推）。
- P3–P6：抄自契约 0.3 第 1.4、10.4–10.6 节；带候选的一轮、形成期候选另与 0.2 引擎在全 0.2 历史上的结果对照。
  撤回回到种子段后 ``upgraded_from`` 重新出现、一轮的事件不去掉它、一轮进行中确认完成作废这一轮，按契约 0.3 第 1.3、
  1.4 节（10/14 定）钉住。
- P7 分段顺序与新事件的版本；P8 0.3 新建的 Activity。
- P9 多守卫（缺哪个守卫就点名哪个；推导不重判；守卫全成立的一行先于没有守卫的一行，同 0.2）与合成记录者（撤回交给
  记得了它的人）。
- P10 状态表逐格过引擎：格子用登记自检测试从契约 0.3 第 10.4–10.6 节抄来的 ``CELLS``，每格能准入、少一个守卫就拒，
  没列的（状态，动作）一律拒绝。
"""
from __future__ import annotations

from collections import Counter
import copy
from itertools import count
import json
from pathlib import Path
import random

import pytest

from memory_service_runtime.governed import world_v02_lifecycle as v02
from memory_service_runtime.governed import world_v03_lifecycle as lifecycle
from memory_service_runtime.governed.world_v03_lifecycle import V02, V03, EraOrder, Refused
from tests.test_world_v03_registry_check import CELLS, STATES

CONTRACTS = Path(__file__).resolve().parents[1] / "docs" / "contracts"
R02 = json.loads((CONTRACTS / "world-registry-0.2.json").read_text(encoding="utf-8"))
R03 = json.loads((CONTRACTS / "world-registry-0.3.json").read_text(encoding="utf-8"))


def listed_guards(registry):
    """0.2 登记只把每条转移的守卫改写成 0.3 的列表写法：恒等性质里当 0.3 登记用。"""
    copied = copy.deepcopy(registry)
    for spec in [*copied["lifecycles"].values(), copied["issue"]["lifecycle"]]:
        for item in spec["transitions"]:
            guard = item.pop("guard")
            item["guards"] = [guard] if guard else []
    return copied


R02_LISTED = listed_guards(R02)
_ids = count(1)


def ev(action, outcome=None, *, supersedes=None, candidate=False, guards=None, disposition=None, by=(), version=V02):
    return {"event_id": f"e{next(_ids)}", "action": action, "outcome": outcome, "disposition": disposition,
            "supersedes_event_id": supersedes, "candidate": candidate, "guards": dict(guards or {}),
            "recorders": set(by), "contract_version": version}


def ev3(action, outcome=None, **kwargs):
    return ev(action, outcome, version=V03, **kwargs)


def held(*guards):
    return {guard: True for guard in guards}


def created(version=V02):
    return ev("world_create_object", version=version)


def withdraw(event, by=(), version=V03):
    return ev(event["action"], "withdrawn", supersedes=event["event_id"], by=by, version=version)


def derive03(object_type, events):
    return lifecycle.derive(R03, object_type, events, registry_02=R02)


def admit03(object_type, events, event):
    return lifecycle.admit(R03, object_type, events, event, registry_02=R02)


def refusal(object_type, events, event):
    with pytest.raises(Refused) as caught:
        admit03(object_type, events, event)
    return caught.value.reason


# ------------------------------------------------------------------ 0.2 的历史：走到每个 0.2 状态的一条路径
# 每步是 (动作, 结果)，或 (动作, 结果, 事件的其余字段)

COMPLETE = {"guards": {"round_complete": True}}
EXECUTION = {
    "unassigned": [],
    "assigned": [("world_assign", None)],
    "in_progress": [("world_assign", None), ("world_start", None)],
    "delivered": [("world_assign", None), ("world_start", None), ("world_deliver", None)],
    "adjusting": [("world_assign", None), ("world_start", None), ("world_deliver", None), ("world_reject", None)],
    "closed": [("world_assign", None), ("world_start", None), ("world_deliver", None), ("world_accept", None)],
    "cancelled": [("world_cancel", None)],
}
ESTABLISHED = [("world_commit_mission", None), ("world_confirm_mission", "accepted")]
DELIVERED = [*ESTABLISHED, ("world_start", None), ("world_deliver", None)]
AGREED = [("world_assign_strategy_round", None), ("world_agree_strategy", None, COMPLETE)]
ROUTED = [("world_raise_issue", None), ("world_route_issue", None)]
OWNED = [*ROUTED, ("world_own_issue", None)]
PATHS02 = {
    "Mission": {
        "draft": [], "committed": ESTABLISHED[:1], "established": ESTABLISHED,
        "in_progress": [*ESTABLISHED, ("world_start", None)], "delivered": DELIVERED,
        "adjusting": [*DELIVERED, ("world_reject", None)], "closed": [*DELIVERED, ("world_accept", None)],
        "cancelled": [("world_cancel", None)],
    },
    "Task": EXECUTION,
    "Activity": EXECUTION,
    "PeriodGoal": {
        "draft": [], "committed": [("world_commit_period_goal", None)],
        "confirmed": [("world_commit_period_goal", None), ("world_confirm_period_goal", "accepted")],
        "closed": [("world_commit_period_goal", None), ("world_confirm_period_goal", "accepted"),
                   ("world_confirm_review", None)],
        "cancelled": [("world_cancel", None)],
    },
    "LongTermGoal": {
        "draft": [], "confirmed": [("world_confirm_long_term_goal", "accepted")],
        "terminated": [("world_cancel", None)],
    },
    "Strategy": {
        "draft": [], "agreed": AGREED, "effective": [*AGREED, ("world_confirm_strategy", "accepted")],
    },
    "Issue": {  # 问题没有建对象这一步，初始段是「未提出」
        "not_raised": [], "pending_routing": ROUTED[:1], "routed": ROUTED, "owned": OWNED,
        "disposed": [*OWNED, ("world_dispose_issue", None, {"disposition": "no_action_close"})],
        "forming": [*ROUTED, ("world_return_issue", None)],
    },
}
TYPES = list(PATHS02)  # Issue 在最后：前六类的随机种子与可行性验证相同


def spec02(object_type):
    return R02["issue"]["lifecycle"] if object_type == "Issue" else R02["lifecycles"][object_type]


def history02(object_type, state):
    events = ([] if object_type == "Issue" else [created()]) + [
        ev(action, outcome, **(rest[0] if rest else {})) for action, outcome, *rest in PATHS02[object_type][state]]
    assert v02.derive(R02, object_type, events)["status"] == state
    return events


# ------------------------------------------------------------------ P1 恒等性质

ALL_RECORDERS = {item["id"] for item in R02["recorders"]}
# 开一轮的事件（带候选）；长期目标没有开轮动作，带候选的确认一步写回
ROUND_OPENERS = {"Mission": ("world_commit_mission", None), "PeriodGoal": ("world_commit_period_goal", None),
                 "LongTermGoal": ("world_confirm_long_term_goal", "accepted"),
                 "Strategy": ("world_assign_strategy_round", None)}
WALKS_PER_START, MAX_TAIL = 40, 12
# 2026-10-14 实测：(起点, 历史, 分界点, 准入比较, 跨分界撤回, 其中 0.2 本会接下的)。前六类合计 42、1,680、17,255、
# 271,400、5,315、4,016，与可行性验证相同；加上 Issue 共 48、1,920、18,897、305,623、5,571、4,016。分界点上 Mission
# 开着一轮的：已成立 174、进行中 220、已交付 248、调整中 153 次；待写回的形成期候选 364 次（Mission 185、周期目标 179）。
RECORDED_SCALE = {"Mission": (13, 520, 5815, 120619, 1496, 1156), "Task": (7, 280, 2835, 41698, 827, 649),
                  "Activity": (7, 280, 2921, 43004, 811, 649), "PeriodGoal": (7, 280, 2694, 34151, 871, 689),
                  "LongTermGoal": (4, 160, 1408, 12117, 555, 262), "Strategy": (4, 160, 1582, 19811, 755, 611),
                  "Issue": (6, 240, 1642, 34223, 256, 0)}


def starts(object_type):
    """游走的起点：走到每个 0.2 状态的梯子；在每个允许一轮的状态里开一轮；Mission、周期目标另加带候选的承诺。"""
    for state in PATHS02[object_type]:
        yield history02(object_type, state)
    if object_type in ROUND_OPENERS:
        action, outcome = ROUND_OPENERS[object_type]
        for state in spec02(object_type)["rounds"]["allowed_in"]:
            yield [*history02(object_type, state), ev(action, outcome, candidate=True)]
    if object_type in ("Mission", "PeriodGoal"):
        yield [*history02(object_type, "draft"), ev(ROUND_OPENERS[object_type][0], candidate=True)]


def options(spec, events, view):
    """下一条事件的候选：每条转移（去重）带候选、不带候选各一条，外加撤回推出当前状态的那条。"""
    found = {}
    for item in spec["transitions"]:
        for carries in (False, True):
            found.setdefault((item["action"], item["outcome"], item["disposition"], item["guard"], carries), {
                "action": item["action"], "outcome": item["outcome"], "disposition": item["disposition"],
                "supersedes_event_id": None, "candidate": carries,
                "guards": {item["guard"]: True} if item["guard"] else {}})
    out = list(found.values())
    producer = next((event for event in events if event["event_id"] == view["event_id"]), None)
    if producer is not None:
        out.append({"action": producer["action"], "outcome": "withdrawn", "disposition": None,
                    "supersedes_event_id": producer["event_id"], "candidate": False, "guards": {}})
    return out


def walk(object_type, start, rng):
    spec = spec02(object_type)
    events = list(start)
    for _ in range(rng.randint(0, MAX_TAIL)):
        choices = options(spec, events, v02.derive(R02, object_type, events))
        rng.shuffle(choices)
        for option in choices:
            event = {**option, "event_id": f"e{next(_ids)}", "recorders": ALL_RECORDERS, "contract_version": V02}
            try:
                v02.admit(R02, object_type, events, event)
            except v02.Refused:
                continue
            events.append(event)
            break
        else:
            break
    return events


def outcome(call):
    try:
        return call()
    except (Refused, v02.Refused) as caught:
        return caught.reason


def run_identity(object_type):
    """对一类对象跑恒等性质，返回计数（起点、历史、分界点、准入比较、跨分界撤回、分界点上的 0.2 状态与开着的一轮）。"""
    spec = spec02(object_type)
    rng = random.Random(20261014 + TYPES.index(object_type))
    counts = Counter()
    for start in starts(object_type):
        counts["starts"] += 1
        for _ in range(WALKS_PER_START):
            events = walk(object_type, start, rng)
            counts["histories"] += 1
            for k in range(len(events) + 1):
                before = {event["event_id"] for event in events[:k]}
                tagged = [{**event, "contract_version": V02 if i < k else V03} for i, event in enumerate(events)]
                plain = events[:k] + [event for event in events[k:] if not (
                    event["outcome"] == "withdrawn" and event["supersedes_event_id"] in before)]
                expected = v02.derive(R02, object_type, plain)
                got = lifecycle.derive(R02_LISTED, object_type, tagged, registry_02=R02, mapping={})
                assert got == {**expected, "upgraded_from": None}, (k, events)
                counts["splits"] += 1
                for option in options(spec, plain, expected):
                    event = {**option, "event_id": "next", "recorders": ALL_RECORDERS, "contract_version": V03}
                    got = outcome(lambda: lifecycle.admit(R02_LISTED, object_type, tagged, event, registry_02=R02,
                                                          mapping={}))
                    if option["supersedes_event_id"] in before:
                        assert got == "state", (k, events, option)
                        counts["crossing_withdrawals"] += 1
                        if not isinstance(outcome(lambda: v02.admit(R02, object_type, plain, event)), str):
                            counts["crossing_withdrawals_0_2_admits"] += 1  # 0.2 本会接下、分段后被拒的
                        continue
                    want = outcome(lambda: {**v02.admit(R02, object_type, plain, event), "upgraded_from": None})
                    assert got == want, (k, events, option)
                    counts["admits"] += 1
                if k:
                    view = v02.derive(R02, object_type, events[:k])
                    counts["state", view["status"]] += 1
                    if view["round"]:
                        counts["round_open_in", view["status"]] += 1
                    if lifecycle.seed(R02, object_type, events[:k], mapping={})["candidate_event_id"]:
                        counts["pending_candidate"] += 1
    return counts


@pytest.mark.parametrize("object_type", TYPES)
def test_identity_mapping_replays_exactly_like_the_0_2_engine(object_type):
    counts = run_identity(object_type)
    spec = spec02(object_type)
    states = {item["id"] for item in spec["states"]}
    if object_type == "Issue":  # 有 0.2 行的问题都提出过，「未提出」只在没有 0.2 段（k=0）时出现
        states.discard(spec["initial"])
    assert {key[1] for key in counts if key[0] == "state"} == states
    if object_type != "Issue":  # 问题的动作不能撤回，没有 0.2 本会接下的撤回
        assert counts["crossing_withdrawals_0_2_admits"] > 0
    if object_type == "Mission":  # 0.2 第 12 节：已成立、进行中、已交付、调整中
        assert {key[1] for key in counts if key[0] == "round_open_in"} == {
            "established", "in_progress", "delivered", "adjusting"}
    if object_type in ("Mission", "PeriodGoal"):
        assert counts["pending_candidate"] > 0
    scale = tuple(counts[key] for key in ("starts", "histories", "splits", "admits", "crossing_withdrawals",
                                          "crossing_withdrawals_0_2_admits"))
    assert scale == RECORDED_SCALE[object_type]


# ------------------------------------------------------------------ P2 对照表（契约 0.3 第 1.3 节，逐格）

MAPPED = {  # (类型, 0.2 状态) → (0.3 状态, 中文名)；没列的同名
    ("Activity", "delivered"): ("closed", "已关闭"), ("Activity", "adjusting"): ("in_progress", "进行中"),
    ("Task", "delivered"): ("in_progress", "进行中"), ("Task", "adjusting"): ("in_progress", "进行中"),
    ("Mission", "delivered"): ("in_progress", "进行中"), ("Mission", "adjusting"): ("in_progress", "进行中"),
}
NAMES_02 = {"delivered": "已交付", "adjusting": "调整中"}


def test_the_state_map_is_the_contract_table():
    assert lifecycle.STATE_MAP == {key: state for key, (state, _) in MAPPED.items()}


@pytest.mark.parametrize("object_type,state", [(t, s) for t in TYPES for s in PATHS02[t]])
def test_each_0_2_state_maps_once_and_keeps_its_producer(object_type, state):
    events = history02(object_type, state)
    plain = v02.derive(R02, object_type, events)
    got = derive03(object_type, events)
    to, name = MAPPED.get((object_type, state), (state, plain["display_name"]))
    assert (got["status"], got["display_name"], got["event_id"]) == (to, name, plain["event_id"])
    assert got["upgraded_from"] == (None if to == state else {
        "contract_version": V02, "status": state, "display_name": NAMES_02[state], "event_id": plain["event_id"]})


def test_seed_reports_what_the_upgrade_carries():
    # 干跑与控制面事件按它计数（#174）：0.2 状态、0.3 状态、进行中的一轮、形成期带过去的候选
    events = [*history02("Mission", "delivered"), ev("world_commit_mission", candidate=True)]
    start = lifecycle.seed(R02, "Mission", events)
    assert (start["v02"]["status"], start["status"], start["event_id"], start["round"]["opened_by_event_id"],
            start["candidate_event_id"]) == ("delivered", "in_progress", events[-2]["event_id"], events[-1]["event_id"],
                                             None)
    forming = [created(), ev("world_commit_mission", candidate=True)]
    start = lifecycle.seed(R02, "Mission", forming)
    assert (start["v02"]["status"], start["status"], start["round"], start["candidate_event_id"]) == (
        "committed", "committed", None, forming[1]["event_id"])
    assert lifecycle.seed(R02, "Company", [created()]) is None


# ------------------------------------------------------------------ P3 升级后在 0.3 里接着走

COMPLETION = {"Task": held("evidence_cited", "task_change_confirmed"), "Mission": held("evidence_cited")}
REOPEN = held("evidence_or_issue_cited")


@pytest.mark.parametrize("object_type,state", [(t, s) for t in ("Task", "Mission") for s in ("delivered", "adjusting")])
def test_delivered_or_adjusting_work_is_closed_by_its_dri_confirming_completion(object_type, state):
    events = history02(object_type, state)
    done = ev3("world_confirm_completion", guards=COMPLETION[object_type], by={"self"})
    result = admit03(object_type, events, done)
    assert (result["status"], result["event_id"], result["upgraded_from"]) == ("closed", done["event_id"], None)
    assert refusal(object_type, events, ev3("world_confirm_completion", guards=COMPLETION[object_type],
                                            by={"parent"})) == "recorder"
    assert refusal(object_type, events, ev3("world_confirm_completion", by={"self"})) == "guard"  # 没引用证据
    assert refusal(object_type, events, ev3("world_accept", by={"parent"})) == "state"
    assert refusal(object_type, events, ev3("world_deliver", by={"self"})) == "state"


def test_an_activity_delivered_before_the_upgrade_is_closed_and_reopened_by_the_task_dri():
    events = history02("Activity", "delivered")
    assert refusal("Activity", events, ev3("world_reopen", guards=REOPEN, by={"self"})) == "recorder"
    assert refusal("Activity", events, ev3("world_reopen", by={"parent"})) == "guard"  # 没引用证据或问题
    reopen = ev3("world_reopen", guards=REOPEN, by={"parent"})
    assert admit03("Activity", events, reopen)["status"] == "in_progress"
    deliver = ev3("world_deliver", by={"self"})
    result = admit03("Activity", [*events, reopen], deliver)
    assert (result["status"], result["event_id"]) == ("closed", deliver["event_id"])


def test_an_activity_being_adjusted_closes_on_its_next_delivery():
    events = history02("Activity", "adjusting")
    assert admit03("Activity", events, ev3("world_deliver", by={"self"}))["status"] == "closed"


def test_a_task_assigned_before_the_upgrade_starts_only_after_its_plan_is_confirmed():
    events = history02("Task", "assigned")
    for guards in ({}, {"task_plan_confirmed": False}):
        assert refusal("Task", events, ev3("world_start", guards=guards, by={"self"})) == "guard"
    start = ev3("world_start", guards=held("task_plan_confirmed"), by={"self"})
    assert admit03("Task", events, start)["status"] == "in_progress"
    # 推导不重判守卫：已记的开始没带守卫事实也推进
    assert derive03("Task", [*events, ev3("world_start")])["status"] == "in_progress"


@pytest.mark.parametrize("state", ["assigned", "in_progress"])
def test_confirming_a_task_plan_is_a_self_loop_that_keeps_the_producer(state):
    events = history02("Task", state)
    result = admit03("Task", events, ev3("world_confirm_task_plan", by={"self"}))
    assert (result["status"], result["event_id"]) == (state, events[-1]["event_id"])
    assert refusal("Task", events, ev3("world_confirm_task_plan", by={"parent"})) == "recorder"


# ------------------------------------------------------------------ P4 撤回不跨分界（契约 0.3 第 1.4 节）


def test_events_recorded_before_the_upgrade_are_not_withdrawn():
    task = history02("Task", "delivered")  # 映射到进行中
    assert refusal("Task", task, withdraw(task[-1], by={"self"})) == "state"
    mission = history02("Mission", "in_progress")  # 同名，纯 0.2 允许撤回这条开始
    assert v02.admit(R02, "Mission", mission, withdraw(mission[-1], by={"self_or_agent"}))["status"] == "established"
    assert refusal("Mission", mission, withdraw(mission[-1], by={"self_or_agent"})) == "state"
    established = history02("Mission", "established")
    confirm = established[-1]  # 让它成为正式的那条
    assert refusal("Mission", established, withdraw(confirm, by={"gate_role"})) == "state"
    view = derive03("Mission", [*established, withdraw(confirm)])  # 推导时这一行不起作用
    assert (view["status"], view["event_id"], view["formal_event_id"]) == (
        "established", confirm["event_id"], confirm["event_id"])


def test_a_0_3_start_is_withdrawn_back_to_the_seed_stage():
    events = history02("Mission", "established")
    start = ev3("world_start")
    back = withdraw(start, by={"self_or_agent"})
    result = admit03("Mission", [*events, start], back)
    assert (result["status"], result["event_id"], result["upgraded_from"]) == ("established", back["event_id"], None)


def test_withdrawing_a_0_3_completion_returns_to_the_mapped_state():
    events = history02("Task", "delivered")
    done = ev3("world_confirm_completion")
    back = withdraw(done, by={"self"})
    result = admit03("Task", [*events, done], back)
    assert (result["status"], result["event_id"]) == ("in_progress", back["event_id"])
    # 契约 0.3 第 1.3 节（10/14 定）：回到种子段后 upgraded_from 重新出现，仍指 0.2 推出它的事件
    assert result["upgraded_from"] == {"contract_version": V02, "status": "delivered", "display_name": "已交付",
                                       "event_id": events[-1]["event_id"]}
    after = [*events, done, back]
    assert refusal("Task", after, withdraw(back, by={"self"})) == "state"
    assert refusal("Task", after, withdraw(events[-1], by={"self"})) == "state"


# ------------------------------------------------------------------ P5 0.2 开的一轮原样延续


def round_opened_in(state):
    events = [*history02("Mission", state), ev("world_commit_mission", candidate=True)]
    return events, events[-1]["event_id"]


ACCEPT_MISSION = {"guards": held("parent_goal_confirmed"), "by": {"gate_role"}}


@pytest.mark.parametrize("state", ["established", "in_progress", "delivered", "adjusting"])
def test_a_mission_round_opened_in_0_2_carries_over(state):
    events, opened = round_opened_in(state)
    stays = "established" if state == "established" else "in_progress"
    # 开轮不推出新状态，推出种子段的仍是开轮前那条；映射改了状态的带 upgraded_from，一轮的事件不去掉它（第 1.3 节）
    upgraded = None if state == stays else {"contract_version": V02, "status": state, "display_name": NAMES_02[state],
                                            "event_id": events[-2]["event_id"]}
    view = derive03("Mission", events)
    assert (view["status"], view["round"], view["upgraded_from"]) == (
        stays, {"opened_by_event_id": opened, "stage": "committed", "candidate_event_id": opened}, upgraded)
    result = admit03("Mission", events, ev3("world_confirm_mission", "accepted", **ACCEPT_MISSION))
    assert (result["status"], result["writes_back"], result["candidate_event_id"], result["round"],
            result["upgraded_from"]) == (stays, True, opened, None, upgraded)
    result = admit03("Mission", events, ev3("world_confirm_mission", "returned", by={"gate_role"}))
    assert (result["status"], result["ends_round"], result["writes_back"], result["round"], result["upgraded_from"]) == (
        stays, True, False, None, upgraded)
    again = ev3("world_commit_mission", candidate=True, guards=held("parent_goal_confirmed", "task_panorama_present"),
                by={"self"})
    assert refusal("Mission", events, again) == "state"
    cancel = ev3("world_cancel")
    assert derive03("Mission", [*events, cancel])["round"] is None
    result = admit03("Mission", [*events, cancel], withdraw(cancel, by={"parent"}))
    assert (result["status"], result["round"]["opened_by_event_id"], result["upgraded_from"]) == (stays, opened, upgraded)


def test_confirming_completion_during_an_open_round_voids_the_round():
    # 契约 0.3 第 1.4 节（10/14 定）：继承 0.2 的 rounds.voided_in，关闭即作废这一轮
    events, _ = round_opened_in("delivered")
    result = admit03("Mission", events, ev3("world_confirm_completion", guards=COMPLETION["Mission"], by={"self"}))
    assert (result["status"], result["ends_round"], result["writes_back"], result["round"]) == (
        "closed", True, False, None)


def test_a_period_goal_round_opened_in_0_2_is_written_back_in_0_3():
    events = [*history02("PeriodGoal", "confirmed"), ev("world_commit_period_goal", candidate=True)]
    accept = ev3("world_confirm_period_goal", "accepted", guards=held("formation_anchors"), by={"gate_role"})
    result = admit03("PeriodGoal", events, accept)
    assert (result["writes_back"], result["candidate_event_id"]) == (True, events[-1]["event_id"])


# ------------------------------------------------------------------ P6 形成期待写回的候选

FORMATION = {"Mission": ("world_commit_mission", "world_confirm_mission", "parent_goal_confirmed"),
             "PeriodGoal": ("world_commit_period_goal", "world_confirm_period_goal", "formation_anchors")}


def accepted(object_type):
    _, confirm, guard = FORMATION[object_type]
    return ev3(confirm, "accepted", guards=held(guard), by={"gate_role"})


@pytest.mark.parametrize("object_type", FORMATION)
def test_a_draft_commitment_carries_its_candidate_across_the_upgrade(object_type):
    commit, _, _ = FORMATION[object_type]
    events = [created(), ev(commit, candidate=True)]
    accept = accepted(object_type)
    result = admit03(object_type, events, accept)
    assert (result["makes_formal"], result["candidate_event_id"]) == (True, events[1]["event_id"])
    assert result == {**v02.admit(R02, object_type, events, accept), "upgraded_from": None}  # 同全 0.2 的历史


@pytest.mark.parametrize("object_type", FORMATION)
def test_withdrawing_a_return_recovers_the_carried_candidate(object_type):
    commit, confirm, _ = FORMATION[object_type]
    carried, returned = ev(commit, candidate=True), ev(confirm, "returned")
    back = withdraw(returned, version=V02)
    events = [created(), carried, returned, back]
    assert v02.derive(R02, object_type, events)["event_id"] == back["event_id"]  # 推出当前状态的已不是承诺
    assert admit03(object_type, events, accepted(object_type))["candidate_event_id"] == carried["event_id"]


@pytest.mark.parametrize("object_type", FORMATION)
def test_no_candidate_is_carried_without_one_or_after_a_return(object_type):
    commit, confirm, _ = FORMATION[object_type]
    bare = [created(), ev(commit)]
    assert admit03(object_type, bare, accepted(object_type))["candidate_event_id"] is None
    recommitted = [created(), ev(commit, candidate=True), ev(confirm, "returned"), ev3(commit)]
    assert admit03(object_type, recommitted, accepted(object_type))["candidate_event_id"] is None


@pytest.mark.parametrize("object_type", FORMATION)
def test_a_seed_without_the_pending_candidate_loses_the_write_back(object_type, monkeypatch):
    # 记录这个坑：种子若只取 0.2 derive 的公开结果、不取回待写回的候选，0.3 的确认接受成了正式却不写回候选
    commit, _, _ = FORMATION[object_type]
    events = [created(), ev(commit, candidate=True)]
    monkeypatch.setattr(lifecycle, "_pending_candidate", lambda *args: None)
    result = admit03(object_type, events, accepted(object_type))
    assert (result["makes_formal"], result["candidate_event_id"]) == (True, None)


# ------------------------------------------------------------------ P7 分段顺序与新事件的版本；P8 0.3 新建的对象


def test_a_0_2_row_after_a_0_3_row_fails_closed():
    events = [*history02("Task", "assigned"), ev3("world_start"), ev("world_cancel")]
    with pytest.raises(EraOrder):
        derive03("Task", events)
    with pytest.raises(EraOrder):
        admit03("Task", events, ev3("world_cancel", by={"parent"}))


def test_an_unknown_or_missing_contract_version_fails_closed():
    for version in ("tkos.world/0.1", None):
        with pytest.raises(EraOrder):
            derive03("Task", [created(), ev("world_assign", version=version)])
    unversioned = {key: value for key, value in ev("world_assign").items() if key != "contract_version"}
    with pytest.raises(EraOrder):
        derive03("Task", [created(), unversioned])


def test_a_new_event_is_admitted_only_under_0_3():
    events = history02("Task", "assigned")
    cancel = ev3("world_cancel", by={"parent"})
    assert admit03("Task", events, cancel)["status"] == "cancelled"
    for version in (V02, "tkos.world/0.1", None):
        with pytest.raises(EraOrder):
            admit03("Task", events, {**cancel, "contract_version": version})
    with pytest.raises(EraOrder):
        admit03("Task", events, {key: value for key, value in cancel.items() if key != "contract_version"})


def test_a_native_0_3_activity_closes_on_delivery():
    events = [created(V03), ev3("world_assign"), ev3("world_start")]
    deliver = ev3("world_deliver", by={"self"})
    result = admit03("Activity", events, deliver)
    assert (result["status"], result["event_id"], result["upgraded_from"]) == ("closed", deliver["event_id"], None)
    view = derive03("Activity", [*events, deliver])
    assert (view["status"], view["upgraded_from"]) == ("closed", None)


# ------------------------------------------------------------------ P9 多守卫与合成记录者

# 0.3 新建对象走到每个 0.3 状态的一条路径：(动作, 结果)；推导不重判守卫，路径上的事件不必带守卫事实
PATHS03 = {
    "Mission": {
        "draft": [], "committed": [("world_commit_mission", None)],
        "established": [("world_commit_mission", None), ("world_confirm_mission", "accepted")],
        "in_progress": [("world_commit_mission", None), ("world_confirm_mission", "accepted"), ("world_start", None)],
        "closed": [("world_commit_mission", None), ("world_confirm_mission", "accepted"), ("world_start", None),
                   ("world_confirm_completion", None)],
        "cancelled": [("world_cancel", None)],
    },
    "Task": {
        "unassigned": [], "assigned": [("world_assign", None)],
        "in_progress": [("world_assign", None), ("world_start", None)],
        "closed": [("world_assign", None), ("world_start", None), ("world_confirm_completion", None)],
        "cancelled": [("world_cancel", None)],
    },
    "Activity": {
        "unassigned": [], "assigned": [("world_assign", None)],
        "in_progress": [("world_assign", None), ("world_start", None)],
        "closed": [("world_assign", None), ("world_start", None), ("world_deliver", None)],
        "cancelled": [("world_cancel", None)],
    },
}


def history03(object_type, state):
    events = [created(V03)] + [ev3(action, outcome) for action, outcome in PATHS03[object_type][state]]
    assert derive03(object_type, events)["status"] == state
    return events


def test_a_task_closes_only_with_evidence_and_no_pending_change():
    # 契约 0.3 第 10.5 节：确认完成一行两个守卫，缺哪个拒绝里就点名哪个，成立的不提
    events = history03("Task", "in_progress")
    for facts, unmet, met in ((held("evidence_cited"), "task_change_confirmed", "evidence_cited"),
                              ({"evidence_cited": True, "task_change_confirmed": False}, "task_change_confirmed",
                               "evidence_cited"),
                              (held("task_change_confirmed"), "evidence_cited", "task_change_confirmed")):
        with pytest.raises(Refused) as caught:
            admit03("Task", events, ev3("world_confirm_completion", guards=facts, by={"self"}))
        assert caught.value.reason == "guard"
        assert unmet in str(caught.value) and met not in str(caught.value)
    with pytest.raises(Refused) as caught:
        admit03("Task", events, ev3("world_confirm_completion", by={"self"}))
    assert str(caught.value) == "world_confirm_completion needs evidence_cited and task_change_confirmed."
    result = admit03("Task", events, ev3("world_confirm_completion", guards=COMPLETION["Task"], by={"self"}))
    assert result["status"] == "closed"


def test_committing_a_mission_needs_its_parent_goal_and_a_task_panorama():
    events = history03("Mission", "draft")
    for guards in (held("parent_goal_confirmed"), held("task_panorama_present")):
        assert refusal("Mission", events, ev3("world_commit_mission", guards=guards, by={"self"})) == "guard"
    both = held("parent_goal_confirmed", "task_panorama_present")
    assert admit03("Mission", events, ev3("world_commit_mission", guards=both, by={"self"}))["status"] == "committed"


def test_derivation_does_not_rejudge_guards_but_skips_a_false_fact():
    # 推导不重判：已记的确认完成没带守卫事实也推进；带着某个守卫为假的不推进（同 0.2 的单守卫）
    events = history03("Task", "in_progress")
    assert derive03("Task", [*events, ev3("world_confirm_completion")])["status"] == "closed"
    stale = ev3("world_confirm_completion", guards={"evidence_cited": True, "task_change_confirmed": False})
    assert derive03("Task", [*events, stale])["status"] == "in_progress"


def test_a_row_whose_guards_all_hold_is_chosen_before_a_guardless_one():
    # 0.2 推导的排序：几条转移仅差守卫时，守卫成立的那条先于没有守卫的那条（不论登记里谁在前）。现行登记里没有
    # 「有守卫、没守卫」同键的两行，这里在 Activity 的开始旁边造一条带守卫、进入已关闭的，两个引擎对照。
    r02 = copy.deepcopy(R02)
    rows = r02["lifecycles"]["Activity"]["transitions"]
    start = next(item for item in rows if item["action"] == "world_start")
    rows.insert(rows.index(start) + 1, {**start, "guard": "once", "to": "closed"})
    r03 = listed_guards(r02)
    events = [created(V03), ev3("world_assign")]
    for facts, to in (({}, "in_progress"), (held("once"), "closed"), ({"once": False}, "in_progress")):
        tail = ev3("world_start", guards=facts)
        assert v02.derive(r02, "Activity", [*events, tail])["status"] == to
        assert lifecycle.derive(r03, "Activity", [*events, tail], registry_02=R02)["status"] == to


@pytest.mark.parametrize("object_type", ["Mission", "Task"])
def test_a_reopen_is_withdrawn_by_whoever_may_record_it(object_type):
    events = history03(object_type, "closed")
    reopen = ev3("world_reopen", guards=REOPEN, by={"self", "self_or_parent"})
    assert admit03(object_type, events, reopen)["by"] == "self_or_parent"
    for recorder in ("self", "parent"):  # 对象 DRI 记的重开，DRI 自己撤得回，上一级也撤得回
        result = admit03(object_type, [*events, reopen], withdraw(reopen, by={recorder, "self_or_parent"}))
        assert result["status"] == "closed"
    # 合成类别由服务算进来；只给出 self 不够——这正是只差 by 的两行会出错的地方
    assert refusal(object_type, [*events, reopen], withdraw(reopen, by={"self"})) == "recorder"


# ------------------------------------------------------------------ P10 状态表逐格过引擎（格子见登记自检测试）

FLAT_CELLS = sorted(((object_type, *cell) for object_type, cells in CELLS.items() for cell in cells), key=repr)


def test_the_ladders_reach_every_0_3_state():
    assert {object_type: set(paths) for object_type, paths in PATHS03.items()} == STATES


@pytest.mark.parametrize("object_type,start,action,outcome,to,by,guards", FLAT_CELLS)
def test_every_listed_0_3_cell_is_admitted(object_type, start, action, outcome, to, by, guards):
    events = history03(object_type, start)
    before = derive03(object_type, events)["event_id"]
    event = ev3(action, outcome, guards=held(*guards), by={by})
    result = admit03(object_type, events, event)
    assert (result["status"], result["by"]) == (to, by)
    assert result["event_id"] == (before if to == start else event["event_id"])
    after = derive03(object_type, [*events, event])
    assert (after["status"], after["event_id"]) == (result["status"], result["event_id"])
    for guard in guards:  # 每个守卫都管用
        missing = ev3(action, outcome, guards={**held(*guards), guard: False}, by={by})
        assert refusal(object_type, events, missing) == "guard"


def _unlisted():
    actions = {item["action"]: item for item in [*R02["actions"], *R03["actions"]]}  # 含 0.3 去掉的验收通过、退回
    for object_type, cells in CELLS.items():
        listed = {(start, action, outcome) for start, action, outcome, *_ in cells}
        for start in sorted(STATES[object_type]):
            for action, spec in actions.items():
                for outcome in [None, *(item for item in spec["outcomes"] if item != "withdrawn")]:
                    if (start, action, outcome) not in listed:
                        yield object_type, start, action, outcome


ALL_FACTS = {item["id"]: True for item in R03["guards"]}
ALL_RECORDERS_03 = {item["id"] for item in R03["recorders"]}


@pytest.mark.parametrize("object_type,start,action,outcome", list(_unlisted()))
def test_every_unlisted_0_3_combination_is_refused(object_type, start, action, outcome):
    events = history03(object_type, start)
    event = ev3(action, outcome, guards=ALL_FACTS, by=ALL_RECORDERS_03)
    assert refusal(object_type, events, event) == "state"
