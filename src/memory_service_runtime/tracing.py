"""runtime-api 的追踪（A23）：出了回执或失败的治理事务各发一条、读按规则抽样发一条只有元数据的 span 到 Langfuse，默认关。

插件那一路由 world-mcp 记 trace（tkos_world_mcp.tracing）；Nexus、天枢直接调 HTTP 面，只能在这里记。几方靠请求编号对上：
调用方把自己的 trace id 当 X-Request-ID 带来，这里的 span 就落在同一个 trace id 下，不另起一条。world-mcp 另带 W3C traceparent
（父节点是它那条 tool observation，trace id 与 X-Request-ID 相同），这里的 span 挂在它下面当子节点，trace 名还是工具名。
traceparent 只该来自把 span 发进同一个 Langfuse 项目的调用方：父节点不在这个项目里的话，这条就成了没有根的子节点，
trace 列表里没有名字。所以代码只认两种都满足的（见 upstream）：trace id 就是这次的请求编号；调用方不是对照表里登记的
服务主体（Nexus、天枢的 trace 记在它们自己的项目里，打点方案第三节 C、第四节；它们的 HTTP 客户端开了 OTel 自动注入也会带
traceparent）。不认的照没有上游 span 的规则记。world-mcp 转发用的是用户自己的凭证，不在对照表里。

开关与凭证（API 容器里设）：
- TKOS_RUNTIME_API_TRACING=langfuse 才开；空着就关；别的值提示一句，照样关。和 world-mcp 的 TKOS_WORLD_MCP_TRACING
  各管各的。没开时不装中间件、不 import SDK，db._governed 调的 tracing.note 什么都不做，请求的行为和日志与不开时一样。
- 地址、公钥、私钥文件、环境名沿用 world-mcp 那套：TKOS_LANGFUSE_BASE_URL、TKOS_LANGFUSE_PUBLIC_KEY、
  TKOS_LANGFUSE_SECRET_KEY_FILE（私钥只从文件读，不收环境变量）、TKOS_LANGFUSE_ENVIRONMENT（可选）。
- TKOS_RUNTIME_API_TRACING_CALLERS（可选）：服务主体的对照表，`<主体 id>=<名字>`，逗号分隔，例如
  `<Nexus 的主体 id>=nexus,<天枢的主体 id>=tianshu`。主体 id 是 UUID，名字只收小写字母、数字和 -；不合格的项不用，
  启动那一行记下不用了几项。
- TKOS_RUNTIME_API_TRACING_READ_SAMPLE_RATE（可选）：读的抽样比例，0 到 1 的小数，空着是 0.02（1/50）；0 是只记空的、
  慢的，1 是读全记。不合格的（不是数、不在 0 到 1 之间）用 0.02，启动那一行记下。
- 缺一项、私钥文件读不了或是空的、没装 tracing extra、SDK 起不来：记一行 tracing_off，服务照常，不追踪。

记什么：
- 写入与失败，一条 span 对一行 governed_transaction 运行记录：事务提交且出了回执（db.record_action 记下的，含重放）的、
  事务失败（运行记录的 outcome 不是 committed）的，各一条。一个请求里有几个这样的事务就几条（来源导入会有多条），都在同一个
  trace 里。没拿到连接的（池满的 SERVICE_BUSY、库连不上的 EVIDENCE_UNAVAILABLE）没有事务、没有运行记录，db.transaction
  另交来一行（只有错误码和等连接耗时），也算失败的事务。
- 进事务之前就被拒的（没有运行记录），只在请求带了 Bearer 凭证（credentialed）、答复在 PRE_TRANSACTION 里时记一条失败（11/16 定）：
  422（请求体不合 schema、strict_query、事务前的命令校验；FastAPI 默认形状没有 error.code 的记 HTTP_422）、413、
  来源权限的 403 SOURCE_PERMISSION_MISSING。不知道是谁，记法同没拿到连接的那一行：没有 user、tag，metadata 只有
  请求编号、方法、路由模板、状态码、耗时与错误码。缺头的 401 多是扫描，不记。
- 读，一个请求最多一条：请求里的事务都是成功又没出回执的（读、prepare、取上下文落包，以及工作台不出回执的保存一类），
  算一次读。返回为空的、超过耗时阈值的全记，取上下文两条路由（CONTEXT_ROUTES）全记（11/16 定），其余按请求编号抽样；
  有回执或失败的请求里夹着的读事务不另记。取上下文的另记 context_facts 取的编号和数（上下文包 id、六问答没答、
  用掉的字数和上限），不记正文。
  事务都提交了、答复却是 4xx、5xx 的（提交之后才出错，例如事务外的 404、没接住的异常）不管抽没抽中都记，按失败记：
  错误码取 JSON 答复的 error.code，取不到记 HTTP_<状态码>，不记 message。
  - 返回条数（returned）：2xx 的 JSON 答复（不超过 1 MiB），顶层的 items（各列表端点）、events（取事件）、children
    （取子对象）是数组就取它的长度；顶层有 snapshot 的（取状态）有快照为 1、null 为 0。别的（取对象、取上下文、名册等）
    为 null，不算空。0 就是返回为空。答复正文只在本进程里数一下，不发出去。
  - 慢：请求耗时超过阈值，阈值同 world-mcp 的 latency_ok（tkos_world_mcp.tracing.BUDGET_MS）：取上下文（READ_BUDGET_MS
    里 CONTEXT_ROUTES 那两条路由）8 秒，其余读 3 秒。
  - 抽样：请求编号的 SHA-256 前 8 字节折成 [0, 1) 里的数，小于比例就抽中；同一个编号的读要么都抽中要么都不（调用方一次
    流程的几次读用同一个编号，就整条 trace 一起留）。空的、慢的不管抽没抽中都记，metadata 的 sampled 照实写：按
    sampled 筛出来的是不偏的样本，看空读率、耗时分布用它，条数除以 sample_rate 约等于读的总数。
- 有上游 span（请求带了一个合格的 traceparent，见 parent_of，且 upstream 认它）：父节点取它，span 开在 OTel 的远端父上下文里，
  不经 SDK 的 trace_context（SDK 5.2.0 经那里开的一律标成 trace 的开头，Langfuse 就拿这条的名字当 trace 名，A23 问题 a）。
  上游的采样位不看，回执和失败照样记；baggage 头一律不收，调用方改不了这里的 tags、user、trace 名。
- 认证之前就失败的（401、没拿到连接的 503）不知道调用方是谁，traceparent 只按 trace id 判认不认。
- 没有上游 span（没带、带了不止一个、不合格的、trace id 不是请求编号的、对照表里的服务主体带来的 traceparent 都算没有）：
  请求编号（observability.REQUEST_ID：收下的
  X-Request-ID，或中间件自己生成的 32 位十六进制）是 32 位小写十六进制就直接当 trace id，否则用
  Langfuse.create_trace_id(seed=请求编号)，这条就是 trace 的开头。全零的不算（OTel 认它无效，span 会落进随机的新 trace）。
- span 名是「方法 路由模板」，例如 POST /v1/actions；user 是 <scope>/<主体>（同 world-mcp）；tags 只有 caller:<名字>：
  对照表里的 Agent 主体用表里的名字，其余 Agent 是 agent，人一律是 human（不写人名，对照表也不改人的）；认证没过、
  不知道是谁的不打 tag、不记 user。
- input、output 不记。metadata 是请求编号、方法、路由模板、状态码、请求耗时，加运行记录那一行（scope、动作类型、回执 id、
  效果任务 id、是否重放、等连接、等锁、持锁耗时）；失败的另记错误码（运行记录的 outcome；提交之后才出错的读取答复的
  error.code，见上），不记 message、detail。level：请求失败了（status ≥400）是 ERROR；事务失败、被路由接住、请求照样
  成功的是 WARNING（11/16 定）。请求成没成仍看 status（C10），不看 level。读的另记 returned、empty、slow、budget_ms、sampled、
  sample_rate 和这次读的事务数 transactions，几个事务的等连接、等锁、持锁耗时各自相加；没失败的读 level 不设。
- 不打分数：tool_ok、latency_ok 只由 world-mcp 打，插件那一路一条 trace 只有一份分数。
- span 在请求结束、响应发完之后才交给 SDK（SDK 不收起始时刻），所以它在时间轴上没有宽度；耗时看 metadata。

不影响请求：交给 SDK 的都在响应发完之后，这里出什么错都只记一行 tracing_skipped（stderr，整个进程只这一次），不往外抛；
OTel 发送失败的那几行（Langfuse 连不上时每批各一两行，只有地址与端口，见 _SEND_FAILED）也并进这一次，之后不再出 stderr。
只有追踪本身的失败（建 span 出错、发送失败）占这一次；SDK 与 OTel 的其他日志照常交给根 logger，不占。
SDK 在后台线程批量发（OTLP 到 /api/public/otel/v1/traces，默认 5 秒一批），发不出去只丢 span。app 关闭时（lifespan 收尾，
install 装的）调 SDK 的 shutdown 发完缓冲：不能靠 SDK 自己登记的 atexit，uvicorn 收到 SIGTERM、正常关闭之后会把信号再抛一次，
进程按信号退出，atexit 不跑，关进程前几秒的 span 就丢了（A23 验收 11/13 实测）。Langfuse 挂住时发完缓冲可能超过
docker stop 的 10 秒，被强杀的只丢 span。用自己的 TracerProvider，不接管进程全局的那个。
"""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager, nullcontext
from contextvars import ContextVar
import hashlib
from importlib import metadata as package_metadata
import json
import logging
import os
from pathlib import Path
import random
import re
import threading
import time
from typing import Any, Callable, Mapping
from uuid import UUID

