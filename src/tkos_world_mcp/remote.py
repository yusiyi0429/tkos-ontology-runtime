"""tkos-world-mcp-remote：world 自己提供的 MCP，传输是 Streamable HTTP（ADR-0017 决定一，#262）。

只挂本人应用 /app/mcp（ADR-0018）与它的受保护资源元数据。远程老入口 /mcp 2026-11-18 19:22（UTC+8）下线（A13），
它和它的元数据不再挂，进程答 404（经 nginx 是 410）；本机 stdio 入口 tkos-world-mcp 不受影响。

仍是 HTTP 面的薄壳（ADR-0004）：本进程不持任何凭证，每个会话用调用者自己带来的 Bearer 转到 HTTP 面；工具、参数校验、
写入的 prepare 再 commit 与运行日志，和本机 stdio 入口是同一份（server.WorldTools）。
- 认凭证：每个 HTTP 请求都带调用者的 Bearer 问一次 GET /v1/whoami。人与 Agent、完整与只读都收；无效、过期、吊销、
  主体没有生效指派都是 401，带 WWW-Authenticate 指向受保护资源元数据（RFC 9728），客户端据此去登录（授权服务另做）。
  HTTP 面连不上或答非所问是 503，不让客户端以为要重新登录。成功的认证核对 runtime-api 不出 trace（11/19 定），
  失败的照旧记。
- 会话绑定凭证：mcp 库按 (client_id, subject) 把会话绑到开它的那枚凭证上，换一枚凭证拿同一个会话 id 是 404。
  client_id 取凭证的 SHA-256，subject 是 <scope>/<主体>。
- 选面：每个会话第一次列工具或调用工具时选一次，选出来就沿用。TKOS_WORLD_CONTRACT_VERSION 默认 auto，按 scope 认契约版本；
  本人应用只有 0.3 的面，0.2 的 scope 没有工具；只读凭证只留读工具。认不出 scope 的版本时这次没有工具，调用报 CONTRACT_UNKNOWN；列对象时 HTTP 面答忙，调用报
  SERVICE_BUSY 并带要等的秒数。认不出不记住，下次列工具或调用时再认。服务端和 MCP 是同一个版本，
  不比客户端版本（#233 的提示只给本机入口）。
- 运行日志同本机入口，每个会话一个文件，另记调用的主体。每个会话第一次列工具时另记一行 tools/list：主体、客户端、
  凭证的访问级别、契约版本和交给客户端的工具个数与名单（排序），不占调用序号，再列不记。
  只留 30 天（ADR-0017 决定六）：开新会话时顺手删掉 30 天前的文件，至多一小时查一次。
- 转发时 User-Agent 是 tkos-world-mcp-remote/<包版本>，后面带握手时客户端报的名字与版本，凭证使用采样分得出客户端。

环境变量：
- TKOS_WORLD_API_URL：HTTP 面的内部地址；
- TKOS_WORLD_PUBLIC_URL：对外地址，例如 https://world.example.com。受保护资源是 <对外地址>/app/mcp，授权服务是对外地址本身；
- TKOS_WORLD_CONTRACT_VERSION：tkos.world/0.2、tkos.world/0.3 或 auto，默认 auto；
- TKOS_WORLD_MCP_LOG_DIR：运行日志目录，默认 artifacts/world-mcp-runs；
- TKOS_WORLD_MCP_HOST、TKOS_WORLD_MCP_PORT：监听地址，默认 127.0.0.1:8020；
- 追踪（发到 Langfuse，默认关）：TKOS_WORLD_MCP_TRACING 与 TKOS_LANGFUSE_*，见 tracing 模块。trace 的入口
  记作 app；开了的，工具调用转给 HTTP 面的请求带 X-Request-ID（就是这次的 trace id）。
"""
from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime
import time
import hashlib
import os
from pathlib import Path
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

from tkos_world_cli import user_agent
from tkos_world_cli.cli import AUTO, listed_contract

