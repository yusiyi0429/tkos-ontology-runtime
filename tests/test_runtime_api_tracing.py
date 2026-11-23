"""runtime-api 的追踪（memory_service_runtime.tracing，A23）：默认关，不开时什么都不变；开了给有回执或失败的事务的请求、
按空、慢、抽样记下的读、没拿到连接的 503、带凭证进事务前就被拒的，各发一棵树（请求 → 事务 → 阶段，11/17 立项），
节点有真实起止；请求节点记 HTTP 上来回的正文（按路由三档、抹凭证、截断），事务节点记要做什么、结局与表汇总（11/18 定）；
trace id 规则、caller 对照、追踪出错不外抛、Langfuse 连不上只提示一次。

不连数据库、不连真 Langfuse：治理事务走真的 db._governed 与 db.acquire_fence，连接是假的（同 test_service_busy，另装一份
pg_stat_xact_user_tables），认证换成按 token 给身份；Langfuse 用记下树的假发送端，或本进程起的假服务（真 SDK 发 OTLP 给它）、
一个没人听的端口。表汇总对着真库核的在 tests/test_runtime_api_tracing_db.py。
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import gzip
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.testclient import TestClient
import httpx
import psycopg
from psycopg.pq import TransactionStatus
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, ConfigDict
import pytest

from memory_service_app.limits import BodyLimitMiddleware
from memory_service_runtime import observability, tracing
from memory_service_runtime.governed import db
from memory_service_runtime.governed.errors import GovernedError
from memory_service_runtime.governed.list_query import strict_query
from memory_service_runtime.governed.routes import bearer, install_errors

SCOPE, HUMAN, AGENT, NEXUS, RECEIPT, OTHER_RECEIPT, TASK, SELECTION, IMPORT = (str(uuid4()) for _ in range(9))
PRIVATE = "只在库里的会议原文片段"
OBJECTS, EVENTS = [str(uuid4()) for _ in range(60)], [str(uuid4()) for _ in range(60)]
CREDENTIAL = secrets.token_urlsafe(48)  # 和 world 签的凭证同一形态
REDACTED = "[redacted]"
TRACE_ID = uuid4().hex
UPSTREAM = uuid4().hex[:16]  # 上游 span 的 id（world-mcp 那条 tool observation 一类）
UNDER_TOOL = {"X-Request-ID": TRACE_ID, "traceparent": f"00-{TRACE_ID}-{UPSTREAM}-01"}  # 插件那一路：挂在工具节点下面
PEOPLE = {"human": (HUMAN, "human"), "agent": (AGENT, "agent"), "nexus": (NEXUS, "agent")}
NAMES = {"human": "测试同事", "agent": "测试同事的 Claude Code", "nexus": "测试用服务主体"}  # 主体的显示名
LINE_KEYS = {"event", "request_id", "scope_id", "pool_wait_ms", "lock_wait_ms", "held_ms", "outcome"}
ACTION_KEYS = {"action_type", "receipt_id", "effect_task_ids", "replayed"}
WRITE = "POST /v1/things/{thing_id}/actions"
PHASES = (("等连接",), ("等 scope 栅栏锁",), ("执行",))  # 走到了栅栏的事务的三段
REQUEST_KEYS = {"request_id", "method", "route", "status", "duration_ms", "transactions"}
# 直调的（没有上游工具节点）请求节点另带客户端与主体的名字（11/19 定）；插件那一路的只有 REQUEST_KEYS。
DIRECT_KEYS = REQUEST_KEYS | {"client", "principal_name"}
TRANSACTION_KEYS = {"scope_id", "pool_wait_ms", "lock_wait_ms", "held_ms", "tables_read", "tables_written"}
# 假连接一开始就在 pg_stat_xact_user_tables 里的数：同一连接上前几个事务没刷出去的，表汇总要减掉。
LEFTOVER = {1: ["gov_credentials", 5, 0, 0, 0], 2: ["gov_scopes", 2, 0, 0, 0], 3: ["gov_action_receipts", 1, 1, 0, 0],
            4: ["gov_world_events", 0, 3, 0, 0], 5: ["gov_world_event_subjects", 0, 0, 0, 0],
            6: ["gov_world_app_source_imports", 0, 0, 0, 0]}
CONNS: list = []  # 这个用例里用过的假连接


class _Conn:
    """假连接：scope 栅栏那条 FOR UPDATE 语句等 fence 秒才返回，读一次 gov_scopes；busy 时它像等锁超时那样抛
    LockNotAvailable。另有一份 pg_stat_xact_user_tables（counts，开头是 LEFTOVER），stats 为 "broken" 时查它抛 psycopg 的错。"""

    def __init__(self, fence: float = 0.0, busy: bool = False, stats: str = "ok") -> None:
        self.fence, self.busy, self.stats = fence, busy, stats
        self.counts = {relid: list(row) for relid, row in LEFTOVER.items()}
        self.info = SimpleNamespace(transaction_status=TransactionStatus.INTRANS)
        self.statements: list[str] = []
        self.savepoints = 0
        CONNS.append(self)

    @contextmanager
    def transaction(self):
        self.savepoints += 1
        yield

    def execute(self, query, params=()):
        self.statements.append(query)
        if "FROM gov_credentials" in query:
            self.counts[1][1] += 1
        if "FOR UPDATE" in query:
            time.sleep(self.fence)
            if self.busy:
                raise psycopg.errors.LockNotAvailable("lock_timeout")
            self.counts[2][1] += 1
        return self

    def fetchone(self):
        return {"scope_id": SCOPE}

    def wrote(self, relid: int, inserted: int = 0, updated: int = 0) -> None:
        self.counts[relid][2] += inserted
        self.counts[relid][3] += updated

    @contextmanager
    def cursor(self, row_factory=None):
        conn = self

        class Cursor:
            def execute(self, query):
                conn.statements.append(query)
                if conn.stats == "broken":
                    raise psycopg.errors.InsufficientPrivilege("permission denied for view pg_stat_xact_user_tables")
                return self

            def fetchall(self):
                return [(relid, *row) for relid, row in conn.counts.items()]

        yield Cursor()


@pytest.fixture(autouse=True)
def conns():
    CONNS.clear()
    yield CONNS


@pytest.fixture
def governed(monkeypatch):
    """真的 db._governed，假的连接与认证：token 是 PEOPLE 的键就取 scope 栅栏（真的 acquire_fence）再给身份（带 NAMES 里的
    显示名），别的都当凭证查不到（没走到栅栏）。交回记下的运行记录。"""
    def authenticate(conn, token):
        conn.execute("SELECT credential_id FROM gov_credentials WHERE credential_digest=%s", (token,))
        if token not in PEOPLE:
            raise GovernedError("UNAUTHENTICATED")
        db.acquire_fence(conn, "SELECT * FROM gov_scopes WHERE scope_id=%s FOR UPDATE", (SCOPE,))
        principal_id, principal_type = PEOPLE[token]
        return db.AuthContext(scope_id=SCOPE, tenant_id="t", company_id="c", principal_id=principal_id,
                              principal_type=principal_type, auth_epoch=1, assignments=[], display_name=NAMES[token])

    monkeypatch.setattr(db, "set_timeouts", lambda conn: None)
    monkeypatch.setattr(db, "authenticate", authenticate)
    monkeypatch.setattr(db, "_record_credential_usage", lambda conn, token: None)
    lines: list[dict] = []
    real = observability.log
    monkeypatch.setattr(observability, "log", lambda event, **fields: (lines.append({"event": event, **fields}),
                                                                       real(event, **fields)))
    return lines


@pytest.fixture(autouse=True)
def sdk_loggers():
    """quiet_sdk_logs 改的是进程全局的 logger：每个用例之后复原，免得上一个用例的追踪接着收 SDK 的日志。"""
    saved = {name: (list(logging.getLogger(name).handlers), logging.getLogger(name).propagate)
             for name in tracing.SDK_LOGGERS}
    yield
    for name, (handlers, propagate) in saved.items():
        logging.getLogger(name).handlers[:] = handlers
        logging.getLogger(name).propagate = propagate


def _app(tracer=None, env=None) -> FastAPI:
    """和 main.py 一样的装法：错误处理器、TraceMiddleware（开了才有）在 RequestIdMiddleware 里面一层。
    给了 env 就照 main.py 用 tracing.install 装（追踪放在 app.state.tracer），否则直接装给的 tracer。"""
    app = FastAPI()
    install_errors(app)

    @app.post("/v1/things/{thing_id}/actions")
    def write(thing_id: str, body: dict, authorization: str = Header()):
        with db._governed(_Conn(), authorization, 1.5) as (conn, _):
            db.record_intent("record_event", SimpleNamespace(object_id=thing_id, expected_version=3),
                             [SimpleNamespace(object_id=OTHER_RECEIPT, expected_version=1)])
            conn.wrote(4, inserted=1)  # gov_world_events
            conn.wrote(5, inserted=2)  # gov_world_event_subjects：触发器带出来的
            conn.wrote(3, inserted=1)  # gov_action_receipts
            return db.record_action({"action_type": "record_event", "receipt_id": RECEIPT, "effect_task_ids": [TASK],
                                     "object_versions": [{"object_id": thing_id, "object_version": 4, "note": PRIVATE}],
                                     "result": {"text": PRIVATE}}, replayed=False)

    @app.post("/v1/imports")
    def imports(body: dict, authorization: str = Header()):  # 来源导入一类：一个请求里几个事务、几张回执
        with db._governed(conn := _Conn(), authorization, 0.0):
            conn.wrote(6, inserted=1)  # 认身份、核选择、记下收到了：写了库，不出回执
        for receipt in (RECEIPT, OTHER_RECEIPT):
            with db._governed(_Conn(), authorization, 0.0):
                db.record_action({"action_type": "record_event", "receipt_id": receipt}, replayed=receipt == OTHER_RECEIPT)
        return {"imports": 2}

    @app.post("/v1/batch")
    def batch(plan: str, authorization: str = Header()):  # 导入一类的大请求：plan 一个字一个事务（r 读、w 写了库不出回执、
        for kind in plan:                                  # R 回执、f 接住的失败）
            try:
                with db._governed(conn := _Conn(), authorization, 0.5):
                    if kind == "w":
                        conn.wrote(6, inserted=1, updated=1)
                    elif kind == "R":
                        db.record_action({"action_type": "record_event", "receipt_id": RECEIPT}, replayed=False)
                    elif kind == "f":
                        raise GovernedError("NOT_FOUND", f"读回失败：{PRIVATE}")
            except GovernedError:
                pass
        return {"done": len(plan)}

    @app.post("/v1/fenced")
    def fenced(wait: float = 0.0, busy: bool = False, lent: float = 0.005,
               authorization: str = Header()):  # 等连接、等栅栏、执行都花了时间
        asked = time.perf_counter()
        time.sleep(lent)  # 同 db.transaction：借连接等了多久按实测交给 _governed
        with db._governed(_Conn(fence=wait, busy=busy), authorization, (time.perf_counter() - asked) * 1000):
            time.sleep(0.01)
            return db.record_action({"action_type": "record_event", "receipt_id": RECEIPT}, replayed=False)

    @app.get("/v1/things/{thing_id}")
    def read(thing_id: str, authorization: str = Header()):
        with db._governed(_Conn(), authorization, 0.0):
            return {"thing": PRIVATE}

    @app.post("/v1/things/{thing_id}/refused")
    def refused(thing_id: str, body: dict, authorization: str = Header()):
        with db._governed(_Conn(), authorization, 0.0):
            raise GovernedError("VERSION_CONFLICT", f"版本变了：{PRIVATE}")

    @app.get("/v1/lists/{kind}")
    def listing(kind: str, n: int = 0, pause: float = 0.0, authorization: str = Header()):  # 列表、取事件、取状态一类
        with db._governed(_Conn(), authorization, 1.5):
            time.sleep(pause)
            rows = [{"title": PRIVATE}] * n
            return {"snapshot": rows[0] if rows else None} if kind == "snapshot" else {kind: rows, "next_cursor": None}

    @app.post("/v1/world/objects/{object_id}/context")
    def context(object_id: str, body: dict, pause: float = 0.0, pad: int = 0,
                authorization: str = Header()):  # 取上下文：落一行包，不出回执；pad 是正文后面补的字数
        with db._governed(_Conn(), authorization, 0.0):
            time.sleep(pause)
            return {"context_pack_id": RECEIPT, "question": PRIVATE,
                    "context_pack": {"markdown": PRIVATE + "长" * pad, "layers": []}, "plan": {"taken": [{"key": PRIVATE}]},
                    "coverage": {"why": {"question": PRIVATE, "answered": True, "evidence": [{"ref": PRIVATE}],
                                         "gap": None},
                                 "what": {"question": PRIVATE, "answered": False, "evidence": [], "gap": PRIVATE}},
                    "budget": {"max_chars": 24000, "used_chars": 763, "max_events_per_object": 20,
                               "window_start": "2026-11-01T00:00:00Z", "estimated_tokens": 191, "over_budget": False}}

    @app.post("/v1/world/company-context")
    def company_context(body: dict, pad: int = 0, authorization: str = Header()):  # 公司全局取材：不落包，只有字数和上限
        with db._governed(_Conn(), authorization, 0.0):
            return {"question": PRIVATE, "context_pack": {"markdown": PRIVATE + "长" * pad, "chars": 412,
                                                          "max_chars": 60000,
                                                          "materials": [{"ref": PRIVATE}]},
                    "retrieval": {"included_refs": [PRIVATE]}}

    @app.post("/v1/swallowed")
    def swallowed(body: dict, authorization: str = Header()):  # 被吞的失败：读回失败接住了，回执照出，答 200
        with db._governed(_Conn(), authorization, 0.0):
            db.record_action({"action_type": "record_event", "receipt_id": RECEIPT}, replayed=False)
        try:
            with db._governed(_Conn(), authorization, 0.0):
                raise GovernedError("NOT_FOUND", f"读回失败：{PRIVATE}")
        except GovernedError:
            pass
        return {"receipt_id": RECEIPT}

    class Strict(BaseModel):
        model_config = ConfigDict(extra="forbid")
        question: str

    @app.post("/v1/world/strict")
    def strict(body: Strict, request: Request, token: Annotated[str, Depends(bearer)]):  # 事务前：schema、strict_query
        strict_query(request.query_params, set())
        with db._governed(_Conn(), token, 0.0):
            return {"items": []}

    @app.post("/v1/task-writeback/strict")
    def writeback(body: Strict, token: Annotated[str, Depends(bearer)]):  # FastAPI 默认形状的 422，没有 error.code
        with db._governed(_Conn(), token, 0.0):
            return {"items": []}

    @app.post("/api/v1/clark/{k}")
    def clark(k: int, body: dict, authorization: str = Header()):  # Clark 只读 façade 一类：Basic 认证，不进治理事务（C1）
        return {"k": k}

    @app.post("/v1/credentials/claim")
    def claim(body: Strict):  # 不进治理事务（C1）
        return {}

    @app.post("/v1/world-app/sources/{code}")
    def source_guard(code: str, body: dict, token: Annotated[str, Depends(bearer)]):  # 事务前抛的 403
        raise GovernedError(code, f"没有来源权限：{PRIVATE}", status=403)

    @app.get("/v1/several")
    def several(authorization: str = Header()):  # 一次读里几个事务（例如逐项核验的列表）
        for wait in (1.5, 2.0, 0.5):
            with db._governed(_Conn(), authorization, wait):
                pass
        return {"items": []}

    @app.get("/v1/views")
    def views(objects: int = 0, events: int = 0, authorization: str = Header()):  # 带着内容回来的对象视图、事件视图
        with db._governed(_Conn(), authorization, 0.0):
            return {"items": [{"object_id": object_id, "version": 2, "blocks": [], "title": PRIVATE}
                              for object_id in OBJECTS[:objects]],
                    "events": [{"event_id": event_id, "occurred_at": "2026-11-19T09:00:00+08:00",
                                "subject_refs": [f"{OTHER_RECEIPT}@1"]} for event_id in EVENTS[:events]]}

    @app.get("/v1/streamed")
    def streamed(authorization: str = Header()):  # 分几片发出的 JSON 答复
        with db._governed(_Conn(), authorization, 0.0):
            pass
        return StreamingResponse(iter([b'{"items": [', json.dumps(PRIVATE).encode(), b"]}"]), media_type="application/json")

    @app.get("/v1/odd/{shape}")
    def odd(shape: str, authorization: str = Header()):  # 数不了条数的答复：太大的、不是 JSON 的
        with db._governed(_Conn(), authorization, 0.0):
            if shape == "big":
                return {"items": [], "pad": "x" * tracing.MAX_COUNTED_BODY}
            return PlainTextResponse('{"items": []}')

    @app.get("/v1/after/{how}")
    def after(how: str, authorization: str = Header()):  # 事务提交之后才出错：事务外的 404、没接住的异常
        with db._governed(_Conn(), authorization, 0.0):
            pass
        if how == "missing":
            raise GovernedError("NOT_FOUND", f"没有这个文件：{PRIVATE}")
        if how == "odd":
            return PlainTextResponse(PRIVATE, status_code=409)
        raise RuntimeError(PRIVATE)

    @app.get("/v1/pooled")
    def pooled(authorization: str = Header()):  # 真的 db.transaction：没拿到连接的 503
        with db.transaction(authorization):
            return {"items": []}

    @app.post("/v1/world-app/sources/{selection_id}/imports")
    def source_import(selection_id: str, body: dict, authorization: str = Header()):  # 来源导入：只记编号投影
        with db._governed(_Conn(), authorization, 0.0):
            db.record_action({"action_type": "record_event", "receipt_id": RECEIPT}, replayed=False)
        return {"import_id": IMPORT, "status": "event_recorded", "version": 2,
                "items": [{"item_id": "item:1", "quote": PRIVATE}], "event": {"content": {"text": PRIVATE}}}

    @app.get("/v1/whoami")
    def whoami(authorization: str = Header()):  # 不记正文的一类
        with db._governed(_Conn(), authorization, 0.0):
            return {"principal": {"display_name": PRIVATE}}

    @app.post("/oauth/token")
    def oauth_token(body: dict, authorization: str = Header()):  # 不在 /v1/ 下（远程 MCP 的 OAuth 一类）：不记正文
        try:
            with db._governed(_Conn(), authorization, 0.0):
                raise GovernedError("FORBIDDEN", f"不给：{PRIVATE}")
        except GovernedError:
            return {"access_token": CREDENTIAL, "note": PRIVATE}

    @app.post("/v1/echo")
    def echo(body: dict, authorization: str = Header()):  # 答复把收到的原样带回：答复体也抹凭证、超了也截
        with db._governed(_Conn(), authorization, 0.0):
            db.record_action({"action_type": "record_event", "receipt_id": RECEIPT}, replayed=False)
        return {"echo": body}

    @app.post("/v1/stats/{how}")
    def stats(how: str, authorization: str = Header()):  # 表汇总取不到：查视图出错（broken）、事务体里有语句失败（inerror）；
        conn = _Conn(stats="ok" if how == "inerror" else "broken")  # unknown：查视图出错，又写了库、不出回执
        try:
            with db._governed(conn, authorization, 0.0):
                if how == "unknown":
                    conn.wrote(6, inserted=1)
                    return {"saved": True}
                if how == "inerror":
                    conn.info.transaction_status = TransactionStatus.INERROR
                    raise psycopg.errors.DivisionByZero("division by zero")
                return db.record_action({"action_type": "record_event", "receipt_id": RECEIPT}, replayed=False)
        except psycopg.Error:
            return {"caught": True}

    app.add_middleware(BodyLimitMiddleware)  # 同 main.py：在 TraceMiddleware 里面，413 也经过它
    if env is not None:
        tracer = tracing.install(app, env)
    elif tracer is not None:
        app.add_middleware(tracing.TraceMiddleware, tracer=tracer)
    app.add_middleware(observability.RequestIdMiddleware)
    app.state.tracer = tracer
    return app


class FakeSender:
    """记下追踪交给发送端的每棵树；fail 指定哪一步抛错。没有打分的入口：打了分数就会报错。"""

    def __init__(self, fail: str | None = None) -> None:
        self.sent: list[tracing.Trace] = []
        self.fail = fail

    def send(self, trace: tracing.Trace) -> None:
        if self.fail == "send":
            raise RuntimeError("send broke")
        self.sent.append(trace)

    def shutdown(self):
        if self.fail == "shutdown":
            raise RuntimeError("shutdown broke")

    def roots(self) -> list[tracing.Node]:
        return [trace.root for trace in self.sent]

    def dump(self) -> str:
        return json.dumps([asdict(trace) for trace in self.sent], ensure_ascii=False, default=str)


def _shape(node: tracing.Node) -> tuple:
    """树的形状：(节点名, 各子节点的形状…)。"""
    return (node.name, *(_shape(child) for child in node.children))


def _metadata(fake: FakeSender) -> str:
    """树上每个节点的名字与 metadata（不带 input、output）：metadata 仍不记 message、detail 与正文。"""
    def walk(node: tracing.Node):
        yield {"name": node.name, "metadata": node.metadata, "status_message": node.status_message}
        for child in node.children:
            yield from walk(child)
    return json.dumps([item for root in fake.roots() for item in walk(root)], ensure_ascii=False, default=str)


def _ms(node: tracing.Node) -> float:
    return (node.end - node.start) / 1e6


def _create_trace_id(*, seed=None):
    from langfuse import Langfuse
    return Langfuse.create_trace_id(seed=seed)


def _tracer(fake: FakeSender, table=None, rate=0.0) -> tracing.LangfuseTracer:
    """抽样比例默认 0：读只有空的、慢的才发，用例不随请求编号偶然多出一棵。"""
    return tracing.LangfuseTracer(fake, _create_trace_id, table, rate)


def _write(client: TestClient, token: str = "human", **headers):
    return client.post("/v1/things/a/actions", json={"content": PRIVATE, "token": "x"},
                       headers={"Authorization": token, **headers})


# 验收第 1 条：默认不开时行为和现在一样。

def test_tracing_is_off_by_default_and_the_app_does_not_install_it(governed):
    assert tracing.from_env({}) is None and governed == []
    from memory_service_app import main
    assert tracing.TraceMiddleware not in [middleware.cls for middleware in main.app.user_middleware]


def test_without_tracing_requests_and_their_log_lines_are_unchanged(governed, conns):
    client = TestClient(_app())
    response = _write(client, **{"X-Request-ID": TRACE_ID})
    assert response.status_code == 200 and response.json()["receipt_id"] == RECEIPT
    assert response.headers["x-request-id"] == TRACE_ID
    [line] = [line for line in governed if line["event"] == "governed_transaction"]
    assert set(line) == LINE_KEYS - {"request_id"} | ACTION_KEYS and line["outcome"] == "committed"
    assert isinstance(line["lock_wait_ms"], float) and isinstance(line["held_ms"], float)
    assert client.post("/v1/things/a/refused", json={}, headers={"Authorization": "human"}).status_code == 409
    assert tracing.NOTED.get() is None
    assert not [line for line in governed if line["event"].startswith("tracing")]
    # 11/18：表汇总只在开了追踪的请求里查；没开时一条都不多查，也不多开 savepoint（只有事务本身那一层）。
    assert len(conns) == 2 and all(conn.savepoints == 1 for conn in conns)
    assert not [query for conn in conns for query in conn.statements if "pg_stat" in query]


# 第 3 条（无库的那一半）与第 6 条：只记元数据，名字是路由模板，caller 按对照表；请求 → 事务 → 阶段。

def test_a_write_is_a_request_node_over_its_receipt_transaction_and_three_phases(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, {NEXUS: "nexus"})))
    response = _write(client, "nexus", **{"X-Request-ID": TRACE_ID})
    assert response.status_code == 200
    [sent] = fake.sent
    assert (sent.trace_id, sent.parent) == (TRACE_ID, None)  # 自己是 trace 的开头
    assert (sent.user_id, sent.tags) == (f"{SCOPE}/{NEXUS}", ["caller:nexus"])
    root = sent.root
    assert _shape(root) == (WRITE, ("事务 1 · 回执", *PHASES))
    assert set(root.metadata) == DIRECT_KEYS and (root.level, root.status_message) == (None, None)
    assert (root.metadata["request_id"], root.metadata["route"], root.metadata["status"]) == (
        TRACE_ID, "/v1/things/{thing_id}/actions", 200)
    assert (root.metadata["method"], root.metadata["transactions"]) == ("POST", 1) and root.metadata["duration_ms"] >= 0
    [receipt] = root.children
    assert set(receipt.metadata) == TRANSACTION_KEYS | ACTION_KEYS and (receipt.level, receipt.status_message) == (None, None)
    assert (receipt.metadata["receipt_id"], receipt.metadata["effect_task_ids"], receipt.metadata["replayed"]) == (
        RECEIPT, [TASK], False)
    assert (receipt.metadata["scope_id"], receipt.metadata["action_type"], receipt.metadata["pool_wait_ms"]) == (
        SCOPE, "record_event", 1.5)
    assert receipt.metadata["held_ms"] >= 0 and receipt.metadata["lock_wait_ms"] >= 0
    assert all(phase.metadata is None and phase.level is None for phase in receipt.children)  # 阶段只有名字和起止
    # 11/18：请求节点是 HTTP 上来回的正文（抹过凭证）；事务节点是要做的动作、结局与表汇总；阶段节点没有 input、output。
    assert root.input == {"method": "POST", "path": "/v1/things/a/actions", "body": {"content": PRIVATE, "token": REDACTED}}
    assert root.output == {"status": 200, "body": response.json()}
    assert receipt.input == {"action_type": "record_event", "object_id": "a", "expected_version": 3,
                             "expected_versions": [{"object_id": OTHER_RECEIPT, "expected_version": 1}]}
    written = {"gov_action_receipts": 1, "gov_world_event_subjects": 2, "gov_world_events": 1}
    assert receipt.output == {"outcome": "committed", "receipt_id": RECEIPT,
                              "object_versions": [{"object_id": "a", "object_version": 4}],
                              "tables": {"read": {"gov_credentials": 1, "gov_scopes": 1}, "inserted": written}}
    assert (receipt.metadata["tables_read"], receipt.metadata["tables_written"]) == (
        ["gov_credentials", "gov_scopes"], sorted(written))
    assert all(phase.input is None and phase.output is None for phase in receipt.children)
    assert PRIVATE not in _metadata(fake)
    assert not [line for line in governed if line["event"] == "tracing_skipped"]
    # 运行记录那一行和不开追踪时一字不差：动作、表汇总都不进它。
    [line] = [line for line in governed if line["event"] == "governed_transaction"]
    assert set(line) == LINE_KEYS - {"request_id"} | ACTION_KEYS


def test_every_node_spans_its_real_time_and_the_phases_tile_their_transaction(governed):
    """11/17 立项：Timeline 上有真实宽度。请求节点从进门到响应发完；事务从开始借连接到结束；等连接、等 scope 栅栏锁、执行
    首尾相接（等连接与等栅栏之间是认凭证的那几条语句），宽度与 metadata 里的毫秒数一致。"""
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    before = time.time_ns()
    assert client.post("/v1/fenced?wait=0.02", headers={"Authorization": "agent"}).status_code == 200
    after = time.time_ns()
    [root] = fake.roots()
    assert _shape(root) == ("POST /v1/fenced", ("事务 1 · 回执", *PHASES))
    [receipt] = root.children
    waiting, fencing, running = receipt.children
    assert before <= root.start <= waiting.start == receipt.start
    assert waiting.end <= fencing.start and fencing.end == running.start and running.end == receipt.end
    assert receipt.end <= root.end <= after + 1_000_000  # 墙钟与单调钟各取一次，留 1 毫秒
    metadata = receipt.metadata
    assert _ms(waiting) >= 5 and abs(_ms(waiting) - metadata["pool_wait_ms"]) <= 0.06
    assert _ms(fencing) >= 20 and abs(_ms(fencing) - metadata["lock_wait_ms"]) <= 0.06
    assert _ms(running) >= 10
    assert abs(_ms(receipt) - metadata["pool_wait_ms"] - metadata["held_ms"]) <= 0.11
    assert abs(_ms(root) - root.metadata["duration_ms"]) <= 0.06


def test_a_transaction_that_did_not_wait_has_no_phase_nodes(governed):
    """11/17 定的 F、G（阶段节点按需画）：等连接、等 scope 栅栏锁都不到 STAGE_WAIT_MS（1 ms）的事务不画三段，Tree 停在事务
    节点，宽度与 metadata 照旧；任一段到了就三段都画。"""
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    headers = {"Authorization": "agent"}
    assert client.post("/v1/imports", json={}, headers=headers).status_code == 200  # 借连接 0、栅栏不等
    assert client.post("/v1/batch?plan=R", headers=headers).status_code == 200  # 借连接 0.5 ms，不到 1 ms
    assert client.post("/v1/fenced?lent=0&wait=0", headers=headers).status_code == 200
    imports, batch, quick = fake.roots()
    assert _shape(imports) == ("POST /v1/imports", ("事务 1 · 写",), ("事务 2 · 回执",), ("事务 3 · 回执",))
    assert _shape(batch) == ("POST /v1/batch", ("事务 1 · 回执",))
    assert _shape(quick) == ("POST /v1/fenced", ("事务 1 · 回执",))
    [receipt] = quick.children
    assert receipt.end > receipt.start and receipt.metadata["held_ms"] >= 10  # 执行的 10 ms 还在事务节点的宽度里
    assert tracing.STAGE_WAIT_MS == 1


def test_a_transaction_that_waited_at_least_a_millisecond_on_either_wait_draws_all_three_phases(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    headers = {"Authorization": "agent"}
    assert client.post("/v1/fenced?lent=0&wait=0.005", headers=headers).status_code == 200  # 只等了栅栏
    assert client.post("/v1/fenced?lent=0.005&wait=0", headers=headers).status_code == 200  # 只等了连接
    for root in fake.roots():
        assert _shape(root) == ("POST /v1/fenced", ("事务 1 · 回执", *PHASES))
        [receipt] = root.children
        waiting, fencing, running = receipt.children
        assert waiting.start == receipt.start and running.end == receipt.end
    fenced, lent = fake.roots()
    assert _ms(fenced.children[0].children[1]) >= 5 and _ms(lent.children[0].children[0]) >= 5


def test_a_fence_wait_that_timed_out_runs_to_the_end_of_its_transaction_with_no_execution(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    response = client.post("/v1/fenced?wait=0.02&busy=true", headers={"Authorization": "agent"})
    assert response.status_code == 503 and response.json()["error"]["code"] == "SERVICE_BUSY"
    [root] = fake.roots()
    assert _shape(root) == ("POST /v1/fenced", ("事务 1 · 失败", ("等连接",), ("等 scope 栅栏锁",)))
    assert (root.level, root.status_message, root.metadata["error_code"]) == ("ERROR", "SERVICE_BUSY", "SERVICE_BUSY")
    [failed] = root.children
    assert (failed.level, failed.status_message) == ("ERROR", "SERVICE_BUSY")
    _, fencing = failed.children
    assert fencing.end == failed.end and _ms(fencing) >= 20
    # 运行记录那一行不变：没拿到锁的没有等锁耗时
    [line] = [line for line in governed if line["event"] == "governed_transaction"]
    assert (line["outcome"], line["lock_wait_ms"]) == ("SERVICE_BUSY", None) and failed.metadata["lock_wait_ms"] is None


@pytest.mark.parametrize(("token", "principal", "tag"), [("human", HUMAN, "caller:human"), ("agent", AGENT, "caller:agent")])
def test_people_are_human_and_agents_off_the_table_are_agent(governed, token, principal, tag):
    fake = FakeSender()
    # 对照表里写了人的 id 也不改：人一律 human，不写名字。
    assert _write(TestClient(_app(_tracer(fake, {HUMAN: "somebody", NEXUS: "nexus"}))), token).status_code == 200
    [sent] = fake.sent
    assert (sent.user_id, sent.tags) == (f"{SCOPE}/{principal}", [tag])


def test_the_caller_table_takes_uuid_and_lowercase_name_pairs_and_counts_the_rest():
    upper = NEXUS.upper()
    table, ignored = tracing.callers(f" {upper}=nexus , {AGENT}=tianshu,,not-a-uuid=x,{HUMAN}=Bad Name,{TASK}=")
    assert table == {NEXUS: "nexus", AGENT: "tianshu"} and ignored == 3
    assert tracing.caller("agent", NEXUS, table) == "nexus" and tracing.caller("agent", HUMAN, table) == "agent"
    assert tracing.caller("human", NEXUS, table) == "human" and tracing.caller(None, None, table) is None


# 第 4 条：失败的事务让请求出一棵 ERROR 的树。成功的读不空、不慢、没抽中就不出（读的规则见下面「读」一节）。

def test_a_read_that_is_neither_empty_slow_nor_sampled_sends_nothing(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    assert client.get("/v1/things/a", headers={"Authorization": "agent"}).json() == {"thing": PRIVATE}
    assert client.get("/v1/lists/items?n=2", headers={"Authorization": "agent"}).status_code == 200
    assert fake.sent == []


def test_a_failed_transaction_is_an_error_request_over_an_error_transaction_with_its_code_and_no_message(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    response = client.post("/v1/things/a/refused", json={"content": PRIVATE}, headers={"Authorization": "agent"})
    assert response.status_code == 409 and PRIVATE in response.text  # 调用方照样拿到原来的答复
    [root] = fake.roots()
    assert _shape(root) == ("POST /v1/things/{thing_id}/refused", ("事务 1 · 失败",))  # 没等过，不画阶段
    assert (root.level, root.status_message) == ("ERROR", "VERSION_CONFLICT")
    assert (root.metadata["error_code"], root.metadata["status"]) == ("VERSION_CONFLICT", 409)
    [failed] = root.children
    assert (failed.level, failed.status_message, failed.metadata["error_code"]) == ("ERROR",) + ("VERSION_CONFLICT",) * 2
    assert set(failed.metadata) == TRANSACTION_KEYS | {"error_code"}  # 没有回执字段，也没有 outcome
    assert root.input["body"] == {"content": PRIVATE} and root.output == {"status": 409, "body": response.json()}
    assert failed.input == {"entry": "/v1/things/{thing_id}/refused"}  # 没有动作：读的入口
    assert failed.output == {"outcome": "VERSION_CONFLICT", "tables": {"read": {"gov_credentials": 1, "gov_scopes": 1}}}
    assert PRIVATE not in _metadata(fake)  # message 只在答复体里，metadata 照旧不记


def test_a_credential_that_does_not_authenticate_never_reaches_the_fence_and_has_no_user_or_caller(governed):
    fake = FakeSender()
    assert _write(TestClient(_app(_tracer(fake))), "revoked").status_code == 401
    [sent] = fake.sent
    assert _shape(sent.root) == (WRITE, ("事务 1 · 失败", ("等连接",), ("执行",)))
    assert (sent.root.level, sent.root.metadata["error_code"]) == ("ERROR", "UNAUTHENTICATED")
    [failed] = sent.root.children
    assert (failed.metadata["error_code"], failed.metadata["scope_id"], failed.metadata["lock_wait_ms"]) == (
        "UNAUTHENTICATED", None, None)
    assert (sent.user_id, sent.tags) == (None, None)


def test_every_transaction_of_one_request_is_a_numbered_child_of_its_one_request_node(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    response = client.post("/v1/imports", json={}, headers={"Authorization": "agent", "X-Request-ID": TRACE_ID})
    assert response.status_code == 200
    [sent] = fake.sent
    assert sent.trace_id == TRACE_ID and sent.root.metadata["transactions"] == 3
    assert _shape(sent.root) == ("POST /v1/imports", ("事务 1 · 写",), ("事务 2 · 回执",),
                                 ("事务 3 · 回执",))  # 都没等过，不画阶段
    read, first, second = sent.root.children
    assert set(read.metadata) == TRANSACTION_KEYS and read.level is None
    # 11/18 本人定：没出回执、表汇总里写了库的叫「写」，不叫「读」；记不记照旧（C5）。
    assert read.metadata["tables_written"] == ["gov_world_app_source_imports"]
    assert read.output["tables"]["inserted"] == {"gov_world_app_source_imports": 1}
    assert [(node.metadata["receipt_id"], node.metadata["replayed"]) for node in (first, second)] == [
        (RECEIPT, False), (OTHER_RECEIPT, True)]
    assert read.end <= first.start and first.end <= second.start  # 按请求里的先后
    assert "sampled" not in sent.root.metadata  # 有回执的请求不是读


# B（11/17 定）：事务多于 20 个时只展开出回执的和失败的，其余的读并成一个节点。

def test_more_than_twenty_transactions_fold_the_reads_into_one_node_with_their_totals(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=1.0)))
    plan = "r" * 10 + "R" + "r" * 5 + "f" + "r" * 8 + "R"  # 26 个：第 11、26 个出回执，第 17 个失败被接住
    assert client.post(f"/v1/batch?plan={plan}", headers={"Authorization": "agent"}).status_code == 200
    [root] = fake.roots()
    assert root.metadata["transactions"] == 26 and root.level is None
    folded, first, failed, last = root.children  # 按开始先后：最早的是第一个读
    assert _shape(folded) == ("另有 23 个读事务",)
    assert [node.name for node in (first, failed, last)] == ["事务 11 · 回执", "事务 17 · 失败", "事务 26 · 回执"]
    assert [_shape(node)[1:] for node in (first, last)] == [(), ()]  # 借连接 0.5 ms，不到 STAGE_WAIT_MS
    assert (failed.level, failed.status_message) == ("WARNING", "NOT_FOUND")
    assert folded.metadata == {"transactions": 23, "pool_wait_ms": 11.5, "lock_wait_ms": folded.metadata["lock_wait_ms"],
                               "held_ms": folded.metadata["held_ms"]}
    assert folded.metadata["lock_wait_ms"] >= 0 and folded.metadata["held_ms"] >= 0
    assert folded.start < first.start and failed.end < folded.end <= last.end  # 起止取最早、最晚的读
    assert (folded.input, folded.output) == (None, None)  # 合并节点没有 input、output
    assert failed.output == {"outcome": "NOT_FOUND", "tables": {"read": {"gov_credentials": 1, "gov_scopes": 1}}}
    assert PRIVATE not in fake.dump()


@pytest.mark.parametrize(("plan", "names"), [
    ("r" * 19 + "R", [f"事务 {n} · 读" for n in range(1, 20)] + ["事务 20 · 回执"]),  # 正好 20 个：都展开
    ("r" * 25, ["另有 25 个读事务"]),  # 全是读（抽中了）：只有并成的那一个
    ("r" * 18 + "wR", [f"事务 {n} · 读" for n in range(1, 19)] + ["事务 19 · 写", "事务 20 · 回执"]),
    ("w" * 3 + "r" * 20 + "R", ["另有 23 个事务（写 3 个）", "事务 24 · 回执"]),  # 写了库的照旧并进去，名字里点出几个写
])
def test_twenty_transactions_are_all_shown_and_an_all_read_request_folds_whole(governed, plan, names):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=1.0)))
    assert client.post(f"/v1/batch?plan={plan}", headers={"Authorization": "agent"}).status_code == 200
    [root] = fake.roots()
    assert [child.name for child in root.children] == names


# 读（11/13 本人定）：空的、慢的全记，其余按请求编号抽样；一个请求至多一棵，读的那组字段在请求节点上。

# 直调的读另带返回了哪些对象、事件（11/19 定，见下「直调的读补对象 id」）。
READ_KEYS = DIRECT_KEYS | {"returned", "empty", "slow", "budget_ms", "sampled", "sample_rate", "read_refs", "read_event_ids"}


@pytest.mark.parametrize(("path", "count"), [("/v1/lists/items", 0), ("/v1/lists/events", 0), ("/v1/lists/children", 0),
                                             ("/v1/lists/snapshot", 0)])
def test_an_empty_read_is_always_one_tree_with_metadata_only(governed, path, count):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, {NEXUS: "nexus"})))
    assert client.get(path, headers={"Authorization": "nexus", "X-Request-ID": TRACE_ID}).status_code == 200
    [sent] = fake.sent
    root = sent.root
    assert _shape(root) == ("GET /v1/lists/{kind}", ("事务 1 · 读", *PHASES)) and sent.trace_id == TRACE_ID
    assert (root.level, root.status_message) == (None, None)
    metadata = root.metadata
    assert set(metadata) == READ_KEYS
    assert (metadata["returned"], metadata["empty"], metadata["slow"], metadata["sampled"]) == (count, True, False, False)
    assert (metadata["status"], metadata["transactions"], metadata["budget_ms"], metadata["sample_rate"]) == (
        200, 1, 3000, 0.0)
    [read] = root.children
    assert (read.metadata["scope_id"], read.metadata["pool_wait_ms"], read.level) == (SCOPE, 1.5, None)
    assert (sent.user_id, sent.tags) == (f"{SCOPE}/{NEXUS}", ["caller:nexus"])
    assert read.input == {"entry": "/v1/lists/{kind}"}
    assert PRIVATE not in fake.dump()


@pytest.mark.parametrize(("path", "count"), [("/v1/lists/items?n=3", 3), ("/v1/lists/events?n=1", 1),
                                             ("/v1/lists/snapshot?n=1", 1), ("/v1/things/a", None)])
def test_a_read_that_returns_something_counts_it_and_is_not_empty(governed, path, count):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=1.0)))
    response = client.get(path, headers={"Authorization": "agent"})
    assert response.status_code == 200
    [root] = fake.roots()
    assert (root.metadata["returned"], root.metadata["empty"]) == (count, False)
    assert root.output == {"status": 200, "body": response.json()}  # 11/18：读也记答复全文
    assert PRIVATE not in _metadata(fake)


def test_a_slow_read_is_always_one_tree_and_context_reads_get_the_context_budget(governed, monkeypatch):
    monkeypatch.setattr(tracing, "READ_BUDGET_MS", {"context": 60_000, "read": 5})
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    headers = {"Authorization": "human"}
    assert client.get("/v1/lists/items?n=2&pause=0.05", headers=headers).status_code == 200
    assert client.post("/v1/world/objects/a/context?pause=0.05", json={"question": PRIVATE}, headers=headers).status_code == 200
    listed, context = fake.roots()  # 取上下文按 context 的阈值，0.05 秒不算慢；它是全记的，照样发
    assert context.metadata["slow"] is False and context.metadata["budget_ms"] == 60_000
    metadata = listed.metadata
    assert (metadata["route"], metadata["slow"], metadata["empty"], metadata["returned"]) == ("/v1/lists/{kind}", True, False, 2)
    assert metadata["budget_ms"] == 5 and metadata["duration_ms"] > 5
    [read] = listed.children
    _, _, running = read.children
    assert _ms(running) >= 50  # 慢在执行那一段
    monkeypatch.setattr(tracing, "READ_BUDGET_MS", {"context": 5, "read": 60_000})
    assert client.post("/v1/world/objects/a/context?pause=0.05", json={}, headers=headers).status_code == 200
    root = fake.roots()[-1]
    assert root.name == "POST /v1/world/objects/{object_id}/context"
    assert (root.metadata["slow"], root.metadata["budget_ms"]) == (True, 5)
    assert PRIVATE not in _metadata(fake)


def test_reads_are_sampled_by_their_request_id_at_the_configured_rate(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=0.25)))
    request_ids = [uuid4().hex for _ in range(200)]
    for request_id in request_ids + request_ids[:20]:  # 同一个编号再读一次，结果一样
        assert client.get("/v1/things/a", headers={"Authorization": "agent", "X-Request-ID": request_id}).status_code == 200
    expected = [request_id for request_id in request_ids + request_ids[:20] if tracing.sampled(request_id, 0.25)]
    roots = fake.roots()
    assert [root.metadata["request_id"] for root in roots] == expected
    assert 20 <= len({root.metadata["request_id"] for root in roots}) <= 85  # 200 个里约 50 个
    assert all(root.metadata["sampled"] and not root.metadata["empty"] and root.metadata["sample_rate"] == 0.25
               for root in roots)


def test_sampling_is_a_fixed_fraction_of_request_ids():
    ids = [uuid4().hex for _ in range(20_000)]
    assert not any(tracing.sampled(request_id, 0.0) for request_id in ids[:100])
    assert all(tracing.sampled(request_id, 1.0) for request_id in ids[:100])
    assert abs(sum(tracing.sampled(request_id, 0.02) for request_id in ids) / len(ids) - 0.02) < 0.006
    assert [tracing.sampled(request_id, 0.3) for request_id in ids[:50]] == [tracing.sampled(request_id, 0.3)
                                                                             for request_id in ids[:50]]


def test_an_empty_read_also_says_whether_it_was_sampled(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=0.5)))
    request_ids = [uuid4().hex for _ in range(20)]
    for request_id in request_ids:
        client.get("/v1/lists/items", headers={"Authorization": "agent", "X-Request-ID": request_id})
    assert [root.metadata["sampled"] for root in fake.roots()] == [tracing.sampled(i, 0.5) for i in request_ids]


def test_a_read_of_several_transactions_is_one_tree_with_each_wait_on_its_own_transaction(governed):
    fake = FakeSender()
    assert TestClient(_app(_tracer(fake))).get("/v1/several", headers={"Authorization": "agent"}).status_code == 200
    [root] = fake.roots()
    assert root.metadata["transactions"] == 3 and root.metadata["empty"] is True
    assert [node.name for node in root.children] == ["事务 1 · 读", "事务 2 · 读", "事务 3 · 读"]
    assert [node.metadata["pool_wait_ms"] for node in root.children] == [1.5, 2.0, 0.5]
    assert [len(node.children) for node in root.children] == [3, 3, 0]  # 0.5 ms 不到 STAGE_WAIT_MS，不画阶段
    assert [round(_ms(node.children[0]), 1) for node in root.children[:2]] == [1.5, 2.0]  # 等连接的宽度就是它


@pytest.mark.parametrize(("how", "status", "code"), [("missing", 404, "NOT_FOUND"), ("odd", 409, "HTTP_409"),
                                                    ("broken", 500, "HTTP_500")])
def test_a_request_that_fails_after_its_transactions_committed_is_always_an_error_tree(governed, how, status, code):
    """独立核验（11/13）：事务都提交了、答复却是 4xx、5xx 的，失败都记，不按读抽样；错误码不带 message，落在请求节点上。"""
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)), raise_server_exceptions=False)
    response = client.get(f"/v1/after/{how}", headers={"Authorization": "agent"})
    assert response.status_code == status
    [root] = fake.roots()
    assert (root.level, root.status_message) == ("ERROR", code)
    metadata = root.metadata
    assert (metadata["error_code"], metadata["status"], metadata["empty"], metadata["returned"]) == (code, status, False, None)
    [read] = root.children
    assert (read.name, read.level) == ("事务 1 · 读", None)  # 事务本身是好的
    kind = response.headers["content-type"]
    if how == "broken":  # 没接住的异常越过了中间件：没有答复体
        assert root.output == {"status": status}
    elif kind == "application/json":
        assert root.output == {"status": status, "body": response.json()}
    else:  # 不是 JSON 的只记 content_type 与字节数，不记字节
        assert root.output == {"status": status, "body": {"content_type": kind, "bytes": len(response.content)}}
    assert PRIVATE not in _metadata(fake) and (how == "missing" or PRIVATE not in fake.dump())


# 直调的请求节点补客户端（11/19 定）：metadata 的 client 取 User-Agent（observability.USER_AGENT，只留可打印字符），截到
# 120 字；插件那一路的不带（world-mcp 的工具节点上有 client:<名字> 的 tag）。

def test_a_direct_request_names_its_client_cut_to_120_characters_and_one_under_a_plugin_tool_does_not(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    agent = "nexus-http/2.1 " + "x" * 200
    assert _write(client, **{"User-Agent": agent}).status_code == 200
    assert _write(client, **{"User-Agent": agent, **UNDER_TOOL}).status_code == 200
    direct, under = fake.sent
    assert direct.root.metadata["client"] == agent[:120] and direct.parent is None
    assert set(under.root.metadata) == REQUEST_KEYS and under.parent == UPSTREAM
    assert direct.tags == under.tags == ["caller:human"]  # 客户端不进 tags


# 根节点记名字（11/19 本人定，方案 A）：直调的根请求节点 metadata 另记 principal_name（主体的显示名，Agent 主体照记）；
# user 照旧是 <scope>/<主体>，名字不进 tags；插件那一路它不是根，不记；认证没过、不知道是谁的不记。

@pytest.mark.parametrize("token", ["human", "agent"])
def test_a_direct_root_names_its_principal_without_changing_the_user_or_the_tags(governed, token):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    assert _write(client, token).status_code == 200
    assert _write(client, token, **UNDER_TOOL).status_code == 200
    assert _write(client, "revoked").status_code == 401
    direct, under, refused = fake.sent
    principal_id, kind = PEOPLE[token]
    assert direct.root.metadata["principal_name"] == NAMES[token]
    assert (direct.user_id, direct.tags) == (f"{SCOPE}/{principal_id}", [f"caller:{kind}"])
    assert (under.user_id, under.tags) == (direct.user_id, direct.tags) and "principal_name" not in under.root.metadata
    assert (refused.user_id, refused.tags) == (None, None) and "principal_name" not in refused.root.metadata
    assert all("principal_name" not in child.metadata for child in direct.root.children)  # 只上请求节点


# 直调的读补对象 id（11/19 定）：没有上游工具节点、成功的读，请求节点记返回了哪些对象与事件（read_refs、read_event_ids，
# 字段名与判据同 world-mcp 工具节点上的），各最多 50 个，超出的另记 *_truncated。

def test_a_direct_read_names_the_objects_and_events_it_returned_up_to_fifty_of_each(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=1.0)))
    for query in ("objects=3&events=2", "objects=51&events=60", ""):
        assert client.get(f"/v1/views?{query}", headers={"Authorization": "agent"}).status_code == 200
    few, many, none = (root.metadata for root in fake.roots())
    assert few["read_refs"] == sorted(f"{object_id}@2" for object_id in OBJECTS[:3])
    assert few["read_event_ids"] == sorted(EVENTS[:2])
    assert not {"read_refs_truncated", "read_event_ids_truncated"} & set(few)
    assert many["read_refs"] == sorted(f"{object_id}@2" for object_id in OBJECTS[:51])[:50]
    assert many["read_event_ids"] == sorted(EVENTS)[:50]
    assert many["read_refs_truncated"] is True and many["read_event_ids_truncated"] is True
    assert (none["read_refs"], none["read_event_ids"], none["empty"]) == ([], [], True)
    assert f"{OTHER_RECEIPT}@1" not in json.dumps(few)  # 只以引用形式出现的（事件的主体）不算读到
    assert PRIVATE not in _metadata(fake)


def test_a_read_under_a_plugin_tool_a_failed_one_or_one_not_answered_in_json_names_nothing(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=1.0)))
    headers = {"Authorization": "agent"}
    assert client.get("/v1/views?objects=2&events=1", headers={**headers, **UNDER_TOOL}).status_code == 200
    assert client.get("/v1/after/missing", headers=headers).status_code == 404  # 提交之后才出错的
    assert client.get("/v1/odd/text", headers=headers).status_code == 200  # 答复不是 JSON：不记、不报错
    roots = fake.roots()
    assert [sent.parent for sent in fake.sent] == [UPSTREAM, None, None]
    assert all(not {"read_refs", "read_event_ids"} & set(root.metadata) for root in roots)
    assert not [line for line in governed if line["event"] == "tracing_skipped"]


def test_read_content_takes_the_context_pack_on_the_context_routes_and_the_whole_answer_elsewhere():
    inside, outside, event = (str(uuid4()) for _ in range(3))
    answer = json.dumps({"context_pack": {"layers": [{"objects": [{"ref": f"{inside}@2", "title": "x"}]}],
                                          "events": [{"event_id": event, "occurred_at": "2026-11-19T09:00:00Z"}]},
                         "plan": {"taken": [{"object_id": outside, "version": 1, "blocks": []}]}}).encode()
    for route in sorted(tracing.CONTEXT_ROUTES):  # 检索计划里的不是交出去的内容（同 world-mcp 的 RunLog.write）
        assert tracing.read_content(route, answer) == {"read_refs": [f"{inside}@2"], "read_event_ids": [event]}
    assert tracing.read_content("/v1/lists/{kind}", answer) == {
        "read_refs": sorted([f"{inside}@2", f"{outside}@1"]), "read_event_ids": [event]}
    for body in (None, b"not json", b"[]", b'"text"', b"5"):
        assert tracing.read_content("/v1/lists/{kind}", body) == {}


# 待定 5（11/16 定）：被路由接住、请求照样 200 的失败事务记 WARNING；ERROR 只留给让请求失败（答复 ≥400）的。

def test_a_failed_transaction_the_route_swallowed_is_a_warning_and_the_receipt_is_unchanged(governed):
    fake = FakeSender()
    response = TestClient(_app(_tracer(fake))).post("/v1/swallowed", json={}, headers={"Authorization": "agent"})
    assert response.status_code == 200
    [root] = fake.roots()
    assert (root.level, root.metadata["status"]) == (None, 200) and "error_code" not in root.metadata
    receipt, swallowed = root.children
    assert (receipt.name, receipt.metadata["receipt_id"], receipt.level) == ("事务 1 · 回执", RECEIPT, None)
    assert (swallowed.name, swallowed.level, swallowed.status_message) == ("事务 2 · 失败", "WARNING", "NOT_FOUND")
    assert swallowed.metadata["error_code"] == "NOT_FOUND"
    assert PRIVATE not in fake.dump()


# 待定 7（11/16 定）：两条取上下文的路由成功的读全记，带包 id、覆盖情况、字数和上限；不带正文，sampled 照实写。

CONTEXT_KEYS = READ_KEYS | {"context_pack_id", "coverage", "used_chars", "max_chars"}


def test_every_object_context_read_is_a_tree_with_its_pack_coverage_and_budget_and_no_content(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, {NEXUS: "nexus"})))
    request_ids = [uuid4().hex for _ in range(5)]
    for request_id in request_ids:
        assert client.post("/v1/world/objects/a/context", json={"question": PRIVATE},
                           headers={"Authorization": "nexus", "X-Request-ID": request_id}).status_code == 200
    roots = fake.roots()
    assert [root.metadata["request_id"] for root in roots] == request_ids
    metadata = roots[0].metadata
    assert set(metadata) == CONTEXT_KEYS and roots[0].level is None
    assert (metadata["context_pack_id"], metadata["used_chars"], metadata["max_chars"]) == (RECEIPT, 763, 24000)
    assert metadata["coverage"] == {"why": True, "what": False}
    assert (metadata["sampled"], metadata["sample_rate"], metadata["budget_ms"]) == (False, 0.0, 8000)
    assert (metadata["returned"], metadata["empty"]) == (None, False)
    [read] = roots[0].children  # 读事务的 input：读的入口与路径参数里的对象
    assert read.input == {"entry": "/v1/world/objects/{object_id}/context", "object_id": "a"}
    assert roots[0].input == {"method": "POST", "path": "/v1/world/objects/a/context", "body": {"question": PRIVATE}}
    assert roots[0].output["body"]["context_pack"]["markdown"] == PRIVATE
    assert PRIVATE not in _metadata(fake)


def test_every_company_context_read_is_a_tree_with_only_its_chars_and_limit(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    assert client.post("/v1/world/company-context", json={}, headers={"Authorization": "agent"}).status_code == 200
    [root] = fake.roots()
    metadata = root.metadata
    assert set(metadata) == READ_KEYS | {"used_chars", "max_chars"}
    assert (metadata["used_chars"], metadata["max_chars"], metadata["sampled"]) == (412, 60000, False)
    assert PRIVATE not in _metadata(fake)


def test_a_context_answer_over_the_counting_limit_still_carries_its_facts(governed, monkeypatch):
    monkeypatch.setattr(tracing, "MAX_COUNTED_BODY", 64)  # 取上下文的答复比数条数的上限大，照样取编号和数
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    assert client.post("/v1/world/objects/a/context", json={}, headers={"Authorization": "agent"}).status_code == 200
    assert client.get("/v1/odd/big", headers={"Authorization": "agent"}).status_code == 200  # 别的读仍不数
    [root] = fake.roots()
    assert (root.metadata["context_pack_id"], root.metadata["used_chars"]) == (RECEIPT, 763)


def test_a_broken_route_match_names_the_tree_unrouted_and_leaves_the_request_alone(governed, monkeypatch):
    from starlette.routing import Route

    def broken(self, scope):
        raise RuntimeError("matches broke")

    monkeypatch.setattr(Route, "matches", broken)
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    path = f"/v1/world/objects/{uuid4()}/context"
    response = client.post(path, json={"question": "x" * (2 << 20)}, headers={"Authorization": "Bearer nexus"})
    assert response.status_code == 413
    assert [root.name for root in fake.roots()] == [f"POST {observability.UNROUTED}"]


def test_the_context_facts_take_only_ids_numbers_and_answered_flags():
    pack = str(uuid4())
    assert tracing.context_facts("/v1/world/objects/{object_id}/context", json.dumps(
        {"context_pack_id": pack, "coverage": {"why": {"answered": True}, "now": {"answered": "yes"}, "bad key": {}},
         "budget": {"used_chars": 5, "max_chars": True}}).encode()) == {"context_pack_id": pack,
                                                                        "coverage": {"why": True}, "used_chars": 5}
    assert tracing.context_facts("/v1/world/objects/{object_id}/context", json.dumps(
        {"context_pack_id": PRIVATE, "coverage": PRIVATE, "budget": PRIVATE}).encode()) == {}
    assert tracing.context_facts("/v1/world/company-context", b"not json") == {}
    assert tracing.context_facts("/v1/world/company-context", None) == {}
    assert tracing.context_facts("/v1/lists/{kind}", b'{"budget": {"used_chars": 1}}') == {}


# 待定 1（11/16 定）：带了 Authorization 头、进事务前就被拒的 422、413、来源权限的 403，记一棵只有请求节点的 ERROR 树，
# 不带身份。没带头的、别的码都不记。

REFUSED_KEYS = REQUEST_KEYS | {"client", "error_code"}  # 直调的，不知道是谁：没有名字


@pytest.mark.parametrize(("path", "body", "status", "code"), [
    ("/v1/world/strict", {"question": PRIVATE, "extra": 1}, 422, "INVALID_REQUEST"),
    ("/v1/world/strict?limit=1", {"question": PRIVATE}, 422, "INVALID_REQUEST"),
    ("/v1/task-writeback/strict", {"extra": PRIVATE}, 422, "HTTP_422"),
    ("/v1/world-app/sources/SOURCE_PERMISSION_MISSING", {}, 403, "SOURCE_PERMISSION_MISSING"),
    ("/v1/world/strict", {"question": "x" * (2 << 20)}, 413, "REQUEST_TOO_LARGE"),
])
def test_a_request_refused_before_its_transaction_with_a_credential_is_only_an_error_request_node(
        governed, path, body, status, code):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, {NEXUS: "nexus"})))
    response = client.post(path, json=body, headers={"Authorization": "Bearer nexus", "X-Request-ID": TRACE_ID})
    assert response.status_code == status
    [sent] = fake.sent
    assert (sent.trace_id, sent.parent) == (TRACE_ID, None)
    root = sent.root
    assert root.children == () and root.end > root.start
    assert (root.level, root.status_message) == ("ERROR", code)
    assert set(root.metadata) == REFUSED_KEYS
    assert (root.metadata["error_code"], root.metadata["status"], root.metadata["transactions"]) == (code, status, 0)
    assert root.metadata["request_id"] == TRACE_ID and root.metadata["method"] == "POST"
    assert (sent.user_id, sent.tags) == (None, None)
    # 来源路由的答复只记回执级投影：错误码、说明都不是编号，留下的是空的
    assert root.output == {"status": status, "body": {} if "world-app/sources" in path else response.json()}
    if status == 413:  # 按 Content-Length 拒的，应用没读请求体：只记声明的字节数
        assert root.input["body"] == {"content_type": "application/json",
                                      "bytes": int(response.request.headers["content-length"])}
    assert PRIVATE not in _metadata(fake)


def test_the_refused_request_is_named_by_its_route_template_even_when_refused_before_routing(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    headers = {"Authorization": "Bearer nexus"}
    assert client.post("/v1/world-app/sources/SOURCE_PERMISSION_MISSING", json={}, headers=headers).status_code == 403
    big = {"question": "x" * (2 << 20)}
    assert client.post(f"/v1/world/objects/{uuid4()}/context", json=big, headers=headers).status_code == 413
    assert client.post("/v1/no/such/route", json=big, headers=headers).status_code == 413
    assert [root.name for root in fake.roots()] == ["POST /v1/world-app/sources/{code}",
                                                    "POST /v1/world/objects/{object_id}/context",
                                                    f"POST {observability.UNROUTED}"]


@pytest.mark.parametrize(("path", "body", "headers", "status"), [
    ("/v1/world/strict", {"question": "q"}, {}, 401),
    ("/v1/world/strict", {"question": "x" * (2 << 20)}, {}, 413),
    ("/v1/world/strict", {"question": "q"}, {"Authorization": "Basic abc"}, 401),
    ("/v1/world-app/sources/FORBIDDEN", {}, {"Authorization": "Bearer nexus"}, 403),
    ("/api/v1/clark/not-a-number", {}, {"Authorization": "Basic dXNlcjpwYXNz"}, 422),
    ("/api/v1/clark/not-a-number", {}, {"Authorization": "Bearer nexus"}, 422),
    ("/api/v1/clark/1", {"x": "x" * (2 << 20)}, {"Authorization": "Basic dXNlcjpwYXNz"}, 413),
    ("/v1/credentials/claim", {"extra": 1}, {"Authorization": "Bearer nexus"}, 422),
    ("/v1/world/strict", {"extra": 1}, {"Authorization": "Bearer  "}, 401),
    ("/v1/nowhere", {}, {"Authorization": "Bearer nexus"}, 404),
])
def test_refusals_without_a_credential_header_or_outside_the_list_send_nothing(governed, path, body, headers, status):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    assert client.post(path, json=body, headers=headers).status_code == status
    assert fake.sent == []


def test_the_error_code_of_a_failed_answer_is_only_a_registered_looking_code():
    assert tracing.error_code(404, b'{"error": {"code": "NOT_FOUND", "message": "x"}}') == "NOT_FOUND"
    for body in (None, b"oops", b"[]", b'{"error": "NOT_FOUND"}', b'{"error": {"code": "not a code"}}',
                 b'{"error": {"code": 5}}', b'{"detail": "x"}'):
        assert tracing.error_code(502, body) == "HTTP_502", body


@pytest.mark.parametrize("shape", ["big", "text"])
def test_an_answer_too_big_or_not_json_is_not_counted_and_not_empty(governed, shape):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    response = client.get(f"/v1/odd/{shape}", headers={"Authorization": "agent"})
    assert response.status_code == 200 and '"items"' in response.text  # 调用方照样拿到全文
    assert fake.sent == []


def test_returned_counts_only_the_known_top_level_lists_of_a_2xx_json_object():
    assert tracing.returned(200, b'{"items": [1, 2], "events": []}') == 2
    assert tracing.returned(200, b'{"object_id": "x", "events": []}') == 0
    assert tracing.returned(200, b'{"snapshot": {"as_of": "x"}}') == 1
    assert tracing.returned(200, b'{"gaps": [], "context_pack": {"materials": []}}') is None
    for status, body in ((200, b"[]"), (200, b"not json"), (200, None), (404, b'{"items": []}'), (200, b'{"items": {}}')):
        assert tracing.returned(status, body) is None


def test_the_sample_rate_takes_a_fraction_from_zero_to_one_and_falls_back_to_one_in_fifty():
    assert tracing.sample_rate("") == (0.02, False) and tracing.sample_rate(" 0.5 ") == (0.5, False)
    assert tracing.sample_rate("0") == (0.0, False) and tracing.sample_rate("1") == (1.0, False)
    for bad in ("1/50", "-0.1", "1.5", "nan", "inf", "fifty"):
        assert tracing.sample_rate(bad) == (0.02, True), bad


def test_the_slow_read_budgets_are_world_mcps_latency_budgets_on_the_routes_it_calls():
    from tkos_world_mcp import tools_v03
    from tkos_world_mcp.tracing import BUDGET_MS, CONTEXT_TOOLS
    from memory_service_app import main

    assert tracing.READ_BUDGET_MS == {"context": BUDGET_MS["context"], "read": BUDGET_MS["read"]}
    assert tracing.CONTEXT_ROUTES == {tools_v03.READS[tool][1] for tool in CONTEXT_TOOLS}
    assert tracing.CONTEXT_ROUTES <= set(main.app.openapi()["paths"])


# 正文（11/18 定）：按路由三档记，都先抹凭证、再按 LIMIT_BYTES 截断（取上下文的答复按 CONTEXT_LIMIT_BYTES，11/19 定）。

@pytest.mark.parametrize(("route", "rule"), [
    ("/v1/credentials/claim", "none"), ("/v1/world-app/source-notifications/oauth/callback", "none"),
    ("/v1/whoami", "none"), ("/v1/health", "none"), ("/oauth/login", "none"), ("/oauth/feishu/callback", "none"),
    ("/authorize", "none"), ("/token", "none"), ("/register", "none"), ("/revoke", "none"),
    ("/.well-known/oauth-authorization-server", "none"), ("/api/v1/entities/{code}", "none"), ("/healthz", "none"),
    ("/v1/world-app/sources", "projection"), ("/v1/world-app/sources/{selection_id}/imports", "projection"),
    ("/v1/world-app/source-notifications/bindings", "projection"), ("/v1/world-app/source-observations", "projection"),
    ("/v1/world-app/service-candidates/{event_id}/prepare", "projection"),
    ("/v1/world-service/sources/imports", "projection"),
    ("/v1/actions", "full"), ("/v1/world/company-context", "full"), ("/v1/world/objects/{object_id}/context", "full"),
    ("/v1/world-app/work-items/{item_id}/reject", "full"), ("/v1/task-writeback/actions", "full"),
    ("/v1/evidence-assets", "full"), ("/v1/no/such/route", "full"),
])
def test_each_route_records_its_bodies_by_one_rule(route, rule):
    assert tracing.body_rule(route) == rule


def test_the_rules_cover_every_route_of_the_real_app_and_none_is_only_the_listed_ones():
    from memory_service_app.main import app

    paths = set(app.openapi()["paths"])
    none = {path for path in paths if tracing.body_rule(path) == "none"}
    assert none == {path for path in paths if path in tracing.NO_BODY or not path.startswith("/v1/")}
    assert tracing.NO_BODY <= paths
    projected = {path for path in paths if tracing.body_rule(path) == "projection"}
    assert projected and all(path.startswith(("/v1/world-app/source", "/v1/world-app/service-candidates",
                                              "/v1/world-service/")) for path in projected)


def test_a_source_route_records_only_the_projection_of_its_query_body_and_answer(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    increment = {"source_id": "source:1", "snapshot_version": "s:2", "batch_id": "b:3",
                 "items": [{"item_id": "item:1", "item_version": "v1", "quote": PRIVATE}]}
    response = client.post(f"/v1/world-app/sources/{SELECTION}/imports?import_id={IMPORT}&note={PRIVATE}",
                           json={"selection_version": 1, "increment": increment}, headers={"Authorization": "agent"})
    assert response.status_code == 200 and PRIVATE in response.text
    [root] = fake.roots()
    assert root.input == {"method": "POST", "path": f"/v1/world-app/sources/{SELECTION}/imports",
                          "query": {"import_id": IMPORT},
                          "body": {"selection_version": 1, "source_id": "source:1", "snapshot_version": "s:2",
                                   "batch_id": "b:3", "items": [{"item_id": "item:1", "item_version": "v1"}]}}
    assert root.output == {"status": 200, "body": {"import_id": IMPORT, "status": "event_recorded", "version": 2,
                                                   "items": [{"item_id": "item:1"}]}}
    assert PRIVATE not in fake.dump()


@pytest.mark.parametrize(("method", "path", "body", "route", "status"), [
    ("POST", f"/oauth/token?code={PRIVATE}", {"client_secret": CREDENTIAL, "code": PRIVATE}, "/oauth/token", 200),
])
def test_credential_and_oauth_routes_record_no_query_and_no_body(governed, method, path, body, route, status):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=1.0)))
    response = client.request(method, path, json=body, headers={"Authorization": "agent"})
    assert response.status_code == status and PRIVATE in response.text
    [root] = fake.roots()
    assert (root.input, root.output) == ({"method": method, "route": route}, {"status": status})
    assert PRIVATE not in fake.dump() and CREDENTIAL not in fake.dump()


def test_a_successful_whoami_sends_nothing_and_a_refused_one_is_recorded_without_its_query_or_who(governed):
    """11/19 本人定：远程 /app/mcp 每个 HTTP 请求都先用调用者的凭证问一次 whoami，成功的不成 trace（读全记也不出）；
    失败的照旧记，探坏凭证、排障要看，只有方法与路由模板，不知道是谁。"""
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=1.0)))
    path = f"/v1/whoami?token={CREDENTIAL}&q={PRIVATE}"
    assert client.get(path, headers={"Authorization": "agent"}).status_code == 200
    assert fake.sent == []
    assert client.get(path, headers={"Authorization": "revoked"}).status_code == 401
    [sent] = fake.sent
    root = sent.root
    assert (root.name, root.level, root.metadata["error_code"]) == ("GET /v1/whoami", "ERROR", "UNAUTHENTICATED")
    assert (root.input, root.output) == ({"method": "GET", "route": "/v1/whoami"}, {"status": 401})
    assert (sent.user_id, sent.tags) == (None, None) and "principal_name" not in root.metadata
    assert PRIVATE not in fake.dump() and CREDENTIAL not in fake.dump()


def _fingerprint(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:16]


# 正文去重（11/19 定）：插件那一路（有上游工具节点）成功的请求，正文在 world-mcp 的工具节点上已有一份，请求节点只记原始
# 字节数与指纹；失败的、直调的照旧记全文。

@pytest.mark.parametrize(("method", "path", "body", "route"), [
    ("POST", "/v1/things/a/actions", {"content": PRIVATE}, "/v1/things/{thing_id}/actions"),
    ("GET", "/v1/lists/items?n=2", None, "/v1/lists/{kind}"),
    ("POST", "/v1/world/objects/a/context", {"question": PRIVATE}, tracing.OBJECT_CONTEXT),
    ("POST", f"/v1/world-app/sources/{SELECTION}/imports?import_id={IMPORT}", {"selection_version": 1, "note": PRIVATE},
     "/v1/world-app/sources/{selection_id}/imports"),
])
def test_a_successful_request_under_a_plugin_tool_records_only_the_size_and_fingerprint_of_each_body(
        governed, method, path, body, route):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=1.0)))
    response = client.request(method, path, json=body, headers={"Authorization": "agent", **UNDER_TOOL})
    assert response.status_code == 200
    [sent] = fake.sent
    root, given = sent.root, response.request.content
    assert sent.parent == UPSTREAM
    assert root.input == {"method": method, "route": route, "bytes": len(given), "sha256_16": _fingerprint(given)}
    assert root.output == {"status": 200, "bytes": len(response.content), "sha256_16": _fingerprint(response.content)}
    assert PRIVATE in response.text + given.decode() and PRIVATE not in fake.dump()
    [transaction] = root.children  # 事务节点照旧：要做的事与表汇总
    assert transaction.input is not None and transaction.output["tables"]["read"]


def test_a_failed_request_under_a_plugin_tool_and_direct_ones_keep_their_bodies_in_full(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=1.0)))
    refused = client.post("/v1/things/a/refused", json={"content": PRIVATE},
                          headers={"Authorization": "agent", **UNDER_TOOL})
    written = _write(client)
    read = client.get("/v1/lists/items?n=2", headers={"Authorization": "agent"})
    assert (refused.status_code, written.status_code, read.status_code) == (409, 200, 200)
    assert [sent.parent for sent in fake.sent] == [UPSTREAM, None, None]
    failed, direct_write, direct_read = fake.roots()
    assert failed.input == {"method": "POST", "path": "/v1/things/a/refused", "body": {"content": PRIVATE}}
    assert failed.output == {"status": 409, "body": refused.json()}
    assert direct_write.input == {"method": "POST", "path": "/v1/things/a/actions",
                                  "body": {"content": PRIVATE, "token": REDACTED}}
    assert direct_write.output == {"status": 200, "body": written.json()}
    assert direct_read.output == {"status": 200, "body": read.json()}


def test_the_fingerprint_covers_every_piece_of_a_body_even_one_too_big_to_keep(governed, monkeypatch):
    monkeypatch.setattr(tracing, "MAX_COUNTED_BODY", 64)
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=1.0)))
    echoed = client.post("/v1/echo", json={"text": PRIVATE * 50}, headers={"Authorization": "agent", **UNDER_TOOL})
    streamed = client.get("/v1/streamed", headers={"Authorization": "agent", **UNDER_TOOL})
    assert echoed.status_code == streamed.status_code == 200 and json.loads(streamed.content) == {"items": [PRIVATE]}
    echo, stream = fake.roots()
    given = echoed.request.content
    assert len(given) > 64 and echo.input["sha256_16"] == _fingerprint(given) and echo.input["bytes"] == len(given)
    for root, response in ((echo, echoed), (stream, streamed)):
        assert root.output == {"status": 200, "bytes": len(response.content), "sha256_16": _fingerprint(response.content)}


def test_credentials_are_wiped_from_the_request_body_the_answer_body_and_the_query(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    body = {"token": "x", "nested": {"api_key": "k", "password": "p", "text": f"误贴的 Bearer {CREDENTIAL} 和 {CREDENTIAL}"},
            "keep": f"{OTHER_RECEIPT}@3", "list": [CREDENTIAL, PRIVATE]}
    response = client.post(f"/v1/echo?api_key=k&q=Bearer%20{CREDENTIAL}&q={PRIVATE}", json=body,
                           headers={"Authorization": "agent"})
    assert response.status_code == 200 and response.json() == {"echo": body}  # 调用方拿到的不抹
    [root] = fake.roots()
    wiped = {"token": REDACTED, "nested": {"api_key": REDACTED, "password": REDACTED,
                                           "text": f"误贴的 {REDACTED} 和 {REDACTED}"},
             "keep": f"{OTHER_RECEIPT}@3", "list": [REDACTED, PRIVATE]}
    assert root.input == {"method": "POST", "path": "/v1/echo", "query": {"api_key": REDACTED, "q": [REDACTED, PRIVATE]},
                          "body": wiped}
    assert root.output == {"status": 200, "body": {"echo": wiped}}
    assert CREDENTIAL not in fake.dump()


def _sent_size(value) -> int:
    """SDK 发出的字节数（langfuse 5.2.0 的 EventSerializer：汉字转义成 6 字节）。"""
    return len(json.dumps(value).encode())


def test_a_request_and_an_answer_over_the_limit_are_each_cut_to_a_marked_head(governed):
    from tkos_world_mcp.tracing import LIMIT_BYTES

    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    body = {"text": f"开头误贴的 {CREDENTIAL} " + "中" * 12_000}  # UTF-8 不到 64 KiB，SDK 发出去超了
    assert client.post("/v1/echo", json=body, headers={"Authorization": "agent"}).status_code == 200
    [root] = fake.roots()
    for given in (root.input, root.output):
        assert given["truncated"] is True and given["bytes"] > LIMIT_BYTES >= _sent_size(given) > LIMIT_BYTES - 1024
        assert given["head"].startswith("{") and REDACTED in given["head"]  # 先抹再截
    assert CREDENTIAL not in fake.dump()
    [receipt] = root.children
    assert receipt.output["receipt_id"] == RECEIPT  # 事务节点不受影响


@pytest.mark.parametrize("path", ["/v1/world/objects/a/context", "/v1/world/company-context"])
def test_a_context_answer_is_kept_whole_up_to_the_context_limit_and_its_request_at_the_usual_one(governed, path):
    """11/19：取上下文两条路由的 output 按 CONTEXT_LIMIT_BYTES（2 MiB）截，input 与别的路由仍按 LIMIT_BYTES。"""
    from tkos_world_mcp.tracing import CONTEXT_LIMIT_BYTES, LIMIT_BYTES

    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    question = {"question": "问" * 12_000}
    answers = []
    for pad in (100_000, 400_000):  # 发出去约 600 KB：64 KiB 以上、2 MiB 以内；约 2.4 MB：超了
        response = client.post(f"{path}?pad={pad}", json=question,
                               headers={"Authorization": "agent"})
        assert response.status_code == 200
        answers.append(response.json())
    kept, cut = fake.roots()
    assert kept.output == {"status": 200, "body": answers[0]}
    assert LIMIT_BYTES < _sent_size(kept.output) <= CONTEXT_LIMIT_BYTES
    assert cut.output["truncated"] is True and CONTEXT_LIMIT_BYTES - 1024 < _sent_size(cut.output) <= CONTEXT_LIMIT_BYTES
    for root in (kept, cut):
        assert root.input["truncated"] is True and LIMIT_BYTES >= _sent_size(root.input)
    assert client.post("/v1/echo", json={"text": "中" * 12_000}, headers={"Authorization": "agent"}).status_code == 200
    other = fake.roots()[-1].output  # 别的路由照旧 64 KiB
    assert other["truncated"] is True and LIMIT_BYTES - 1024 < _sent_size(other) <= LIMIT_BYTES


def test_a_body_that_is_not_json_or_too_big_to_keep_is_only_its_type_and_size(governed, monkeypatch):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    response = client.post("/v1/echo", content=PRIVATE.encode(), headers={"Authorization": "Bearer nexus",
                                                                          "Content-Type": "text/plain"})
    assert response.status_code == 422  # 进事务前被拒、带了凭证的：只有请求节点
    monkeypatch.setattr(tracing, "MAX_COUNTED_BODY", 64)
    big = {"text": PRIVATE * 10}
    answer = client.post("/v1/echo", json=big, headers={"Authorization": "agent"})
    assert answer.status_code == 200
    refused, kept = fake.roots()
    assert refused.input["body"] == {"content_type": "text/plain", "bytes": len(PRIVATE.encode())}
    assert kept.input["body"] == {"content_type": "application/json",
                                  "bytes": int(answer.request.headers["content-length"])}
    assert kept.output["body"] == {"content_type": "application/json", "bytes": len(answer.content)}
    # FastAPI 默认形状的 422 把收到的正文回显在答复里（input），那是答复体，照记；请求体那一边没有字节。
    assert PRIVATE not in json.dumps([refused.input, kept.input, kept.output], ensure_ascii=False)


# 表汇总（11/18 定）：开头一份、末尾一份相减；取不到的记 None，请求照常。

def test_the_table_summary_leaves_out_counts_the_connection_carried_from_earlier_transactions(governed, conns):
    """假连接一开始就有前几个事务没刷出去的数（LEFTOVER：gov_credentials 读过 5 次、gov_action_receipts 插过 1 行）：
    汇总只有这个事务的，开头、末尾各查一次，各包一个 savepoint。"""
    fake = FakeSender()
    assert _write(TestClient(_app(_tracer(fake)))).status_code == 200
    [receipt] = fake.roots()[0].children
    assert receipt.output["tables"]["read"] == {"gov_credentials": 1, "gov_scopes": 1}
    assert receipt.output["tables"]["inserted"]["gov_action_receipts"] == 1
    [conn] = conns
    assert [query for query in conn.statements if "pg_stat_xact_user_tables" in query] == [tracing._TABLE_COUNTS] * 2
    assert conn.savepoints == 3 and conn.statements[0] == tracing._TABLE_COUNTS  # 开头那份在认证之前


@pytest.mark.parametrize(("how", "queried"), [("broken", 1), ("inerror", 1)])
def test_a_summary_that_cannot_be_taken_is_none_and_the_request_is_unchanged(governed, conns, how, queried):
    """查视图出错（权限一类）：只回滚那个 savepoint，开头取不到就不再取；事务体里有语句失败（INERROR）：末尾不查。
    两种都记 None，metadata 不带 tables_read、tables_written，请求和不追踪时一样。"""
    fake = FakeSender()
    response = TestClient(_app(_tracer(fake))).post(f"/v1/stats/{how}", headers={"Authorization": "agent"})
    plain = TestClient(_app()).post(f"/v1/stats/{how}", headers={"Authorization": "agent"})
    assert (response.status_code, response.json()) == (plain.status_code, plain.json()) == (200, response.json())
    [root] = fake.roots()
    [node] = root.children
    assert node.output["tables"] is None and "tables_read" not in node.metadata
    stats = [query for query in conns[0].statements if "pg_stat_xact_user_tables" in query]
    assert len(stats) == queried
    assert not [line for line in governed if line["event"] == "tracing_skipped"]


def test_a_write_whose_summary_cannot_be_taken_is_still_named_a_read(governed):
    """11/18：分不出写没写（表汇总是 None）的不出回执的事务叫读。"""
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=1.0)))
    assert client.post("/v1/stats/unknown", headers={"Authorization": "agent"}).status_code == 200
    [root] = fake.roots()
    assert _shape(root) == ("POST /v1/stats/{how}", ("事务 1 · 读",))
    assert root.children[0].output["tables"] is None


@pytest.mark.parametrize(("rate", "kept"), [(0.0, False), (1.0, True)])
def test_a_write_without_a_receipt_is_still_kept_by_the_read_rules(governed, rate, kept):
    """11/18：叫「写」只是改名字；不出回执的写照旧按读的规则判记不记（C5）：不空、不慢、没抽中就不记，抽中了带读的那组字段。"""
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, rate=rate)))
    assert client.post("/v1/batch?plan=w", headers={"Authorization": "agent"}).status_code == 200
    roots = fake.roots()
    assert bool(roots) is kept
    if kept:
        assert _shape(roots[0]) == ("POST /v1/batch", ("事务 1 · 写",)) and roots[0].metadata["sampled"] is True


def test_the_sdk_mask_wipes_credentials_but_leaves_the_table_summary_alone():
    summary = {"read": {"gov_credentials": 2, "gov_login_secrets": 1}}
    masked = tracing._mask(data={"outcome": "committed", "tables": summary, "token": "x", "note": f"Bearer {CREDENTIAL}"})
    assert masked == {"outcome": "committed", "tables": summary, "token": REDACTED, "note": REDACTED}
    assert tracing._mask(data={"read": {"gov_credentials": 2}}) == {"read": {"gov_credentials": REDACTED}}  # 别处照抹


# 池满（SERVICE_BUSY）、库连不上（EVIDENCE_UNAVAILABLE）：没拿到连接，没有事务，也各发一棵 ERROR 树，事务下只有等连接。

class _Pool:
    def __init__(self, before: dict, after: dict, error: Exception):
        self.stats, self.error = [before, after], error

    def get_stats(self):
        return self.stats.pop(0)

    def connection(self, timeout):
        time.sleep(0.003)
        raise self.error


FULL = {"pool_size": 10, "pool_max": 10, "pool_available": 0}


@pytest.mark.parametrize(("after", "error", "code"), [
    (FULL, PoolTimeout("couldn't get a connection after 1.00 sec"), "SERVICE_BUSY"),
    ({**FULL, "connections_errors": 2}, PoolTimeout("couldn't get a connection after 1.00 sec"), "EVIDENCE_UNAVAILABLE"),
    (FULL, psycopg.OperationalError("connection refused: host=10.0.0.1 password=hunter2"), "EVIDENCE_UNAVAILABLE")])
def test_no_connection_from_the_pool_is_an_error_tree_whose_transaction_only_waited_for_a_connection(
        governed, monkeypatch, after, error, code):
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused@127.0.0.1:1/unused")
    monkeypatch.setenv("GOVERNED_POOL_MAX_SIZE", "10")
    monkeypatch.setenv("GOVERNED_POOL_TIMEOUT_SECONDS", "1")
    pools = []
    monkeypatch.setattr(db, "_pool", lambda *args: pools.append(_Pool(FULL, after, error)) or pools[-1])
    fake = FakeSender()
    traced = TestClient(_app(_tracer(fake, {NEXUS: "nexus"}, rate=1.0)))
    response = traced.get("/v1/pooled", headers={"Authorization": "nexus", "X-Request-ID": TRACE_ID})
    assert response.status_code == 503 and response.json()["error"]["code"] == code
    [sent] = fake.sent
    root = sent.root
    assert _shape(root) == ("GET /v1/pooled", ("事务 1 · 失败", ("等连接",))) and sent.trace_id == TRACE_ID
    assert (root.level, root.status_message) == ("ERROR", code)
    assert set(root.metadata) == REFUSED_KEYS
    assert (root.metadata["error_code"], root.metadata["status"], root.metadata["transactions"]) == (code, 503, 1)
    [failed] = root.children
    assert set(failed.metadata) == {"scope_id", "pool_wait_ms", "error_code"}
    assert (failed.metadata["error_code"], failed.metadata["scope_id"], failed.level) == (code, None, "ERROR")
    [waiting] = failed.children
    assert (waiting.start, waiting.end) == (failed.start, failed.end) and root.start <= waiting.start
    assert _ms(waiting) >= 3 and abs(_ms(waiting) - failed.metadata["pool_wait_ms"]) <= 0.06
    assert (sent.user_id, sent.tags) == (None, None)  # 没认证，不知道是谁
    sent_text = fake.dump()
    message = response.json()["error"]["message"]  # 答复的 message 只在答复体里，异常正文哪里都不进
    assert root.output == {"status": 503, "body": response.json()} and message not in _metadata(fake)
    assert "hunter2" not in sent_text and "refused" not in sent_text
    assert (failed.input, failed.output) == ({"entry": "/v1/pooled"}, {"outcome": code, "tables": None})
    # 没开追踪：同样的 503、同样的答复，什么都不记
    plain = TestClient(_app()).get("/v1/pooled", headers={"Authorization": "nexus", "X-Request-ID": TRACE_ID})
    assert (plain.status_code, plain.json(), plain.headers.get("retry-after")) == (
        503, response.json(), response.headers.get("retry-after"))
    assert tracing.NOTED.get() is None and len(fake.sent) == 1


def test_no_database_configured_is_an_unavailable_error_tree(governed, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL_FILE", raising=False)
    fake = FakeSender()
    response = TestClient(_app(_tracer(fake))).get("/v1/pooled", headers={"Authorization": "agent"})
    assert response.status_code == 503 and response.json()["error"]["code"] == "EVIDENCE_UNAVAILABLE"
    [root] = fake.roots()
    [failed] = root.children
    assert (failed.metadata["error_code"], failed.metadata["pool_wait_ms"]) == ("EVIDENCE_UNAVAILABLE", 0.0)


# 第 6 条：trace id 规则。

def test_a_lowercase_32_hex_request_id_is_the_trace_id_and_anything_else_seeds_one():
    pytest.importorskip("langfuse")
    from langfuse import Langfuse

    assert tracing.trace_id_for(TRACE_ID, Langfuse.create_trace_id) == TRACE_ID
    # 全零的 32 位十六进制合格式，但 OTel 认它无效（span 会落进随机的新 trace），也当不合格、按种子算（独立核验 e）。
    for request_id in (TRACE_ID.upper(), TRACE_ID[:31], "clark-7f3a:trace.01", f"{TRACE_ID}0", "0" * 32):
        made = tracing.trace_id_for(request_id, Langfuse.create_trace_id)
        assert made == Langfuse.create_trace_id(seed=request_id) != request_id
        assert len(made) == 32 and made == made.lower() and int(made, 16) >= 0


def test_the_trace_id_follows_the_request_id_the_middleware_settled_on(governed):
    pytest.importorskip("langfuse")
    from langfuse import Langfuse

    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    generated = _write(client).headers["x-request-id"]  # 没带：中间件自己生成的 32 位十六进制，直接用
    seeded = _write(client, **{"X-Request-ID": "clark-7f3a:trace.01"}).headers["x-request-id"]
    assert [sent.trace_id for sent in fake.sent] == [generated, Langfuse.create_trace_id(seed="clark-7f3a:trace.01")]
    assert seeded == "clark-7f3a:trace.01"


# 问题 a：带了上游 span（W3C traceparent）就挂在它下面，不当 trace 的开头；没带、坏的照旧。

def test_a_traceparent_names_the_upstream_span_only_when_it_is_well_formed():
    assert tracing.parent_of([f"00-{TRACE_ID}-{UPSTREAM}-01"]) == (TRACE_ID, UPSTREAM)
    assert tracing.parent_of([f" 00-{TRACE_ID}-{UPSTREAM}-00 "]) == (TRACE_ID, UPSTREAM)  # 采样位不看
    assert tracing.parent_of([f"01-{TRACE_ID}-{UPSTREAM}-01-later"]) == (TRACE_ID, UPSTREAM)  # 更高版本只取前四段
    for bad in ([], [f"00-{TRACE_ID}-{UPSTREAM}-01"] * 2, [""], ["garbage"], [f"00-{TRACE_ID.upper()}-{UPSTREAM}-01"],
                [f"ff-{TRACE_ID}-{UPSTREAM}-01"], [f"00-{'0' * 32}-{UPSTREAM}-01"], [f"00-{TRACE_ID}-{'0' * 16}-01"],
                [f"00-{TRACE_ID}-{UPSTREAM}-01-later"], [f"00-{TRACE_ID[:31]}-{UPSTREAM}-01"],
                [f"00-{TRACE_ID}-{UPSTREAM[:15]}-01"], [f"00-{TRACE_ID}-{UPSTREAM}-1"], [f"00_{TRACE_ID}_{UPSTREAM}_01"],
                [f"0-{TRACE_ID}-{UPSTREAM}-01"], [f"00-{TRACE_ID}-{UPSTREAM}-01\n00"]):
        assert tracing.parent_of(bad) is None, bad


def test_with_an_upstream_span_the_tree_hangs_under_it_and_is_not_a_trace_of_its_own(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    traceparent = f"00-{TRACE_ID}-{UPSTREAM}-01"
    assert _write(client, **{"X-Request-ID": TRACE_ID, "traceparent": traceparent}).status_code == 200
    [sent] = fake.sent
    assert (sent.trace_id, sent.parent) == (TRACE_ID, UPSTREAM)
    assert _shape(sent.root) == (WRITE, ("事务 1 · 回执", *PHASES))
    assert (sent.user_id, sent.tags) == (f"{SCOPE}/{HUMAN}", ["caller:human"])  # caller 不变
    assert not [line for line in governed if line["event"] == "tracing_skipped"]


def test_an_agent_off_the_caller_table_with_a_matching_traceparent_is_still_hung_under_it(governed):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, {NEXUS: "nexus"})))
    assert _write(client, "agent", **{"X-Request-ID": TRACE_ID, "traceparent": f"00-{TRACE_ID}-{UPSTREAM}-01"}).status_code == 200
    [sent] = fake.sent
    assert sent.parent == UPSTREAM and sent.tags == ["caller:agent"]


@pytest.mark.parametrize("token, headers", [
    # 对照表里登记的服务主体（Nexus、天枢）：trace 在它们自己的项目里，带来的 traceparent（例如 OTel 自动注入）不认
    ("nexus", {"X-Request-ID": TRACE_ID, "traceparent": f"00-{TRACE_ID}-{UPSTREAM}-01"}),
    # trace id 不是这次的请求编号：不是 world-mcp 那样两个头带同一个值
    ("human", {"X-Request-ID": TRACE_ID, "traceparent": f"00-{uuid4().hex}-{UPSTREAM}-01"}),
    ("human", {"X-Request-ID": TRACE_ID.upper(), "traceparent": f"00-{TRACE_ID}-{UPSTREAM}-01"}),
    ("human", {"traceparent": f"00-{TRACE_ID}-{UPSTREAM}-01"}),  # 没带 X-Request-ID：中间件生成的请求编号对不上
])
def test_a_traceparent_from_a_listed_service_or_off_the_request_id_is_not_taken(governed, token, headers):
    pytest.importorskip("langfuse")
    from langfuse import Langfuse

    fake = FakeSender()
    client = TestClient(_app(_tracer(fake, {NEXUS: "nexus"})))
    request_id = _write(client, token, **headers).headers["x-request-id"]
    [sent] = fake.sent  # 照没有上游 span 的规则：自己是 trace 的开头，trace id 按请求编号
    assert (sent.trace_id, sent.parent) == (tracing.trace_id_for(request_id, Langfuse.create_trace_id), None)
    assert not [line for line in governed if line["event"] == "tracing_skipped"]


@pytest.mark.parametrize("traceparent", ["garbage", f"00-{TRACE_ID}-{'0' * 16}-01", f"ff-{TRACE_ID}-{UPSTREAM}-01"])
def test_a_bad_traceparent_falls_back_to_the_request_id_rule_without_a_word(governed, traceparent):
    fake = FakeSender()
    client = TestClient(_app(_tracer(fake)))
    assert _write(client, **{"X-Request-ID": TRACE_ID, "traceparent": traceparent}).status_code == 200
    [sent] = fake.sent
    assert (sent.trace_id, sent.parent) == (TRACE_ID, None)
    assert not [line for line in governed if line["event"] == "tracing_skipped"]


# 第 6 条：追踪出错不外抛，只提示一次。

def test_a_broken_sender_never_changes_the_request_and_says_so_once(governed):
    fake = FakeSender("send")
    client = TestClient(_app(_tracer(fake)))
    for _ in range(3):
        response = _write(client)
        assert response.status_code == 200 and response.json()["receipt_id"] == RECEIPT
    assert client.post("/v1/things/a/refused", json={}, headers={"Authorization": "human"}).status_code == 409
    [said] = [line for line in governed if line["event"] == "tracing_skipped"]
    assert said["reason"] == "RuntimeError"


def test_a_broken_shutdown_only_says_so_once(governed):
    tracer = _tracer(FakeSender("shutdown"))
    tracer.shutdown()
    tracer.shutdown()
    assert [line["reason"] for line in governed if line["event"] == "tracing_skipped"] == ["RuntimeError"]


def test_only_a_failed_send_takes_the_one_hint_and_other_sdk_logs_pass_through(governed, caplog):
    """独立核验 d：SDK 与 OTel 的其他 WARNING 不占「只提示一次」的名额，照常交给根 logger；发送失败的才并进这一次。"""
    tracer = _tracer(FakeSender())
    tracer.quiet_sdk_logs()
    caplog.set_level(logging.WARNING)
    exporter = logging.getLogger("opentelemetry.exporter.otlp.proto.http.trace_exporter")
    logging.getLogger("langfuse").warning("Passed trace ID 'x' is not a valid 32 lowercase hex char Langfuse trace id.")
    exporter.warning("Exporter already shutdown, ignoring batch")
    assert not [line for line in governed if line["event"] == "tracing_skipped"]
    assert [record.getMessage()[:20] for record in caplog.records if record.name.startswith(tracing.SDK_LOGGERS)] == [
        "Passed trace ID 'x' ", "Exporter already shu"]
    caplog.clear()
    exporter.warning("Transient error ConnectionError encountered while exporting span batch, retrying in 1.00s.")
    exporter.error("Failed to export span batch due to timeout, max retries or shutdown.")
    [said] = [line for line in governed if line["event"] == "tracing_skipped"]
    assert said["reason"].startswith(exporter.name) and "Transient error" in said["reason"]
    assert not [record for record in caplog.records if record.name.startswith(tracing.SDK_LOGGERS)]


def test_a_bad_setup_only_says_why_tracing_is_off(tmp_path, governed):
    assert tracing.from_env({tracing.MODE: "otel"}) is None
    assert tracing.from_env({tracing.MODE: "langfuse"}) is None
    env = {tracing.MODE: "langfuse", tracing.BASE_URL: "http://127.0.0.1:9", tracing.PUBLIC_KEY: "pk-lf-test",
           tracing.SECRET_KEY_FILE: str(tmp_path / "missing")}
    assert tracing.from_env(env) is None
    (tmp_path / "empty").write_text("\n")
    assert tracing.from_env({**env, tracing.SECRET_KEY_FILE: str(tmp_path / "empty")}) is None
    reasons = [line["reason"] for line in governed if line["event"] == "tracing_off"]
    assert len(reasons) == 4 and "must be langfuse" in reasons[0]
    assert all(name in reasons[1] for name in (tracing.BASE_URL, tracing.PUBLIC_KEY, tracing.SECRET_KEY_FILE))
    assert "cannot read" in reasons[2] and "is empty" in reasons[3]
    app = FastAPI()
    assert tracing.install(app, {}) is None and app.user_middleware == []


# 真 SDK：第 3 条在本机能核的那一半（发出去的只有元数据，树的父子与起止），第 5 条（Langfuse 连不上）。

class FakeLangfuseServer:
    """假的 Langfuse：收 OTLP（gzip 的 protobuf），只记下来（span，与每批 resource 的属性），一律答 200。"""

    def __init__(self) -> None:
        self.spans: list = []
        self.resources: list[dict] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/api/public/otel/v1/traces":
                    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
                    if self.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    request = ExportTraceServiceRequest.FromString(raw)
                    server.spans.extend(span for resource in request.resource_spans
                                        for scope in resource.scope_spans for span in scope.spans)
                    server.resources.extend({attribute.key: attribute.value.string_value
                                             for attribute in resource.resource.attributes}
                                            for resource in request.resource_spans)
                self.send_response(200)
                self.send_header("Content-Type", "application/x-protobuf")
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.http.shutdown()


def _environment(url: str, tmp_path) -> dict:
    secret = tmp_path / "langfuse-secret-key"
    secret.write_text(f"sk-lf-{uuid4()}\n")
    return {tracing.MODE: "langfuse", tracing.BASE_URL: url, tracing.PUBLIC_KEY: f"pk-lf-{uuid4()}",
            tracing.SECRET_KEY_FILE: str(secret), tracing.ENVIRONMENT: "test", tracing.CALLERS: f"{NEXUS}=nexus",
            tracing.READ_SAMPLE_RATE: "0"}  # 读只有空的、慢的才发：用例不随请求编号偶然多出一棵


def _attributes(span) -> dict:
    return {attribute.key: attribute.value.string_value or list(attribute.value.array_value.values)
            for attribute in span.attributes}


def _flags(span) -> dict:
    return {attribute.key: attribute.value.bool_value for attribute in span.attributes
            if attribute.value.WhichOneof("value") == "bool_value"}


ROOT_FLAGS = ("langfuse.internal.as_root", "langfuse.internal.is_app_root")
PHASE_NAMES = ("等连接", "等 scope 栅栏锁", "执行")


def test_the_real_sdk_sends_the_tree_with_its_parents_times_and_only_metadata(tmp_path, governed):
    pytest.importorskip("langfuse")
    langfuse = FakeLangfuseServer()
    app = _app(env=_environment(langfuse.url, tmp_path))
    tracer, client = app.state.tracer, TestClient(app)
    assert isinstance(tracer, tracing.LangfuseTracer)
    began = time.time_ns()
    try:
        response = client.post("/v1/fenced?wait=0.005", headers={"Authorization": "nexus", "X-Request-ID": TRACE_ID})
        assert response.status_code == 200
        assert client.get("/v1/things/a", headers={"Authorization": "nexus"}).status_code == 200  # 没抽中的读：一个都不发
        tracer.sender.client.flush()
    finally:
        tracer.sender.client.shutdown()
        langfuse.close()
    spans = langfuse.spans
    named = {span.name: span for span in spans}
    assert len(spans) == 5 and set(named) == {"POST /v1/fenced", "事务 1 · 回执", *PHASE_NAMES}
    assert {span.trace_id.hex() for span in spans} == {TRACE_ID}
    root, receipt = named["POST /v1/fenced"], named["事务 1 · 回执"]
    # 父子：请求 → 事务 → 阶段；请求节点的父是本进程的随机父节点（同 SDK 的 trace_context），不在发出的 span 里
    assert receipt.parent_span_id == root.span_id
    assert all(named[name].parent_span_id == receipt.span_id for name in PHASE_NAMES)
    assert root.parent_span_id and root.parent_span_id not in {span.span_id for span in spans}
    # trace 的开头只有请求节点：只它标 as_root，谁都没有 trace 名，Langfuse 就拿它的名字当 trace 名
    assert _flags(root)["langfuse.internal.as_root"] is True
    assert not [span.name for span in spans if span is not root and set(_flags(span)) & set(ROOT_FLAGS)]
    assert not [span.name for span in spans if "langfuse.trace.name" in _attributes(span)]
    # 起止：真实宽度，子在父里面，等栅栏接着执行
    assert all(span.end_time_unix_nano > span.start_time_unix_nano for span in spans)
    assert root.start_time_unix_nano <= receipt.start_time_unix_nano < receipt.end_time_unix_nano <= root.end_time_unix_nano
    assert named["等连接"].start_time_unix_nano == receipt.start_time_unix_nano
    assert named["等 scope 栅栏锁"].end_time_unix_nano == named["执行"].start_time_unix_nano
    assert named["执行"].end_time_unix_nano == receipt.end_time_unix_nano
    assert abs(root.start_time_unix_nano - began) < 60 * 10 ** 9  # 墙钟纳秒
    # user、tags 每个节点都有（子节点的上下文从父节点派生）；input、output 只有请求节点与事务节点有
    for span in spans:
        attributes = _attributes(span)
        assert attributes["langfuse.observation.type"] == "span" and attributes["user.id"] == f"{SCOPE}/{NEXUS}"
        assert [tag.string_value for tag in attributes["langfuse.trace.tags"]] == ["caller:nexus"]
        has = {key.rsplit(".", 1)[1] for key in attributes if key.endswith((".input", ".output"))}
        assert has == ({"input", "output"} if span in (root, receipt) else set()), span.name
    assert json.loads(_attributes(root)["langfuse.observation.input"]) == {
        "method": "POST", "path": "/v1/fenced", "query": {"wait": "0.005"}}
    assert json.loads(_attributes(root)["langfuse.observation.output"]) == {"status": 200, "body": response.json()}
    # 表汇总经 SDK 的 mask 原样发出：gov_credentials 这种表名不会被按键名的规则换成 [redacted]
    assert json.loads(_attributes(receipt)["langfuse.observation.output"])["tables"] == {
        "read": {"gov_credentials": 1, "gov_scopes": 1}}
    assert json.loads(_attributes(receipt)["langfuse.observation.metadata.receipt_id"]) == RECEIPT  # SDK 把值编成 JSON
    assert json.loads(_attributes(root)["langfuse.observation.metadata.transactions"]) == 1
    assert PRIVATE not in json.dumps([{key: str(value) for key, value in _attributes(span).items()} for span in spans],
                                     ensure_ascii=False)
    [on] = [line for line in governed if line["event"] == "tracing_on"]
    assert on["callers"] == ["nexus"] and on["ignored_callers"] == 0
    assert on["read_sample_rate"] == 0.0 and on["read_sample_rate_ignored"] is False
    from opentelemetry import trace
    assert isinstance(trace.get_tracer_provider(), trace.ProxyTracerProvider)  # 没接管进程全局的 TracerProvider


def test_the_real_sdk_hangs_the_tree_under_the_upstream_span_and_leaves_the_trace_name_to_it(tmp_path, governed):
    """问题 a：Langfuse（v4.77.0 eventsTable.ts）给 observation 的 trace 名是它自己设的 trace 名，没设时只有根才拿自己的名字；
    根是没有父节点或带 is_app_root 的。所以有上游 span 时，请求节点要以它为父，树上谁都没有 as_root、is_app_root、trace 名；
    没带、坏的、对照表里的服务主体带来的、trace id 不是请求编号的 traceparent 照旧是 trace 的开头（只请求节点 as_root）。"""
    pytest.importorskip("langfuse")
    langfuse = FakeLangfuseServer()
    app = _app(env=_environment(langfuse.url, tmp_path))
    tracer, client = app.state.tracer, TestClient(app)
    child, unsampled, plain, broken, listed, elsewhere = (uuid4().hex for _ in range(6))
    try:
        for token, trace_id, traceparent in (
                ("human", child, f"00-{child}-{UPSTREAM}-01"), ("human", unsampled, f"00-{unsampled}-{UPSTREAM}-00"),
                ("human", plain, None), ("human", broken, f"00-{broken}-{'0' * 16}-01"),
                ("nexus", listed, f"00-{listed}-{UPSTREAM}-01"),  # 对照表里的服务主体：不认
                ("human", elsewhere, f"00-{uuid4().hex}-{UPSTREAM}-01")):  # trace id 不是请求编号：不认
            headers = {"X-Request-ID": trace_id, **({"traceparent": traceparent} if traceparent else {})}
            assert _write(client, token, **headers).status_code == 200
        tracer.sender.client.flush()
    finally:
        tracer.sender.client.shutdown()
        langfuse.close()
    traces: dict[str, list] = {}
    for span in langfuse.spans:
        traces.setdefault(span.trace_id.hex(), []).append(span)
    assert set(traces) == {child, unsampled, plain, broken, listed, elsewhere}
    assert all(len(spans) == 5 for spans in traces.values())

    def root_of(trace_id):
        [root] = [span for span in traces[trace_id] if span.name == WRITE]
        return root

    for trace_id in (child, unsampled):  # 上游没采样也照样记
        root = root_of(trace_id)
        assert root.parent_span_id.hex() == UPSTREAM
        assert not [span.name for span in traces[trace_id] if set(_flags(span)) & set(ROOT_FLAGS)]
        for span in traces[trace_id]:
            attributes = _attributes(span)
            assert attributes["user.id"] == f"{SCOPE}/{HUMAN}"
            assert [tag.string_value for tag in attributes["langfuse.trace.tags"]] == ["caller:human"]
            # 没有 trace 名（langfuse.trace.name），也没有从别处带进来的其他 trace 级属性
            assert not [key for key in attributes if key.startswith("langfuse.trace.") and key != "langfuse.trace.tags"]
    for trace_id in (plain, broken, listed, elsewhere):
        root = root_of(trace_id)
        assert _flags(root)["langfuse.internal.as_root"] is True and root.parent_span_id.hex() != UPSTREAM
        assert not [span.name for span in traces[trace_id] if span is not root and set(_flags(span)) & set(ROOT_FLAGS)]
    assert not [line for line in governed if line["event"] == "tracing_skipped"]


@pytest.mark.parametrize(("given", "named"), [(None, "runtime-api"), ("  ", "runtime-api"),
                                             ("runtime-api-staging", "runtime-api-staging")])
def test_the_real_sdk_names_the_service_runtime_api_unless_otel_service_name_is_set(tmp_path, governed, given, named):
    """11/19 定：节点的 service.name 在代码里给默认值 runtime-api（以前是 unknown_service:python）；部署里显式设了
    OTEL_SERVICE_NAME 的照它的。"""
    pytest.importorskip("langfuse")
    langfuse = FakeLangfuseServer()
    app = _app(env={**_environment(langfuse.url, tmp_path), **({"OTEL_SERVICE_NAME": given} if given else {})})
    tracer, client = app.state.tracer, TestClient(app)
    try:
        assert _write(client, "nexus").status_code == 200
        tracer.sender.client.flush()
    finally:
        tracer.sender.client.shutdown()
        langfuse.close()
    assert len(langfuse.spans) == 5 and {resource["service.name"] for resource in langfuse.resources} == {named}


def test_a_real_sdk_that_changed_under_us_leaves_requests_alone_and_says_so_once(tmp_path, governed, monkeypatch):
    """发送端用了 SDK 的私有属性 _otel_tracer：哪天 SDK 改了它，请求照常，只提示一次，什么都不发。"""
    pytest.importorskip("langfuse")
    langfuse = FakeLangfuseServer()
    app = _app(env=_environment(langfuse.url, tmp_path))
    tracer, client = app.state.tracer, TestClient(app)
    monkeypatch.delattr(tracer.sender.client, "_otel_tracer")
    try:
        for _ in range(2):
            response = _write(client, "nexus")
            assert response.status_code == 200 and response.json()["receipt_id"] == RECEIPT
        assert client.post("/v1/things/a/refused", json={}, headers={"Authorization": "human"}).status_code == 409
        tracer.sender.client.flush()
    finally:
        tracer.sender.client.shutdown()
        langfuse.close()
    assert langfuse.spans == []
    assert [line["reason"] for line in governed if line["event"] == "tracing_skipped"] == ["AttributeError"]


def test_the_app_sends_what_is_buffered_when_it_shuts_down(tmp_path, governed):
    """install 把发完缓冲挂在 app 的 lifespan 收尾上：不手动 flush，关了 app 就发出去（SDK 默认 5 秒一批）。"""
    pytest.importorskip("langfuse")
    langfuse = FakeLangfuseServer()
    try:
        app = _app(env=_environment(langfuse.url, tmp_path))
        with TestClient(app) as client:
            assert _write(client, "nexus", **{"X-Request-ID": TRACE_ID}).status_code == 200
            assert langfuse.spans == []  # 还在缓冲里
    finally:
        langfuse.close()
    assert len(langfuse.spans) == 5 and {span.trace_id.hex() for span in langfuse.spans} == {TRACE_ID}


PROBE_APP = """
import time