from memory_service_runtime import observability

MODE, CALLERS = "TKOS_RUNTIME_API_TRACING", "TKOS_RUNTIME_API_TRACING_CALLERS"
READ_SAMPLE_RATE, DEFAULT_READ_SAMPLE_RATE = "TKOS_RUNTIME_API_TRACING_READ_SAMPLE_RATE", 0.02
# 慢读的阈值（毫秒），同 world-mcp 的 latency_ok 预算（tkos_world_mcp.tracing.BUDGET_MS 的 context、read）；
# 取上下文是 world-mcp 的 CONTEXT_TOOLS 转发到的两条路由。
READ_BUDGET_MS = {"context": 8000, "read": 3000}
OBJECT_CONTEXT, COMPANY_CONTEXT = "/v1/world/objects/{object_id}/context", "/v1/world/company-context"
CONTEXT_ROUTES = frozenset({OBJECT_CONTEXT, COMPANY_CONTEXT})
# 进事务前就被拒、带了 Authorization 头的请求记一条失败（待定 1）：状态码 → 只记哪些错误码，None 是都记。
# 缺头的 401（多是扫描）、别的状态码不记。
PRE_TRANSACTION: dict[int, frozenset[str] | None] = {413: None, 422: None,
                                                     403: frozenset({"SOURCE_PERMISSION_MISSING"})}
