"""runtime-api 的追踪（A23）：出了回执或失败的治理事务，各发一条只有元数据的 span 到 Langfuse，默认关。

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
- 缺一项、私钥文件读不了或是空的、没装 tracing extra、SDK 起不来：记一行 tracing_off，服务照常，不追踪。

记什么（一条 span 对一行 governed_transaction 运行记录）：
- 事务提交且出了回执（db.record_action 记下的，含重放）的、事务失败（运行记录的 outcome 不是 committed）的，各一条；
  成功又没出回执的（读、prepare）不记。一个请求里有几个这样的事务就几条（来源导入会有多条），都在同一个 trace 里。
- 有上游 span（请求带了一个合格的 traceparent，见 parent_of，且 upstream 认它）：父节点取它，span 开在 OTel 的远端父上下文里，
  不经 SDK 的 trace_context（SDK 5.2.0 经那里开的一律标成 trace 的开头，Langfuse 就拿这条的名字当 trace 名，A23 问题 a）。
  上游的采样位不看，回执和失败照样记；baggage 头一律不收，调用方改不了这里的 tags、user、trace 名。
- 没有上游 span（没带、带了不止一个、不合格的、trace id 不是请求编号的、对照表里的服务主体带来的 traceparent 都算没有）：
  请求编号（observability.REQUEST_ID：收下的
  X-Request-ID，或中间件自己生成的 32 位十六进制）是 32 位小写十六进制就直接当 trace id，否则用
  Langfuse.create_trace_id(seed=请求编号)，这条就是 trace 的开头。全零的不算（OTel 认它无效，span 会落进随机的新 trace）。
- span 名是「方法 路由模板」，例如 POST /v1/actions；user 是 <scope>/<主体>（同 world-mcp）；tags 只有 caller:<名字>：
  对照表里的 Agent 主体用表里的名字，其余 Agent 是 agent，人一律是 human（不写人名，对照表也不改人的）；认证没过、
  不知道是谁的不打 tag、不记 user。
- input、output 不记。metadata 是请求编号、方法、路由模板、状态码、请求耗时，加运行记录那一行（scope、动作类型、回执 id、
  效果任务 id、是否重放、等连接、等锁、持锁耗时）；失败的另记错误码（运行记录的 outcome，不记 message、detail），
  level 是 ERROR。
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
from importlib import metadata as package_metadata
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Mapping
from uuid import UUID

from memory_service_runtime import observability

MODE, CALLERS = "TKOS_RUNTIME_API_TRACING", "TKOS_RUNTIME_API_TRACING_CALLERS"
BASE_URL, PUBLIC_KEY, SECRET_KEY_FILE = "TKOS_LANGFUSE_BASE_URL", "TKOS_LANGFUSE_PUBLIC_KEY", "TKOS_LANGFUSE_SECRET_KEY_FILE"
ENVIRONMENT = "TKOS_LANGFUSE_ENVIRONMENT"
SDK_LOGGERS = ("langfuse", "opentelemetry")
_TRACE_ID = re.compile(r"(?!0{32}\Z)[0-9a-f]{32}\Z")  # 全零的 OTel 认作无效
# OTel 的 OTLP 导出器与批处理器报发送失败的那几行（重试、放弃、丢批、编码失败、导出抛错、队列满）；别的日志不算。
_SEND_FAILED = re.compile(r"(?i)^(failed to (export|encode)|transient error|dropping span batch|exception while exporting|"
                          r"queue full)")
_NAME = re.compile(r"[a-z0-9-]{1,40}\Z")
# W3C traceparent：版本-trace id-父 span id-标志位，只认小写十六进制。版本 ff、全零的 id 不合格；版本 00 正好四段，
# 更高的版本按规范只取前四段，后面还可以有。
_TRACEPARENT = re.compile(r"(?!ff)([0-9a-f]{2})-(?!0{32})([0-9a-f]{32})-(?!0{16})([0-9a-f]{16})-[0-9a-f]{2}(-.*)?")
# SDK 认的「上游已认领这条 trace」的 baggage 键（langfuse 5.2.0 _client/propagation.py 的 LANGFUSE_TRACE_ID_BAGGAGE_KEY）。
# 不放它，SDK 见本进程里没有父节点，会把挂在远端父节点下的 span 标成本进程的根（is_app_root），Langfuse 照样当 trace 的开头。
_CLAIM = "langfuse_trace_id"

# 本请求里要发的运行记录：TraceMiddleware 在请求开始时放一个空列表，db._governed 每个事务结束时经 note 放进来；
# 没开追踪（没装中间件）时为 None，note 什么都不做。列表跨线程共享（同步路由在线程池里跑，拿到的是同一个对象）。
NOTED: ContextVar[list[dict[str, Any]] | None] = ContextVar("tkos_traced_transactions", default=None)


def note(line: Mapping[str, Any], ctx: Any) -> None:
    """db._governed 每个事务结束时调：line 是那一行 governed_transaction 运行记录，ctx 是认证出的 AuthContext（没过为 None）。
    开了追踪的请求里，出了回执或失败的这一行留到请求结束时发；别的什么都不做。"""
    noted = NOTED.get()
    if noted is None or (line.get("outcome") == "committed" and not line.get("receipt_id")):
        return
    noted.append({"line": dict(line), "principal_type": getattr(ctx, "principal_type", None),
                  "principal_id": getattr(ctx, "principal_id", None)})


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
    """一条 span 交给 SDK 的全部内容：名字、user、tags、metadata、level、status_message。只有标识、状态与耗时，没有正文。"""
    line = noted["line"]
    failed = line.get("outcome") != "committed"
    metadata = {"request_id": request_id, "method": method, "route": route, "status": status, "duration_ms": duration_ms,
                **{key: value for key, value in line.items() if key != "outcome"}}
    if failed:
        metadata["error_code"] = line.get("outcome")
    principal_id, scope_id = noted.get("principal_id"), line.get("scope_id")
    name = caller(noted.get("principal_type"), principal_id, table)
    return {"name": f"{method} {route}", "user_id": f"{scope_id}/{principal_id}" if principal_id and scope_id else None,
            "tags": [f"caller:{name}"] if name else None, "metadata": metadata,
            "level": "ERROR" if failed else None, "status_message": metadata.get("error_code")}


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
                 table: Mapping[str, str] | None = None) -> None:
        self.client, self.propagate, self.create_trace_id = client, propagate, create_trace_id
        self.table = dict(table or {})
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
             parent: tuple[str, str] | None = None) -> None:
        """请求结束后把记下的运行记录各发成一条 span（upstream 认 parent 就挂在它下面）；出什么错都只提示一次，不往外抛。"""
        request_id = observability.REQUEST_ID.get()
        for item in noted:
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
        marker = NOTED.set(noted)
        started, status = time.perf_counter(), 500

        async def send_status(message: dict) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_status)
        finally:
            NOTED.reset(marker)
            if noted:
                route = getattr(scope.get("route"), "path", None) or scope["path"]
                self.tracer.send(noted, method=scope["method"], route=route, status=status,
                                 duration_ms=round((time.perf_counter() - started) * 1000, 1), parent=parent)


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
    try:
        client = Langfuse(public_key=public_key, secret_key=secret_key, base_url=base_url, timeout=5,
                          environment=environ.get(ENVIRONMENT, "").strip() or None, release=_release(),
                          tracer_provider=TracerProvider())
    except Exception as exc:  # noqa: BLE001
        return _off(f"the Langfuse client did not start ({exc.__class__.__name__})")
    tracer = LangfuseTracer(client, propagate_attributes, Langfuse.create_trace_id, table)
    tracer.quiet_sdk_logs()
    observability.log("tracing_on", base_url=base_url, callers=sorted(set(table.values())), ignored_callers=ignored)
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
