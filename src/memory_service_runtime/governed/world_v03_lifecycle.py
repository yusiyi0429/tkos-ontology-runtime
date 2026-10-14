"""tkos.world/0.3 的生命周期推导与门准入（契约 0.3 第 1.2–1.4、10 至 13 节，ADR-0002、ADR-0011）：按登记的状态表运行的纯函数。

复制 0.2 的引擎（``world_v02_lifecycle``）再扩展，0.2 的模块一行不改（ADR-0011 决定 1）。登记以参数传入，不读文件、
不读环境、不连数据库：``registry`` 是 0.3 的登记，``registry_02`` 是冻结的 0.2 登记（推导升级前的事件用）。各类对象的
状态表取自 ``lifecycles``，Issue 的取自 ``issue.lifecycle``。每条输入事件带 event_id、action（产生它的动作）、outcome、
disposition、supersedes_event_id、contract_version（记录时的契约版本），可选 candidate（是否带候选内容）与 guards
（守卫 id → 真假）；admit 的新事件另带 recorders：记录者对这个对象满足的记录者类别（登记 ``recorders``，代记时按被代记
的人算；「A 或 B 都能记」的合成类别如 ``self_or_parent``，由服务在记录者是 A 或 B 时算进来）。

0.3 的扩展：

- 一条转移可带多个守卫（``guards`` 是列表，例如契约 0.3 第 10.4 节承诺 Mission、10.5 节 Task 确认完成那两行）：准入要
  每个守卫的事实都为真，拒绝时点名没成立的守卫。推导照旧不重判，只跳过事件带着某个守卫为假的转移。
- 「A 或 B 都能记」在状态表里写成一个合成的记录者类别，不写成只差 ``by`` 的两行：引擎不记事件按哪一行准入，撤回按
  推出当前状态的那一行的 ``by`` 判，两行会把撤回交给没记它的人（契约 0.3 第 1.5 节）。引擎本身照 0.2 只比对类别。
- 分段重放（契约 0.3 第 1.2 节）：事件按 contract_version 分成 0.2 段与 0.3 段；版本不认识、0.3 的行之后又出现 0.2 的
  行，一律拒（``EraOrder``）。有 0.2 段的是升级过的对象：0.2 段交给冻结引擎的公开 ``derive`` 推导，状态按对照表
  （``STATE_MAP``，第 1.3 节）映射一次作种子段（``seed``），再按 0.3 的状态表接着重放 0.3 段。
  - 种子段带上 0.2 推出它的事件、正式内容与进行中的一轮；形成中带候选的承诺（Mission、周期目标）待写回的候选不在
    0.2 的推导结果里，用冻结引擎的公开 ``admit`` 试探一条进入正式的事件取回（第 1.4 节）。
  - 种子段不是 0.3 的转移推出的，0.2 的行也不进 0.3 的重放，所以升级前记的门事件、生命周期事件不能撤回（第 1.4 节）。
  - ``upgraded_from``：对象还停在种子段、而映射改了它的状态（已交付、调整中）时，给出 0.2 的状态、中文名与推出它的
    事件；撤回 0.3 的事件回到种子段时重新出现，一轮的事件不推出新状态、不去掉它（第 1.3 节）。
- admit 只接受 0.3 的新事件。

同 0.2 的规则：

- 推导按列表顺序（记录顺序）逐条处理，初始段由建对象推出（Issue 没有推出初始段的事件）。与当前状态匹配的
  转移推出新状态；自环不换状态，也不换推出它的事件；没有匹配转移的事件不改变生命周期。
- 推导不重判守卫与记录者：已记的事件在准入时判过，此后事实变了也不改历史。只有几条转移仅差守卫时
  （Strategy 的 Agreement：本轮未齐、本轮补齐）按事件带的守卫事实选，所以已记的 Agreement 要带
  ``round_complete``。准入则严格判：守卫事实都为真、记录者类别符合转移的 ``by``，否则拒绝。
- 撤回（契约第 11 节）：只撤推出当前状态的那条门事件或生命周期事件，同一动作、按原转移的 ``by`` 记；
  状态回到它之前，这一段改由撤回事件推出。撤回事件、再确认、没推出状态的 Agreement、一轮重走中的
  事件因此都不能撤回。一轮写回过之后，让对象成为正式的那条事件也不能再撤回（登记
  ``rules.withdrawal.never`` 的 ``formal_confirm_after_write_back``）。
- 正式内容（契约第 12 节）：第一次进入 ``formal_on`` 的事件让对象有了正式内容，形成中带候选的事件
  （``rounds.candidate_carried_by``）的候选随之写回；撤回这条事件收回正式内容。
- 一轮重走：有正式内容以后，``rounds`` 里的动作从初始段起按同一张表虚走，不改变生命周期段，只在
  ``rounds.allowed_in`` 的状态里推进。开轮的事件要带候选（Strategy 这类有 Agreement 的一轮可以不带），
  一轮未完不能再开，只有 Strategy 未齐时重新指定是换成新的一轮；走到 ``formal_on`` 写回候选，退回初始段
  则本轮作废；长期目标这类没有开轮动作的，带候选的确认一步写回。Strategy 一轮已补齐且不带候选时，
  再确认结束本轮。
- 一轮进行中对象进入 ``rounds.voided_in`` 的状态（已关闭、已取消、已终止）时，这一轮作废，同退回：候选不写回、
  正式内容不变。撤回让它进入该状态的那条事件，同撤回一条退回：上一段连同这一轮原样回来；撤回回到这类状态时，
  其间开的一轮同样作废。

admit 返回记下后所处的状态，与这条事件对正式内容指针的作用：成为正式、收回正式、开轮、写回、结束本轮，
以及要写回的候选来自哪条事件；另给 ``by``：这条事件按哪类记录者被准入（撤回取原转移的），服务据此记下用到的指派。
"""
from __future__ import annotations