# 「带了凭证」只认治理面收的 Bearer 头（routes.bearer 的形状），只在 /v1/ 下、不在这几条不进治理事务的路由上（C1）；
# Clark 只读 façade 的 Basic 认证、/healthz、/api/v1/*、/oauth/* 都在外面。
UNTRACED = frozenset({"/v1/health", "/v1/credentials/claim", "/v1/world-app/source-notifications/oauth/callback"})
# 数返回条数的答复：只数这么大以内的 JSON（取上下文两条路由不设上限，要从里面取编号和数）；顶层这几个键是数组就是条数（列表端点、取事件、取子对象），snapshot 另算。
MAX_COUNTED_BODY = 1 << 20
COUNTED = ("items", "events", "children")
BASE_URL, PUBLIC_KEY, SECRET_KEY_FILE = "TKOS_LANGFUSE_BASE_URL", "TKOS_LANGFUSE_PUBLIC_KEY", "TKOS_LANGFUSE_SECRET_KEY_FILE"
ENVIRONMENT = "TKOS_LANGFUSE_ENVIRONMENT"
SDK_LOGGERS = ("langfuse", "opentelemetry")
_TRACE_ID = re.compile(r"(?!0{32}\Z)[0-9a-f]{32}\Z")  # 全零的 OTel 认作无效
# OTel 的 OTLP 导出器与批处理器报发送失败的那几行（重试、放弃、丢批、编码失败、导出抛错、队列满）；别的日志不算。
_SEND_FAILED = re.compile(r"(?i)^(failed to (export|encode)|transient error|dropping span batch|exception while exporting|"
                          r"queue full)")
_NAME = re.compile(r"[a-z0-9-]{1,40}\Z")
_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")  # 治理面答复的错误码（errors.py 登记的那种）
_QUESTION = re.compile(r"[a-z_]{1,32}")  # 取上下文 coverage 的键（why、what、who、now、happened、basis）
# W3C traceparent：版本-trace id-父 span id-标志位，只认小写十六进制。版本 ff、全零的 id 不合格；版本 00 正好四段，
# 更高的版本按规范只取前四段，后面还可以有。
_TRACEPARENT = re.compile(r"(?!ff)([0-9a-f]{2})-(?!0{32})([0-9a-f]{32})-(?!0{16})([0-9a-f]{16})-[0-9a-f]{2}(-.*)?")
# SDK 认的「上游已认领这条 trace」的 baggage 键（langfuse 5.2.0 _client/propagation.py 的 LANGFUSE_TRACE_ID_BAGGAGE_KEY）。
# 不放它，SDK 见本进程里没有父节点，会把挂在远端父节点下的 span 标成本进程的根（is_app_root），Langfuse 照样当 trace 的开头。
_CLAIM = "langfuse_trace_id"

