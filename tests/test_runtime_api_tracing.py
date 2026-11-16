"""runtime-api 的追踪（memory_service_runtime.tracing，A23）：默认关，不开时什么都不变；开了给出了回执或失败的治理事务
各发一条只有元数据的 span，读按空、慢、抽样至多一条，没拿到连接的 503 也发一条；trace id 规则、caller 对照、不记正文、
追踪出错不外抛、Langfuse 连不上只提示一次。

不连数据库、不连真 Langfuse：治理事务走真的 db._governed，连接是假的（同 test_service_busy），认证换成按 token 给身份；
Langfuse 用假客户端，或本进程起的假服务（真 SDK 发 OTLP 给它）、一个没人听的端口。
"""
from __future__ import annotations

from contextlib import contextmanager
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from uuid import uuid4

from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient
import httpx
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, ConfigDict
import pytest

from memory_service_app.limits import BodyLimitMiddleware
from memory_service_runtime import observability, tracing
from memory_service_runtime.governed import db
from memory_service_runtime.governed.errors import GovernedError
from memory_service_runtime.governed.list_query import strict_query
from memory_service_runtime.governed.routes import bearer, install_errors

SCOPE, HUMAN, AGENT, NEXUS, RECEIPT, OTHER_RECEIPT, TASK = (str(uuid4()) for _ in range(7))
PRIVATE = "只在库里的会议原文片段"
TRACE_ID = uuid4().hex
UPSTREAM = uuid4().hex[:16]  # 上游 span 的 id（world-mcp 那条 tool observation 一类）
PEOPLE = {"human": (HUMAN, "human"), "agent": (AGENT, "agent"), "nexus": (NEXUS, "agent")}
LINE_KEYS = {"event", "request_id", "scope_id", "pool_wait_ms", "lock_wait_ms", "held_ms", "outcome"}
ACTION_KEYS = {"action_type", "receipt_id", "effect_task_ids", "replayed"}


class _Conn:
    @contextmanager
    def transaction(self):
        yield