from typing import Any

from . import world_v02_lifecycle as v02

V02, V03 = "tkos.world/0.2", "tkos.world/0.3"
# 契约 0.3 第 1.3 节的对照表：(类型, 0.2 状态) → 0.3 状态；没列出的同名保留
STATE_MAP = {("Activity", "delivered"): "closed", ("Activity", "adjusting"): "in_progress",
             ("Task", "delivered"): "in_progress", ("Task", "adjusting"): "in_progress",
             ("Mission", "delivered"): "in_progress", ("Mission", "adjusting"): "in_progress"}


class Refused(ValueError):
    """这条事件现在不能记。reason：state（状态表或撤回、重走规则不允许）、recorder（记录者不符）、guard（守卫不成立）。"""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class EraOrder(ValueError):
    """事件的契约版本不认识、0.3 的行之后又出现 0.2 的行，或要记的新事件不是 0.3 的（fail closed）。"""


def _spec(registry: dict[str, Any], object_type: str) -> dict[str, Any] | None:
    if object_type == "Issue":
        return registry["issue"]["lifecycle"]
    return registry["lifecycles"].get(object_type)


class _Replay:
    """按记录顺序重放一个对象的事件：状态的历史、正式内容由哪条事件带来、形成中的候选、进行中的一轮。
    升级过的对象从种子段起步（``start`` 是 ``seed`` 的结果），只重放 0.3 段。"""

    def __init__(self, registry: dict[str, Any], spec: dict[str, Any], events: list[dict[str, Any]],
                 start: dict[str, Any] | None = None) -> None:
        self.spec = spec
        self.actions = {item["action"]: item for item in registry["actions"]}
        self.withdrawable = set(registry["rules"]["withdrawal"]["classes"])
        self.keeps_rewritten = "formal_confirm_after_write_back" in registry["rules"]["withdrawal"]["never"]
        self.rounds = spec.get("rounds") or {}
        self.round_actions = {self.rounds[key] for key in ("opened_by", "agreed_by", "closed_by", "candidate_carried_by")
                              if self.rounds.get(key)}
        self.voided_in = set(self.rounds.get("voided_in") or [])
        created = next((event["event_id"] for event in events if event["action"] == "world_create_object"), None)
        # 状态的历史，撤回时回到上一段：{state, producer（推出它的事件）, transition, candidate（这一段里待写回的
        # 形成期候选来自哪条事件）}
        self.stages: list[dict[str, Any]] = [{"state": spec["initial"], "producer": created, "transition": None,
                                              "candidate": None}]
        self.seen: dict[str, dict[str, Any]] = {}
        self.formal_by: str | None = None
        self.written_back = False  # 一轮重走写回过
        self.round: dict[str, Any] | None = None  # {"opened_by", "stage", "candidate"}
        self.seed_stage: dict[str, Any] | None = None
        if start is not None:  # 种子段没有推出它的转移，所以撤不回；撤回 0.3 的事件回到这一段时还是同一个对象
            self.seed_stage = {"state": start["status"], "producer": start["event_id"], "transition": None,
                               "candidate": start["candidate_event_id"]}
            self.stages = [self.seed_stage]
            self.formal_by = start["formal_event_id"]
            current = start["round"]
            self.round = current and {"opened_by": current["opened_by_event_id"], "stage": current["stage"],
                                      "candidate": current["candidate_event_id"]}
        for event in events:
            try:
                self.step(event, admitting=False)
            except Refused:
                pass  # 不改变生命周期的事件

    def choose(self, state: str, event: dict[str, Any], admitting: bool) -> dict[str, Any] | None:
        found = [item for item in self.spec["transitions"]
                 if item["from"] == state and item["action"] == event["action"]
                 and item["outcome"] == event.get("outcome") and item["disposition"] == event.get("disposition")]
        facts = event.get("guards") or {}
        if not admitting:
            found = [item for item in found if all(facts.get(guard) is not False for guard in item["guards"])]
            # 守卫全为真的那条先选；没有守卫的排在它后面，同 0.2 的单守卫
            found.sort(key=lambda item: not (item["guards"]
                                             and all(facts.get(guard) is True for guard in item["guards"])))
            return found[0] if found else None
        if not found:
            return None
        held = [item for item in found if all(facts.get(guard) is True for guard in item["guards"])]
        if not held:
            unmet = (" and ".join(guard for guard in item["guards"] if facts.get(guard) is not True) for item in found)
            raise Refused("guard", f"{event['action']} needs {' or '.join(unmet)}.")
        allowed = [item for item in held if item["by"] in event["recorders"]]
        if not allowed:
            raise Refused("recorder", f"{event['action']} at {state} is recorded by "
                                      f"{' or '.join(item['by'] for item in held)}.")
        return allowed[0]

    def step(self, event: dict[str, Any], *, admitting: bool) -> dict[str, Any]:
        """记下一条事件，返回它对正式内容指针的作用；不能记则抛 Refused，状态不变。"""
        effect = {"makes_formal": False, "unmakes_formal": False, "opens_round": False, "writes_back": False,
                  "ends_round": False, "candidate_event_id": None, "by": None}
        if event.get("outcome") == "withdrawn":
            self.withdraw(event, effect, admitting)
        elif self.formal_by is not None and event["action"] in self.round_actions:
            self.rerun(event, effect, admitting)
        else:
            self.advance(event, effect, admitting)
        self.seen[event["event_id"]] = event
        return effect

    def advance(self, event: dict[str, Any], effect: dict[str, Any], admitting: bool) -> None:
        top = self.stages[-1]
        found = self.choose(top["state"], event, admitting)
        if found is None:
            raise Refused("state", f"{event['action']} is not allowed at this stage ({top['state']}).")
        effect["by"] = found["by"]
        initial = self.spec["initial"]
        if event.get("candidate") and not (event["action"] == self.rounds.get("candidate_carried_by")
                                           and self.rounds.get("agreed_by") is None and found["to"] != initial):
            raise Refused("state", f"{event['action']} does not carry a candidate here; only a draft commitment "
                                   "(a long-term goal's confirmation) does.")
        candidate = event["event_id"] if event.get("candidate") else None if found["to"] == initial else top["candidate"]
        if found["to"] != top["state"]:
            top = {"state": found["to"], "producer": event["event_id"], "transition": found}
            self.stages.append(top)
            if found["to"] in self.voided_in and self.round is not None:
                top["voided_round"] = self.round  # 撤回这条事件时原样回来
                self.round = None  # 进入终态：进行中的一轮作废，同退回
                effect["ends_round"] = True
        top["candidate"] = candidate
        if found["to"] == self.spec.get("formal_on") and self.formal_by is None:
            self.formal_by = event["event_id"]
            effect.update(makes_formal=True, candidate_event_id=candidate)
            top["candidate"] = None
        if (self.round is not None and self.actions[event["action"]]["event_kind"] == "reconfirm"
                and self.round["candidate"] is None and self.round["stage"] != self.spec["initial"]):
            self.round = None  # 结论为不改的一轮由再确认结束
            effect["ends_round"] = True

    def withdraw(self, event: dict[str, Any], effect: dict[str, Any], admitting: bool) -> None:
        producing = self.stages[-1]["transition"]
        original = self.seen.get(event.get("supersedes_event_id"))
        if (original is None or producing is None or original["event_id"] != self.stages[-1]["producer"]
                or original.get("outcome") == "withdrawn" or original["action"] != event["action"]
                or self.actions[event["action"]]["class"] not in self.withdrawable):
            raise Refused("state", "Only the gate or lifecycle event that produced the current state is withdrawn, "
                                   "by the same action.")
        if self.formal_by == original["event_id"] and self.written_back and self.keeps_rewritten:
            raise Refused("state", "A re-run has rewritten the formal content; the event that made it formal "
                                   "is no longer withdrawn. Open another re-run instead.")
        if admitting and producing["by"] not in event["recorders"]:
            raise Refused("recorder", f"The withdrawal is recorded by {producing['by']}, like the original.")
        effect["by"] = producing["by"]
        popped = self.stages.pop()  # 上一段连同它的候选原样回来，只是改由撤回事件推出
        self.stages[-1]["producer"] = event["event_id"]
        if popped.get("voided_round") is not None:
            self.round = popped["voided_round"]  # 进入终态时作废的一轮随上一段原样回来
        elif self.stages[-1]["state"] in self.voided_in and self.round is not None:
            self.round = None  # 撤回回到终态：其间开的一轮作废
            effect["ends_round"] = True
        if self.formal_by == original["event_id"]:
            self.formal_by = None
            effect["unmakes_formal"] = True
            if self.round is not None:
                self.round = None  # 一轮改的是正式内容，正式内容收回，这一轮随之作废
                effect["ends_round"] = True

    def rerun(self, event: dict[str, Any], effect: dict[str, Any], admitting: bool) -> None:
        """一轮重走（契约第 12 节）：从初始段起按同一张表虚走，不动生命周期段。"""
        state, initial, formal = self.stages[-1]["state"], self.spec["initial"], self.spec["formal_on"]
        if state not in self.rounds["allowed_in"]:
            raise Refused("state", f"No re-run of the gate at this stage ({state}).")
        action, carries = event["action"], bool(event.get("candidate"))
        opening = action == self.rounds["opened_by"]
        one_shot = self.rounds["opened_by"] is None and action == self.rounds["closed_by"]  # 长期目标：一步写回
        if self.round is None and not (opening or one_shot):
            raise Refused("state", "No re-run of the gate is open.")
        found = self.choose(self.round["stage"] if self.round else initial, event, admitting)
        if found is None or (one_shot and found["to"] != formal):
            raise Refused("state", "A re-run of the gate is still open; the confirmer accepts or returns it first."
                          if self.round else f"{action} does not re-run the gate at this stage ({state}).")
        effect["by"] = found["by"]
        if carries and not (opening or one_shot):
            raise Refused("state", f"{action} does not carry a candidate; the round's opening event does.")
        if (opening or one_shot) and not carries and self.rounds["agreed_by"] is None:
            raise Refused("state", "A re-run of the gate on formal content carries the candidate content.")
        if opening:
            self.round = {"opened_by": event["event_id"], "stage": found["to"],
                          "candidate": event["event_id"] if carries else None}
            effect["opens_round"] = True
        elif found["to"] == formal:
            candidate = self.round["candidate"] if self.round else event["event_id"]
            if candidate is None:
                raise Refused("state", "A re-run without a candidate ends with a reconfirmation.")
            self.round = None
            self.written_back = True
            effect.update(writes_back=True, candidate_event_id=candidate)
        elif found["to"] == initial and found["from"] != initial:
            self.round = None  # 退回：候选作废
            effect["ends_round"] = True
        else:
            self.round["stage"] = found["to"]

    def view(self) -> dict[str, Any]:
        state, producer = self.stages[-1]["state"], self.stages[-1]["producer"]
        names = {item["id"]: item["display_name"] for item in self.spec["states"]}
        current = self.round and {"opened_by_event_id": self.round["opened_by"], "stage": self.round["stage"],
                                  "candidate_event_id": self.round["candidate"]}
        return {"status": state, "display_name": names[state], "event_id": producer,
                "formal_event_id": self.formal_by, "round": current}