# 本请求的运行记录：TraceMiddleware 在请求开始时放一个空列表，db._governed 每个事务结束时、db.transaction 没拿到连接时
# 经 note 放进来；没开追踪（没装中间件）时为 None，note 什么都不做。列表跨线程共享（同步路由在线程池里跑，拿到的是同一个对象）。
NOTED: ContextVar[list[dict[str, Any]] | None] = ContextVar("tkos_traced_transactions", default=None)


def note(line: Mapping[str, Any], ctx: Any) -> None:
    """db._governed 每个事务结束时调：line 是那一行 governed_transaction 运行记录，ctx 是认证出的 AuthContext（没过为 None）；
    db.transaction 没拿到连接时也调，line 只有错误码和等连接耗时。开了追踪的请求里留到请求结束时，由 TraceMiddleware 分出
    写入、失败与读；没开时什么都不做。"""
    noted = NOTED.get()
    if noted is None:
        return
    noted.append({"line": dict(line), "principal_type": getattr(ctx, "principal_type", None),
                  "principal_id": getattr(ctx, "principal_id", None)})


def recorded(line: Mapping[str, Any]) -> bool:
    """这一行各发一条 span：出了回执的、失败的。别的（成功又没出回执的）只在整个请求都是这样时算一次读。"""
    return line.get("outcome") != "committed" or bool(line.get("receipt_id"))


def sample_rate(text: str) -> tuple[float, bool]:
    """TKOS_RUNTIME_API_TRACING_READ_SAMPLE_RATE 的值：0 到 1 的小数，空着用默认；交回比例和给的值是否不合格（不合格也用默认）。"""
    if not text.strip():
        return DEFAULT_READ_SAMPLE_RATE, False
    try:
        rate = float(text)
    except ValueError:
        return DEFAULT_READ_SAMPLE_RATE, True
    return (rate, False) if 0 <= rate <= 1 else (DEFAULT_READ_SAMPLE_RATE, True)  # NaN 也不在这里面


def sampled(request_id: str | None, rate: float) -> bool:
    """按请求编号抽样：SHA-256 前 8 字节折成 [0, 1) 里的数，小于比例就抽中；同一个编号结果总一样。没有编号时随机抽。"""
    if not request_id:
        return random.random() < rate
    return int.from_bytes(hashlib.sha256(request_id.encode("utf-8")).digest()[:8], "big") / 2 ** 64 < rate


def returned(status: int, body: bytes | None) -> int | None:
    """读的返回条数：2xx 的 JSON 对象，顶层 COUNTED 里第一个是数组的取长度，顶层有 snapshot 的有快照为 1、null 为 0；
    别的、数不了的（没留正文、不是 JSON）为 None，不算空。"""
    if body is None or not 200 <= status < 300:
        return None
    try:
        answer = json.loads(body)
    except ValueError:
        return None
    if not isinstance(answer, dict):
        return None
    for key in COUNTED:
        if isinstance(answer.get(key), list):
            return len(answer[key])
    if "snapshot" in answer:
        return 0 if answer["snapshot"] is None else 1
    return None


def error_code(status: int, body: bytes | None) -> str:
    """事务都提交了、答复却是 4xx、5xx 的错误码：JSON 答复的 error.code，取不到（不是 JSON、没接住的异常）记 HTTP_<状态码>。"""
    try:
        code = json.loads(body)["error"]["code"] if body is not None else None
    except (ValueError, LookupError, TypeError):
        code = None
    return code if isinstance(code, str) and _CODE.fullmatch(code) else f"HTTP_{status}"