from . import tracing
from .server import CONTRACT_VERSIONS, Face, WorldTools, _error, face_for, narrowed
from .application import ApplicationRunLog, ApplicationTools, face as application_face
from .tracing import Tracer

TOOL = "tkos-world-mcp-remote"
KEEP_SECONDS, RECHECK_SECONDS = 30 * 86400, 3600


class WorldUnavailable(Exception):
    """HTTP 面连不上或答非所问：认不了凭证，但也不是凭证的错。HTTP 面自己说忙（503 SERVICE_BUSY）时带着它要求等的秒数。"""

    def __init__(self, reason: str, retry_after: int | None = None) -> None:
        super().__init__(reason)
        self.retry_after = retry_after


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


def _token(ctx: ServerRequestContext) -> AccessToken:
    user = ctx.request.scope.get("user") if isinstance(ctx.request, Request) else None
    if not isinstance(user, AuthenticatedUser):  # 认证中间件挡在前面，走不到这里；防的是装配错
        raise RuntimeError("remote MCP request without an authenticated user")
    return user.access_token


class RemoteTools:
    """按会话分派：每个会话第一次用到时选面、建 ApplicationTools，之后沿用；会话结束随之回收。"""

    def __init__(self, http: httpx.AsyncClient, log_dir: Path, version: str, tokens: WorldTokens | None = None,
                 tracer: Tracer | None = None) -> None:
        self.http, self.log_dir, self.version, self.tokens = http, log_dir, version, tokens
        self.tracer = tracer or Tracer()
        self.sessions: weakref.WeakKeyDictionary[Connection, WorldTools | None] = weakref.WeakKeyDictionary()
        self.pruned_at = 0.0

    def prune(self, now: float | None = None) -> None:
        """删掉 30 天前的运行日志；至多一小时查一次。删不掉只提示，不影响调用。"""
        now = time.time() if now is None else now
        if now - self.pruned_at < RECHECK_SECONDS:
            return
        self.pruned_at = now
        try:
            for path in self.log_dir.glob("*.jsonl"):
                if path.stat().st_mtime < now - KEEP_SECONDS:
                    path.unlink()
        except OSError as exc:
            print(f"{TOOL}: old run logs not removed ({exc.__class__.__name__})", file=sys.stderr)

    async def tools_for(self, ctx: ServerRequestContext) -> WorldTools | None:
        # mcp 2.2 的 ServerSession 每个请求新建一个，按它记永远认不出同一会话；跨请求不变的是它背后的 Connection。
        connection = ctx.session._connection
        if connection in self.sessions:
            return self.sessions[connection]
        token = _token(ctx)
        params = ctx.session.client_params
        reported = f" ({params.client_info.name[:80]} {params.client_info.version[:80]})" if params else ""
        agent = user_agent(TOOL) + reported
        if self.tokens is not None:
            self.tokens.agents[token.client_id] = agent
        http = _Bearer(self.http, token.token, agent)
        face = await self.face(http, (token.claims or {}).get("access_level"))
        self.prune()
        tools = face and ApplicationTools(http, ApplicationRunLog(self.log_dir, face, principal=token.subject),  # type: ignore[arg-type]
                                          face, tracer=self.tracer, channel="app",
                                          principal_name=(token.claims or {}).get("display_name"))
        if tools is not None:  # 认不出就下次再认：scope 后来有了对象、HTTP 面恢复，同一会话照样能用
            self.sessions[connection] = tools
        return tools

    async def face(self, http: _Bearer, level: Any) -> Face | None:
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
        selected = application_face(selected) if selected and selected.contract_version == "tkos.world/0.3" else None
        return selected and narrowed(selected, level)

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
            text = _error("SERVICE_BUSY", "world is busy; retry later.", retryable=True, retry_after_seconds=exc.retry_after)
            return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=True)
        if tools is None:
            text = _error("CONTRACT_UNKNOWN", "Could not tell this scope's contract version (tkos.world/0.2 or 0.3); "
                                              "the scope may have no objects yet.")
            return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=True)
        return await tools.call_tool(ctx, params)