@pytest.fixture
def governed(monkeypatch):
    """真的 db._governed，假的连接与认证：token 是 PEOPLE 的键，别的都当凭证无效。交回记下的运行记录。"""
    def authenticate(conn, token):
        if token not in PEOPLE:
            raise GovernedError("UNAUTHENTICATED")
        principal_id, principal_type = PEOPLE[token]
        return db.AuthContext(scope_id=SCOPE, tenant_id="t", company_id="c", principal_id=principal_id,
                              principal_type=principal_type, auth_epoch=1, assignments=[])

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
        with db._governed(_Conn(), authorization, 1.5):
            return db.record_action({"action_type": "record_event", "receipt_id": RECEIPT, "effect_task_ids": [TASK]},
                                    replayed=False)

    @app.post("/v1/imports")
    def imports(body: dict, authorization: str = Header()):  # 来源导入一类：一个请求里几个事务、几张回执
        with db._governed(_Conn(), authorization, 0.0):
            pass  # 认身份、核选择，不出回执
        for receipt in (RECEIPT, OTHER_RECEIPT):
            with db._governed(_Conn(), authorization, 0.0):
                db.record_action({"action_type": "record_event", "receipt_id": receipt}, replayed=receipt == OTHER_RECEIPT)
        return {"imports": 2}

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
    def context(object_id: str, body: dict, pause: float = 0.0, authorization: str = Header()):  # 取上下文：落一行包，不出回执
        with db._governed(_Conn(), authorization, 0.0):
            time.sleep(pause)
            return {"context_pack_id": RECEIPT, "question": PRIVATE,
                    "context_pack": {"markdown": PRIVATE, "layers": []}, "plan": {"taken": [{"key": PRIVATE}]},
                    "coverage": {"why": {"question": PRIVATE, "answered": True, "evidence": [{"ref": PRIVATE}],
                                         "gap": None},
                                 "what": {"question": PRIVATE, "answered": False, "evidence": [], "gap": PRIVATE}},
                    "budget": {"max_chars": 24000, "used_chars": 763, "max_events_per_object": 20,
                               "window_start": "2026-11-01T00:00:00Z", "estimated_tokens": 191, "over_budget": False}}

    @app.post("/v1/world/company-context")
    def company_context(body: dict, authorization: str = Header()):  # 公司全局取材：不落包，只有字数和上限
        with db._governed(_Conn(), authorization, 0.0):
            return {"question": PRIVATE, "context_pack": {"markdown": PRIVATE, "chars": 412, "max_chars": 60000,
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

    app.add_middleware(BodyLimitMiddleware)  # 同 main.py：在 TraceMiddleware 里面，413 也经过它
    if env is not None:
        tracer = tracing.install(app, env)
    elif tracer is not None:
        app.add_middleware(tracing.TraceMiddleware, tracer=tracer)
    app.add_middleware(observability.RequestIdMiddleware)
    app.state.tracer = tracer
    return app


class FakeObservation:
    def __init__(self, calls: list, fail: str | None) -> None:
        self.calls, self.fail = calls, fail

    def end(self):
        if self.fail == "end":
            raise RuntimeError("end broke")
        self.calls.append(("end", {}))


class FakeLangfuse:
    """记下追踪交给 SDK 的每一步；fail 指定哪一步抛错。没有 create_score：打了分数就会报错。"""

    def __init__(self, fail: str | None = None) -> None:
        self.calls: list = []
        self.propagated: list[dict] = []
        self.fail = fail

    @contextmanager
    def propagate(self, **attributes):
        if self.fail == "propagate":
            raise RuntimeError("propagate broke")
        self.propagated.append(attributes)
        yield

    def start_observation(self, **fields):
        if self.fail == "start":
            raise RuntimeError("start broke")
        self.calls.append(("start", fields))
        return FakeObservation(self.calls, self.fail)

    def started(self) -> list[dict]:
        return [fields for name, fields in self.calls if name == "start"]

    def shutdown(self):
        if self.fail == "shutdown":
            raise RuntimeError("shutdown broke")
        self.calls.append(("shutdown", {}))


def _create_trace_id(*, seed=None):
    from langfuse import Langfuse
    return Langfuse.create_trace_id(seed=seed)


def _tracer(fake: FakeLangfuse, table=None, rate=0.0) -> tracing.LangfuseTracer:
    """抽样比例默认 0：读只有空的、慢的才发，用例不随请求编号偶然多出一条。"""
    return tracing.LangfuseTracer(fake, fake.propagate, _create_trace_id, table, rate)


def _write(client: TestClient, token: str = "human", **headers):
    return client.post("/v1/things/a/actions", json={"content": PRIVATE, "token": "x"},
                       headers={"Authorization": token, **headers})


# 验收第 1 条：默认不开时行为和现在一样。

def test_tracing_is_off_by_default_and_the_app_does_not_install_it(governed):
    assert tracing.from_env({}) is None and governed == []
    from memory_service_app import main
    assert tracing.TraceMiddleware not in [middleware.cls for middleware in main.app.user_middleware]


def test_without_tracing_requests_and_their_log_lines_are_unchanged(governed):
    client = TestClient(_app())
    response = _write(client, **{"X-Request-ID": TRACE_ID})
    assert response.status_code == 200 and response.json()["receipt_id"] == RECEIPT
    assert response.headers["x-request-id"] == TRACE_ID
    [line] = [line for line in governed if line["event"] == "governed_transaction"]
    assert set(line) == LINE_KEYS - {"request_id"} | ACTION_KEYS and line["outcome"] == "committed"
    assert client.post("/v1/things/a/refused", json={}, headers={"Authorization": "human"}).status_code == 409
    assert tracing.NOTED.get() is None
    assert not [line for line in governed if line["event"].startswith("tracing")]


# 第 3 条（无库的那一半）与第 6 条：只记元数据，名字是路由模板，caller 按对照表。

def test_a_write_is_one_span_named_by_its_route_with_metadata_and_no_content(governed):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake, {NEXUS: "nexus"})))
    response = _write(client, "nexus", **{"X-Request-ID": TRACE_ID})
    assert response.status_code == 200
    [started] = fake.started()
    assert started["name"] == "POST /v1/things/{thing_id}/actions" and started["as_type"] == "span"
    assert started["trace_context"] == {"trace_id": TRACE_ID}
    assert "input" not in started and "output" not in started
    assert started["level"] is None and started["status_message"] is None
    metadata = started["metadata"]
    assert set(metadata) == {"request_id", "method", "route", "status", "duration_ms", "scope_id", "pool_wait_ms",
                             "lock_wait_ms", "held_ms"} | ACTION_KEYS
    assert (metadata["request_id"], metadata["route"], metadata["status"]) == (TRACE_ID, "/v1/things/{thing_id}/actions", 200)
    assert (metadata["receipt_id"], metadata["effect_task_ids"], metadata["replayed"]) == (RECEIPT, [TASK], False)
    assert (metadata["scope_id"], metadata["action_type"], metadata["pool_wait_ms"]) == (SCOPE, "record_event", 1.5)
    assert metadata["duration_ms"] >= 0 and metadata["held_ms"] >= 0
    assert fake.propagated == [{"user_id": f"{SCOPE}/{NEXUS}", "tags": ["caller:nexus"]}]
    assert [name for name, _ in fake.calls] == ["start", "end"]  # 不打分数
    assert PRIVATE not in json.dumps([fake.calls, fake.propagated], ensure_ascii=False, default=str)
    assert not [line for line in governed if line["event"] == "tracing_skipped"]


@pytest.mark.parametrize(("token", "principal", "tag"), [("human", HUMAN, "caller:human"), ("agent", AGENT, "caller:agent")])
def test_people_are_human_and_agents_off_the_table_are_agent(governed, token, principal, tag):
    fake = FakeLangfuse()
    # 对照表里写了人的 id 也不改：人一律 human，不写名字。
    assert _write(TestClient(_app(_tracer(fake, {HUMAN: "somebody", NEXUS: "nexus"}))), token).status_code == 200
    assert fake.propagated == [{"user_id": f"{SCOPE}/{principal}", "tags": [tag]}]


def test_the_caller_table_takes_uuid_and_lowercase_name_pairs_and_counts_the_rest():
    upper = NEXUS.upper()
    table, ignored = tracing.callers(f" {upper}=nexus , {AGENT}=tianshu,,not-a-uuid=x,{HUMAN}=Bad Name,{TASK}=")
    assert table == {NEXUS: "nexus", AGENT: "tianshu"} and ignored == 3
    assert tracing.caller("agent", NEXUS, table) == "nexus" and tracing.caller("agent", HUMAN, table) == "agent"
    assert tracing.caller("human", NEXUS, table) == "human" and tracing.caller(None, None, table) is None


