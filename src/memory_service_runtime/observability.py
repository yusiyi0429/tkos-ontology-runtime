"""请求 ID 与结构化运行记录。

- 每个 HTTP 请求一行 ``http_request``：方法、路由模板（route_path：没走到路由的按路由表找，找不到的记 UNROUTED）、
  状态与耗时，响应头带回 ``X-Request-ID``。
- 每个治理事务一行 ``governed_transaction``：取连接与等 scope 锁的耗时、持有时长、结果；
  经 /v1/actions 或工作台提交的动作、证据上传，另带回执 id、动作类型与效果任务 id。
  Worker 的任务日志按 task_id 对上。
- 装了读策略的 scope 上，有本应拒绝、降级或扣下内容的读一行 ``governed_read_policy``：读面、模式（shadow 或 enforce）、
  主体与对象、事件的 id 与条数（world_read_policy，ADR-0029）。

日志只写标识符、路由模板与耗时，不写请求体、查询串、凭证、SQL 或业务内容。
"""
from __future__ import annotations

from contextvars import ContextVar
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import sys
import time
from typing import Any
import uuid

LOGGER = logging.getLogger("world.runtime")
REQUEST_ID: ContextVar[str | None] = ContextVar("world_request_id", default=None)
# 给凭证使用采样与追踪（直调请求节点的 client，tracing.CLIENT_CHARS），不进运行日志，也不参与身份与权限判断。
USER_AGENT: ContextVar[str | None] = ContextVar("world_user_agent", default=None)
_ACCEPTED = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
# 设了 WORLD_RUNTIME_LOG_DIR 时另写一份到卷里，换版重建容器也留得下；最多 10 个文件、各 50 MiB。
# 轮转只在单进程里安全：只给 runtime-api 设，不给 Worker。
LOG_FILE_BYTES = 50 * 1024 * 1024
LOG_FILE_COUNT = 10
# 配不上任何路由的请求（404、路由之前按长度拒的 413）在运行记录与 trace 里的路由名：原始 path 是调用方写的，可能带着实际 id。
UNROUTED = "<unrouted>"


def route_path(scope: dict) -> str:
    """运行记录与 trace 共用的路由名：路由过的取它的模板；没走到路由就答了的（413 在 BodyLimitMiddleware 里拒）按 app 的
    路由表找完全匹配的那条，没有就取第一条只差方法的（同 Starlette 选 405 的那条）；都匹配不上、匹配时出了错的是 UNROUTED，不用原始 path，也不往外抛。
    include_router 装进来的路由在 app.routes 顶层是一组（FastAPI 0.141 起是没有 .path 的 _IncludedRouter），要用
    fastapi.routing.iter_route_contexts 展开成一条条带完整前缀的路由再配。"""
    route = scope.get("route")
    if route is None:
        try:
            from fastapi.routing import iter_route_contexts
            from starlette.routing import Match

            routes = list(iter_route_contexts(getattr(scope.get("app"), "routes", ())))
            matches = [(candidate, candidate.matches(scope)[0]) for candidate in routes]
            route = next((candidate for candidate, match in matches if match == Match.FULL),
                         next((candidate for candidate, match in matches if match == Match.PARTIAL), None))
        except Exception:  # noqa: BLE001 记日志、追踪的错都不能变成请求的错
            route = None
    return getattr(route, "path", None) or UNROUTED


def log(event: str, **fields: Any) -> None:
    LOGGER.info(json.dumps({"event": event, "request_id": REQUEST_ID.get(), **fields},
                           ensure_ascii=False, separators=(",", ":"), default=str))


def ensure_handler() -> None:
    """进程没给 world.runtime 配日志时，挂一个写 stderr 的处理器（设了日志目录再加一个轮转文件），每行就是一条 JSON。"""
    if not LOGGER.handlers:
        handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
        log_dir = os.environ.get("WORLD_RUNTIME_LOG_DIR", "").strip()
        if log_dir:
            handlers.append(RotatingFileHandler(os.path.join(log_dir, "runtime-api.jsonl"), encoding="utf-8",
                                                maxBytes=LOG_FILE_BYTES, backupCount=LOG_FILE_COUNT - 1))
        for handler in handlers:
            handler.setFormatter(logging.Formatter("%(message)s"))
            LOGGER.addHandler(handler)
        LOGGER.setLevel(logging.INFO)
        LOGGER.propagate = False


class RequestIdMiddleware:
    """沿用格式合法的 X-Request-ID，否则新生成；写回响应头，请求结束记一行 http_request。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = dict(scope.get("headers") or []).get(b"x-request-id", b"").decode("latin-1")
        request_id = incoming if _ACCEPTED.match(incoming) else uuid.uuid4().hex
        token = REQUEST_ID.set(request_id)
        client = dict(scope.get("headers") or []).get(b"user-agent", b"").decode("latin-1")
        client_token = USER_AGENT.set("".join(c for c in client if c.isprintable()).strip()[:256] or None)
        started, status = time.perf_counter(), 500

        async def send_with_id(message: dict) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = {**message, "headers": [*message.get("headers", []),
                                                  (b"x-request-id", request_id.encode("latin-1"))]}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            log("http_request", method=scope["method"], path=route_path(scope),
                status=status, duration_ms=round((time.perf_counter() - started) * 1000, 1))
            REQUEST_ID.reset(token)
            USER_AGENT.reset(client_token)