async def _unavailable(request: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, WorldUnavailable) and exc.retry_after:
        # 认凭证这一步最先撞上忙：忙就照实说并转交 Retry-After，不说成连不上。
        return JSONResponse({"error": {"code": "SERVICE_BUSY", "message": "world is busy; retry later.",
                                       "retryable": True, "retry_after_seconds": exc.retry_after}},
                            status_code=503, headers={"Retry-After": str(exc.retry_after)})
    if isinstance(exc, WorldUnavailable):
        return JSONResponse({"error": {"code": "HTTP_UNAVAILABLE", "message": "world is unavailable; try again."}},
                            status_code=503)
    return JSONResponse({"error": {"code": "INTERNAL", "message": "internal error"}}, status_code=500)


def _channel(api_url: str, public_url: str, log_dir: Path, version: str, tracer: Tracer | None = None) -> Starlette:
    public = public_url.rstrip("/")
    http = httpx.AsyncClient(base_url=api_url.rstrip("/"), timeout=60, event_hooks=tracing.REQUEST_HOOKS)
    tokens = WorldTokens(http)
    tools = RemoteTools(http, log_dir, version, tokens, tracer)
    # /app/mcp 不带 instructions：Codex 把它摊进插件每个工具的字节预算，545 字节就让 62 个工具只剩 43 个（openai/codex#44308）。
    # 准备、确认、提交与读回的做法和服务忙怎么办，world 插件的技能里都有。
    server = Server("tkos-world-app", instructions=None, on_list_tools=tools.list_tools,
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
               tracer: Tracer | None = None) -> Starlette:
    """/app/mcp 与它的受保护资源元数据，别的路径一律 404（/mcp 已下线）。追踪在进程退出时收尾。
    运行日志照旧写在 log_dir/application（/mcp 在时 log_dir 本身归它），换版前后同一处。"""
    tracer = tracer or Tracer()
    application = _channel(api_url, public_url, log_dir / "application", version, tracer=tracer)

    @asynccontextmanager
    async def lifespan(_app):
        async with AsyncExitStack() as stack:
            stack.callback(tracer.shutdown)  # 最先登记、最后执行：通道关了再把缓冲里的 trace 发完
            await stack.enter_async_context(application.router.lifespan_context(application))
            yield

    return Starlette(routes=[
        Route("/app/mcp", application, methods=["GET", "POST", "DELETE"]),
        Route("/.well-known/oauth-protected-resource/app/mcp", application, methods=["GET"]),
    ], lifespan=lifespan)


def main() -> None:
    api_url = os.environ.get("TKOS_WORLD_API_URL", "").strip()
    public_url = os.environ.get("TKOS_WORLD_PUBLIC_URL", "").strip()
    if not api_url or not public_url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        print(f"{TOOL} needs TKOS_WORLD_API_URL and an https TKOS_WORLD_PUBLIC_URL.", file=sys.stderr)
        raise SystemExit(2)
    version = os.environ.get("TKOS_WORLD_CONTRACT_VERSION", "").strip() or AUTO
    if version != AUTO and (version == CONTRACT_VERSIONS[0] or face_for(version) is None):  # 0.1 不上远程
        print(f"{TOOL}: TKOS_WORLD_CONTRACT_VERSION must be {' or '.join((*CONTRACT_VERSIONS[1:], AUTO))}.",
              file=sys.stderr)
        raise SystemExit(2)
    log_dir = Path(os.environ.get("TKOS_WORLD_MCP_LOG_DIR") or "artifacts/world-mcp-runs")
    import uvicorn

    uvicorn.run(create_app(api_url, public_url, log_dir, version, tracing.from_env()),
                host=os.environ.get("TKOS_WORLD_MCP_HOST", "127.0.0.1"),
                port=int(os.environ.get("TKOS_WORLD_MCP_PORT", "8020")))


if __name__ == "__main__":
    main()