# 第 4 条：失败的事务出一条 ERROR。成功的读不空、不慢、没抽中就不出（读的规则见下面「读」一节）。

def test_a_read_that_is_neither_empty_slow_nor_sampled_sends_nothing(governed):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)))
    assert client.get("/v1/things/a", headers={"Authorization": "agent"}).json() == {"thing": PRIVATE}
    assert client.get("/v1/lists/items?n=2", headers={"Authorization": "agent"}).status_code == 200
    assert fake.calls == []


def test_a_failed_transaction_is_one_error_span_with_its_code_and_no_message(governed):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)))
    response = client.post("/v1/things/a/refused", json={"content": PRIVATE}, headers={"Authorization": "agent"})
    assert response.status_code == 409 and PRIVATE in response.text  # 调用方照样拿到原来的答复
    [started] = fake.started()
    assert started["name"] == "POST /v1/things/{thing_id}/refused"
    assert started["level"] == "ERROR" and started["status_message"] == "VERSION_CONFLICT"
    assert started["metadata"]["error_code"] == "VERSION_CONFLICT" and started["metadata"]["status"] == 409
    assert "receipt_id" not in started["metadata"] and "outcome" not in started["metadata"]
    assert PRIVATE not in json.dumps(fake.calls, ensure_ascii=False, default=str)


def test_a_credential_that_does_not_authenticate_is_an_error_span_without_user_or_caller(governed):
    fake = FakeLangfuse()
    assert _write(TestClient(_app(_tracer(fake))), "revoked").status_code == 401
    [started] = fake.started()
    assert started["level"] == "ERROR" and started["metadata"]["error_code"] == "UNAUTHENTICATED"
    assert started["metadata"]["scope_id"] is None
    assert fake.propagated == [{"user_id": None, "tags": None}]


def test_each_receipt_in_one_request_is_its_own_span_in_the_same_trace(governed):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)))
    response = client.post("/v1/imports", json={}, headers={"Authorization": "agent", "X-Request-ID": TRACE_ID})
    assert response.status_code == 200
    started = fake.started()
    assert [(s["metadata"]["receipt_id"], s["metadata"]["replayed"]) for s in started] == [(RECEIPT, False),
                                                                                           (OTHER_RECEIPT, True)]
    assert {s["trace_context"]["trace_id"] for s in started} == {TRACE_ID}
    assert {s["name"] for s in started} == {"POST /v1/imports"}


# 读（11/13 本人定）：空的、慢的全记，其余按请求编号抽样；一个请求至多一条，只有元数据。

READ_KEYS = {"request_id", "method", "route", "status", "duration_ms", "scope_id", "pool_wait_ms", "lock_wait_ms",
             "held_ms", "transactions", "returned", "empty", "slow", "budget_ms", "sampled", "sample_rate"}


@pytest.mark.parametrize(("path", "count"), [("/v1/lists/items", 0), ("/v1/lists/events", 0), ("/v1/lists/children", 0),
                                             ("/v1/lists/snapshot", 0)])
def test_an_empty_read_is_always_one_span_with_metadata_only(governed, path, count):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake, {NEXUS: "nexus"})))
    assert client.get(path, headers={"Authorization": "nexus", "X-Request-ID": TRACE_ID}).status_code == 200
    [started] = fake.started()
    assert started["name"] == "GET /v1/lists/{kind}" and started["trace_context"] == {"trace_id": TRACE_ID}
    assert started["level"] is None and started["status_message"] is None
    assert "input" not in started and "output" not in started
    metadata = started["metadata"]
    assert set(metadata) == READ_KEYS
    assert (metadata["returned"], metadata["empty"], metadata["slow"], metadata["sampled"]) == (count, True, False, False)
    assert (metadata["status"], metadata["scope_id"], metadata["transactions"], metadata["pool_wait_ms"]) == (200, SCOPE, 1, 1.5)
    assert (metadata["budget_ms"], metadata["sample_rate"]) == (3000, 0.0)
    assert fake.propagated == [{"user_id": f"{SCOPE}/{NEXUS}", "tags": ["caller:nexus"]}]
    assert [name for name, _ in fake.calls] == ["start", "end"]


@pytest.mark.parametrize(("path", "count"), [("/v1/lists/items?n=3", 3), ("/v1/lists/events?n=1", 1),
                                             ("/v1/lists/snapshot?n=1", 1), ("/v1/things/a", None)])
def test_a_read_that_returns_something_counts_it_and_is_not_empty(governed, path, count):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake, rate=1.0)))
    assert client.get(path, headers={"Authorization": "agent"}).status_code == 200
    [started] = fake.started()
    assert (started["metadata"]["returned"], started["metadata"]["empty"]) == (count, False)
    assert PRIVATE not in json.dumps(fake.calls, ensure_ascii=False, default=str)


