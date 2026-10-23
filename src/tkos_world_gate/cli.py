"""tkos-gate：要本人授权的写入（#217、#223；ADR-0014、ADR-0015、ADR-0016）。

记门（承诺、确认、复盘确认，Strategy 的一轮，Task 的三道门，标记核心战役）、确认完成、重开、取消、建对象、指派、
登记与撤销委托用的命令。它和 tkos-world、tkos-world-mcp 同在一个包里，但不属于 Agent 面（契约 0.3 第 9.3 节）。
三种用法：
- 本人模式（ADR-0014）：在终端里由本人运行；凭证在运行时粘贴（不回显）；粘贴后先查 whoami，必须是人、完整权限；
  写入先 prepare、列出摘要，本人输入 y 才提交。
- 对话里确认（ADR-0016，一人一枚人凭证）：本人已在这一轮对话里明说「确认」，由 Agent 加 --confirmed <本人的原话>
  运行。不要终端、不问 y；凭证从存好的地方读（TKOS_WORLD_TOKEN、TKOS_WORLD_AGENT_TOKEN、~/.tkos-world/agent.token，
  依次取，同 tkos-world update），whoami 必须是人、完整权限。门事件的内容里写上本人的原话。
- 代记模式（ADR-0015）：用 Agent 自己凭证的（例如天枢那样的服务主体）加 --for <本人主体 id> --record <在哪里
  确认的> 运行；whoami 必须是 Agent、完整权限；请求带 on_behalf_of（被代记的人、外部记录 id、外部确认时刻＝运行
  时刻，截到整秒）。服务端按本人登记给这个 Agent 的委托与本人的角色判权。只管承诺、确认与复盘确认。
不在终端里、也没带 --confirmed 或 --for：list、show 用存好的凭证只读，写入的命令停下。都钉内容版本，最后打印
事件 id 与回执 id。

用法（地址取 --api，不给就取环境变量 TKOS_WORLD_API_URL）：
  tkos-gate list                                      等我记的门（服务端要有 GET /v1/world/gates/pending）
  tkos-gate show <对象 id>                             对象的当前内容、进行中的一轮与最新快照里的候选
  tkos-gate commit <对象 id>@<版本> [--from-snapshot | --candidate-file <文件>] [--note <文字>]
  tkos-gate confirm <对象 id>@<版本> (--accept | --return --note <理由>)  周期目标、Mission、长期目标、Strategy
  tkos-gate confirm-review <快照 id>@<版本> [--note <文字>]
  tkos-gate open-round <Strategy id>@<版本> --to <主体 id,…> [--candidate-file <文件>]   指定 Strategy 本轮责任人
  tkos-gate agree <Strategy id>@<版本> [--note <文字>]                      记 Agreement
  tkos-gate mark-core <Mission id>@<版本> [--note <理由>]                   标记核心战役（关注）
  tkos-gate confirm-plan <Task id>@<版本> [--note <文字>]                   确认 Task 计划
  tkos-gate confirm-change <Task id>@<版本> [--note <文字>]                 确认 Task 改动
  tkos-gate confirm-checkpoint <Task id>@<版本> --checkpoint <治理点组件引用> --purpose <原始目的>
            --evidence <实际证据> --risk <剩余风险> --fallback <替代或恢复措施> [--note <文字>]   确认治理点变更
  tkos-gate complete <对象 id>@<版本> (--cite <引用> | --link <链接>)… [--note <文字>]   确认完成（Mission、Task）
  tkos-gate reopen <对象 id>@<版本> (--cite <引用> | --link <链接>)… --note <理由>
  tkos-gate cancel <对象 id>@<版本> --note <理由>
  tkos-gate create <类型> --domain <分区 id> --payload <载荷文件>      建对象，例如照飞书的卡建 Mission
  tkos-gate assign <对象 id>@<版本> --to <主体 id>                    指派责任人，例如 Mission 的 Owner
  tkos-gate delegate --to <服务主体 id> --families <族,…> --domains <分区 id,…> --until <到期时刻>
  tkos-gate revoke-delegation <登记事件 id>
  写入的命令加 --confirmed "<本人的原话>" 是对话里确认；commit、confirm、confirm-review 加 --for <本人主体 id>
  --record <外部记录 id> 是代记模式。记门时这道门回应了一条「请求」外部事件的（#208），加 --request <请求事件 id>，
  门事件的内容就引用它（开一轮、建对象、指派、委托没有这个选项）。
Windows 上用 python -m tkos_world_gate，参数相同。

<版本> 是对象的 business.version（show 里的「第 N 版」），也就是你看过的那一版内容；对象现在不是这一版就停下。
提交时的 expected_version 现读对象版本（object_version）再填：门会让它加一，内容版本不变（#149）。
请求先记进 ~/.tkos-world/gate-state.json（600，不含凭证）：中断后重跑同一条命令原样重发，已提交的拿回原回执；
只认这枚凭证的主体自己记下的，同一台机器上换了人的凭证，照常预检、问 y。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from tkos_world_cli import user_agent

CONTRACT = "tkos.world/0.3"
KEY_PREFIX = "tkos-gate:"
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
PINNED = re.compile(rf"^({UUID})@([1-9][0-9]*)$")
EVENT = re.compile(rf"^(?:event:)?({UUID})$")
# 引用的业务形式（契约第 5 节）：对象、块、组件、事件；治理点只收组件形式。块名、组件 id 的写法同服务端。
BLOCK, COMPONENT = r"[a-z][a-z0-9_]*", r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"
CITED = re.compile(rf"^(?:{UUID}@[1-9][0-9]*(?:#{BLOCK}(?:/{COMPONENT})?)?|event:{UUID})$")
CHECKPOINT = re.compile(rf"^{UUID}@[1-9][0-9]*#{BLOCK}/{COMPONENT}$")
LINK = re.compile(r"^https?://\S+$")
LINK_LIMIT = 2048
MATERIALS = "materials"
MARKER = re.compile(rf"^候选修订[：:]\s*({UUID})@([1-9][0-9]*)\s*$", re.M)
JSON_BLOCK = re.compile(r"```json[ \t]*\n(.*?)\n```", re.S)
FAMILIES = ("gate", "assign", "lifecycle", "issue", "create", "revise")
COMMIT = {"PeriodGoal": "world_commit_period_goal", "Mission": "world_commit_mission"}
CONFIRM = {"PeriodGoal": "world_confirm_period_goal", "Mission": "world_confirm_mission",
           "LongTermGoal": "world_confirm_long_term_goal", "Strategy": "world_confirm_strategy"}
ASSIGN = {"ResponsibilityUnit": "world_assign", "Mission": "world_assign", "Task": "world_assign",
          "Activity": "world_assign"}
# 第三批（#217）：命令 -> {目标类型: 动作}。目标类型同服务端（world_v03_models.ACTION_TARGETS）。
ON = {"open-round": {"Strategy": "world_assign_strategy_round"}, "agree": {"Strategy": "world_agree_strategy"},
      "mark-core": {"Mission": "world_mark_core_battle"}, "confirm-plan": {"Task": "world_confirm_task_plan"},
      "confirm-change": {"Task": "world_confirm_task_change"},
      "confirm-checkpoint": {"Task": "world_confirm_checkpoint_change"},
      "complete": {kind: "world_confirm_completion" for kind in ("Mission", "Task")},
      "reopen": {kind: "world_reopen" for kind in ("Mission", "Task", "Activity")},
      "cancel": {kind: "world_cancel" for kind in ("LongTermGoal", "PeriodGoal", "Mission", "Task", "Activity")}}
TYPES = {"PeriodGoal": "周期目标", "Mission": "Mission", "LongTermGoal": "长期目标", "StateSnapshot": "状态快照",
         "ResponsibilityUnit": "责任单元", "Task": "Task", "Activity": "Activity", "Strategy": "Strategy"}
NAMES = {"world_commit_period_goal": "承诺周期目标", "world_commit_mission": "承诺 Mission（立项）",
         "world_confirm_period_goal": "确认周期目标", "world_confirm_mission": "确认 Mission（立项）",
         "world_confirm_long_term_goal": "确认长期目标", "world_confirm_review": "复盘确认",
         "world_grant_delegation": "登记委托", "world_revoke_delegation": "撤销委托",
         "world_create_object": "建对象", "world_assign": "指派",
         "world_confirm_strategy": "确认 Strategy 生效", "world_assign_strategy_round": "指定本轮责任人",
         "world_agree_strategy": "记 Agreement", "world_mark_core_battle": "标记核心战役（关注）",
         "world_confirm_task_plan": "确认 Task 计划", "world_confirm_task_change": "确认 Task 改动",
         "world_confirm_checkpoint_change": "确认治理点变更", "world_confirm_completion": "确认完成",
         "world_reopen": "重开", "world_cancel": "取消"}
# 「等我记的门」里能记的一项 -> 命令（只要对象与版本就能拼出整行的）。
LISTED = {"world_agree_strategy": "agree", "world_mark_core_battle": "mark-core",
          "world_confirm_task_plan": "confirm-plan", "world_confirm_task_change": "confirm-change"}
OUTCOMES = {"accepted": "接受", "returned": "退回"}
HINTS = {401: "凭证不对或已过期：请确认粘贴的是你本人凭证的全部内容。",
         403: "这枚凭证不能记这一道：谁能记由服务端按角色判。",
         409: "对象刚被改过、状态不允许，或者这一道已经记过：先用 show 看现在的样子。",
         422: "请求没被接受：请把这几行发给维护方。"}
PROXY_PREFIX = "tkos-gate-proxy:"
PROXY_HINTS = {403: "没有能用的委托：本人要先在终端里用本人模式把「门」这一族、这个分区委托给这个 Agent"
                    "（tkos-gate delegate --to <这个 Agent 的主体 id> --families gate …），或者本人直接用本人模式记这一道。",
               422: "请求没被接受：如果说的是外部确认时刻晚于记录时刻，是本机时钟比服务端快，校准时间后重跑；"
                    "其余请把这几行发给维护方。"}
RECORD_LIMIT = 256
CHAT_PREFIX = "tkos-gate-chat:"
CHAT_HINTS = {401: "存好的凭证不对或已过期：换成维护方发给你的那一枚（TKOS_WORLD_TOKEN 或 ~/.tkos-world/agent.token）。",
              403: "这枚凭证不能做这一项：谁能做由服务端按本人的角色判（例如 Mission 的 Owner 只有所属周期目标的 DRI 能指派）。"}
CONFIRMED_LIMIT = 500
NOT_ON_A_TERMINAL = ("不在终端里：Agent 运行写入的命令要带 --confirmed \"<本人在这一轮里说的原话>\"。先把要记的内容讲给本人、"
                     "问他，本人明说「确认」再跑（ADR-0016）；或者把这一整行命令交给本人在终端里自己跑。")
STATE = Path.home() / ".tkos-world" / "gate-state.json"
AGENT_TOKEN = Path.home() / ".tkos-world" / "agent.token"
PROMPT_TOKEN = "请粘贴你本人的凭证（粘贴后不显示），然后按回车："
PROMPT_YES = "确认照做请输入 y 后回车，输入其他内容会停止："
RETURN_NEEDS_REASON = "退回要写理由：加 --note <理由>，负责人会看到"
NEEDS_REASON = {"reopen": "重开要写理由：加 --note <理由>", "cancel": "取消要写理由：加 --note <理由>，负责人会看到"}


class GateError(Exception):
    """要停下告诉本人的情况：参数不对、对象变了、服务端拒绝。"""


class Declined(GateError):
    """本人没有输入 y：什么都没写，不算出错。"""


def fail(message: str) -> None:
    raise GateError(message)


def digest(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def flat(text: Any) -> str:
    return " ".join(str(text or "").split())


def short(text: Any, width: int = 200) -> str:
    text = flat(text)
    return text if len(text) <= width else text[:width] + "…"


def pinned(text: str) -> tuple[str, int]:
    """<对象 id>@<版本>：版本是 business.version，钉住本人看过的那一版内容。"""
    match = PINNED.match(text.strip().lower())
    if match is None:
        fail(f"「{text}」要写成 <对象 id>@<版本>：版本是你看过的那一版（show 里的「第 N 版」）")
    return match.group(1), int(match.group(2))


def event_id(text: str) -> str:
    match = EVENT.match(text.strip().lower())
    if match is None:
        fail(f"「{text}」不是事件 id")
    return match.group(1)


def listed(text: str, what: str) -> list[str]:
    items = [item.strip() for item in text.split(",") if item.strip()]
    if not items:
        fail(f"{what}至少写一个")
    if len(set(items)) != len(items):
        fail(f"{what}里有重复")
    return items


def cited(text: str) -> str:
    """证据或问题组件的引用：事件 id（可带 event:），或 <对象 id>@<版本>[#块[/组件]]。"""
    text = text.strip()
    event = EVENT.match(text.lower())
    if event is not None:
        return f"event:{event.group(1)}"
    if CITED.match(text) is None:
        fail(f"「{text}」不是引用：写事件 id，或 <对象 id>@<版本>[#块[/组件]]")
    return text


def read_candidate(path: Path) -> dict:
    """候选文件：非空的合并补丁（JSON 对象）。"""
    try:
        patch = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(f"读不了候选文件 {path}：{exc}")
    if not isinstance(patch, dict) or not patch:
        fail("候选文件必须是非空的合并补丁（JSON 对象）")
    return patch


def event_content(note: str | None, refs: list[str] = (), links: list[str] = ()) -> dict:
    """门与生命周期动作的事件内容（块值）：说明、引用与材料链接；都没有就不带。"""
    value = {**({"text": note} if note else {}), **({"refs": list(refs)} if refs else {}),
             **({"artifacts": list(links)} if links else {})}
    return {"content": value} if value else {}


# ------------------------------------------------------------------ 候选（同 gate.py，#145 的写法）
def parse_candidate(text: str | None) -> dict | None:
    """从快照材料块的 text 里取出候选：{"object_id", "version", "patch"}；没有标记行返回 None，写法不对就停。"""
    markers = list(MARKER.finditer(text or ""))
    if not markers:
        return None
    if len(markers) > 1:
        fail("快照材料里有不止一份候选：一条快照只放一份")
    block = JSON_BLOCK.search(text, markers[0].end())
    if block is None:
        fail("候选标记行后面没有 json 代码块")
    try:
        patch = json.loads(block.group(1))
    except ValueError as exc:
        fail(f"候选的 json 解析不了：{exc}")
    if not isinstance(patch, dict) or not patch:
        fail("候选必须是非空的合并补丁（JSON 对象）")
    return {"object_id": markers[0].group(1), "version": int(markers[0].group(2)), "patch": patch}


def rows(business: dict, patch: dict) -> list[tuple[str, str, str]]:
    """补丁提到的每一处：（位置，当前，候选）。只列补丁里的内容，合并规则以服务端为准。"""
    current = {(block["id"], item["id"]): item for block in business["blocks"]
               for item in ((block.get("value") or {}).get("components") or [])}
    blocks = {block["id"]: block for block in business["blocks"]}
    relations = {relation["field"]: relation["value"] for relation in business.get("relations", [])}
    found = []
    for key, value in patch.items():
        if key == "blocks":
            continue
        if key in relations:
            now = ([item["ref"] for item in relations[key]] if isinstance(relations[key], list)
                   else (relations[key] or {}).get("ref"))
        else:
            now = business["attributes"].get(key, business.get(key))
        found.append((key, json.dumps(now, ensure_ascii=False), json.dumps(value, ensure_ascii=False)))
    for block_id, given in (patch.get("blocks") or {}).items():
        if given is None:
            found.append((block_id, (blocks.get(block_id) or {}).get("text") or "", "（整块清空）"))
            continue
        for field in ("text", "refs", "artifacts"):
            if field in given:
                now = ((blocks.get(block_id) or {}).get("value") or {}).get(field)
                found.append((f"{block_id}.{field}", json.dumps(now, ensure_ascii=False),
                              json.dumps(given[field], ensure_ascii=False)))
        for item in given.get("components") or []:
            existing = current.get((block_id, item.get("id")))
            found.append((f"{block_id}/{item.get('id')}", short(existing["text"]) if existing else "（新增）",
                          "（删除）" if item.get("removed") else short(item.get("text"))))
    return found


# ------------------------------------------------------------------ 请求
def target_of(business: dict) -> dict:
    """目标：对象当前的修订与对象版本（expected_version 现读，门会让它加一）。"""
    return {"object_id": business["object_id"], "revision_id": business["revision_id"],
            "expected_version": business["object_version"]}


def request(action: str, target: dict | None, params: dict, key: str, *, proxy: bool = False,
            chat: bool = False) -> dict:
    how = " 代记" if proxy else "（对话里确认）" if chat else ""
    return {"action_type": action, "contract_version": CONTRACT, "target": target, "expected_versions": [],
            "idempotency_key": key, "reason": f"tkos-gate{how}：{NAMES[action]}", "params": params}


def stable(params: dict) -> dict:
    """幂等键与「同一请求」只看要记的内容和本人在哪里确认的：代记的外部确认时刻每次运行现打，不算进去。"""
    behalf = params.get("on_behalf_of")
    if not behalf:
        return params
    return {**params, "on_behalf_of": {key: value for key, value in behalf.items() if key != "external_confirmed_at"}}


def gate_key(action: str, target: dict, params: dict, prefix: str = KEY_PREFIX) -> str:
    """门动作的幂等键：对象 id，加动作、修订、对象版本与参数的摘要（服务端限 128 个字符）。同一条命令重跑是同一个
    键；门记上以后对象版本变了，同一修订上的下一道门就是新请求。代记用另一个前缀，库里分得出来。"""
    return (f"{prefix}{target['object_id']}:"
            f"{digest([action, target['revision_id'], target['expected_version'], stable(params)])}")


def committed(status: int, receipt: Any) -> bool:
    return status in (200, 201) and isinstance(receipt, dict) and receipt.get("status") == "committed"


def same_request(pending: dict, body: dict) -> bool:
    """记下的请求是不是这条命令上次没收到回答的那一条：同一动作、同一对象的同一修订、同样的参数（对象版本可以不同：
    门要是其实已经记上，它已经加过一）；没有目标的（委托）按幂等键。参数不同（比如上次退回、这次接受）不算。"""
    if pending["action_type"] != body["action_type"]:
        return False
    if body["target"] is None:
        return pending["idempotency_key"] == body["idempotency_key"]
    before = pending.get("target") or {}
    return (before.get("object_id"), before.get("revision_id"), digest(stable(pending["params"]))) == (
        body["target"]["object_id"], body["target"]["revision_id"], digest(stable(body["params"])))


def command_for(action: str, object_id: str, version: int, outcome: str | None, api: str | None) -> str | None:
    """「等我记的门」里能记的一项，给出对应的一整行命令；还没有命令的门（例如再确认）给 None。"""
    head = "tkos-gate" + (f" --api {api}" if api else "")
    pin = f"{object_id}@{version}"
    if action in COMMIT.values():
        return f"{head} commit {pin}"
    if action in CONFIRM.values():
        return f"{head} confirm {pin} " + ("--accept" if outcome == "accepted" else "--return --note <理由>")
    if action == "world_confirm_review":
        return f"{head} confirm-review {pin}"
    if action in LISTED:
        return f"{head} {LISTED[action]} {pin}"
    return None


# ------------------------------------------------------------------ 服务
class Http:
    """HTTP 面的客户端：凭证只放进请求头，不打印、不落盘。"""

    def __init__(self, base: str, token: str):
        self.base, self.token = base.rstrip("/"), token

    def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        request_ = urllib.request.Request(self.base + path, method=method,
                                          data=None if body is None else json.dumps(body).encode("utf-8"))
        request_.add_header("Content-Type", "application/json")
        request_.add_header("Authorization", "Bearer " + self.token)
        request_.add_header("User-Agent", user_agent("tkos-gate"))
        try:
            with urllib.request.urlopen(request_, timeout=60) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                return error.code, json.loads(raw or b"null")
            except ValueError:
                return error.code, raw.decode("utf-8", "replace")
        except (urllib.error.URLError, OSError) as error:
            fail(f"连不上 {self.base}（{error}）：网络好了再跑同一条命令，记下的请求会原样重发")


class Gate:
    def __init__(self, http: Any, *, api: str | None = None, state_path: Path = STATE,
                 ask: Callable[[str], str] = input, say: Callable[[str], None] = print, proxy: dict | None = None,
                 chat: str | None = None, reading: bool = False, request: str | None = None):
        """proxy 是代记模式的 {"principal_id": 本人主体 id, "record": 外部记录 id}；chat 是对话里确认时本人的原话；
        reading 是不在终端里、只读查看（list、show）；三者都没有就是本人模式。request 是这道门回应的那条「请求」事件
        （#208），记门时写进事件内容的引用。"""
        self.http, self.api, self.state_path, self.ask, self.say = http, api, state_path, ask, say
        self.proxy, self.chat, self.reading, self.request = proxy, chat, reading, request
        self.prefix = PROXY_PREFIX if proxy else CHAT_PREFIX if chat is not None else KEY_PREFIX
        self.me: str | None = None  # 凭证的主体，whoami 之后才知道
        try:
            self.state = json.loads(state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.state = {}
        except ValueError:
            fail(f"状态文件 {state_path} 坏了：把它改个名留着，再重跑")
        for key in ("pending", "pending_by", "receipts", "sent", "confirmed"):
            self.state.setdefault(key, {})

    # ---------------------------------------------------------- 读
    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_name(self.state_path.name + ".tmp")
        temporary.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.state_path)

    def refused(self, what: str, status: int, value: Any) -> None:
        error = value.get("error", {}) if isinstance(value, dict) else {}
        special = PROXY_HINTS if self.proxy else CHAT_HINTS if self.chat is not None or self.reading else {}
        hint = special.get(status) or HINTS.get(status, "服务端出错：稍后再跑同一条命令。" if status >= 500 else "")
        fail(f"{what}没通过：HTTP {status} {error.get('code', '')} {error.get('message', '')}".rstrip()
             + (f"\n{hint}" if hint else ""))

    def get(self, path: str) -> Any:
        status, value = self.http.call("GET", path)
        if status != 200:
            self.refused(f"读 {path} ", status, value)
        return value

    def whoami(self) -> dict:
        """本人模式与对话里确认：凭证必须是人的完整凭证，Agent 的、只读的都说明原因后停下。代记模式反过来：必须是
        Agent 的完整凭证，人的凭证在这里不收。只读查看只要凭证有效。"""
        status, who = self.http.call("GET", "/v1/whoami")
        if status != 200:
            self.refused("核对凭证", status, who)
        principal, credential = who.get("principal") or {}, who.get("credential") or {}
        name, self.me = principal.get("display_name"), principal.get("principal_id")
        if self.reading:
            self.say(f"凭证核对通过：{name}（只读查看）。")
            return who
        if self.chat is not None:
            if principal.get("principal_type") != "human":
                fail(f"这是 Agent「{name}」的凭证：--confirmed 用本人的凭证（一人一枚，ADR-0016）。用 Agent 自己凭证"
                     "代记的，改用 --for、--record")
            if credential.get("access_level") != "full":
                fail(f"这是「{name}」的只读凭证：要完整权限的本人凭证")
            self.say(f"凭证核对通过：你是 {name}。本人在对话里确认过：{self.chat}")
            return who
        if self.proxy is not None:
            if principal.get("principal_type") != "agent":
                fail(f"这是人「{name}」的凭证：代记用本人的 Agent 自己的凭证（TKOS_WORLD_AGENT_TOKEN 或 "
                     "~/.tkos-world/agent.token）；本人自己记，就去掉 --for、--record，在终端里运行")
            if credential.get("access_level") != "full":
                fail(f"这是 Agent「{name}」的只读凭证：代记要完整权限的 Agent 凭证")
            self.say(f"凭证核对通过：Agent「{name}」，代 {self.proxy['principal_id']} 记。")
            return who
        if principal.get("principal_type") != "human":
            fail(f"这是 Agent「{name}」的凭证：门只由人记，请粘贴你本人的凭证，不是 Agent 用的那一枚")
        if credential.get("access_level") != "full":
            fail(f"这是「{name}」的只读凭证：记门要完整权限的本人凭证")
        self.say(f"凭证核对通过：你是 {name}。")
        return who

    def view(self, object_id: str) -> dict:
        view = self.get(f"/v1/world/objects/{object_id}")
        version = (view.get("protocol") or {}).get("contract_version")
        if version != CONTRACT:
            fail(f"对象绑定的契约版本是 {version}：tkos-gate 只认 {CONTRACT}")
        return view

    def pinned_view(self, text: str, actions: dict[str, str]) -> tuple[dict, str]:
        """按 <对象 id>@<版本> 取对象：类型要在这条命令里，内容版本要和命令写的一致。"""
        object_id, version = pinned(text)
        view = self.view(object_id)
        business = view.get("business")
        if business is None or business["object_type"] not in actions:
            kind = TYPES.get((business or view).get("object_type"), (business or view).get("object_type"))
            fail(f"{kind}不用这条命令：它只管{'、'.join(TYPES[item] for item in actions)}")
        if business["version"] != version:
            fail(f"{business['type_display_name']}「{business['title']}」现在是第 {business['version']} 版，命令写的是"
                 f"第 {version} 版：内容在你看过之后变了，先用 show 看清楚，再用新的版本号重跑")
        return view, actions[business["object_type"]]

    def describe(self, view: dict) -> None:
        business, records = view["business"], view["records"]
        people = ((view.get("identity") or {}).get("responsible") or {}).get("principals") or []
        life = records.get("lifecycle")
        self.say(f"{business['type_display_name']}「{business['title']}」第 {business['version']} 版"
                 f"（{business['object_id']}）")
        self.say(f"  状态：{life['display_name'] if life else '—'}；责任人："
                 f"{'、'.join(person['display_name'] for person in people) or '—'}；正式内容："
                 f"{'有' if business['formal']['effective_revision_id'] else '还没有'}")
        if business.get("round"):
            self.say(f"  进行中的一轮：{business['round'].get('display_name', '')}")

    def content(self, business: dict) -> None:
        """逐块列出内容（组件全文），本人确认之前看清认的是什么。"""
        for key, value in business.get("attributes", {}).items():
            if value not in (None, [], ""):
                self.say(f"  {key}：{flat(value) if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}")
        for block in business["blocks"]:
            value = block.get("value") or {}
            if not value.get("components") and not value.get("text"):
                self.say(f"  【{block['display_name']}】空")
                continue
            self.say(f"  【{block['display_name']}】")
            if value.get("text"):
                self.say(f"    {flat(value['text'])}")
            for item in value.get("components") or []:
                self.say(f"    · {item['id']}（{item['type']}）：{flat(item['text'])}")

    def behalf(self, params: dict) -> dict:
        """对话里确认：门事件的内容里写上本人的原话（ADR-0016）。代记模式给参数加 on_behalf_of：外部确认时刻就是
        现在（截到整秒），不由调用者给（ADR-0015）。带了 --request 的，先把那条请求事件加进内容的引用（#208），
        之后按引用就能从请求查到这道门。"""
        if self.request is not None:
            content = params.get("content") or {}
            params = {**params, "content": {**content, "refs": [*content.get("refs", []), f"event:{self.request}"]}}
            self.say(f"回应的请求：event:{self.request}（门事件的内容引用它）。")
        if self.chat is not None:
            line = f"本人在对话里确认：{self.chat}"
            content = params.get("content") or {}
            text = (content.get("text") or "").strip()
            return {**params, "content": {**content, "text": f"{text}\n{line}" if text else line}}
        if self.proxy is None:
            return params
        moment = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        self.say(f"本人在这里确认过：{self.proxy['record']}；外部确认时刻记作 {moment}。")
        return {**params, "on_behalf_of": {"principal_id": self.proxy["principal_id"],
                                           "external_record_id": self.proxy["record"], "external_confirmed_at": moment}}

    def whose(self) -> str:
        if self.proxy is not None:
            return f"代 {self.proxy['principal_id']} 记（记录者是这个 Agent，本人可以撤回）"
        if self.chat is not None:
            return "记在你名下（你在对话里确认过，由 Agent 运行）"
        return "记在你名下"

    def body(self, action: str, target: dict | None, params: dict, key: str) -> dict:
        return request(action, target, params, key, proxy=self.proxy is not None, chat=self.chat is not None)

    def show_rows(self, business: dict, patch: dict) -> None:
        for where, now, then in rows(business, patch):
            self.say(f"  · {where}\n      当前：{now}\n      候选：{then}")

    def snapshot_candidate(self, object_id: str) -> tuple[dict | None, str | None]:
        """最新快照里的候选与它材料块的引用；没有快照或没有候选给 (None, None)。"""
        shot = self.get(f"/v1/world/objects/{object_id}/state")["snapshot"]
        materials = next((block for block in (shot or {}).get("blocks", []) if block["id"] == MATERIALS), None)
        candidate = parse_candidate(((materials or {}).get("value") or {}).get("text"))
        if candidate is None:
            return None, None
        return candidate, f"{shot['ref']}#{MATERIALS}"

    def snapshot_head(self, view: dict) -> dict:
        """状态快照的读回不带对象版本：从列对象的对象头里找它（按快照的周期筛，翻页找到为止）。"""
        query = {"type": "StateSnapshot", "limit": "100", **({"period": view["period"]} if view.get("period") else {})}
        cursor = None
        while True:
            page = self.get("/v1/world/objects?" + urllib.parse.urlencode({**query, **({"cursor": cursor} if cursor else {})}))
            found = next((item for item in page["items"] if item["object_id"] == view["object_id"]), None)
            if found is not None:
                return found
            cursor = page.get("next_cursor")
            if not cursor:
                fail(f"列对象里找不到快照 {view['object_id']}")

    # ---------------------------------------------------------- 写
    def submit(self, body: dict) -> dict:
        """拿回原回执，或原样重发上次中断的请求，或 prepare、本人输入 y 后提交。

        上次中断的请求按「同一动作、同一对象」找（委托按幂等键）：门要是其实已经记上，对象版本已经变了，同一条命令
        现算出来的是新键，只有原样重发记下的那一条，服务端才认出是同一个请求、交回原回执。

        都只认这枚凭证的主体自己记下的：回执看它的记录者（actor_id），中断的请求看 pending_by。服务端的回执按主体与
        键查，换了人用同样的键是这个人的新请求——拿前一个人的回执，会把没记的说成已记；重发前一个人的请求，会不问 y 就
        记在这个人名下。升级前记下、不知是谁的中断请求不再重发。"""
        key = body["idempotency_key"]
        done = self.state["receipts"].get(key)
        if done is not None and done.get("actor_id") == self.me:
            self.say("这一条已经提交过，不再重复记。")
            return done
        for old_key, pending in list(self.state["pending"].items()):
            if self.state["pending_by"].get(old_key) != self.me or not same_request(pending, body):
                continue
            status, receipt = self.http.call("POST", "/v1/actions", pending)
            if committed(status, receipt):
                self.say("上次中断的那一条已经记上了。")
                return self.record(old_key, receipt, pending)
            if status >= 500:
                fail(f"重发上次中断的请求：服务端 {status}，稍后再跑同一条命令（记下的请求留着）")
            self.say(f"上次中断的请求没有记上（HTTP {status}），重新预检。")
            del self.state["pending"][old_key]
            self.state["pending_by"].pop(old_key, None)
            self.save()
        status, prepared = self.http.call("POST", "/v1/actions/prepare", body)
        if status != 200:
            self.refused("服务端预检", status, prepared)
        body = {**body, "expected_versions": prepared.get("expected_versions", [])}
        self.say("服务端预检通过，还没有写。")
        if self.proxy is not None:
            self.say("代记：本人已在对话里确认，不再询问。")
        elif self.chat is not None:
            self.say("本人已在对话里确认，不再询问。")
        elif self.ask(PROMPT_YES).strip().lower() != "y":
            raise Declined("已停止，什么都没写。")
        self.state["pending"][key], self.state["pending_by"][key] = body, self.me
        self.save()
        status, receipt = self.http.call("POST", "/v1/actions", body)
        if not committed(status, receipt):
            self.refused("提交", status, receipt)
        return self.record(key, receipt, body)

    def record(self, key: str, receipt: dict, body: dict) -> dict:
        """记下回执与实际提交的请求体（不含凭证）；对话里确认的，另记本人的原话（建对象、指派的参数里放不下它）。"""
        self.state["receipts"][key], self.state["sent"][key] = receipt, body
        if self.chat is not None:
            self.state["confirmed"][key] = self.chat
        self.state["pending"].pop(key, None)
        self.state["pending_by"].pop(key, None)
        self.save()
        return receipt

    def report(self, receipt: dict, object_id: str | None = None) -> None:
        self.say(f"已记上：事件 {receipt['result']['event_id']}，回执 {receipt['receipt_id']}")
        if object_id is not None:
            try:
                life = (self.get(f"/v1/world/objects/{object_id}").get("records") or {}).get("lifecycle")
            except GateError as exc:  # 已经记上了：读回失败只提示，不算这条命令失败
                self.say(f"  已记上，但读回现在的状态失败：{exc}")
                return
            if life:
                self.say(f"  现在的状态：{life['display_name']}")

    # ---------------------------------------------------------- 命令
    def list_gates(self) -> dict:
        status, value = self.http.call("GET", "/v1/world/gates/pending")
        if status == 404 and not (isinstance(value, dict) and value.get("error")):
            fail("服务端还没有「等我记的门」这个读接口（要 v0.8.0 及以后）：先用 show 看单个对象")
        if status != 200:
            self.refused("读等我记的门", status, value)
        for title, items in (("等你记的门", value["gates"]), ("另外能记、不改状态的", value["optional"])):
            self.say(f"{title}：{len(items)} 道")
            for item in items:
                obj, gate = item["object"], item["gate"]
                kind = obj.get("type_display_name") or TYPES.get(obj["object_type"], obj["object_type"])
                self.say(f"· {kind}「{obj['title']}」第 {obj['version']} 版（{obj['object_id']}）：{gate['display_name']}")
                for outcome in item["outcomes"]:
                    label = f"（{OUTCOMES.get(outcome['outcome'], outcome['outcome'])}）" if outcome["outcome"] else ""
                    if outcome["recordable"]:
                        line = command_for(gate["action"], obj["object_id"], obj["version"], outcome["outcome"], self.api)
                        self.say(f"    能记{label}：" + (line or "tkos-gate 还没有这道门的命令"))
                        continue
                    for blocked in outcome["blocked_by"]:
                        waits = "；".join(f"等「{wait['object']['title']}」的{wait['gate']['display_name']}"
                                         for wait in blocked["waiting_on"] if wait.get("gate"))
                        self.say(f"    被拦{label}：{blocked['description']}" + (f"（{waits}）" if waits else ""))
        return value

    def show(self, object_id: str) -> None:
        view = self.get(f"/v1/world/objects/{object_id}")
        if "business" not in view:  # 状态快照：读回是快照视图
            self.say(f"状态快照「{view['title']}」第 {view['version']} 版（{view['object_id']}）："
                     f"{(view.get('payload_type') or {}).get('display_name', '')}，周期 {view.get('period') or '—'}")
            for block in view.get("blocks", []):
                if (block.get("value") or {}).get("text"):
                    self.say(f"  【{block['display_name']}】{short(block['value']['text'], 300)}")
            return
        self.describe(view)
        business = view["business"]
        self.content(business)
        if business.get("round") and business["round"].get("candidate"):
            self.say("这一轮留存的候选（确认接受时写回）：")
            self.show_rows(business, business["round"]["candidate"])
        if business["object_type"] in COMMIT:
            candidate, ref = self.snapshot_candidate(object_id)
            if candidate is None:
                self.say("最新快照里没有候选。")
            elif candidate["object_id"] != object_id:
                self.say(f"最新快照里的候选（{ref}）针对的是 {candidate['object_id']}，不是这个对象。")
            else:
                stale = "" if candidate["version"] == business["version"] else f"，已过期：对象现在是第 {business['version']} 版"
                self.say(f"最新快照的候选（{ref}）针对第 {candidate['version']} 版{stale}：")
                self.show_rows(business, candidate["patch"])

    def commit(self, text: str, *, from_snapshot: bool = False, candidate_file: Path | None = None,
               note: str | None = None) -> dict:
        view, action = self.pinned_view(text, COMMIT)
        business = view["business"]
        object_id = business["object_id"]
        self.describe(view)
        params: dict[str, Any] = {}
        refs: list[str] = []
        if from_snapshot or candidate_file is not None:
            candidate, ref = self.snapshot_candidate(object_id)
            if candidate is not None and candidate["object_id"] != object_id:
                if from_snapshot:
                    fail(f"最新快照里的候选针对的是 {candidate['object_id']}，不是这个对象")
                candidate, ref = None, None
            if from_snapshot:
                if candidate is None:
                    fail("最新快照里没有候选：用 --candidate-file 给补丁，或者不带候选直接承诺")
                if candidate["version"] != business["version"]:
                    fail(f"候选针对第 {candidate['version']} 版，对象现在是第 {business['version']} 版：候选已过期，"
                         "让 Agent 按当前版本重新起草")
                patch, source = candidate["patch"], f"快照 {ref} 的候选"
            else:
                patch = read_candidate(candidate_file)
                source = f"文件 {candidate_file.name}" + (f"（据快照 {ref} 的候选修改）" if candidate else "")
            params["payload"] = patch
            refs = [ref] if ref else []
            self.say(f"承诺时带的候选（来自{source}）：")
            self.show_rows(business, patch)
            note = note or f"带候选承诺，候选来自{source}"
        else:
            self.say("不带候选：承诺的就是下面这一版内容。")
            self.content(business)
        if note or refs:
            params["content"] = {"text": note or "", **({"refs": refs} if refs else {})}
        params = self.behalf(params)
        target = target_of(business)
        self.say(f"将要记：{NAMES[action]}，{self.whose()}。")
        receipt = self.submit(self.body(action, target, params, gate_key(action, target, params, self.prefix)))
        self.report(receipt, object_id)
        return receipt

    def confirm(self, text: str, *, outcome: str, note: str | None = None) -> dict:
        if outcome == "returned" and not (note or "").strip():
            fail(RETURN_NEEDS_REASON)
        view, action = self.pinned_view(text, CONFIRM)
        business = view["business"]
        self.describe(view)
        if business.get("round") and business["round"].get("candidate"):
            self.say("这一轮留存的候选（接受即写回为新修订，退回则这一轮作废）：")
            self.show_rows(business, business["round"]["candidate"])
        else:
            self.content(business)
        params: dict[str, Any] = self.behalf({"outcome": outcome, **({"content": {"text": note}} if note else {})})
        target = target_of(business)
        self.say(f"将要记：{NAMES[action]}（{OUTCOMES[outcome]}），{self.whose()}。")
        receipt = self.submit(self.body(action, target, params, gate_key(action, target, params, self.prefix)))
        self.report(receipt, business["object_id"])
        return receipt

    def confirm_review(self, text: str, *, note: str | None = None) -> dict:
        snapshot_id, version = pinned(text)
        view = self.view(snapshot_id)
        if "business" in view or view.get("object_type") != "StateSnapshot":
            fail("复盘确认的对象是状态快照（公司复盘或周期目标的期末复盘）")
        if view["version"] != version:
            fail(f"快照「{view['title']}」现在是第 {view['version']} 版，命令写的是第 {version} 版")
        self.show(snapshot_id)
        head = self.snapshot_head(view)
        target = {"object_id": snapshot_id, "revision_id": view["revision_id"], "expected_version": head["object_version"]}
        params: dict[str, Any] = self.behalf({"content": {"text": note}} if note else {})
        self.say(f"将要记：复盘确认，{self.whose()}。")
        receipt = self.submit(self.body("world_confirm_review", target, params,
                                        gate_key("world_confirm_review", target, params, self.prefix)))
        self.report(receipt)
        return receipt

    def delegate(self, *, to: str, families: list[str], domains: list[str], until: str) -> dict:
        params = {"delegate_principal_id": to, "families": families, "domain_ids": domains, "valid_until": until}
        self.say(f"将要登记委托：受托方 {to}；族 {'、'.join(families)}；分区 {len(domains)} 个"
                 f"（{'、'.join(domains)}）；到 {until}。记在你名下，撤销用 revoke-delegation。")
        receipt = self.submit(self.body("world_grant_delegation", None, params, f"{self.prefix}delegate:{digest(params)}"))
        self.report(receipt)
        return receipt

    def revoke(self, text: str) -> dict:
        event = event_id(text)
        params = {"delegation_event_id": event}
        self.say(f"将要撤销委托：登记事件 {event}。撤销即时生效。")
        receipt = self.submit(self.body("world_revoke_delegation", None, params, f"{self.prefix}revoke:{event}"))
        self.report(receipt)
        return receipt

    def create(self, object_type: str, domain: str, payload_file: Path) -> dict:
        """建对象（ADR-0016）：载荷照服务端的写法（title、关系、blocks），本人看过列出的内容再确认。"""
        try:
            payload = json.loads(payload_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            fail(f"读不了载荷文件 {payload_file}：{exc}")
        if not isinstance(payload, dict) or not str(payload.get("title") or "").strip():
            fail("载荷必须是 JSON 对象，至少要有 title")
        kind = TYPES.get(object_type, object_type)
        self.say(f"{kind}「{flat(payload['title'])}」，放在分区 {domain}：")
        for key, value in payload.items():
            if key not in ("title", "blocks"):
                self.say(f"  {key}：{value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}")
        for block, value in (payload.get("blocks") or {}).items():
            value = value or {}
            self.say(f"  【{block}】" + (f"{flat(value['text'])}" if value.get("text") else ""))
            for item in value.get("components") or []:
                self.say(f"    · {item.get('id')}（{item.get('type')}）：{flat(item.get('text') or '')}")
        params = {"domain_id": domain, "object_type": object_type, "payload": payload}
        self.say(f"将要记：建{kind}，{self.whose()}。")
        receipt = self.submit(self.body("world_create_object", None, params,
                                        f"{self.prefix}create:{digest([object_type, domain, payload])}"))
        self.report(receipt)
        created = (receipt.get("result") or {}).get("object_id")
        if created:
            self.say(f"  新对象：{created}（用 show 看它现在的样子）")
        return receipt

    def assign(self, text: str, *, to: str) -> dict:
        """指派责任人（ADR-0016）：谁能指派由服务端按角色判，例如 Mission 的 Owner 只有所属周期目标的 DRI 能指派。"""
        view, action = self.pinned_view(text, ASSIGN)
        business = view["business"]
        self.describe(view)
        params = {"principal_id": to}
        target = target_of(business)
        self.say(f"将要记：指派 {to} 为「{business['title']}」的责任人，{self.whose()}。")
        receipt = self.submit(self.body(action, target, params, gate_key(action, target, params, self.prefix)))
        self.report(receipt, business["object_id"])
        return receipt

    def record_on(self, command: str, text: str, params: dict[str, Any], *, details: list[str] = ()) -> dict:
        """第三批的一道（#217）：按 <对象 id>@<版本> 取对象，列出现在的内容（进行中的一轮带着候选的，列候选），本人
        确认后提交。参数由命令给；对话里确认的原话经 behalf 写进事件内容。"""
        view, action = self.pinned_view(text, ON[command])
        business = view["business"]
        self.describe(view)
        if business.get("round") and business["round"].get("candidate"):
            self.say("这一轮留存的候选：")
            self.show_rows(business, business["round"]["candidate"])
        else:
            self.content(business)
        for line in details:
            self.say(line)
        params = self.behalf(params)
        target = target_of(business)
        self.say(f"将要记：{NAMES[action]}，{self.whose()}。")
        receipt = self.submit(self.body(action, target, params, gate_key(action, target, params, self.prefix)))
        self.report(receipt, business["object_id"])
        return receipt

    def confirm_checkpoint(self, text: str, *, checkpoint: str, explanation: dict[str, str],
                           note: str | None = None) -> dict:
        """确认治理点变更：治理点是 Task 计划里的组件，另带四项说明；本人看过列出的说明再确认。"""
        labels = {"purpose": "原始目的", "evidence": "实际证据", "residual_risk": "剩余风险", "fallback": "替代或恢复措施"}
        lines = [f"治理点：{checkpoint}", *(f"  {labels[key]}：{flat(value)}" for key, value in explanation.items())]
        return self.record_on("confirm-checkpoint", text, {"checkpoint_ref": checkpoint, "explanation": explanation,
                                                          **event_content(note)}, details=lines)

    def open_round(self, text: str, *, to: list[str], candidate_file: Path | None = None) -> dict:
        """指定 Strategy 本轮责任人（开一轮），可带候选。它是记录事件、不带事件内容，所以对话里确认的原话只记在本机
        状态里（同建对象、指派）。"""
        view, action = self.pinned_view(text, ON["open-round"])
        business = view["business"]
        self.describe(view)
        params: dict[str, Any] = {"principal_ids": to}
        if candidate_file is not None:
            params["payload"] = read_candidate(candidate_file)
            self.say(f"本轮带的候选（来自文件 {candidate_file.name}）：")
            self.show_rows(business, params["payload"])
        else:
            self.content(business)
        target = target_of(business)
        self.say(f"将要记：{NAMES[action]}（{'、'.join(to)}），{self.whose()}。")
        receipt = self.submit(self.body(action, target, params, gate_key(action, target, params, self.prefix)))
        self.report(receipt, business["object_id"])
        return receipt


# ------------------------------------------------------------------ 入口
def proxy_options(command: argparse.ArgumentParser) -> None:
    command.add_argument("--for", dest="for_person", metavar="<本人主体 id>",
                         help="代记模式：本人已在对话里确认，由本人的 Agent 按委托代记（ADR-0015）")
    command.add_argument("--record", metavar="<外部记录 id>",
                         help="代记模式必填：本人在哪里确认的，例如 claude-code:<会话或日期时间>:<对象 id>@<版本>")


def request_option(command: argparse.ArgumentParser) -> None:
    command.add_argument("--request", metavar="<请求事件 id>",
                         help="这道门回应的那条「请求」外部事件（#208）：写进门事件内容的引用，之后按引用能从请求查到它")


def chat_option(command: argparse.ArgumentParser) -> None:
    command.add_argument("--confirmed", metavar="<本人的原话>",
                         help="本人已在这一轮对话里明说确认：由 Agent 用存好的本人凭证运行，不要终端、不问 y（ADR-0016）")


def stored_token() -> str:
    """一人一枚人凭证（ADR-0016）：依次取 TKOS_WORLD_TOKEN、TKOS_WORLD_AGENT_TOKEN、~/.tkos-world/agent.token
    （同 tkos-world update）；不打印。"""
    for name in ("TKOS_WORLD_TOKEN", "TKOS_WORLD_AGENT_TOKEN"):
        token = os.environ.get(name, "").strip()
        if token:
            return token
    try:
        token = AGENT_TOKEN.read_text(encoding="utf-8").strip()
    except OSError:
        token = ""
    if not token:
        fail("找不到存好的凭证：设环境变量 TKOS_WORLD_TOKEN，或者放在 ~/.tkos-world/agent.token（ADR-0016）")
    return token


def agent_token() -> str:
    """代记用本人的 Agent 自己的凭证：先取 TKOS_WORLD_AGENT_TOKEN，没有就读 ~/.tkos-world/agent.token；不打印。"""
    token = os.environ.get("TKOS_WORLD_AGENT_TOKEN", "").strip()
    if not token:
        try:
            token = AGENT_TOKEN.read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
    if not token:
        fail("找不到 Agent 的凭证：代记用环境变量 TKOS_WORLD_AGENT_TOKEN，或 ~/.tkos-world/agent.token")
    return token


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="tkos-gate", description="要本人授权的写入：本人在终端里粘贴凭证、按 y"
                                   "（ADR-0014）；本人在对话里确认后，由 Agent 加 --confirmed 用存好的本人凭证运行"
                                   "（ADR-0016）；或由用自己凭证的 Agent 加 --for、--record 按委托代记（ADR-0015）")
    root.add_argument("--api", help="服务地址，不给就取环境变量 TKOS_WORLD_API_URL")
    sub = root.add_subparsers(dest="command", required=True, metavar="<命令>")
    sub.add_parser("list", help="等我记的门")
    sub.add_parser("show", help="看对象：当前内容、进行中的一轮、最新快照里的候选").add_argument("object_id")
    commit = sub.add_parser("commit", help="承诺周期目标或 Mission")
    commit.add_argument("pinned", metavar="<对象 id>@<版本>")
    source = commit.add_mutually_exclusive_group()
    source.add_argument("--from-snapshot", action="store_true", help="带最新快照里 Agent 起草的候选")
    source.add_argument("--candidate-file", type=Path, help="带文件里的候选（合并补丁 JSON）")
    commit.add_argument("--note", help="写进承诺事件的说明")
    confirm = sub.add_parser("confirm", help="确认周期目标、Mission、长期目标或 Strategy：接受或退回")
    confirm.add_argument("pinned", metavar="<对象 id>@<版本>")
    outcome = confirm.add_mutually_exclusive_group(required=True)
    outcome.add_argument("--accept", dest="outcome", action="store_const", const="accepted")
    outcome.add_argument("--return", dest="outcome", action="store_const", const="returned")
    confirm.add_argument("--note", help="退回的理由（退回必填），或接受时的说明")
    review = sub.add_parser("confirm-review", help="复盘确认（状态快照）")
    review.add_argument("pinned", metavar="<快照 id>@<版本>")
    review.add_argument("--note", help="写进复盘确认事件的说明")
    for command in (commit, confirm, review):
        proxy_options(command)
    create = sub.add_parser("create", help="建对象，例如照飞书的卡建 Mission")
    create.add_argument("object_type", metavar="<类型>", help="例如 Mission、Task")
    create.add_argument("--domain", required=True, help="分区 id")
    create.add_argument("--payload", required=True, type=Path, help="载荷文件：JSON，title、关系与 blocks")
    assign = sub.add_parser("assign", help="指派责任人，例如 Mission 的 Owner")
    assign.add_argument("pinned", metavar="<对象 id>@<版本>")
    assign.add_argument("--to", required=True, help="被指派的主体 id")
    grant = sub.add_parser("delegate", help="登记委托：服务主体按委托代你记")
    grant.add_argument("--to", required=True, help="受托的服务主体 id")
    grant.add_argument("--families", required=True, help=f"动作族，逗号分隔：{','.join(FAMILIES)}")
    grant.add_argument("--domains", required=True, help="分区 id，逗号分隔")
    grant.add_argument("--until", required=True, help="到期时刻，带时区，例如 2026-12-28T23:59:59+08:00")
    revoke = sub.add_parser("revoke-delegation", help="撤销委托")
    revoke.add_argument("event_id", metavar="<登记事件 id>")
    rounds = sub.add_parser("open-round", help="指定 Strategy 本轮责任人（开一轮），可带候选；CEO 记")
    rounds.add_argument("pinned", metavar="<Strategy id>@<版本>")
    rounds.add_argument("--to", required=True, help="本轮责任人的主体 id，逗号分隔")
    rounds.add_argument("--candidate-file", type=Path, help="本轮的候选（合并补丁 JSON，只含正式块与正式属性）")
    agree = sub.add_parser("agree", help="记 Agreement：Strategy 本轮被指定的人")
    agree.add_argument("pinned", metavar="<Strategy id>@<版本>")
    agree.add_argument("--note", help="写进 Agreement 的判断")
    core = sub.add_parser("mark-core", help="标记核心战役（关注）：CEO 记")
    core.add_argument("pinned", metavar="<Mission id>@<版本>")
    core.add_argument("--note", help="关注的理由")
    plan = sub.add_parser("confirm-plan", help="确认 Task 计划：Task DRI 本人")
    plan.add_argument("pinned", metavar="<Task id>@<版本>")
    plan.add_argument("--note", help="写进确认事件的说明")
    change = sub.add_parser("confirm-change", help="确认 Task 改动：Mission DRI 本人")
    change.add_argument("pinned", metavar="<Task id>@<版本>")
    change.add_argument("--note", help="写进确认事件的说明")
    point = sub.add_parser("confirm-checkpoint", help="确认治理点变更：删掉治理点或改它的判断人之前记")
    point.add_argument("pinned", metavar="<Task id>@<版本>")
    point.add_argument("--checkpoint", required=True, help="治理点组件的引用：<Task id>@<版本>#<块>/<组件 id>")
    point.add_argument("--purpose", required=True, help="原始目的")
    point.add_argument("--evidence", required=True, help="实际证据")
    point.add_argument("--risk", required=True, help="剩余风险")
    point.add_argument("--fallback", required=True, help="替代或恢复措施")
    point.add_argument("--note", help="写进确认事件的说明")
    complete = sub.add_parser("complete", help="确认完成（Mission、Task）：至少引用一项证据")
    reopen = sub.add_parser("reopen", help="重开：引用证据或问题组件，写理由")
    for command in (complete, reopen):
        command.add_argument("pinned", metavar="<对象 id>@<版本>")
        command.add_argument("--cite", action="append", default=[], metavar="<引用>",
                             help="证据或问题组件的引用：事件 id，或 <对象 id>@<版本>[#块[/组件]]；可写多次")
        command.add_argument("--link", action="append", default=[], metavar="<链接>",
                             help="材料链接（http:// 或 https://）；可写多次")
    complete.add_argument("--note", help="写进确认完成事件的说明")
    reopen.add_argument("--note", help="重开的理由（必填）")
    cancel = sub.add_parser("cancel", help="取消：写理由")
    cancel.add_argument("pinned", metavar="<对象 id>@<版本>")
    cancel.add_argument("--note", help="取消的理由（必填）")
    for command in (commit, confirm, review, create, assign, grant, revoke, rounds, agree, core, plan, change, point,
                    complete, reopen, cancel):
        chat_option(command)
    for command in (commit, confirm, review, agree, core, plan, change, point, complete, reopen, cancel):
        request_option(command)  # 事件带内容的这几道；开一轮、建对象、指派、委托的参数里放不下引用
    return root


def checked(args: argparse.Namespace) -> None:
    """不要凭证就能核的参数先核，免得粘贴之后才发现写错。"""
    if getattr(args, "request", None) is not None:
        args.request = event_id(args.request)
    if getattr(args, "confirmed", None) is not None:
        args.confirmed = " ".join(args.confirmed.split())
        if not args.confirmed:
            fail("--confirmed 要写本人在这一轮里说的原话，不能空着")
        if len(args.confirmed) > CONFIRMED_LIMIT:
            fail(f"--confirmed 不能超过 {CONFIRMED_LIMIT} 个字符")
        if getattr(args, "for_person", None) is not None or getattr(args, "record", None) is not None:
            fail("--confirmed（本人的凭证）和 --for、--record（Agent 自己的凭证代记）只能用一种")
    if args.command == "create":
        if not args.object_type.strip():
            fail("要写建什么类型的对象，例如 Mission")
        if re.fullmatch(UUID, args.domain.strip().lower()) is None:
            fail(f"「{args.domain}」不是分区 id")
        args.domain = args.domain.strip().lower()
    elif args.command == "assign":
        pinned(args.pinned)
        if re.fullmatch(UUID, args.to.strip().lower()) is None:
            fail(f"被指派的「{args.to}」不是主体 id")
        args.to = args.to.strip().lower()
    elif args.command in ("commit", "confirm", "confirm-review"):
        pinned(args.pinned)
        if args.command == "confirm" and args.outcome == "returned" and not (args.note or "").strip():
            fail(RETURN_NEEDS_REASON)
        if args.for_person is not None or args.record is not None:
            if args.for_person is None or not (args.record or "").strip():
                fail("代记要同时写 --for <本人主体 id> 和 --record <本人在哪里确认的>")
            if re.fullmatch(UUID, args.for_person.strip().lower()) is None:
                fail(f"「{args.for_person}」不是主体 id")
            args.for_person = args.for_person.strip().lower()
            args.record = " ".join(args.record.split())
            if len(args.record) > RECORD_LIMIT:
                fail(f"--record 不能超过 {RECORD_LIMIT} 个字符")
    elif args.command in ON:
        pinned(args.pinned)
        if args.command in NEEDS_REASON and not (args.note or "").strip():
            fail(NEEDS_REASON[args.command])
        if args.command == "open-round":
            args.to = [item.lower() for item in listed(args.to, "本轮责任人")]
            bad = [item for item in args.to if re.fullmatch(UUID, item) is None]
            if bad:
                fail(f"不是主体 id：{'、'.join(bad)}")
        elif args.command == "confirm-checkpoint":
            args.checkpoint = args.checkpoint.strip()
            if CHECKPOINT.match(args.checkpoint) is None:
                fail(f"「{args.checkpoint}」不是治理点组件的引用：写成 <Task id>@<版本>#<块>/<组件 id>")
            if not all(text.strip() for text in (args.purpose, args.evidence, args.risk, args.fallback)):
                fail("四项说明（--purpose、--evidence、--risk、--fallback）都要写，不能空着")
        elif args.command in ("complete", "reopen"):
            args.cite = [cited(item) for item in args.cite]
            args.link = [item.strip() for item in args.link]
            bad = [item for item in args.link if LINK.match(item) is None or len(item) > LINK_LIMIT]
            if bad:
                fail(f"不是链接（要 http:// 或 https:// 开头，不超过 {LINK_LIMIT} 个字符）：{'、'.join(bad)}")
            if not args.cite and not args.link:
                fail("至少写一项证据：--cite <引用> 或 --link <链接>" + ("" if args.command == "complete" else
                                                                   "（重开也可以引用问题组件）"))
    elif args.command == "show":
        if re.fullmatch(UUID, args.object_id.strip().lower()) is None:
            fail(f"「{args.object_id}」不是对象 id")
        args.object_id = args.object_id.strip().lower()
    elif args.command == "revoke-delegation":
        event_id(args.event_id)
    elif args.command == "delegate":
        if re.fullmatch(UUID, args.to.strip().lower()) is None:
            fail(f"受托方「{args.to}」不是主体 id")
        args.families = listed(args.families, "族")
        unknown = [item for item in args.families if item not in FAMILIES]
        if unknown:
            fail(f"不认识的族：{'、'.join(unknown)}（可选：{'、'.join(FAMILIES)}）")
        args.domains = [item.lower() for item in listed(args.domains, "分区")]
        bad = [item for item in args.domains if re.fullmatch(UUID, item) is None]
        if bad:
            fail(f"不是分区 id：{'、'.join(bad)}")
        try:
            moment = datetime.fromisoformat(args.until)
        except ValueError:
            fail(f"到期时刻「{args.until}」写法不对：例如 2026-12-28T23:59:59+08:00")
        if moment.tzinfo is None:
            fail("到期时刻要带时区，例如 +08:00")


def main(argv: list[str] | None = None, *, stdin: Any = None, http: Callable[[str, str], Any] = Http,
         secret: Callable[[str], str] = getpass.getpass, ask: Callable[[str], str] = input,
         say: Callable[[str], None] = print, state_path: Path = STATE) -> int:
    args = parser().parse_args(argv)
    stdin = sys.stdin if stdin is None else stdin
    proxy = getattr(args, "for_person", None) is not None or getattr(args, "record", None) is not None
    chat = getattr(args, "confirmed", None) is not None
    reading = args.command in ("list", "show")
    try:
        # 本人模式第一步：不是终端就拒绝（ADR-0014）。Windows 上 getpass 直接读控制台，不看标准输入，所以这一步在读
        # 凭证之前。对话里确认（ADR-0016）与代记（ADR-0015）由 Agent 运行，不要终端；只读查看不在终端里时用存好的凭证。
        terminal = stdin.isatty()
        if not (proxy or chat or terminal or reading):
            fail(NOT_ON_A_TERMINAL)
        base = (args.api or os.environ.get("TKOS_WORLD_API_URL", "")).strip()
        if not base:
            fail("不知道服务地址：加 --api <地址>，或者设好环境变量 TKOS_WORLD_API_URL")
        checked(args)
        request = getattr(args, "request", None)
        if proxy:
            gate = Gate(http(base, agent_token()), api=args.api, state_path=state_path, ask=ask, say=say,
                        proxy={"principal_id": args.for_person, "record": args.record}, request=request)
        elif chat:
            gate = Gate(http(base, stored_token()), api=args.api, state_path=state_path, ask=ask, say=say,
                        chat=args.confirmed, request=request)
        elif not terminal:
            gate = Gate(http(base, stored_token()), api=args.api, state_path=state_path, ask=ask, say=say,
                        reading=True, request=request)
        else:
            token = secret(PROMPT_TOKEN).strip()
            if not token:
                fail("没有粘贴凭证，已停止，什么都没写。")
            gate = Gate(http(base, token), api=args.api, state_path=state_path, ask=ask, say=say, request=request)
        gate.whoami()
        if args.command == "list":
            gate.list_gates()
        elif args.command == "show":
            gate.show(args.object_id)
        elif args.command == "commit":
            gate.commit(args.pinned, from_snapshot=args.from_snapshot, candidate_file=args.candidate_file,
                        note=args.note)
        elif args.command == "confirm":
            gate.confirm(args.pinned, outcome=args.outcome, note=args.note)
        elif args.command == "confirm-review":
            gate.confirm_review(args.pinned, note=args.note)
        elif args.command == "create":
            gate.create(args.object_type.strip(), args.domain, args.payload)
        elif args.command == "assign":
            gate.assign(args.pinned, to=args.to)
        elif args.command == "delegate":
            gate.delegate(to=args.to.strip().lower(), families=args.families, domains=args.domains, until=args.until)
        elif args.command == "open-round":
            gate.open_round(args.pinned, to=args.to, candidate_file=args.candidate_file)
        elif args.command == "confirm-checkpoint":
            gate.confirm_checkpoint(args.pinned, checkpoint=args.checkpoint, note=args.note, explanation={
                "purpose": args.purpose.strip(), "evidence": args.evidence.strip(), "residual_risk": args.risk.strip(),
                "fallback": args.fallback.strip()})
        elif args.command in ("complete", "reopen"):
            gate.record_on(args.command, args.pinned, event_content(args.note, args.cite, args.link))
        elif args.command in ON:
            gate.record_on(args.command, args.pinned, event_content(args.note))
        else:
            gate.revoke(args.event_id)
    except Declined as exc:
        say(str(exc))
        return 0
    except GateError as exc:
        print(f"停下了：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