def refused(status: int, body: bytes | None) -> dict[str, Any] | None:
    """没进事务（noted 为空）、带了 Authorization 头的请求记不记：PRE_TRANSACTION 里的按失败记一条，没有身份，
    记法同没拿到连接的那一行；错误码同 error_code。不在里面的交回 None。"""
    if status not in PRE_TRANSACTION:
        return None
    code, codes = error_code(status, body), PRE_TRANSACTION[status]
    if codes is not None and code not in codes:
        return None
    return {"line": {"outcome": code}, "principal_type": None, "principal_id": None}


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def context_facts(route: str, body: bytes | None) -> dict[str, Any]:
    """取上下文两条路由答复里的编号和数（待定 7，对齐插件 TOOL output 的 context_pack_id、coverage、budget）：按对象取的
    有上下文包 id、六问各答没答（coverage，{问: bool}）、用掉的字数和上限；公司全局取材只有字数和上限。问题、依据、
    缺口说明、正文都不取。不是这两条路由、数不了的（没留正文、不是 JSON）为 {}，形状不对的那一项不写。"""
    if route not in CONTEXT_ROUTES or body is None:
        return {}
    try:
        answer = json.loads(body)
    except ValueError:
        return {}
    if not isinstance(answer, dict):
        return {}
    facts: dict[str, Any] = {}
    if route == COMPANY_CONTEXT:
        budget, used = answer.get("context_pack"), "chars"
    else:
        budget, used = answer.get("budget"), "used_chars"
        try:
            facts["context_pack_id"] = str(UUID(answer.get("context_pack_id")))
        except (TypeError, ValueError, AttributeError):
            pass
        coverage = answer.get("coverage")
        if isinstance(coverage, dict):
            answered = {name: item["answered"] for name, item in coverage.items()
                        if _QUESTION.fullmatch(name) and isinstance(item, dict) and isinstance(item.get("answered"), bool)}
            if answered:
                facts["coverage"] = answered
    if isinstance(budget, dict):
        for key, given in (("used_chars", used), ("max_chars", "max_chars")):
            if _count(budget.get(given)) is not None:
                facts[key] = budget[given]
    return facts


def read(noted: list[dict[str, Any]], *, route: str, status: int, duration_ms: float, body: bytes | None,
         request_id: str | None, rate: float) -> dict[str, Any] | None:
    """一次读（noted 里都是成功又没出回执的事务）记不记：答复是 4xx、5xx 的（提交之后才出错）按失败记，取上下文两条路由
    全记（另带 context_facts），其余空的、慢的、抽中的记，交回并成一行的记录（交给 attributes）；都不是交回 None。
    sampled 总按请求编号照实写，全记的取上下文也不改它，按 sampled 筛出来的还是不偏的样本。"""
    count = returned(status, body)
    context = route in CONTEXT_ROUTES
    budget = READ_BUDGET_MS["context" if context else "read"]
    facts = {"returned": count, "empty": count == 0, "slow": duration_ms > budget, "budget_ms": budget,
             "sampled": sampled(request_id, rate), "sample_rate": rate}
    failed = status >= 400
    if not (failed or context or facts["empty"] or facts["slow"] or facts["sampled"]):
        return None
    if not failed:
        facts.update(context_facts(route, body))
    lines = [item["line"] for item in noted]

    def total(key: str) -> float | None:
        values = [line[key] for line in lines if line.get(key) is not None]
        return round(sum(values), 1) if values else None

    line = {"scope_id": lines[0].get("scope_id"), "pool_wait_ms": total("pool_wait_ms"),
            "lock_wait_ms": total("lock_wait_ms"), "held_ms": total("held_ms"),
            "outcome": error_code(status, body) if failed else "committed", "transactions": len(lines)}
    return {"line": line, "principal_type": noted[0]["principal_type"], "principal_id": noted[0]["principal_id"],
            "read": facts}


def trace_id_for(request_id: str | None, create: Callable[..., str]) -> str:
    """请求编号是 32 位小写十六进制（不是全零）就直接当 trace id，否则用它作种子算一个（create 是 Langfuse.create_trace_id）。"""
    if request_id and _TRACE_ID.match(request_id):
        return request_id
    return create(seed=request_id) if request_id else create()


def parent_of(values: list[str]) -> tuple[str, str] | None:
    """请求里 traceparent 头的值（可能没有或不止一个）指的上游 span：(trace id, span id)。没带、不止一个、不合格的为 None，
    照没有上游 span 办，不报错。"""
    if len(values) != 1:
        return None
    match = _TRACEPARENT.fullmatch(values[0].strip())
    if match is None or (match.group(1) == "00" and match.group(4)):
        return None
    return match.group(2), match.group(3)