def test_a_slow_read_is_always_one_span_and_context_reads_get_the_context_budget(governed, monkeypatch):
    monkeypatch.setattr(tracing, "READ_BUDGET_MS", {"context": 60_000, "read": 5})
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)))
    headers = {"Authorization": "human"}
    assert client.get("/v1/lists/items?n=2&pause=0.05", headers=headers).status_code == 200
    assert client.post("/v1/world/objects/a/context?pause=0.05", json={"question": PRIVATE}, headers=headers).status_code == 200
    listed, context = fake.started()  # 取上下文按 context 的阈值，0.05 秒不算慢；它是全记的，照样发
    assert context["metadata"]["slow"] is False and context["metadata"]["budget_ms"] == 60_000
    metadata = listed["metadata"]
    assert (metadata["route"], metadata["slow"], metadata["empty"], metadata["returned"]) == ("/v1/lists/{kind}", True, False, 2)
    assert metadata["budget_ms"] == 5 and metadata["duration_ms"] > 5
    monkeypatch.setattr(tracing, "READ_BUDGET_MS", {"context": 5, "read": 60_000})
    assert client.post("/v1/world/objects/a/context?pause=0.05", json={}, headers=headers).status_code == 200
    started = fake.started()[-1]
    assert started["name"] == "POST /v1/world/objects/{object_id}/context"
    assert (started["metadata"]["slow"], started["metadata"]["budget_ms"]) == (True, 5)
    assert PRIVATE not in json.dumps(fake.calls, ensure_ascii=False, default=str)


def test_reads_are_sampled_by_their_request_id_at_the_configured_rate(governed):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake, rate=0.25)))
    request_ids = [uuid4().hex for _ in range(200)]
    for request_id in request_ids + request_ids[:20]:  # 同一个编号再读一次，结果一样
        assert client.get("/v1/things/a", headers={"Authorization": "agent", "X-Request-ID": request_id}).status_code == 200
    expected = [request_id for request_id in request_ids + request_ids[:20] if tracing.sampled(request_id, 0.25)]
    started = fake.started()
    assert [s["metadata"]["request_id"] for s in started] == expected
    assert 20 <= len({s["metadata"]["request_id"] for s in started}) <= 85  # 200 个里约 50 个
    assert all(s["metadata"]["sampled"] and not s["metadata"]["empty"] and s["metadata"]["sample_rate"] == 0.25
               for s in started)


def test_sampling_is_a_fixed_fraction_of_request_ids():
    ids = [uuid4().hex for _ in range(20_000)]
    assert not any(tracing.sampled(request_id, 0.0) for request_id in ids[:100])
    assert all(tracing.sampled(request_id, 1.0) for request_id in ids[:100])
    assert abs(sum(tracing.sampled(request_id, 0.02) for request_id in ids) / len(ids) - 0.02) < 0.006
    assert [tracing.sampled(request_id, 0.3) for request_id in ids[:50]] == [tracing.sampled(request_id, 0.3)
                                                                             for request_id in ids[:50]]


def test_an_empty_read_also_says_whether_it_was_sampled(governed):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake, rate=0.5)))
    request_ids = [uuid4().hex for _ in range(20)]
    for request_id in request_ids:
        client.get("/v1/lists/items", headers={"Authorization": "agent", "X-Request-ID": request_id})
    assert [s["metadata"]["sampled"] for s in fake.started()] == [tracing.sampled(i, 0.5) for i in request_ids]


def test_a_read_of_several_transactions_is_one_span_with_their_waits_added(governed):
    fake = FakeLangfuse()
    assert TestClient(_app(_tracer(fake))).get("/v1/several", headers={"Authorization": "agent"}).status_code == 200
    [started] = fake.started()
    assert (started["metadata"]["transactions"], started["metadata"]["pool_wait_ms"]) == (3, 4.0)
    assert started["metadata"]["lock_wait_ms"] is None and started["metadata"]["empty"] is True


def test_reads_inside_a_request_with_receipts_are_not_spans_of_their_own(governed):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake, rate=1.0)))
    assert client.post("/v1/imports", json={}, headers={"Authorization": "agent"}).status_code == 200
    assert [s["metadata"]["receipt_id"] for s in fake.started()] == [RECEIPT, OTHER_RECEIPT]
    assert not [s for s in fake.started() if "sampled" in s["metadata"]]


@pytest.mark.parametrize(("how", "status", "code"), [("missing", 404, "NOT_FOUND"), ("odd", 409, "HTTP_409"),
                                                    ("broken", 500, "HTTP_500")])
def test_a_request_that_fails_after_its_transactions_committed_is_always_an_error_span(governed, how, status, code):
    """独立核验（11/13）：事务都提交了、答复却是 4xx、5xx 的，失败都记，不按读抽样；错误码不带 message。"""
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)), raise_server_exceptions=False)
    assert client.get(f"/v1/after/{how}", headers={"Authorization": "agent"}).status_code == status
    [started] = fake.started()
    assert started["level"] == "ERROR" and started["status_message"] == code
    metadata = started["metadata"]
    assert (metadata["error_code"], metadata["status"], metadata["empty"], metadata["returned"]) == (code, status, False, None)
    assert PRIVATE not in json.dumps(fake.calls, ensure_ascii=False, default=str)


# 待定 5（11/16 定）：被路由接住、请求照样 200 的失败事务记 WARNING；ERROR 只留给让请求失败（答复 ≥400）的。

