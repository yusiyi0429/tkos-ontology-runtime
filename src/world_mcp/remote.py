"""world-mcp-remote：world 自己提供的 MCP，传输是 Streamable HTTP（ADR-0017 决定一，#262）。

只挂本人应用 /app/mcp（ADR-0018）与它的受保护资源元数据。远程老入口 /mcp 2026-11-18 19:22（UTC+8）下线（A13），
它和它的元数据不再挂，进程答 404（经 nginx 是 410）；本机 stdio 入口 world-mcp 不受影响。

仍是 HTTP 面的薄壳（ADR-0004）：本进程不持任何凭证，每个会话用调用者自己带来的 Bearer 转到 HTTP 面；工具、参数校验、
写入的 prepare 再 commit 与运行日志，和本机 stdio 入口是同一份（server.WorldTools）。
- 认凭证：每个 HTTP 请求都带调用者的 Bearer 问一次 GET /v1/whoami。人与 Agent、完整与只读都收；无效、过期、吊销、
  主体没有生效指派都是 401，带 WWW-Authenticate 指向受保护资源元数据（RFC 9728），客户端据此去登录（授权服务另做）。
  HTTP 面连不上或答非所问是 503，不让客户端以为要重新登录。成功的认证核对 runtime-api 不出 trace（11/19 定），
  失败的照旧记。
- 会话绑定凭证：mcp 库按 (client_id, subject) 把会话绑到开它的那枚凭证上，换一枚凭证拿同一个会话 id 是 404。
  client_id 取凭证的 SHA-256，subject 是 <scope>/<主体>。
- 选面：WORLD_CONTRACT_VERSION 默认 auto，用调用者的凭证列一个对象，按 scope 认契约版本；本人应用只有 0.3 的面，
  0.2 的 scope 没有工具；只读凭证只留读工具。选出 0.3 的面后再用这枚凭证问一次 GET /v1/world-app/source-notifications/
  connection（A29）：只有明确答 200 且 status 是 not_configured（公司没配飞书适配），tools、reads、posts 才去掉那 11 个
  来源提醒工具；别的答复、答忙、连不上都照旧全列，也不让选面失败。选出来的面按凭证（摘要）与访问级别记 10 分钟
  （FACE_SECONDS），只记面、不带凭证（D5：Claude Code 走 MCP 2026-07-28，没有会话，不记的话每个请求都多列一次对象，
  runtime-api 那边各成一条独立的根 trace）。提醒连接这一问和列对象一样不在工具调用里，不带 X-Request-ID 与 traceparent，
  runtime-api 那边也可能各成一条根 trace；它随面一起记，同一凭证 10 分钟至多一次。
  认不出 scope 的版本时这次没有工具，调用报 CONTRACT_UNKNOWN；列对象时
  HTTP 面答忙，调用报 SERVICE_BUSY 并带要等的秒数。这两种都不记，下次列工具或调用时再认。服务端和 MCP 是同一个版本，
  不比客户端版本（#233 的提示只给本机入口）。
- 选组（#25，toolsets 模块）：查询参数 toolsets 或请求头 X-World-Toolsets 给逗号分隔的组名，不给是全部。每个请求进
  /app/mcp 时解析一次，组名不认识或两处都给就答 400 INVALID_TOOLSETS，不进 MCP；选出的面（按凭证记的那份）再按组过滤，
  所以换组不用重选面。world 插件给 Codex 的 mcp.json 带请求头选 default，地址不变：Codex 按服务名与地址存登录令牌，
  改地址要重新登录，World Capture 的后台轮也按这个地址找令牌。
- 追踪的 sessionId（Langfuse 的会话分组，D5、O4）：tools/call 的 _meta 带 threadId（Codex 有，同一次对话不变；没有
  就看 x-codex-turn-metadata.thread_id）的，取 sha256(<scope>/<主体>、threadId) 的前 16 位，原始 threadId 不往外写；
  都没有的（Claude Code），同一主体、同一客户端，距上一次调用不超过 15 分钟（SESSION_GAP_SECONDS）沿用上一个，
  超过了另开一个随机的。这张表在进程里，有条数上限，重启从头记。
- 运行日志同本机入口，按 UTC 日一个文件，各个 Connection（老协议是一个会话，2026-07-28 是一个请求）追加同一个，
  按 session 分得开，另记调用的主体。每个 Connection 第一次列工具时另记一行 tools/list：主体、客户端、凭证的访问级别、契约版本和交给客户端的工具个数
  与名单（排序），不占调用序号，再列不记。
  只留 30 天（ADR-0017 决定六；WORLD_MCP_LOG_RETENTION_DAYS 可改）：开新会话时顺手删掉最后写入早于这个天数的
  文件，至多一小时查一次。
- 转发时 User-Agent 是 world-mcp-remote/<包版本>，后面带握手时客户端报的名字与版本，凭证使用采样分得出客户端。

环境变量：
- WORLD_API_URL：HTTP 面的内部地址；
- WORLD_PUBLIC_URL：对外地址，例如 https://world.example.com。受保护资源是 <对外地址>/app/mcp，授权服务是对外地址本身；
- WORLD_CONTRACT_VERSION：world/0.2、world/0.3 或 auto，默认 auto；
- WORLD_MCP_LOG_DIR：运行日志目录，默认 artifacts/world-mcp-runs；
- WORLD_MCP_LOG_RETENTION_DAYS：运行日志留几天，默认 30；
- WORLD_MCP_HOST、WORLD_MCP_PORT：监听地址，默认 127.0.0.1:8020；
- 追踪（发到 Langfuse，默认关）：WORLD_MCP_TRACING 与 WORLD_LANGFUSE_*，见 tracing 模块。trace 的入口
  记作 app；开了的，工具调用转给 HTTP 面的请求带 X-Request-ID（就是这次的 trace id）。
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime
import time
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
from typing import Any
from urllib.parse import urlsplit
import weakref

import httpx
from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.connection import Connection
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from memory_service_runtime.governed.errors import GovernedError
from world_cli import user_agent
from world_cli.cli import AUTO, listed_contract

from . import toolsets, tracing
from .server import (CONTRACT_VERSIONS, LOG_RETENTION_DAYS, Face, WorldTools, _error, face_for, log_retention_days,
                     narrowed, prune_run_logs)
from .application import (NOTIFICATION_CONNECTION, ApplicationRunLog, ApplicationTools, face as application_face,
                          without_notifications)
from .tracing import Tracer

TOOL = "world-mcp-remote"
RECHECK_SECONDS = 3600
# 没有对话标识时按「同一主体、同一客户端，相邻调用间隔」分段。O4 生产实测：对话类相邻调用落在 10–30 分钟的只有 2.9%，
# 这一段里怎么取都差不多；采集后台约每 30–37 分钟一轮，取 15 分钟有一倍余量，不会把相邻两轮并成一段。
SESSION_GAP_SECONDS = 15 * 60
# 选面结果记多久（D5 定不超过 10 分钟）：到期重选，scope 升级、HTTP 面恢复这类变化能跟上。
FACE_SECONDS = 10 * 60
REMEMBERED = 4096  # 上面两张表各至多记这么多条，满了先删最旧的


class WorldUnavailable(Exception):
    """HTTP 面连不上或答非所问：认不了凭证，但也不是凭证的错。HTTP 面自己说忙（503 SERVICE_BUSY）时带着它要求等的秒数。"""

    def __init__(self, reason: str, retry_after: int | None = None) -> None:
        super().__init__(reason)
        self.retry_after = retry_after


def _busy(seconds: int | None) -> dict:
    """本层自己答的忙，和 HTTP 面答忙同形：retry 两句取自同一份 RETRY 登记（governed/errors.py）。"""
    return GovernedError("SERVICE_BUSY", "world is busy; retry later.", retry_after=seconds).body()


def _busy_seconds(response: httpx.Response) -> int | None:
    """HTTP 面答 503 SERVICE_BUSY 时它要求等的秒数；别的答复为 None。"""
    try:
        error, wait = response.json()["error"], int(response.headers["Retry-After"])
    except (ValueError, KeyError, TypeError):
        return None
    busy = response.status_code == 503 and isinstance(error, dict) and error.get("code") == "SERVICE_BUSY"
    return wait if busy and wait > 0 else None


def _expires(value: Any) -> int | None:
    try:
        return int(datetime.fromisoformat(value).timestamp()) if isinstance(value, str) else None
    except ValueError:
        return None


class WorldTokens:
    """mcp 库的 TokenVerifier：凭证就是 world 的凭证，由 HTTP 面的 whoami 认（ADR-0017 决定二、五）。"""

    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http
        # 凭证摘要 → 会话握手后的 User-Agent。认凭证这一路也带上，凭证使用采样才分得出客户端：
        # 采样每分钟一次，先到的多半就是这次 whoami。会话建起来之前只报本工具名与版本。
        self.agents: dict[str, str] = {}

    async def verify_token(self, token: str) -> AccessToken | None:
        digest = hashlib.sha256(token.encode()).hexdigest()
        headers = {"Authorization": f"Bearer {token}", "User-Agent": self.agents.get(digest) or user_agent(TOOL)}
        try:
            response = await self.http.get("/v1/whoami", headers=headers)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise WorldUnavailable(exc.__class__.__name__) from exc
        if response.status_code in (401, 403):
            return None
        try:
            body = response.json() if response.status_code == 200 else None
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise WorldUnavailable(f"whoami answered HTTP {response.status_code}", _busy_seconds(response))
        principal = body.get("principal") if isinstance(body.get("principal"), dict) else {}
        credential = body.get("credential") if isinstance(body.get("credential"), dict) else {}
        scope = body.get("scope") if isinstance(body.get("scope"), dict) else {}
        if principal.get("principal_type") not in ("human", "agent"):
            return None
        return AccessToken(token=token, client_id=digest, scopes=[],
                           expires_at=_expires(credential.get("expires_at")),
                           subject=f"{scope.get('scope_id')}/{principal.get('principal_id')}",
                           claims={"access_level": credential.get("access_level"),
                                   "display_name": principal.get("display_name")})


class _Bearer:
    """一个会话对共享连接池的视图：每个请求带上这个会话的凭证与 User-Agent。WorldTools 只用 get 与 post。"""

    def __init__(self, http: httpx.AsyncClient, token: str, agent: str) -> None:
        self.http, self.headers = http, {"Authorization": f"Bearer {token}", "User-Agent": agent}

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.http.get(url, headers=self.headers, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.http.post(url, headers=self.headers, **kwargs)


async def _notifications_unconfigured(http: _Bearer) -> bool:
    """A29：公司明确没配飞书适配，即提醒连接答 200、正文是对象且 status 为 not_configured。别的答复、答忙、连不上都不算。"""
    try:
        response = await http.get(NOTIFICATION_CONNECTION)
        body = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return False
    return isinstance(body, dict) and body.get("status") == "not_configured"


class _Recent:
    """进程内的小表：每项记下放进来的时刻，最旧的在前；取之前先删掉过了 ttl 秒的，放进去时删掉超出 cap 条的。"""

    def __init__(self, ttl: float, cap: int, clock: Callable[[], float]) -> None:
        self.ttl, self.cap, self.clock = ttl, cap, clock
        self.items: OrderedDict[Any, tuple[float, Any]] = OrderedDict()

    def get(self, key: Any) -> Any:
        now = self.clock()
        while self.items and now - next(iter(self.items.values()))[0] > self.ttl:
            self.items.popitem(last=False)
        entry = self.items.get(key)
        return entry[1] if entry else None

    def put(self, key: Any, value: Any) -> None:
        self.items[key] = (self.clock(), value)
        self.items.move_to_end(key)
        while len(self.items) > self.cap:
            self.items.popitem(last=False)


def _thread(meta: Mapping[str, Any] | None) -> str | None:
    """tools/call 的 _meta 里的对话标识：threadId，没有就是 x-codex-turn-metadata.thread_id（Codex 0.167 实测都带，O4）。
    两个都是客户端自己的扩展键，不在 MCP 规范里，换版可能没有；不是非空字符串就当没有。"""
    meta = meta or {}
    turn = meta.get("x-codex-turn-metadata")
    for thread in (meta.get("threadId"), turn.get("thread_id") if isinstance(turn, dict) else None):
        if isinstance(thread, str) and thread:
            return thread
    return None


def _token(ctx: ServerRequestContext) -> AccessToken:
    user = ctx.request.scope.get("user") if isinstance(ctx.request, Request) else None
    if not isinstance(user, AuthenticatedUser):  # 认证中间件挡在前面，走不到这里；防的是装配错
        raise RuntimeError("remote MCP request without an authenticated user")
    return user.access_token


SELECTED = "world.toolsets"  # 请求 scope 里放 _Toolsets 解析出的选组


class _Toolsets:
    """/app/mcp 的入口：选组在这里解析一次，放进请求的 scope；写错了答 400，不进 MCP。"""

    def __init__(self, app: Starlette) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        request = Request(scope)
        given = [raw for raw in (request.query_params.get(toolsets.QUERY), request.headers.get(toolsets.HEADER))
                 if raw is not None]
        try:
            if len(given) > 1:
                raise toolsets.InvalidToolsets(f"give toolsets either as ?{toolsets.QUERY}= or in the "
                                               f"{toolsets.HEADER} header, not both.")
            scope[SELECTED] = toolsets.parse(given[0] if given else None)
        except toolsets.InvalidToolsets as exc:
            response = JSONResponse({"error": {"code": "INVALID_TOOLSETS", "message": str(exc)}}, status_code=400)
            return await response(scope, receive, send)
        await self.app(scope, receive, send)


class RemoteTools:
    """按 Connection 分派：每个 Connection 第一次用到时建 ApplicationTools，之后沿用，Connection 没了随之回收。
    选面结果按凭证、追踪的 sessionId 按主体加客户端，各记在进程级的表里（clock 给这两张表计时，测试换成假的）。"""

    def __init__(self, http: httpx.AsyncClient, log_dir: Path, version: str, tokens: WorldTokens | None = None,
                 tracer: Tracer | None = None, clock: Callable[[], float] = time.monotonic,
                 keep_days: int = LOG_RETENTION_DAYS) -> None:
        self.http, self.log_dir, self.version, self.tokens, self.keep_days = http, log_dir, version, tokens, keep_days
        self.tracer = tracer or Tracer()
        self.connections: weakref.WeakKeyDictionary[Connection, WorldTools | None] = weakref.WeakKeyDictionary()
        self.sessions = _Recent(SESSION_GAP_SECONDS, REMEMBERED, clock)  # (主体, 客户端名) → sessionId
        self.faces = _Recent(FACE_SECONDS, REMEMBERED, clock)  # (凭证摘要, 访问级别) → Face
        self.pruned_at = 0.0

    def prune(self, now: float | None = None) -> None:
        """删掉 keep_days 天前的运行日志；至多一小时查一次。"""
        now = time.time() if now is None else now
        if now - self.pruned_at < RECHECK_SECONDS:
            return
        self.pruned_at = now
        prune_run_logs(self.log_dir, self.keep_days, now)

    async def tools_for(self, ctx: ServerRequestContext) -> WorldTools | None:
        # mcp 2.2 的 ServerSession 每个请求新建一个，按它记永远认不出同一会话；跨请求不变的是它背后的 Connection。
        # 老协议（Codex 的 2025-06-18）一个会话一个 Connection，这里命中；2026-07-28（Claude Code）每个请求一个新
        # Connection，从不命中，每次都用这次请求的凭证新建，跨请求省下的只有选面（faces）。
        connection = ctx.session._connection
        if connection in self.connections:
            return self.connections[connection]
        token = _token(ctx)
        params = ctx.session.client_params
        reported = f" ({params.client_info.name[:80]} {params.client_info.version[:80]})" if params else ""
        agent = user_agent(TOOL) + reported
        if self.tokens is not None:
            self.tokens.agents[token.client_id] = agent
        http = _Bearer(self.http, token.token, agent)
        face = await self.face(http, token.client_id, (token.claims or {}).get("access_level"))
        face = face and toolsets.selected(face, ctx.request.scope.get(SELECTED))
        self.prune()
        tools = face and ApplicationTools(http, ApplicationRunLog(self.log_dir, face, principal=token.subject),  # type: ignore[arg-type]
                                          face, tracer=self.tracer, channel="app",
                                          principal_name=(token.claims or {}).get("display_name"))
        if tools is not None:  # 认不出就下次再认：scope 后来有了对象、HTTP 面恢复，同一会话照样能用
            self.connections[connection] = tools
        return tools

    async def face(self, http: _Bearer, credential: str, level: Any) -> Face | None:
        """选面，按凭证摘要与访问级别记 FACE_SECONDS。只记面本身（工具与端点），转发照旧用这次请求的 _Bearer；
        认凭证在这之前、每个请求都做，吊销了的到不了这里。选不出（None）和 HTTP 面答忙（抛出）都不记。"""
        key = (credential, level)
        remembered = self.faces.get(key)
        if remembered is not None:
            return remembered
        selected = face_for(self.version)
        if self.version == AUTO:
            try:
                listed = await http.get("/v1/world/objects", params={"limit": 1})
            except (httpx.HTTPError, httpx.InvalidURL):
                listed = None
            busy = listed is not None and _busy_seconds(listed)
            if busy:
                raise WorldUnavailable("listing objects answered busy", busy)
            selected = face_for((listed is not None and listed_contract(listed)) or "")
        selected = application_face(selected) if selected and selected.contract_version == "world/0.3" else None
        if selected is None:
            return None
        selected = narrowed(selected, level)
        if await _notifications_unconfigured(http):
            selected = without_notifications(selected)
        self.faces.put(key, selected)
        return selected

    def session(self, ctx: ServerRequestContext, params: types.CallToolRequestParams) -> str:
        """这次工具调用的追踪 sessionId（见模块说明）。按时间分段的那张表只在真要调工具时才动。"""
        subject = _token(ctx).subject
        thread = _thread(params.meta)
        if thread is not None:
            return hashlib.sha256(f"{subject}\n{thread}".encode()).hexdigest()[:16]
        client = ctx.session.client_params
        key = (subject, client.client_info.name if client else "")
        session = self.sessions.get(key) or secrets.token_hex(8)
        self.sessions.put(key, session)  # 刷新时刻：间隔按距上一次调用算
        return session

    async def list_tools(self, ctx: ServerRequestContext, params: types.PaginatedRequestParams | None) -> types.ListToolsResult:
        try:
            tools = await self.tools_for(ctx)
        except WorldUnavailable:
            tools = None
        if tools is None:
            return types.ListToolsResult(tools=[])
        result = await tools.list_tools(ctx, params)
        client = ctx.session.client_params
        tools.log.listed([tool.name for tool in result.tools],
                         client and {"name": client.client_info.name, "version": client.client_info.version},
                         (_token(ctx).claims or {}).get("access_level"))
        return result

    async def call_tool(self, ctx: ServerRequestContext, params: types.CallToolRequestParams) -> types.CallToolResult:
        try:
            tools = await self.tools_for(ctx)
        except WorldUnavailable as exc:
            text = json.dumps(_busy(exc.retry_after), ensure_ascii=False)
            return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=True)
        if tools is None:
            text = _error("CONTRACT_UNKNOWN", "Could not tell this scope's contract version (world/0.2 or 0.3); "
                                              "the scope may have no objects yet.")
            return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=True)
        return await tools.call_tool(ctx, params, session=self.session(ctx, params))


async def _unavailable(request: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, WorldUnavailable) and exc.retry_after:
        # 认凭证这一步最先撞上忙：忙就照实说并转交 Retry-After，不说成连不上。
        return JSONResponse(_busy(exc.retry_after), status_code=503, headers={"Retry-After": str(exc.retry_after)})
    if isinstance(exc, WorldUnavailable):
        return JSONResponse({"error": {"code": "HTTP_UNAVAILABLE", "message": "world is unavailable; try again."}},
                            status_code=503)
    return JSONResponse({"error": {"code": "INTERNAL", "message": "internal error"}}, status_code=500)


def _channel(api_url: str, public_url: str, log_dir: Path, version: str, tracer: Tracer | None = None,
             keep_days: int = LOG_RETENTION_DAYS) -> Starlette:
    public = public_url.rstrip("/")
    http = httpx.AsyncClient(base_url=api_url.rstrip("/"), timeout=60, event_hooks=tracing.REQUEST_HOOKS)
    tokens = WorldTokens(http)
    tools = RemoteTools(http, log_dir, version, tokens, tracer, keep_days=keep_days)
    # /app/mcp 不带 instructions：Codex 把它摊进插件每个工具的字节预算，545 字节就让 62 个工具只剩 43 个（openai/codex#44308）。
    # 准备、确认、提交与读回的做法和服务忙怎么办，world 插件的技能里都有。
    server = Server("world-app", instructions=None, on_list_tools=tools.list_tools,
                    on_call_tool=tools.call_tool)
    host = urlsplit(public).netloc
    path = "/app/mcp"
    app = server.streamable_http_app(
        streamable_http_path=path,
        # 令牌就是 world 的凭证，受众是整个 world（ADR-0017 决定五），不按 /app/mcp 这个资源再核一次。
        auth=AuthSettings(issuer_url=public, resource_server_url=f"{public}{path}", required_scopes=[],
                          validate_token_resource=False),
        token_verifier=tokens,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[host, "127.0.0.1:*", "localhost:*"], allowed_origins=[public]),
    )
    # 认凭证时连不上 HTTP 面，异常从认证中间件抛出，只有服务器错误这一层接得住：答 503。
    app.add_exception_handler(Exception, _unavailable)
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        try:
            async with original_lifespan(application):
                yield
        finally:
            await http.aclose()

    app.router.lifespan_context = lifespan
    return app


def create_app(api_url: str, public_url: str, log_dir: Path, version: str = AUTO,
               tracer: Tracer | None = None, keep_days: int = LOG_RETENTION_DAYS) -> Starlette:
    """/app/mcp 与它的受保护资源元数据，别的路径一律 404（/mcp 已下线）。追踪在进程退出时收尾。
    运行日志照旧写在 log_dir/application（/mcp 在时 log_dir 本身归它），换版前后同一处。"""
    tracer = tracer or Tracer()
    application = _channel(api_url, public_url, log_dir / "application", version, tracer=tracer, keep_days=keep_days)

    @asynccontextmanager
    async def lifespan(_app):
        async with AsyncExitStack() as stack:
            stack.callback(tracer.shutdown)  # 最先登记、最后执行：通道关了再把缓冲里的 trace 发完
            await stack.enter_async_context(application.router.lifespan_context(application))
            yield

    return Starlette(routes=[
        Route("/app/mcp", _Toolsets(application), methods=["GET", "POST", "DELETE"]),
        Route("/.well-known/oauth-protected-resource/app/mcp", application, methods=["GET"]),
    ], lifespan=lifespan)


def main() -> None:
    api_url = os.environ.get("WORLD_API_URL", "").strip()
    public_url = os.environ.get("WORLD_PUBLIC_URL", "").strip()
    if not api_url or not public_url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        print(f"{TOOL} needs WORLD_API_URL and an https WORLD_PUBLIC_URL.", file=sys.stderr)
        raise SystemExit(2)
    version = os.environ.get("WORLD_CONTRACT_VERSION", "").strip() or AUTO
    if version != AUTO and (version == CONTRACT_VERSIONS[0] or face_for(version) is None):  # 0.1 不上远程
        print(f"{TOOL}: WORLD_CONTRACT_VERSION must be {' or '.join((*CONTRACT_VERSIONS[1:], AUTO))}.",
              file=sys.stderr)
        raise SystemExit(2)
    log_dir = Path(os.environ.get("WORLD_MCP_LOG_DIR") or "artifacts/world-mcp-runs")
    keep_days = log_retention_days()
    import uvicorn

    uvicorn.run(create_app(api_url, public_url, log_dir, version, tracing.from_env(), keep_days=keep_days),
                host=os.environ.get("WORLD_MCP_HOST", "127.0.0.1"),
                port=int(os.environ.get("WORLD_MCP_PORT", "8020")), access_log=False)


if __name__ == "__main__":
    main()