from fastapi import FastAPI
from memory_service_runtime import observability, tracing

app = FastAPI()


@app.post("/v1/things")
def write():
    now = time.perf_counter()  # 同 db._governed 交出的一行和时间点
    tracing.note({"scope_id": "s", "outcome": "committed", "receipt_id": "r-1"}, None, pool=(now - 0.002, now),
                 end=time.perf_counter())
    return {"ok": True}


tracing.install(app)
app.add_middleware(observability.RequestIdMiddleware)
"""


def test_a_sigterm_to_uvicorn_still_sends_the_last_spans(tmp_path):
    """A23 验收 11/13 实测：uvicorn 收到 SIGTERM 正常关闭后会再抛一次信号，进程按信号退出、atexit 不跑；
    发完缓冲要在 lifespan 收尾里做，写完 0.3 秒就关进程，整棵树也要发出去。"""
    pytest.importorskip("langfuse")
    (tmp_path / "probe_app.py").write_text(PROBE_APP, encoding="utf-8")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    langfuse = FakeLangfuseServer()
    env = {key: value for key, value in _environment(langfuse.url, tmp_path).items() if key != tracing.CALLERS}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "probe_app:app", "--app-dir", str(tmp_path),
                               "--host", "127.0.0.1", "--port", str(port)], env={**os.environ, **env},
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                assert httpx.post(f"http://127.0.0.1:{port}/v1/things", timeout=2).status_code == 200
                break
            except httpx.TransportError:
                time.sleep(0.1)
        else:
            pytest.fail("the probe app did not start")
        time.sleep(0.3)
        server.send_signal(signal.SIGTERM)
        server.wait(timeout=60)
    finally:
        if server.poll() is None:
            server.kill()
        langfuse.close()
    assert sorted(span.name for span in langfuse.spans) == sorted(["POST /v1/things", "事务 1 · 回执", "等连接", "执行"])


def test_an_unreachable_langfuse_leaves_requests_alone_and_says_so_once(tmp_path, governed, caplog):
    pytest.importorskip("langfuse")
    with socket.socket() as probe:  # 拿一个刚空出来、没人听的端口
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    app = _app(env=_environment(f"http://127.0.0.1:{port}", tmp_path))
    tracer, client = app.state.tracer, TestClient(app)
    caplog.set_level(logging.WARNING)
    try:
        for _ in range(2):
            began = time.monotonic()
            assert _write(client).status_code == 200
            assert client.post("/v1/things/a/refused", json={}, headers={"Authorization": "human"}).status_code == 409
            assert time.monotonic() - began < 2  # 请求不等 Langfuse
            tracer.sender.client.flush()  # 每批都真发一次、都失败
    finally:
        tracer.sender.client.shutdown()
    said = [line for line in governed if line["event"] == "tracing_skipped"]
    assert len(said) == 1 and str(port) in said[0]["reason"]
    # 每批发送失败的那一两行不再往上传（不开时它们经根 logger 的兜底处理器每批都上 stderr）。
    assert not [record for record in caplog.records if record.name.startswith(tracing.SDK_LOGGERS)
                and tracing._SEND_FAILED.search(record.getMessage())]


@pytest.mark.parametrize(("method", "path", "template"), [
    ("POST", "/v1/world/objects/0b0e6c0a-1c1a-4b6e-9c55-0d9f0a3d3b11/context", "/v1/world/objects/{object_id}/context"),
    ("GET", "/v1/objects/0b0e6c0a-1c1a-4b6e-9c55-0d9f0a3d3b11", "/v1/objects/{object_id}"),
    ("POST", "/v1/no/such/route", observability.UNROUTED),
])
def test_a_request_refused_before_routing_is_named_by_the_real_apps_route_template(method, path, template):
    # 真 main.app 的顶层是 include_router 装进来的路由组（FastAPI 0.141 起是没有 .path 的 _IncludedRouter），
    # 只扫顶层会找不到模板、退回带实际 id 的原始 path（C3.2）；配不上的也不用原始 path。
    from memory_service_app.main import app

    scope = {"type": "http", "method": method, "path": path, "root_path": "", "headers": [], "query_string": b"",
             "app": app}
    assert observability.route_path(scope) == template