def test_a_failed_transaction_the_route_swallowed_is_a_warning_and_the_receipt_is_unchanged(governed):
    fake = FakeLangfuse()
    response = TestClient(_app(_tracer(fake))).post("/v1/swallowed", json={}, headers={"Authorization": "agent"})
    assert response.status_code == 200
    receipt, swallowed = fake.started()
    assert (receipt["metadata"]["receipt_id"], receipt["level"]) == (RECEIPT, None)
    assert (swallowed["level"], swallowed["status_message"]) == ("WARNING", "NOT_FOUND")
    assert (swallowed["metadata"]["error_code"], swallowed["metadata"]["status"]) == ("NOT_FOUND", 200)
    assert PRIVATE not in json.dumps(fake.calls, ensure_ascii=False, default=str)


# 待定 7（11/16 定）：两条取上下文的路由成功的读全记，带包 id、覆盖情况、字数和上限；不带正文，sampled 照实写。

CONTEXT_KEYS = READ_KEYS | {"context_pack_id", "coverage", "used_chars", "max_chars"}


def test_every_object_context_read_is_a_span_with_its_pack_coverage_and_budget_and_no_content(governed):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake, {NEXUS: "nexus"})))
    request_ids = [uuid4().hex for _ in range(5)]
    for request_id in request_ids:
        assert client.post("/v1/world/objects/a/context", json={"question": PRIVATE},
                           headers={"Authorization": "nexus", "X-Request-ID": request_id}).status_code == 200
    started = fake.started()
    assert [s["metadata"]["request_id"] for s in started] == request_ids
    metadata = started[0]["metadata"]
    assert set(metadata) == CONTEXT_KEYS and started[0]["level"] is None
    assert (metadata["context_pack_id"], metadata["used_chars"], metadata["max_chars"]) == (RECEIPT, 763, 24000)
    assert metadata["coverage"] == {"why": True, "what": False}
    assert (metadata["sampled"], metadata["sample_rate"], metadata["budget_ms"]) == (False, 0.0, 8000)
    assert (metadata["returned"], metadata["empty"]) == (None, False)
    assert PRIVATE not in json.dumps([fake.calls, fake.propagated], ensure_ascii=False, default=str)


def test_every_company_context_read_is_a_span_with_only_its_chars_and_limit(governed):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)))
    assert client.post("/v1/world/company-context", json={}, headers={"Authorization": "agent"}).status_code == 200
    [started] = fake.started()
    metadata = started["metadata"]
    assert set(metadata) == READ_KEYS | {"used_chars", "max_chars"}
    assert (metadata["used_chars"], metadata["max_chars"], metadata["sampled"]) == (412, 60000, False)
    assert PRIVATE not in json.dumps(fake.calls, ensure_ascii=False, default=str)


def test_a_context_answer_over_the_counting_limit_still_carries_its_facts(governed, monkeypatch):
    monkeypatch.setattr(tracing, "MAX_COUNTED_BODY", 64)  # 取上下文的答复比数条数的上限大，照样取编号和数
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)))
    assert client.post("/v1/world/objects/a/context", json={}, headers={"Authorization": "agent"}).status_code == 200
    assert client.get("/v1/odd/big", headers={"Authorization": "agent"}).status_code == 200  # 别的读仍不数
    [started] = fake.started()
    assert (started["metadata"]["context_pack_id"], started["metadata"]["used_chars"]) == (RECEIPT, 763)


def test_a_broken_route_match_names_the_span_by_its_raw_path_and_leaves_the_request_alone(governed, monkeypatch):
    from starlette.routing import Route

    def broken(self, scope):
        raise RuntimeError("matches broke")

    monkeypatch.setattr(Route, "matches", broken)
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)))
    path = f"/v1/world/objects/{uuid4()}/context"
    response = client.post(path, json={"question": "x" * (2 << 20)}, headers={"Authorization": "Bearer nexus"})
    assert response.status_code == 413
    assert [s["name"] for s in fake.started()] == [f"POST {path}"]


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


# 待定 1（11/16 定）：带了 Authorization 头、进事务前就被拒的 422、413、来源权限的 403，记一条 ERROR，不带身份，
# 记法同没拿到连接的那一行。没带头的、别的码都不记。

REFUSED_KEYS = {"request_id", "method", "route", "status", "duration_ms", "error_code"}


@pytest.mark.parametrize(("path", "body", "status", "code"), [
    ("/v1/world/strict", {"question": PRIVATE, "extra": 1}, 422, "INVALID_REQUEST"),
    ("/v1/world/strict?limit=1", {"question": PRIVATE}, 422, "INVALID_REQUEST"),
    ("/v1/task-writeback/strict", {"extra": PRIVATE}, 422, "HTTP_422"),
    ("/v1/world-app/sources/SOURCE_PERMISSION_MISSING", {}, 403, "SOURCE_PERMISSION_MISSING"),
    ("/v1/world/strict", {"question": "x" * (2 << 20)}, 413, "REQUEST_TOO_LARGE"),
])
def test_a_request_refused_before_its_transaction_with_a_credential_is_an_error_span_without_identity(
        governed, path, body, status, code):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake, {NEXUS: "nexus"})))
    response = client.post(path, json=body, headers={"Authorization": "Bearer nexus", "X-Request-ID": TRACE_ID})
    assert response.status_code == status
    [started] = fake.started()
    assert started["trace_context"] == {"trace_id": TRACE_ID} and started["as_type"] == "span"
    assert (started["level"], started["status_message"]) == ("ERROR", code)
    assert set(started["metadata"]) == REFUSED_KEYS
    assert (started["metadata"]["error_code"], started["metadata"]["status"]) == (code, status)
    assert started["metadata"]["request_id"] == TRACE_ID and started["metadata"]["method"] == "POST"
    assert fake.propagated == [{"user_id": None, "tags": None}]
    assert PRIVATE not in json.dumps(fake.calls, ensure_ascii=False, default=str)


