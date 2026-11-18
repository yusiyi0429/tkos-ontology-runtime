"""tkos-world-mcp：Agent 经 stdio 的 MCP 读写业务世界（票 #26、#57，ADR-0004）。

薄壳：持一个 Agent 身份的凭证，把工具调用转发到现有 HTTP 面；不连数据库、不判权、不做事务。
工具即所选契约版本的 Agent 面（Face），TKOS_WORLD_CONTRACT_VERSION 选版本，默认 auto（同远程 MCP；0.1 的写入已退役，
#245，显式选 0.1 时读照旧、写由 HTTP 面拒绝），取值不认识时
启动即退出（退出码 2）。0.1 是四读（取对象、取上下文、取事件、取状态）加三写（world_revise_object、
world_refresh_state、world_record_event）；0.2 另加开始与交付两写，见 tools_v02；0.3 的工具与 0.2 相同，说明按 0.3，
见 tools_v03。取值 auto 跟随 scope：启动时列一个对象，按它绑定的契约版本（0.2 或 0.3）选面，认不出就退出（见 follow）。
名称与参数和 HTTP 面一一对应；门动作、指派、建关系与建对象不暴露（契约第 9 节），面外的工具在发请求之前就拒绝。
这里只校验工具参数的形状（未知参数、缺少的定位字段），写入内容与三项声明由 HTTP 面校验，
HTTP 的拒绝原样返回。schema 类型里没有 string 的参数传成了 JSON 字符串的（新版 Codex 会这样传），校验之前先解析
回来（规则见 _coerced），schema 不变，今天能用的写法照旧。
写入先 prepare 再 commit，同一条命令、同一个幂等键；不替调用方补目标、不重试。
取上下文成功时只把上下文包 id、渲染后的 Markdown、六问覆盖与预算裁剪摘要交给调用方（实验报告建议 1）；
分层 JSON、检索计划与钉定信息留在 HTTP 面与上下文包表里。其余返回原样交出。

每次工具调用在运行日志（JSONL，每个进程一个文件）里记一行：时间、会话、序号、工具、参数、HTTP 状态
与错误码、返回里的引用与事件 id、交给调用方的字符数；读工具另记带着内容回来的引用与事件 id（read_refs、
read_event_ids，只以引用形式出现的不算）；写入另记幂等键，取上下文另记上下文包 id 与渲染后 Markdown 的
字符数，且引用与读到的内容按 HTTP 面返回的上下文包本身算：交出去的 Markdown 就是这个包渲染的，检索计划里
裁掉的条目与主干上钉定的旧版本不计入。引用按所选版本的业务形式识别：0.1 是对象与块，0.2、0.3 另有组件与事件两种。
参数记的是解析回来之后的；另记 coerced（这次从 JSON 字符串解析回来的参数路径）与 client（握手时客户端报的名字与
版本，没报为 null）。INVALID_ARGUMENTS 的报错也带 client，第一次调用时在 stderr 打一行客户端：客户端换了版本、改了
传法能早发现。凭证不进日志；日志写不进去只在 stderr 提示，不影响已完成的调用。

启动时先自检（#161 R3）：GET /v1/whoami 看凭证是谁的。人与 Agent 的凭证都收（ADR-0016：一人一枚人凭证，Agent
工具用本人的凭证），别的主体拒绝启动（退出码 2）；只读凭证只暴露读工具；凭证无效、主体没有生效指派、HTTP 面连不上，
都拒绝启动；服务端早于 whoami（404）照常启动，只在 stderr 提示。这是防配置错误的护栏，不是安全边界。auto 在自检
之后选面，只选一次：scope 在进程运行中途升级的，重启之后才换成 0.3 的面，在那之前的写入由 HTTP 面按版本拒绝，
什么都不写。

自检之后再比一次客户端版本（#233）：取服务端的客户端清单（GET /v1/world/client），本机装的包和服务端发的那一版不同，
就在 stderr 打一句，并附在第一次工具调用的结果后面（另起一条文字，原来的答复照旧是第一条）；本机较旧叫人跑
tkos-world update，较新说不用处理。服务端没提供客户端、拒绝、不可达或清单不成形都不提示，最多等 5 秒，不影响启动。

环境变量：TKOS_WORLD_API_URL（HTTP 面的地址）、TKOS_WORLD_AGENT_TOKEN（凭证；没有就取 TKOS_WORLD_TOKEN）、
TKOS_WORLD_CONTRACT_VERSION（契约版本，tkos.world/0.1、tkos.world/0.2、tkos.world/0.3 或 auto，默认 auto）、
TKOS_WORLD_MCP_LOG_DIR（运行日志目录，默认 artifacts/world-mcp-runs）。追踪（发到 Langfuse，默认关）的开关与凭证见
tracing 模块；开了的，运行日志那一行另记 trace_id，转给 HTTP 面的请求带 X-Request-ID（就是这个 trace id）。
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import partial
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, NoReturn
from uuid import uuid4

import anyio
import httpx
import jsonschema
from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

from tkos_world_cli import update, user_agent
from tkos_world_cli.cli import AUTO, scope_contract

from . import tracing
from .source_logging import SOURCE_TOOL_PREFIX, source_log_arguments
from .tracing import Span, Tracer

CONTRACT_VERSION = "tkos.world/0.1"
CONTRACT_VERSIONS = (CONTRACT_VERSION, "tkos.world/0.2", "tkos.world/0.3")
REASON = "Agent write through tkos-world-mcp"
# 写入的两跳：同一条命令先 prepare 再提交。
PREPARE, COMMIT = "/v1/actions/prepare", "/v1/actions"
_UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# 引用的业务形式 `<对象 id>@<版本号>#<块路径>`（契约第 5 节）：运行日志按它从返回里取引用集合。
_REF = re.compile(_UUID + r"@[1-9][0-9]*(?:#[a-z][a-z0-9_]*)?")

# 对象 id 只校验到能安全地拼进路径（HTTP 面按 UUID 解析，大小写都收）；长度上限挡住结尾的换行。
_OBJECT_ID = {"type": "string", "pattern": f"^(?i:{_UUID})$", "maxLength": 36, "description": "world 对象 id"}
_DECLARATION = {"type": ["object", "null"], "description": "写入声明三项：scene（所属 Mission 或 Task 的引用 <id>@<版本>）、"
                "trigger（触发事件的文字）、human_acceptance（{required, acceptor}）。Agent 写入必须带齐，缺一项由 HTTP 面拒绝。"}
_KEY = {"type": "string", "minLength": 16, "maxLength": 128, "description": "幂等键；不给则每次调用生成一个。"}
# 服务忙（503 SERVICE_BUSY）与证据存储坏了（503 EVIDENCE_UNAVAILABLE）是两回事，附在 /mcp 与本机入口的 instructions 后面；
# /app/mcp 不带 instructions（Codex 会把它摊进每个工具的预算），同样的话在 world 插件的技能里。
BUSY = ("服务忙时 HTTP 面答 503 SERVICE_BUSY，什么都没有提交，返回里有 retry_after_seconds：读请求等这么多秒后原样重试；"
        "写入等同样的秒数，用返回里交回的 idempotency_key 原样重放同一条命令，不要换键。"
        "503 EVIDENCE_UNAVAILABLE 不是忙（证据存储或数据库不可用），没有等多久的说法：重试一次仍不行就如实告诉用户，不要连续重试。")


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


# 工具名 -> (说明, 参数 schema)。读工具对应 /v1/world/objects/{id} 的四个读投影，写工具即同名的协议动作。
TOOLS: dict[str, tuple[str, dict[str, Any]]] = {
    "world_get_object": (
        "取对象（GET /v1/world/objects/{object_id}）：块、属性、关系引用、生命周期、最新状态快照；version 取指定修订。",
        _schema({"object_id": _OBJECT_ID, "version": {"type": "integer", "minimum": 1}}, ["object_id"])),
    "world_get_context": (
        "取上下文（POST /v1/world/objects/{object_id}/context）：从该对象沿主干向上组装上下文，返回上下文包 id、"
        "Markdown（开头的六问指引按问题给出处，下文分层列块、最新状态快照与近期事件）、六问覆盖与预算裁剪摘要，"
        "每次调用落一行。question 只做记录，不改变返回的内容：同一问题取一次即可；budget.trimmed 为空说明没裁，"
        "调大预算也不会多出内容。",
        _schema({"object_id": _OBJECT_ID, "question": {"type": "string", "minLength": 1,
                                                       "description": "要回答的问题，只做记录，不影响返回的内容"},
                 "budget": _schema({"max_chars": {"type": "integer", "minimum": 1},
                                    "max_events_per_object": {"type": "integer", "minimum": 1}}, []),
                 "recent_days": {"type": "integer", "minimum": 1}}, ["object_id", "question"])),
    "world_get_events": (
        "取事件（GET /v1/world/objects/{object_id}/events）：以该对象为主体、occurred_at 不早于 since 的事件。",
        _schema({"object_id": _OBJECT_ID, "since": {"type": "string", "description": "带时区的时刻"}}, ["object_id"])),
    "world_get_state": (
        "取状态（GET /v1/world/objects/{object_id}/state）：as_of 不晚于该时点的最新状态快照，未经确认。",
        _schema({"object_id": _OBJECT_ID, "as_of": {"type": "string", "description": "带时区的时刻"}}, ["object_id"])),
    "world_revise_object": (
        "修订对象（动作 world_revise_object）：合并补丁 payload；target 取自取对象返回的 object_id、revision_id 与 "
        "object_version（作 expected_version）。Agent 只能修订无门类型，且声明里要人工验收并给出验收人。",
        _schema({"target": _schema({"object_id": _OBJECT_ID, "revision_id": _OBJECT_ID,
                                    "expected_version": {"type": "integer", "minimum": 1}},
                                   ["object_id", "revision_id", "expected_version"]),
                 "payload": {"type": "object"}, "declaration": _DECLARATION, "idempotency_key": _KEY},
                ["target", "payload"])),
    "world_refresh_state": (
        "写状态快照（动作 world_refresh_state）：payload 含 title、subject_ref、as_of 与 progress、issue、artifacts 三块。",
        _schema({"payload": {"type": "object"}, "declaration": _DECLARATION, "idempotency_key": _KEY}, ["payload"])),
    "world_record_event": (
        "记外部事件（动作 world_record_event）：category、subject_refs、occurred_at、content，更正另带 supersedes_event_id。",
        _schema({"category": {"type": "string"}, "subject_refs": {"type": "array", "items": {"type": "string"}},
                 "occurred_at": {"type": "string"}, "content": {"type": "object"},
                 "supersedes_event_id": {"type": "string"}, "declaration": _DECLARATION, "idempotency_key": _KEY},
                ["category", "subject_refs", "occurred_at", "content"])),
}
# 读工具 -> (方法, 路径, 查询参数)：路径里的 {object_id} 取自参数；POST 的其余参数作请求体。
_READS = {"world_get_object": ("GET", "/v1/world/objects/{object_id}", ("version",)),
          "world_get_context": ("POST", "/v1/world/objects/{object_id}/context", ()),
          "world_get_events": ("GET", "/v1/world/objects/{object_id}/events", ("since",)),
          "world_get_state": ("GET", "/v1/world/objects/{object_id}/state", ("as_of",))}


@dataclass(frozen=True)
class Face:
    """一个契约版本的 Agent 面：工具、读工具的 HTTP 端点、运行日志识别引用的业务形式。
    加一个写工具只在 tools 里加一项（名即动作名、参数即动作参数）；加一个读工具另在 reads 里给它的端点。"""
    contract_version: str
    tools: dict[str, tuple[str, dict[str, Any]]]
    reads: dict[str, tuple[str, str, tuple[str, ...]]]
    ref: re.Pattern[str]  # 引用的业务形式：运行日志按它从返回里取引用集合
    component: re.Pattern[str] | None  # 组件形式的引用：块里带着内容回来的组件算读到（0.2）
    instructions: str
    # 独立应用入口的写入直接走应用 HTTP 适配层，不伪装成冻结契约动作。
    posts: dict[str, str] = field(default_factory=dict)


FACE = Face(CONTRACT_VERSION, TOOLS, _READS, _REF, None, "tkos.world/0.1 业务世界：四读三写，写入须带三项声明。")


def face_for(version: str) -> Face | None:
    """按契约版本取 Agent 面：0.1 在本模块，0.2 在 tools_v02，0.3 在 tools_v03；不认识的版本（含 auto）为 None。"""
    if version == CONTRACT_VERSION:
        return FACE
    if version == "tkos.world/0.2":
        from .tools_v02 import FACE as v02
        return v02
    if version == "tkos.world/0.3":
        from .tools_v03 import FACE as v03
        return v03
    return None


def _refuse(message: str) -> NoReturn:
    print(f"tkos-world-mcp: {message}", file=sys.stderr)
    raise SystemExit(2)


def self_check(http: httpx.Client, face: Face) -> Face:
    """启动自检（#161 R3）：按 GET /v1/whoami 的答复决定用哪个面，不该启动就退出（退出码 2）。
    人与 Agent 的凭证都收（ADR-0016），别的主体拒绝；只读凭证只留读工具；服务端没有 whoami（404，早于只读凭证那一版）
    照原样启动。"""
    return narrowed(face, access_level(http))


def access_level(http: httpx.Client) -> Any:
    """自检的前一半：问 whoami，不该启动就退出，否则交回凭证的访问级别；服务端没有 whoami 时当作 full。auto 在这之后、
    收窄之前选面（main）。"""
    try:
        response = http.get("/v1/whoami")
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        _refuse(f"cannot reach TKOS_WORLD_API_URL for the startup self-check ({exc.__class__.__name__}).")
    if response.status_code == 404:
        print("tkos-world-mcp: the server has no /v1/whoami (it predates read-only credentials); "
              "skipping the startup self-check.", file=sys.stderr)
        return "full"
    if response.status_code == 401:
        _refuse("the credential was refused: it is invalid, expired or revoked.")
    if response.status_code == 403:
        _refuse("the credential's principal has no current role assignment in its scope.")
    body = response.json() if response.status_code == 200 and _is_object(response) else None
    if body is None:
        _refuse(f"the startup self-check got HTTP {response.status_code} instead of an identity.")
    principal = body.get("principal") if isinstance(body.get("principal"), dict) else {}
    if principal.get("principal_type") not in ("human", "agent"):
        _refuse(f"this credential belongs to neither a person nor an Agent "
                f"({str(principal.get('display_name'))[:80]}); configure your own credential in TKOS_WORLD_AGENT_TOKEN.")
    credential = body.get("credential") if isinstance(body.get("credential"), dict) else {}
    return credential.get("access_level")


def client_note(http: httpx.Client) -> str | None:
    """启动时比一次客户端版本（#233）：不同就在 stderr 打一句，并交回给第一次工具调用附上；比不了就是 None。"""
    server = update.server_version(http)
    note = update.version_note(update.installed(), server) if server else None
    if note:
        print(f"tkos-world-mcp: {note}", file=sys.stderr)
    return note