def split_eras(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按每行的 contract_version 分成 0.2 段与 0.3 段；版本不认识、0.3 的行之后又出现 0.2 的行，抛 EraOrder。"""
    versions = [event.get("contract_version") for event in events]
    unknown = sorted({str(version) for version in versions} - {V02, V03})
    if unknown:
        raise EraOrder(f"Events recorded under {', '.join(unknown)} are not part of a {V03} lifecycle.")
    first = versions.index(V03) if V03 in versions else len(events)
    if V02 in versions[first:]:
        raise EraOrder(f"A {V02} event follows a {V03} event.")
    return events[:first], events[first:]


def _pending_candidate(registry_02: dict[str, Any], object_type: str, events: list[dict[str, Any]],
                       view: dict[str, Any]) -> str | None:
    """形成中带候选的承诺待写回的候选（0.2 ``derive`` 的结果里没有）：向冻结引擎试探一条进入 ``formal_on`` 的事件取回。"""
    spec = _spec(registry_02, object_type)
    rounds = spec.get("rounds") or {}
    if view["formal_event_id"] is not None or not rounds.get("candidate_carried_by") or rounds.get("agreed_by"):
        return None
    into = [item for item in spec["transitions"] if item["from"] == view["status"] and item["to"] == spec["formal_on"]]
    if not into:
        return None
    item = into[0]  # 进入正式的哪一条都带走这一段的候选
    probe = {"event_id": "probe", "action": item["action"], "outcome": item["outcome"],
             "disposition": item["disposition"], "supersedes_event_id": None, "candidate": False,
             "guards": {item["guard"]: True} if item["guard"] else {}, "recorders": {item["by"]}}
    return v02.admit(registry_02, object_type, events, probe)["candidate_event_id"]


def seed(registry_02: dict[str, Any], object_type: str, events: list[dict[str, Any]],
         mapping: dict[tuple[str, str], str] = STATE_MAP) -> dict[str, Any] | None:
    """升级时一个对象带进 0.3 的起点（契约 0.3 第 1.2–1.4 节）：events 是它的 0.2 行，交给冻结的 0.2 引擎推导，状态按
    对照表映射一次。返回 {status（0.3 状态）, event_id（0.2 推出它的事件）, formal_event_id, round,
    candidate_event_id（形成中带过去的候选）, v02（0.2 推导的原样结果）}；没有生命周期的类型返回 None。"""
    view = v02.derive(registry_02, object_type, events)
    if view is None:
        return None
    return {"status": mapping.get((object_type, view["status"]), view["status"]), "event_id": view["event_id"],
            "formal_event_id": view["formal_event_id"], "round": view["round"],
            "candidate_event_id": _pending_candidate(registry_02, object_type, events, view), "v02": view}


def _replay(registry: dict[str, Any], object_type: str, events: list[dict[str, Any]], registry_02: dict[str, Any],
            mapping: dict[tuple[str, str], str]) -> tuple[_Replay | None, dict[str, Any] | None]:
    spec = _spec(registry, object_type)
    if spec is None:
        return None, None
    events_02, events_03 = split_eras(events)
    start = seed(registry_02, object_type, events_02, mapping) if events_02 else None
    return _Replay(registry, spec, events_03, start), start


def _upgraded_from(replay: _Replay, start: dict[str, Any] | None) -> dict[str, Any] | None:
    """对象还停在种子段、而映射改了它的状态时，标出升级前的状态（契约 0.3 第 1.3 节）。"""
    if start is None or replay.stages[-1] is not replay.seed_stage or start["status"] == start["v02"]["status"]:
        return None
    before = start["v02"]
    return {"contract_version": V02, "status": before["status"], "display_name": before["display_name"],
            "event_id": before["event_id"]}


def derive(registry: dict[str, Any], object_type: str, events: list[dict[str, Any]], *, registry_02: dict[str, Any],
           mapping: dict[tuple[str, str], str] = STATE_MAP) -> dict[str, Any] | None:
    """返回 {status, display_name, event_id（推出它的事件）, formal_event_id, round, upgraded_from}；没有生命周期的类型返回 None。"""
    replay, start = _replay(registry, object_type, events, registry_02, mapping)
    if replay is None:
        return None
    return {**replay.view(), "upgraded_from": _upgraded_from(replay, start)}


def admit(registry: dict[str, Any], object_type: str, events: list[dict[str, Any]], event: dict[str, Any], *,
          registry_02: dict[str, Any], mapping: dict[tuple[str, str], str] = STATE_MAP) -> dict[str, Any]:
    """一条 0.3 的事件接在 events 之后能不能记；能则返回它的作用与记下后所处的状态，否则抛 Refused。"""
    if event.get("contract_version") != V03:
        raise EraOrder(f"A new event is recorded under {V03}, not {event.get('contract_version')}.")
    replay, start = _replay(registry, object_type, events, registry_02, mapping)
    if replay is None:
        raise KeyError(f"{object_type} has no lifecycle")
    effect = replay.step(event, admitting=True)
    return {**effect, **replay.view(), "upgraded_from": _upgraded_from(replay, start)}