def test_the_refused_span_is_named_by_its_route_template_even_when_refused_before_routing(governed):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)))
    headers = {"Authorization": "Bearer nexus"}
    assert client.post("/v1/world-app/sources/SOURCE_PERMISSION_MISSING", json={}, headers=headers).status_code == 403
    big = {"question": "x" * (2 << 20)}
    assert client.post(f"/v1/world/objects/{uuid4()}/context", json=big, headers=headers).status_code == 413
    assert client.post("/v1/no/such/route", json=big, headers=headers).status_code == 413
    assert [s["name"] for s in fake.started()] == ["POST /v1/world-app/sources/{code}",
                                                   "POST /v1/world/objects/{object_id}/context", "POST /v1/no/such/route"]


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
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)))
    assert client.post(path, json=body, headers=headers).status_code == status
    assert fake.calls == []


def test_the_error_code_of_a_failed_answer_is_only_a_registered_looking_code():
    assert tracing.error_code(404, b'{"error": {"code": "NOT_FOUND", "message": "x"}}') == "NOT_FOUND"
    for body in (None, b"oops", b"[]", b'{"error": "NOT_FOUND"}', b'{"error": {"code": "not a code"}}',
                 b'{"error": {"code": 5}}', b'{"detail": "x"}'):
        assert tracing.error_code(502, body) == "HTTP_502", body


@pytest.mark.parametrize("shape", ["big", "text"])
def test_an_answer_too_big_or_not_json_is_not_counted_and_not_empty(governed, shape):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)))
    response = client.get(f"/v1/odd/{shape}", headers={"Authorization": "agent"})
    assert response.status_code == 200 and '"items"' in response.text  # 调用方照样拿到全文
    assert fake.calls == []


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


# 池满（SERVICE_BUSY）、库连不上（EVIDENCE_UNAVAILABLE）：没拿到连接，没有事务，也各发一条 ERROR span。

class _Pool:
    def __init__(self, before: dict, after: dict, error: Exception):
        self.stats, self.error = [before, after], error

    def get_stats(self):
        return self.stats.pop(0)

    def connection(self, timeout):
        raise self.error


FULL = {"pool_size": 10, "pool_max": 10, "pool_available": 0}


@pytest.mark.parametrize(("after", "error", "code"), [
    (FULL, PoolTimeout("couldn't get a connection after 1.00 sec"), "SERVICE_BUSY"),
    ({**FULL, "connections_errors": 2}, PoolTimeout("couldn't get a connection after 1.00 sec"), "EVIDENCE_UNAVAILABLE"),
    (FULL, __import__("psycopg").OperationalError("connection refused: host=10.0.0.1 password=hunter2"),
     "EVIDENCE_UNAVAILABLE")])
def test_no_connection_from_the_pool_is_one_error_span_with_only_its_code(governed, monkeypatch, after, error, code):
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused@127.0.0.1:1/unused")
    monkeypatch.setenv("GOVERNED_POOL_MAX_SIZE", "10")
    monkeypatch.setenv("GOVERNED_POOL_TIMEOUT_SECONDS", "1")
    pools = []
    monkeypatch.setattr(db, "_pool", lambda *args: pools.append(_Pool(FULL, after, error)) or pools[-1])
    fake = FakeLangfuse()
    traced = TestClient(_app(_tracer(fake, {NEXUS: "nexus"}, rate=1.0)))
    response = traced.get("/v1/pooled", headers={"Authorization": "nexus", "X-Request-ID": TRACE_ID})
    assert response.status_code == 503 and response.json()["error"]["code"] == code
    [started] = fake.started()
    assert started["name"] == "GET /v1/pooled" and started["trace_context"] == {"trace_id": TRACE_ID}
    assert started["level"] == "ERROR" and started["status_message"] == code
    metadata = started["metadata"]
    assert set(metadata) == {"request_id", "method", "route", "status", "duration_ms", "scope_id", "pool_wait_ms",
                             "error_code"}
    assert (metadata["error_code"], metadata["status"], metadata["scope_id"]) == (code, 503, None)
    assert metadata["pool_wait_ms"] >= 0
    assert fake.propagated == [{"user_id": None, "tags": None}]  # 没认证，不知道是谁
    sent = json.dumps([fake.calls, fake.propagated], ensure_ascii=False, default=str)
    message = response.json()["error"]["message"]  # 答复里的 message、detail 与异常正文都不进
    assert message and message not in sent and "hunter2" not in sent and "refused" not in sent
    # 没开追踪：同样的 503、同样的答复，什么都不记
    plain = TestClient(_app()).get("/v1/pooled", headers={"Authorization": "nexus", "X-Request-ID": TRACE_ID})
    assert (plain.status_code, plain.json(), plain.headers.get("retry-after")) == (
        503, response.json(), response.headers.get("retry-after"))
    assert tracing.NOTED.get() is None and len(fake.started()) == 1