def upstream(parent: tuple[str, str] | None, request_id: str | None, noted: Mapping[str, Any],
             table: Mapping[str, str]) -> tuple[str, str] | None:
    """parent_of 解出的上游 span 这一条认不认：trace id 不是这次的请求编号（最后用的那个，不一致说明不是 world-mcp 那样两个头
    带同一个值）、调用方是对照表里登记的服务主体（trace 在它们自己的项目里），都不认，交回 None 照没有上游 span 办。"""
    if parent is None or parent[0] != request_id:
        return None
    if noted.get("principal_type") == "agent" and str(noted.get("principal_id")) in table:
        return None
    return parent


@contextmanager
def _under(parent: tuple[str, str]):
    """在上游 span 下面开 span：从空的 OTel 上下文起，放远端父节点（标成已采样）和 _CLAIM，不带本进程别的上下文。"""
    from opentelemetry import baggage, context, trace

    trace_id, span_id = parent
    remote = trace.NonRecordingSpan(trace.SpanContext(int(trace_id, 16), int(span_id, 16), is_remote=True,
                                                      trace_flags=trace.TraceFlags(trace.TraceFlags.SAMPLED)))
    token = context.attach(baggage.set_baggage(_CLAIM, trace_id, trace.set_span_in_context(remote, context.Context())))
    try:
        yield
    finally:
        context.detach(token)


def callers(text: str) -> tuple[dict[str, str], int]:
    """解析服务主体对照表 `<主体 id>=<名字>,…`：交回 {主体 id: 名字} 和不合格、没用上的项数。"""
    table: dict[str, str] = {}
    ignored = 0
    for entry in (part.strip() for part in text.split(",")):
        if not entry:
            continue
        principal, _, name = (piece.strip() for piece in entry.partition("="))
        try:
            principal = str(UUID(principal))
        except ValueError:
            principal = ""
        if principal and _NAME.match(name):
            table[principal] = name
        else:
            ignored += 1
    return table, ignored


def caller(principal_type: Any, principal_id: Any, table: Mapping[str, str]) -> str | None:
    """caller tag 的名字：人一律 human；Agent 在对照表里用表里的名字，不在是 agent；不知道是谁为 None。"""
    if principal_type == "human":
        return "human"
    if principal_type == "agent":
        return table.get(str(principal_id), "agent")
    return None


def attributes(noted: Mapping[str, Any], *, request_id: str | None, method: str, route: str, status: int,
               duration_ms: float, table: Mapping[str, str]) -> dict[str, Any]:
    """一条 span 交给 SDK 的全部内容：名字、user、tags、metadata、level、status_message。只有标识、状态与耗时，没有正文。
    失败的事务：请求失败了（status ≥400）是 ERROR；被路由接住、请求照样成功的是 WARNING（待定 5），错误码照记。"""
    line = noted["line"]
    failed = line.get("outcome") != "committed"
    metadata = {"request_id": request_id, "method": method, "route": route, "status": status, "duration_ms": duration_ms,
                **{key: value for key, value in line.items() if key != "outcome"}, **noted.get("read", {})}
    if failed:
        metadata["error_code"] = line.get("outcome")
    principal_id, scope_id = noted.get("principal_id"), line.get("scope_id")
    name = caller(noted.get("principal_type"), principal_id, table)
    return {"name": f"{method} {route}", "user_id": f"{scope_id}/{principal_id}" if principal_id and scope_id else None,
            "tags": [f"caller:{name}"] if name else None, "metadata": metadata,
            "level": ("ERROR" if status >= 400 else "WARNING") if failed else None,
            "status_message": metadata.get("error_code")}


class _SdkLogs(logging.Handler):
    """SDK 与 OTel 的 logger：发送失败的那几行并进追踪的那一次提示（Langfuse 连不上时每批各一两行，只留第一条，其余丢掉）；
    别的照常交给根 logger，和没装这个处理器时一样，不占那一次。"""

    def __init__(self, tracer: "LangfuseTracer") -> None:
        super().__init__(logging.WARNING)
        self.tracer = tracer

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
            if record.name.startswith("opentelemetry") and _SEND_FAILED.search(message):
                self.tracer.warn(f"{record.name}: {message[:200]}")
            else:
                logging.getLogger().handle(record)
        except Exception:  # noqa: BLE001 记日志本身不能出错
            pass