def narrowed(face: Face, level: Any) -> Face:
    """自检的后一半：完整权限的凭证照原样；只读（以及不认识的级别）只留读工具。"""
    if level != "full":
        return replace(face, tools={name: face.tools[name] for name in face.tools if name in face.reads},
                       instructions=f"{face.contract_version} 业务世界，当前是只读凭证：只有读工具，"
                                    "要写入得换成完整权限的 Agent 凭证。")
    return face


def follow(http: httpx.Client) -> Face:
    """TKOS_WORLD_CONTRACT_VERSION=auto：按这个 scope 的契约版本选面（tkos_world_cli.cli.scope_contract：列一个对象，
    只解析成 0.2 或 0.3；原地升级一个事务切换整个 scope，契约 0.3 第 1.1、1.6 节）。认不出——列对象被拒（早于 0.2 的
    服务端没有这个端点）、scope 里还没有对象、对象是 0.1 的——就退出（退出码 2），不猜、不回退；选定的版本在 stderr
    打一行。"""
    try:
        version, response = scope_contract(http)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        _refuse(f"cannot reach TKOS_WORLD_API_URL to tell the scope's contract version ({exc.__class__.__name__}).")
    if version is None:
        why = (f"GET /v1/world/objects answered HTTP {response.status_code}" if response.status_code != 200
               else "no object bound to tkos.world/0.2 or tkos.world/0.3 was listed")
        _refuse(f"TKOS_WORLD_CONTRACT_VERSION=auto could not tell this scope's contract version ({why}); "
                "set it to tkos.world/0.2 or tkos.world/0.3.")
    print(f"tkos-world-mcp: TKOS_WORLD_CONTRACT_VERSION=auto: this scope is on {version}.", file=sys.stderr)
    return face_for(version)