def test_no_database_configured_is_an_unavailable_error_span(governed, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL_FILE", raising=False)
    fake = FakeLangfuse()
    response = TestClient(_app(_tracer(fake))).get("/v1/pooled", headers={"Authorization": "agent"})
    assert response.status_code == 503 and response.json()["error"]["code"] == "EVIDENCE_UNAVAILABLE"
    [started] = fake.started()
    assert started["metadata"]["error_code"] == "EVIDENCE_UNAVAILABLE" and started["metadata"]["pool_wait_ms"] == 0.0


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

    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)))
    generated = _write(client).headers["x-request-id"]  # 没带：中间件自己生成的 32 位十六进制，直接用
    seeded = _write(client, **{"X-Request-ID": "clark-7f3a:trace.01"}).headers["x-request-id"]
    assert [s["trace_context"]["trace_id"] for s in fake.started()] == [
        generated, Langfuse.create_trace_id(seed="clark-7f3a:trace.01")]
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


def test_with_an_upstream_span_the_span_is_opened_under_it_and_not_as_a_trace_of_its_own(governed):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)))
    traceparent = f"00-{TRACE_ID}-{UPSTREAM}-01"
    assert _write(client, **{"X-Request-ID": TRACE_ID, "traceparent": traceparent}).status_code == 200
    [started] = fake.started()
    assert "trace_context" not in started  # 经 trace_context 开的一律标成 trace 的开头
    assert started["name"] == "POST /v1/things/{thing_id}/actions" and started["metadata"]["receipt_id"] == RECEIPT
    assert fake.propagated == [{"user_id": f"{SCOPE}/{HUMAN}", "tags": ["caller:human"]}]  # 不带 trace 名，caller 不变
    assert not [line for line in governed if line["event"] == "tracing_skipped"]


def test_an_agent_off_the_caller_table_with_a_matching_traceparent_is_still_hung_under_it(governed):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake, {NEXUS: "nexus"})))
    assert _write(client, "agent", **{"X-Request-ID": TRACE_ID, "traceparent": f"00-{TRACE_ID}-{UPSTREAM}-01"}).status_code == 200
    [started] = fake.started()
    assert "trace_context" not in started and fake.propagated[0]["tags"] == ["caller:agent"]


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

    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake, {NEXUS: "nexus"})))
    request_id = _write(client, token, **headers).headers["x-request-id"]
    [started] = fake.started()  # 照没有上游 span 的规则：经 trace_context 开，trace id 按请求编号
    assert started["trace_context"] == {"trace_id": tracing.trace_id_for(request_id, Langfuse.create_trace_id)}
    assert not [line for line in governed if line["event"] == "tracing_skipped"]


@pytest.mark.parametrize("traceparent", ["garbage", f"00-{TRACE_ID}-{'0' * 16}-01", f"ff-{TRACE_ID}-{UPSTREAM}-01"])
def test_a_bad_traceparent_falls_back_to_the_request_id_rule_without_a_word(governed, traceparent):
    fake = FakeLangfuse()
    client = TestClient(_app(_tracer(fake)))
    assert _write(client, **{"X-Request-ID": TRACE_ID, "traceparent": traceparent}).status_code == 200
    [started] = fake.started()
    assert started["trace_context"] == {"trace_id": TRACE_ID}
    assert not [line for line in governed if line["event"] == "tracing_skipped"]


# 第 6 条：追踪出错不外抛，只提示一次。

@pytest.mark.parametrize("fail", ["propagate", "start", "end"])
def test_a_broken_tracer_never_changes_the_request_and_says_so_once(governed, fail):
    fake = FakeLangfuse(fail)
    client = TestClient(_app(_tracer(fake)))
    for _ in range(3):
        response = _write(client)
        assert response.status_code == 200 and response.json()["receipt_id"] == RECEIPT
    assert client.post("/v1/things/a/refused", json={}, headers={"Authorization": "human"}).status_code == 409
    [said] = [line for line in governed if line["event"] == "tracing_skipped"]
    assert said["reason"] == "RuntimeError"


def test_a_broken_shutdown_only_says_so_once(governed):
    tracer = _tracer(FakeLangfuse("shutdown"))
    tracer.shutdown()
    tracer.shutdown()
    assert [line["reason"] for line in governed if line["event"] == "tracing_skipped"] == ["RuntimeError"]


def test_only_a_failed_send_takes_the_one_hint_and_other_sdk_logs_pass_through(governed, caplog):
    """独立核验 d：SDK 与 OTel 的其他 WARNING 不占「只提示一次」的名额，照常交给根 logger；发送失败的才并进这一次。"""
    tracer = _tracer(FakeLangfuse())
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


# 真 SDK：第 3 条在本机能核的那一半（发出去的只有元数据），第 5 条（Langfuse 连不上）。

class FakeLangfuseServer:
    """假的 Langfuse：收 OTLP（gzip 的 protobuf），只记下来，一律答 200。"""

    def __init__(self) -> None:
        self.spans: list = []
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
            tracing.READ_SAMPLE_RATE: "0"}  # 读只有空的、慢的才发：用例不随请求编号偶然多出一条


def _attributes(span) -> dict:
    return {attribute.key: attribute.value.string_value or list(attribute.value.array_value.values)
            for attribute in span.attributes}