class LangfuseTracer:
    def __init__(self, client: Any, propagate: Callable[..., Any], create_trace_id: Callable[..., str],
                 table: Mapping[str, str] | None = None, read_sample_rate: float = DEFAULT_READ_SAMPLE_RATE) -> None:
        self.client, self.propagate, self.create_trace_id = client, propagate, create_trace_id
        self.table = dict(table or {})
        self.read_sample_rate = read_sample_rate
        self.warned = False
        self._lock = threading.Lock()

    def warn(self, reason: str) -> None:
        with self._lock:  # 只提示一次：Langfuse 一直不可用时不刷屏
            if self.warned:
                return
            self.warned = True
        observability.log("tracing_skipped", reason=reason, note="requests are unaffected; further tracing errors are not shown")

    def quiet_sdk_logs(self) -> None:
        handler = _SdkLogs(self)
        for name in SDK_LOGGERS:
            logger = logging.getLogger(name)
            logger.addHandler(handler)
            logger.propagate = False

    def send(self, noted: list[dict[str, Any]], *, method: str, route: str, status: int, duration_ms: float,
             parent: tuple[str, str] | None = None, body: bytes | None = None, credentialed: bool = False) -> None:
        """请求结束后发 span（upstream 认 parent 就挂在它下面）：出了回执、失败的运行记录各一条；都不是的算一次读，按 read
        的规则至多一条（body 是答复正文，只用来数返回条数、取上下文的编号和数）。没进事务的（noted 为空）只在带了
        Bearer 凭证（credentialed）时按 refused 至多一条。出什么错都只提示一次，不往外抛。"""
        request_id = observability.REQUEST_ID.get()
        try:
            if not noted:
                taken = refused(status, body) if credentialed else None
                items = [taken] if taken else []
            else:
                items = [item for item in noted if recorded(item["line"])]
            if noted and not items:
                taken = read(noted, route=route, status=status, duration_ms=duration_ms, body=body,
                             request_id=request_id, rate=self.read_sample_rate)
                items = [taken] if taken else []
        except Exception as exc:  # noqa: BLE001 追踪的任何错都不能变成请求的错
            self.warn(exc.__class__.__name__)
            return
        for item in items:
            try:
                given = attributes(item, request_id=request_id, method=method, route=route, status=status,
                                   duration_ms=duration_ms, table=self.table)
                above = upstream(parent, request_id, item, self.table)
                where = {} if above else {"trace_context": {"trace_id": trace_id_for(request_id, self.create_trace_id)}}
                with (_under(above) if above else nullcontext(),
                      self.propagate(user_id=given["user_id"], tags=given["tags"])):
                    observation = self.client.start_observation(
                        **where, name=given["name"], as_type="span", metadata=given["metadata"], level=given["level"],
                        status_message=given["status_message"])
                observation.end()
            except Exception as exc:  # noqa: BLE001 追踪的任何错都不能变成请求的错
                self.warn(exc.__class__.__name__)

    def shutdown(self) -> None:
        """发完缓冲里的 span（SDK 先刷 span，上限 30 秒）；出错只提示。"""
        try:
            self.client.shutdown()
        except Exception as exc:  # noqa: BLE001
            self.warn(exc.__class__.__name__)


class TraceMiddleware:
    """开了追踪才装（install），在 RequestIdMiddleware 里面一层：每个请求给一个收运行记录的列表，响应发完后把记下的发成 span。"""

    def __init__(self, app: Any, tracer: LangfuseTracer) -> None:
        self.app, self.tracer = app, tracer

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        noted: list[dict[str, Any]] = []
        parent = parent_of([value.decode("latin-1") for key, value in scope["headers"] if key == b"traceparent"])
        carries = credentialed(scope)
        marker = NOTED.set(noted)
        started, status = time.perf_counter(), 500
        # JSON 答复的正文分片（只留引用，不复制），给读数返回条数；不是 JSON、超过 MAX_COUNTED_BODY 的不留（None）。
        chunks: list[bytes] | None = None
        size = 0

        async def send_status(message: dict) -> None:
            nonlocal status, chunks, size
            if message["type"] == "http.response.start":
                status = message["status"]
                kind = dict(message.get("headers") or []).get(b"content-type", b"")
                chunks = [] if kind.split(b";")[0].strip().lower() == b"application/json" else None
            elif message["type"] == "http.response.body" and chunks is not None:
                body = message.get("body", b"")
                size += len(body)
                if size > MAX_COUNTED_BODY and getattr(scope.get("route"), "path", None) not in CONTEXT_ROUTES:
                    chunks = None
                else:
                    chunks.append(body)
            await send(message)

        try:
            await self.app(scope, receive, send_status)
        finally:
            NOTED.reset(marker)
            if noted or (carries and status in PRE_TRANSACTION):
                route = route_of(scope)
                self.tracer.send(noted, method=scope["method"], route=route, status=status,
                                 duration_ms=round((time.perf_counter() - started) * 1000, 1), parent=parent,
                                 body=None if chunks is None else b"".join(chunks), credentialed=carries)