def _is_object(response: httpx.Response) -> bool:
    try:
        return isinstance(response.json(), dict)
    except ValueError:
        return False


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _event_ids(value: Any) -> set[str]:
    if isinstance(value, dict):
        found = {value["event_id"]} if isinstance(value.get("event_id"), str) else set()
        return found.union(*(_event_ids(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_event_ids(item) for item in value))
    return set()


def _content(value: Any, face: Face) -> tuple[set[str], set[str]]:
    """返回里带着内容回来的引用与事件：对象视图（带块的对象、取对象顺带的最新快照、上下文包里一层的对象与状态）、
    块视图、块里的组件视图（0.2）、事件视图。块内引用、关系、referenced_by、supersedes、生命周期里钉的事件只以引用
    形式出现，不算读到；0.2 的投影项里只给标题与引用的下级对象（给了正文的组件照算读到）与形成时带入的长期目标
    （只给对象表头、不带块的内容）也一样（#84）。"""
    refs: set[str] = set()
    events: set[str] = set()

    def walk(item: Any) -> None:
        if isinstance(item, list):
            for entry in item:
                walk(entry)
            return
        if not isinstance(item, dict):
            return
        # 对象视图（带 object_id 与 version）、包里的状态（带 ref 与块）、包里一层的对象（带 ref 与标题）；
        # 包里的一层本身也带块，但它没有 ref，也没有 object_id，不算一个对象。
        if isinstance(item.get("blocks"), list) and {"object_id", "version"} <= item.keys():
            refs.add(f"{item['object_id']}@{item['version']}")
        elif isinstance(item.get("blocks"), list) and "ref" in item or {"title", "ref"} <= item.keys():
            refs.add(str(item["ref"]))
        if {"empty", "text", "ref"} <= item.keys() and face.ref.fullmatch(str(item["ref"])):  # 块视图（空块读到的是标准句）
            refs.add(item["ref"])
        if face.component and {"id", "type", "ref"} <= item.keys() and face.component.fullmatch(str(item["ref"])):
            refs.add(item["ref"])  # 组件视图：随所在的块带着内容回来
        if isinstance(item.get("event_id"), str) and "occurred_at" in item:  # 事件视图
            events.add(item["event_id"])
        for key, entry in item.items():
            if key == "projection" and isinstance(entry, dict):
                # 投影项（0.2）：下级对象只给标题与引用，只以引用形式出现；给了正文的组件照组件视图算读到。
                walk([component for child in entry.get("items") or [] for component in child.get("components") or []])
            elif key == "long_term_goals" and isinstance(entry, list):
                # 形成时带入的长期目标（0.2）：只给对象表头与定义类块的引用、不带块的内容，表头只以引用形式出现。
                walk([part for goal in entry if isinstance(goal, dict) for part in goal.values()])
            else:
                walk(entry)

    walk(value)
    return refs, events


class RunLog:
    """运行日志：每个进程一个 JSONL 文件，每次工具调用一行。"""

    def __init__(self, directory: Path, face: Face = FACE, principal: str | None = None) -> None:
        self.face = face
        self.principal = principal  # 远程入口记调用的主体（<scope>/<主体>）；本机入口只有一个主体，不记
        self.session = str(uuid4())
        self.path = directory / f"{_utc_now()[:19].replace(':', '')}-{self.session[:8]}.jsonl"
        self.seq = 0
        self.tools_listed = False

    def listed(self, tools: list[str], client: dict[str, str] | None, access_level: Any) -> None:
        """记第一次列工具时交出去的工具（A20），再列不记，不占调用序号。远程入口每个会话一个 RunLog，所以是每个会话一行。"""
        if self.tools_listed:
            return
        self.tools_listed = True
        self._append({"at": _utc_now(), "session": self.session, "event": "tools/list", "principal": self.principal,
                      "client": client, "access_level": access_level, "contract_version": self.face.contract_version,
                      "tool_count": len(tools), "tools": sorted(tools)})

    def write(self, tool: str, arguments: dict[str, Any], status: int | None, error_code: str | None, text: str,
              body: Any, idempotency_key: str | None, *, client: dict[str, str] | None, coerced: list[str],
              chars_override: int | None = None, trace_id: str | None = None) -> dict[str, Any]:
        """记一行，并把这一行交回（追踪用它作 trace 的参数与元数据）。trace_id 只在开了追踪时有。"""
        self.seq += 1
        if tool.startswith(SOURCE_TOOL_PREFIX):
            # 来源工具不分入口（含答 INVALID_ARGUMENTS 的：工具不在这一面上，例如本机入口）：参数只记投影；
            # 来源正文与报错都不能经引用、事件提取旁路进入日志（追踪拿到的也是这一行，同样进不去）。
            arguments, chars_override = source_log_arguments(tool, arguments), len(text)
            text, body = "", None
        # 取上下文：引用只取上下文包本身；检索计划记的是裁掉的条目与钉定的出处，不是返回的内容。
        taken = body["context_pack"] if tool in {"world_get_context", "world_get_company_context"} and isinstance(body, dict) \
            and isinstance(body.get("context_pack"), dict) else None
        line = {"at": _utc_now(), "session": self.session, "seq": self.seq, "tool": tool, "arguments": arguments,
                "coerced": coerced, "client": client, "status": status, "error_code": error_code,
                "refs": sorted(set(self.face.ref.findall(json.dumps(taken, ensure_ascii=False) if taken else text))),
                "event_ids": sorted(_event_ids(taken or body)), "chars": len(text) if chars_override is None else chars_override}
        if self.principal is not None:
            line["principal"] = self.principal
        if tool in self.face.reads:
            read_refs, read_event_ids = _content(taken or body, self.face) if status is not None and status < 400 \
                else (set(), set())
            line["read_refs"], line["read_event_ids"] = sorted(read_refs), sorted(read_event_ids)
        if idempotency_key is not None:
            line["idempotency_key"] = idempotency_key
        if taken is not None and tool == "world_get_context":
            line["context_pack_id"] = body.get("context_pack_id")
            line["used_chars"] = (body.get("budget") or {}).get("used_chars")
        if trace_id is not None:
            line["trace_id"] = trace_id
        self._append(line)
        return line

    def _append(self, line: dict[str, Any]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(line, ensure_ascii=False) + "\n")
        except OSError as exc:  # 日志写不进去不能把已完成的调用（尤其已提交的写入）变成失败
            print(f"tkos-world-mcp: run log not written ({exc.__class__.__name__})", file=sys.stderr)


# 与 jsonschema.validate 同一套类型判断（工具 schema 不带 $schema，取最新草案）：布尔不算整数，4.0 算。
_TYPES = jsonschema.validators.validator_for({}).TYPE_CHECKER


def _not_json(constant: str) -> NoReturn:
    raise ValueError(f"{constant} is not JSON")


def _coerced(value: Any, schema: dict[str, Any], coerced: list[str], path: str = "") -> Any:
    """新版 Codex 会把不收字符串的参数（对象、数组、整数，以及对象或 null）当 JSON 字符串传，这里在校验之前解析回来：
    schema 的类型里没有 string、传来的却是字符串，就按严格的 JSON 解析（不认 NaN、Infinity），解析出的类型是 schema
    允许的才换上，路径记进 coerced（顶层参数写名字，往下用 . 接字段、[i] 接下标）；解析不了、类型不对的原样留给校验，
    报错照旧。换上之后再按 properties、items 逐层同样处理，所以外层解析出来、里层不合的，报错说的是解析出来的里层。
    今天能用的写法一个都不变：会被换掉的值原本都过不了校验。"""
    kinds = schema.get("type")
    kinds = [kinds] if isinstance(kinds, str) else kinds or []
    if isinstance(value, str) and kinds and "string" not in kinds:
        try:
            parsed = json.loads(value, parse_constant=_not_json)
        except (ValueError, RecursionError):  # 不是严格的 JSON，或嵌套深得解析器递归出错
            return value
        if not any(_TYPES.is_type(parsed, kind) for kind in kinds):
            return value
        value = parsed
        coerced.append(path)
    properties, items = schema.get("properties"), schema.get("items")
    if isinstance(value, dict) and isinstance(properties, dict):
        return {key: _coerced(item, properties[key], coerced, f"{path}.{key}" if path else key) if key in properties
                else item for key, item in value.items()}
    if isinstance(value, list) and isinstance(items, dict):
        return [_coerced(item, items, coerced, f"{path}[{index}]") for index, item in enumerate(value)]
    return value


def _envelope(name: str, arguments: dict[str, Any], contract_version: str) -> dict[str, Any]:
    """写工具的参数即动作参数；目标与幂等键由调用方给（幂等键不给则生成）。"""
    params = {key: value for key, value in arguments.items() if key not in {"target", "idempotency_key"}}
    return {"action_type": name, "contract_version": contract_version, "target": arguments.get("target"),
            "expected_versions": [], "idempotency_key": arguments.get("idempotency_key") or f"world-mcp-{uuid4()}",
            "reason": REASON, "params": params}


def _error(code: str, message: str, **detail: Any) -> str:
    """本层的错误（参数不合形状、HTTP 面不可达或答非所问），与 HTTP 面的错误同形。"""
    return json.dumps({"error": {"code": code, "message": message, **detail}}, ensure_ascii=False)


def _shown(name: str, body: Any) -> dict[str, Any] | None:
    """取上下文成功时交给调用方的部分：包 id、Markdown、六问覆盖，以及预算加上按原因、按类计的裁剪条数。
    其余工具与不成形的返回为 None，原样交出。"""
    if name not in {"world_get_context", "world_get_company_context"} or not isinstance(body, dict) or not isinstance(body.get("context_pack"), dict):
        return None
    if name == "world_get_company_context":
        return {"interface_version": body.get("interface_version"), "scope": body.get("scope"),
                "observed_at": body.get("observed_at"), "markdown": body["context_pack"].get("markdown"),
                "retrieval": body.get("retrieval"), "gaps": body.get("gaps"),
                "budget": {"used_chars": body["context_pack"].get("chars"), "max_chars": body["context_pack"].get("max_chars")}}
    trimmed: dict[str, dict[str, int]] = {}
    for entry in (body.get("plan") or {}).get("trimmed") or []:
        counted = trimmed.setdefault(str(entry.get("reason")), {})
        counted[str(entry.get("kind"))] = counted.get(str(entry.get("kind")), 0) + 1
    return {"context_pack_id": body.get("context_pack_id"), "markdown": body["context_pack"].get("markdown"),
            "coverage": body.get("coverage"), "budget": {**(body.get("budget") or {}), "trimmed": trimmed}}


class WorldTools:
    def __init__(self, http: httpx.AsyncClient, log: RunLog, face: Face = FACE, note: str | None = None, *,
                 tracer: Tracer | None = None, channel: str = "local") -> None:
        self.http, self.log, self.face = http, log, face
        self.announced = False  # 第一次调用时在 stderr 打过客户端没有
        self.note = note  # 启动时比出的版本提示（#233）：附在第一次调用的结果后面，只附一次
        # 追踪（tracing 模块，默认不追踪）；channel 是入口：本机 stdio 为 local，远程 /app/mcp 为 app。
        self.tracer, self.channel = tracer or Tracer(), channel

    async def list_tools(self, ctx: ServerRequestContext, params: types.PaginatedRequestParams | None) -> types.ListToolsResult:
        return types.ListToolsResult(tools=[types.Tool(name=name, description=description, input_schema=schema)
                                            for name, (description, schema) in self.face.tools.items()])

    def client(self, ctx: ServerRequestContext) -> dict[str, str] | None:
        """握手时客户端报的名字与版本（initialize 的 clientInfo）；没报为 None（mcp 2.2.0 的新协议信封里它是可选的）。
        第一次调用时在 stderr 打一行，客户端换了版本能早发现。启动自检在握手之前，那时还不知道客户端，所以放在这里。"""
        params = ctx.session.client_params
        client = params and {"name": params.client_info.name, "version": params.client_info.version}
        if not self.announced:
            self.announced = True
            said = f"{client['name'][:80]} {client['version'][:80]}" if client else "a client that did not report clientInfo"
            print(f"tkos-world-mcp: first tool call from {said}.", file=sys.stderr)
        return client

    async def call_tool(self, ctx: ServerRequestContext, params: types.CallToolRequestParams) -> types.CallToolResult:
        """开一个 trace（不追踪时什么都不做）再办这次调用；本层没接住的异常也把 trace 收尾，再原样抛出。"""
        client = self.client(ctx)
        span = self.tracer.start(params.name, params.arguments, kind=tracing.kind(params.name, self.face.reads),
                                 session=self.log.session, principal=self.log.principal, client=client,
                                 contract_version=self.face.contract_version, channel=self.channel)
        marker = tracing.SPAN.set(span)  # 这次转发的请求都带它的 X-Request-ID 与 traceparent
        try:
            return await self._call_tool(params, client, span)
        except BaseException as exc:
            self.tracer.end(span, params.name, arguments=params.arguments, line={}, status=None, failed=True,
                            error_code=exc.__class__.__name__)
            raise
        finally:
            tracing.SPAN.reset(marker)

    async def _call_tool(self, params: types.CallToolRequestParams, client: dict[str, str] | None,
                         span: Span | None) -> types.CallToolResult:
        name, arguments, coerced = params.name, dict(params.arguments or {}), []
        # 每一行运行日志都带客户端与解析回来的参数路径
        finish = partial(self.finish, client=client, coerced=coerced, span=span)
        try:
            schema = self.face.tools[name][1]
            arguments = _coerced(arguments, schema, coerced)
            jsonschema.validate(arguments, schema)
        except (KeyError, jsonschema.ValidationError) as exc:
            message = f"unknown tool {name}" if isinstance(exc, KeyError) else exc.message
            return finish(name, arguments, None, _error("INVALID_ARGUMENTS", message, client=client))
        body = None if name in self.face.reads or name in self.face.posts else _envelope(name, arguments, self.face.contract_version)
        key = body and body["idempotency_key"]
        try:
            if name in self.face.posts:
                path = self.face.posts[name]
                response = await self.http.post(path.format(**arguments), json={
                    field: value for field, value in arguments.items() if "{" + field + "}" not in path},
                    extensions={tracing.ROUTE: path})
            elif body is None:
                response = await self.read(name, arguments)
            else:
                response = await self.http.post(PREPARE, json=body)
                if response.status_code == 200:
                    versions = response.json().get("expected_versions") if _is_object(response) else None
                    if not isinstance(versions, list):
                        return finish(name, arguments, 200, _error(
                            "HTTP_UNEXPECTED", "prepare answered without expected_versions", idempotency_key=key), key)
                    response = await self.http.post(COMMIT, json={**body, "expected_versions": versions})
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            # 写入可能已经提交：把用过的幂等键交回去，调用方用它重放即可，不会重复写。
            detail = {"idempotency_key": key} if key else {}
            return finish(name, arguments, None, _error("HTTP_UNAVAILABLE", exc.__class__.__name__, **detail), key)
        return finish(name, arguments, response.status_code, response.text, key)

    async def read(self, name: str, arguments: dict[str, Any]) -> httpx.Response:
        method, template, queries = self.face.reads[name]
        path, route = template.format(**arguments), {tracing.ROUTE: template}  # 转发跳按模板起名，不带实际 id
        if method == "POST":
            if name == "world_prepare_record":
                command = _envelope("world_record_event", arguments, self.face.contract_version)
                response = await self.http.post(path, json=command, extensions=route)
                if response.status_code != 200:
                    return response
                try:
                    prepared = response.json()
                except ValueError:
                    prepared = None
                # 0.3 外部事件只引用不可变修订，没有可变依赖（world_v03.collect_dependencies）。
                # 这保证原记录工具再次 prepare 后仍提交同一命令，不能悄悄换成另一组版本。
                if not isinstance(prepared, dict) or prepared.get("expected_versions") != []:
                    return httpx.Response(502, json={"error": {"code": "HTTP_UNEXPECTED",
                        "message": "Record preparation did not return an empty immutable-reference baseline."}})
                return httpx.Response(200, json={"status": "prepared", "command": command})
            return await self.http.post(path, json={key: value for key, value in arguments.items() if key != "object_id"},
                                        extensions=route)
        response = await self.http.get(path, params={key: arguments[key] for key in queries if key in arguments} or None,
                                       extensions=route)
        if name != "world_get_connection" or response.status_code != 200:
            return response
        try:
            who = response.json()
            principal, scope = who["principal"], who["scope"]
            level = who["credential"]["access_level"]
            identity = {key: principal[key] for key in ("principal_id", "principal_type", "display_name")}
            # 公司名（A27）给人看，tenant_id、company_id 照旧给；更早的服务端没有、或给的不是字符串，就是 null。
            name = scope.get("company_name")
            company = {"scope_id": scope["scope_id"],
                       **{key: scope[key] for key in ("tenant_id", "company_id") if key in scope},
                       "company_name": name if isinstance(name, str) else None}
            assignments = who["assignments"]
        except (ValueError, KeyError, TypeError):
            return httpx.Response(502, json={"error": {"code": "HTTP_UNEXPECTED", "message": "whoami returned no identity."}})
        # 服务的版本与内部构建号（A18）原样交出；早于 v0.11.1 的服务端没有这一项、或给的不是字符串，就是 null。
        reported = who.get("service") if isinstance(who.get("service"), dict) else {}
        service = {key: reported.get(key) if isinstance(reported.get(key), str) else None for key in ("version", "build")}
        return httpx.Response(200, json={
            "principal": identity, "scope": company, "access_level": level, "assignments": assignments,
            "service": service, "checked_at": _utc_now(),
            "capabilities": {
                "query_work": {"status": "available", "reason": "具体对象仍按当前读取权限核验。"},
                "record_facts": {"status": "requires_authorization" if level == "full" else "read_only",
                                 "reason": "记录须有明确来源、目标及当前权限，连接成功不批准写入。"},
                "personal_actions": {"status": "not_connected", "reason": "本连接尚未提供对话内本人操作入口。"},
                "source_supply": {"status": "unknown", "reason": "未取得已授权工作来源与覆盖回执。"},
                "automatic_capture": {"status": "unknown", "reason": "连接不会自动授权或启用本机采集。"},
            },
        })

    def finish(self, name: str, arguments: dict[str, Any], status: int | None, text: str,
               idempotency_key: str | None = None, *, client: dict[str, str] | None,
               coerced: list[str], span: Span | None = None) -> types.CallToolResult:
        """把 HTTP 的返回（或本层的错误）交给调用方，并记一行运行日志：取上下文成功时只交出 _shown 的部分，其余原样。
        status 为 None 表示没有拿到 HTTP 的答复。开了追踪的，日志写完再把这一行交给追踪收尾（tracing 模块）。"""
        try:
            body = json.loads(text)
        except ValueError:
            body = None
        error = body.get("error") if isinstance(body, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        failed = status is None or status >= 400 or code is not None
        if failed and idempotency_key and isinstance(error, dict) and error.get("retryable") is True:
            # 调用方没给过键（工具生成的），重放全靠这里交回；HTTP 连不上的那条（HTTP_UNAVAILABLE）早就这样做。
            error["idempotency_key"] = idempotency_key
            text = json.dumps(body, ensure_ascii=False)
        shown = None if failed else _shown(name, body)
        if shown is not None:
            text = json.dumps(shown, ensure_ascii=False, separators=(",", ":"))
        line = self.log.write(name, arguments, status, code if failed else None, text, body, idempotency_key,
                              client=client, coerced=coerced, trace_id=span.trace_id if span else None)
        self.tracer.end(span, name, arguments=arguments, line=line, status=status, failed=failed, body=body,
                        shown=shown, text=text, error_code=code if failed else None)
        structured = shown if shown is not None else body if isinstance(body, dict) else None
        content = [types.TextContent(type="text", text=text)]
        if self.note:
            content.append(types.TextContent(type="text", text=self.note))
            self.note = None
        return types.CallToolResult(content=content, structured_content=structured, is_error=failed)


async def _serve(url: str, token: str, log_dir: Path, face: Face, note: str | None = None,
                 tracer: Tracer | None = None) -> None:
    async with httpx.AsyncClient(base_url=url, headers={"Authorization": f"Bearer {token}",
                                 "User-Agent": user_agent("tkos-world-mcp")}, timeout=60,
                                 event_hooks=tracing.REQUEST_HOOKS) as http:
        tools = WorldTools(http, RunLog(log_dir, face), face, note, tracer=tracer)
        server = Server("tkos-world", instructions=f"{face.instructions} {BUSY}",
                        on_list_tools=tools.list_tools, on_call_tool=tools.call_tool)
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())


def main() -> None:
    url = os.environ.get("TKOS_WORLD_API_URL", "").strip()
    token = (os.environ.get("TKOS_WORLD_AGENT_TOKEN", "").strip() or os.environ.get("TKOS_WORLD_TOKEN", "").strip())
    if not url or not token:
        print("tkos-world-mcp needs TKOS_WORLD_API_URL and TKOS_WORLD_AGENT_TOKEN (or TKOS_WORLD_TOKEN).", file=sys.stderr)
        raise SystemExit(2)
    version = os.environ.get("TKOS_WORLD_CONTRACT_VERSION", "").strip() or AUTO
    selected = face_for(version)
    if selected is None and version != AUTO:
        print(f"tkos-world-mcp: TKOS_WORLD_CONTRACT_VERSION must be {' or '.join((*CONTRACT_VERSIONS, AUTO))}, "
              f"not {version[:40]!r}.", file=sys.stderr)
        raise SystemExit(2)
    with httpx.Client(base_url=url.rstrip("/"), headers={"Authorization": f"Bearer {token}",
                      "User-Agent": user_agent("tkos-world-mcp")}, timeout=30) as http:
        level = access_level(http)  # 先认凭证，再比客户端版本；auto 再认 scope 的版本；最后按访问级别收窄
        note = client_note(http)
        selected = narrowed(follow(http) if version == AUTO else selected, level)
    log_dir = Path(os.environ.get("TKOS_WORLD_MCP_LOG_DIR") or "artifacts/world-mcp-runs")
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:  # 启动时就提示；之后每次调用仍照常，只是不记日志
        print(f"tkos-world-mcp: run log directory unavailable ({exc.__class__.__name__})", file=sys.stderr)
    tracer = tracing.from_env()
    try:
        anyio.run(_serve, url.rstrip("/"), token, log_dir, selected, note, tracer)
    finally:
        tracer.shutdown()


if __name__ == "__main__":
    main()