def test_the_real_sdk_sends_a_metadata_only_span_under_the_callers_trace_id(tmp_path, governed):
    pytest.importorskip("langfuse")
    langfuse = FakeLangfuseServer()
    app = _app(env=_environment(langfuse.url, tmp_path))
    tracer, client = app.state.tracer, TestClient(app)
    assert isinstance(tracer, tracing.LangfuseTracer)
    try:
        assert _write(client, "nexus", **{"X-Request-ID": TRACE_ID}).status_code == 200
        assert client.get("/v1/things/a", headers={"Authorization": "nexus"}).status_code == 200
        tracer.client.flush()
    finally:
        tracer.client.shutdown()
        langfuse.close()
    [span] = langfuse.spans
    assert span.trace_id.hex() == TRACE_ID and span.name == "POST /v1/things/{thing_id}/actions"
    attributes = _attributes(span)
    assert attributes["langfuse.observation.type"] == "span"
    assert attributes["user.id"] == f"{SCOPE}/{NEXUS}"
    assert [tag.string_value for tag in attributes["langfuse.trace.tags"]] == ["caller:nexus"]
    assert json.loads(attributes["langfuse.observation.metadata.receipt_id"]) == RECEIPT  # SDK 把值编成 JSON
    assert not [key for key in attributes if key.endswith((".input", ".output"))]
    assert PRIVATE not in json.dumps({key: str(value) for key, value in attributes.items()}, ensure_ascii=False)
    [on] = [line for line in governed if line["event"] == "tracing_on"]
    assert on["callers"] == ["nexus"] and on["ignored_callers"] == 0
    assert on["read_sample_rate"] == 0.0 and on["read_sample_rate_ignored"] is False
    from opentelemetry import trace
    assert isinstance(trace.get_tracer_provider(), trace.ProxyTracerProvider)  # 没接管进程全局的 TracerProvider


def _flags(span) -> dict:
    return {attribute.key: attribute.value.bool_value for attribute in span.attributes
            if attribute.value.WhichOneof("value") == "bool_value"}


def test_the_real_sdk_hangs_the_span_under_the_upstream_span_and_leaves_the_trace_name_to_it(tmp_path, governed):
    """问题 a：Langfuse（v4.77.0 eventsTable.ts）给 observation 的 trace 名是它自己设的 trace 名，没设时只有根才拿自己的名字；
    根是没有父节点或带 is_app_root 的。所以有上游 span 时，这里的 span 要有父节点、没有 as_root、没有 is_app_root、
    没有 trace 名；没带、坏的、对照表里的服务主体带来的、trace id 不是请求编号的 traceparent 照旧是 trace 的开头（as_root）。"""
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
        tracer.client.flush()
    finally:
        tracer.client.shutdown()
        langfuse.close()
    spans = {span.trace_id.hex(): span for span in langfuse.spans}
    assert set(spans) == {child, unsampled, plain, broken, listed, elsewhere}
    for trace_id in (child, unsampled):  # 上游没采样也照样记
        span = spans[trace_id]
        assert span.parent_span_id.hex() == UPSTREAM
        assert "langfuse.internal.as_root" not in _flags(span) and "langfuse.internal.is_app_root" not in _flags(span)
        attributes = _attributes(span)
        assert span.name == "POST /v1/things/{thing_id}/actions" and attributes["user.id"] == f"{SCOPE}/{HUMAN}"
        assert [tag.string_value for tag in attributes["langfuse.trace.tags"]] == ["caller:human"]
        # 没有 trace 名（langfuse.trace.name），也没有从别处带进来的其他 trace 级属性
        assert not [key for key in attributes if key.startswith("langfuse.trace.") and key != "langfuse.trace.tags"]
    for trace_id in (plain, broken, listed, elsewhere):
        assert _flags(spans[trace_id])["langfuse.internal.as_root"] is True
        assert spans[trace_id].parent_span_id.hex() != UPSTREAM
    assert not [line for line in governed if line["event"] == "tracing_skipped"]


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
    assert [span.trace_id.hex() for span in langfuse.spans] == [TRACE_ID]


PROBE_APP = """
from fastapi import FastAPI
from memory_service_runtime import observability, tracing

app = FastAPI()


@app.post("/v1/things")
def write():
    tracing.note({"scope_id": "s", "outcome": "committed", "receipt_id": "r-1"}, None)  # 同 db._governed 交出的一行
    return {"ok": True}


tracing.install(app)
app.add_middleware(observability.RequestIdMiddleware)
"""


def test_a_sigterm_to_uvicorn_still_sends_the_last_spans(tmp_path):
    """A23 验收 11/13 实测：uvicorn 收到 SIGTERM 正常关闭后会再抛一次信号，进程按信号退出、atexit 不跑；
    发完缓冲要在 lifespan 收尾里做，写完 0.3 秒就关进程，span 也要发出去。"""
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
    assert [span.name for span in langfuse.spans] == ["POST /v1/things"]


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
            tracer.client.flush()  # 每批都真发一次、都失败
    finally:
        tracer.client.shutdown()
    said = [line for line in governed if line["event"] == "tracing_skipped"]
    assert len(said) == 1 and str(port) in said[0]["reason"]
    # 每批发送失败的那一两行不再往上传（不开时它们经根 logger 的兜底处理器每批都上 stderr）。
    assert not [record for record in caplog.records if record.name.startswith(tracing.SDK_LOGGERS)
                and tracing._SEND_FAILED.search(record.getMessage())]