def route_of(scope: dict) -> str:
    """span 名与 metadata 里的路由模板：路由过的取它的模板；没走到路由就被拒的（413 在 BodyLimitMiddleware 里拒）按 app 的
    路由表找完全匹配的那条，名字里不带实际 id；都匹配不上、匹配时出了错的用原始 path（C8：不往外抛）。"""
    route = scope.get("route")
    if route is None:
        try:
            from starlette.routing import Match

            route = next((candidate for candidate in getattr(scope.get("app"), "routes", ())
                          if candidate.matches(scope)[0] == Match.FULL), None)
        except Exception:  # noqa: BLE001 追踪的任何错都不能变成请求的错
            route = None
    return getattr(route, "path", None) or scope["path"]


def credentialed(scope: dict) -> bool:
    """这个请求算不算带了凭证（只用来判进事务前被拒的记不记）：见 UNTRACED 上面的说明。"""
    path = scope["path"]
    if not path.startswith("/v1/") or path in UNTRACED:
        return False
    for key, value in scope["headers"]:
        if key == b"authorization":
            text = value.decode("latin-1")
            return text.startswith("Bearer ") and bool(text[7:].strip())
    return False


def _off(reason: str) -> None:
    observability.log("tracing_off", reason=reason)
    return None


def _release() -> str | None:
    try:
        return package_metadata.version("tkos-memory-service")
    except package_metadata.PackageNotFoundError:
        return None


def from_env(environ: Mapping[str, str] = os.environ) -> LangfuseTracer | None:
    """按环境变量建追踪；不开或开不了都交回 None（不装中间件），不让服务起不来。"""
    mode = environ.get(MODE, "").strip()
    if not mode:
        return None
    if mode != "langfuse":
        return _off(f"{MODE} must be langfuse or empty, not {mode[:40]!r}")
    base_url = environ.get(BASE_URL, "").strip().rstrip("/")
    public_key = environ.get(PUBLIC_KEY, "").strip()
    secret_file = environ.get(SECRET_KEY_FILE, "").strip()
    missing = [name for name, value in ((BASE_URL, base_url), (PUBLIC_KEY, public_key), (SECRET_KEY_FILE, secret_file))
               if not value]
    if missing:
        return _off(f"{', '.join(missing)} not set")
    try:
        secret_key = Path(secret_file).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        return _off(f"cannot read {SECRET_KEY_FILE} ({exc.__class__.__name__})")
    if not secret_key:
        return _off(f"{SECRET_KEY_FILE} is empty")
    try:
        from langfuse import Langfuse, propagate_attributes
        from opentelemetry.sdk.trace import TracerProvider
    except ImportError:
        return _off("the tracing extra (langfuse) is not installed")
    table, ignored = callers(environ.get(CALLERS, ""))
    rate, bad_rate = sample_rate(environ.get(READ_SAMPLE_RATE, ""))
    try:
        client = Langfuse(public_key=public_key, secret_key=secret_key, base_url=base_url, timeout=5,
                          environment=environ.get(ENVIRONMENT, "").strip() or None, release=_release(),
                          tracer_provider=TracerProvider())
    except Exception as exc:  # noqa: BLE001
        return _off(f"the Langfuse client did not start ({exc.__class__.__name__})")
    tracer = LangfuseTracer(client, propagate_attributes, Langfuse.create_trace_id, table, rate)
    tracer.quiet_sdk_logs()
    observability.log("tracing_on", base_url=base_url, callers=sorted(set(table.values())), ignored_callers=ignored,
                      read_sample_rate=rate, read_sample_rate_ignored=bad_rate)
    return tracer


def install(app: Any, environ: Mapping[str, str] = os.environ) -> LangfuseTracer | None:
    """开了追踪就给 app 装 TraceMiddleware，并在 app 关闭时（lifespan 收尾）发完缓冲。要在 RequestIdMiddleware 之前调
    （后加的在外层），请求编号才已经定了。"""
    tracer = from_env(environ)
    if tracer is None:
        return None
    app.add_middleware(TraceMiddleware, tracer=tracer)
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: Any):
        try:
            async with original(application) as state:
                yield state
        finally:
            tracer.shutdown()

    app.router.lifespan_context = lifespan
    return tracer
