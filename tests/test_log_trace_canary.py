"""金丝雀：运行日志与 runtime-api 的 trace 不带调用方给的原文、实际 id 与凭证（这一类出过 #359、#360、#397→#408、#460）。

在真 app 上核：照 main.py 原样再执行一遍（开了追踪、挂了远程 MCP 的 OAuth 路由），不自己拼 app。每个请求在路径、查询串、
请求体、请求头里埋三个记号，看它们落进了哪里：
- SECRET（凭证样式）：哪里都不许有。
- ID（调用方给的编号）：运行日志、span 名、metadata 与其它属性里都不许有；只许出现在记全文、记投影的路由的 input、output
  里（tracing.py 的「正文」：全文照记，投影只留编号）。
- TEXT（原文）：同 ID，但只许出现在记全文的路由的 input、output 里；来源工具（投影）与不记正文的路由都不许有。
反方向（#460）：计数照留，token 计数、表汇总里的 gov_credentials、字节数、耗时、事务数不被当凭证抹掉。

日志是进程里每个 logger 交出的每一行（world.runtime 的 http_request、governed_transaction 等，和别的 logger）；trace 是
真 SDK 发给本进程里假 Langfuse 的 OTLP span（名字、每个属性、事件、状态）。不连数据库：连接池交出一个空库的假连接
（查询都查不到行，SQL 函数答 null），认证按 token 给身份。管不到的：Worker、
world-mcp 的运行日志与 trace。
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import importlib.util
import json
import logging
import secrets
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg.pq import TransactionStatus
import pytest
from starlette import testclient

from memory_service_runtime import observability, tracing
from memory_service_runtime.governed import db, oauth_routes
from memory_service_runtime.governed.errors import GovernedError
from tests.test_runtime_api_tracing import FakeLangfuseServer

ID = str(uuid4())
SECRET = "Pw0-" + secrets.token_urlsafe(48)  # 和 world 签的凭证同一形态，前面补齐大小写与数字
TEXT_MARK = uuid4().hex
TEXT = f"会议原文：{TEXT_MARK}"
MARKS = {"SECRET": (SECRET,), "ID": (ID, ID.replace("-", "")), "TEXT": (TEXT_MARK,)}
SCOPE, PRINCIPAL = str(uuid4()), str(uuid4())
MEMBER = f"Bearer {SECRET}"  # 认证得过的凭证
DENIED = f"Bearer {SECRET}x"  # 查不到的凭证：事务里认证失败（401）
LIMIT = 4096  # GOVERNED_MAX_BODY_BYTES：413 不用发 1 MiB
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
# 正文出口：按路由记全文的、记投影的、不记的，各许出现哪些记号（tracing.py 的「正文」）。
BODY_ALLOWS = {"full": {"ID", "TEXT"}, "projection": {"ID"}, "none": set()}
BODY_KEYS = ("langfuse.observation.input", "langfuse.observation.output")


def _action(**extra) -> dict:
    return {"action_type": "create_object", "target": None, "expected_versions": [],
            "idempotency_key": f"canary-{ID}", "reason": f"金丝雀 {TEXT}，误贴的凭证 {SECRET}",
            "params": {"object_type": "FeedbackThread", "domain_id": ID,
                       "payload": {"title": TEXT, "description": TEXT}}, **extra}


def _increment(**extra) -> dict:
    return {"selection_version": 1, "increment": {
        "source_id": f"source:{ID}", "snapshot_version": "s:1", "batch_id": f"batch:{ID}",
        "items": [{"item_id": f"item:{ID}", "item_version": "v1", "classification": "fact", "quote": TEXT,
                   "value": f"{TEXT}，误贴的凭证 {SECRET}"}]}, **extra}


@dataclass(frozen=True)
class Case:
    """一个请求：rule 是这条路由记正文的规则（full、projection、none），status 是该得的答复状态。"""
    name: str
    rule: str
    status: int
    method: str
    url: str
    body: Any = None
    content: str | None = None
    headers: dict = field(default_factory=dict)


BIG = {"question": "长" * LIMIT}
CASES = (
    # 治理动作：事务里认证失败、空库里走到判权、请求体不合 schema（事务前，带凭证的 422 记 trace）
    Case("action-denied", "full", 401, "POST", f"/v1/actions?note={TEXT_MARK}", _action(),
         headers={"Authorization": DENIED}),
    Case("action-member", "full", 403, "POST", "/v1/actions", _action(), headers={"Authorization": MEMBER}),
    Case("action-prepare", "full", 403, "POST", "/v1/actions/prepare", _action(), headers={"Authorization": MEMBER}),
    Case("action-schema", "full", 422, "POST", f"/v1/actions?token={SECRET}",
         _action(password=SECRET, estimated_tokens=191), headers={"Authorization": MEMBER}),
    # 读：路径里的对象 id
    Case("object-read", "full", 403, "GET", f"/v1/objects/{ID}", headers={"Authorization": MEMBER}),
    Case("object-events", "full", 403, "GET", f"/v1/world/objects/{ID}/events?limit=5",
         headers={"Authorization": MEMBER}),
    Case("work-item", "full", 403, "GET", f"/v1/world-app/work-items/{ID}", headers={"Authorization": MEMBER}),
    # 取上下文：事务里、事务前的 422（多出的键里有凭证与 token 计数）、按长度拒的 413（路由之前就拒）
    Case("context", "full", 403, "POST", f"/v1/world/objects/{ID}/context", {"question": TEXT},
         headers={"Authorization": MEMBER}),
    Case("context-schema", "full", 422, "POST", f"/v1/world/objects/{ID}/context",
         {"question": TEXT, "access_token": SECRET, "estimated_tokens": 191}, headers={"Authorization": MEMBER}),
    Case("context-too-large", "full", 413, "POST", f"/v1/world/objects/{ID}/context?q={TEXT_MARK}", BIG,
         headers={"Authorization": MEMBER}),
    # world 来源工具（只记投影）：导入、读结果、服务侧导入、请求体不合 schema
    Case("source-import", "projection", 403, "POST", f"/v1/world-app/sources/{ID}/imports", _increment(),
         headers={"Authorization": MEMBER}),
    Case("source-result", "projection", 403, "GET", f"/v1/world-app/sources/imports/{ID}/result",
         headers={"Authorization": MEMBER}),
    Case("service-import", "projection", 403, "POST", "/v1/world-service/sources/imports", _increment(),
         headers={"Authorization": MEMBER, "If-World-Source-Selection": f"{ID}@1"}),
    Case("source-schema", "projection", 422, "POST", f"/v1/world-app/sources/{ID}/imports",
         _increment(note=TEXT, token=SECRET), headers={"Authorization": MEMBER}),
    # 不记正文的 /v1/ 路由：认凭证、来源提醒的 OAuth 回调
    Case("whoami-denied", "none", 401, "GET", "/v1/whoami", headers={"Authorization": DENIED}),
    Case("notification-callback", "none", 503, "GET",
         f"/v1/world-app/source-notifications/oauth/callback?code={SECRET}&state={ID}"),
    # 远程 MCP 的 OAuth（不在 /v1/ 下，不记正文）
    Case("oauth-token", "none", 401, "POST", "/token", content=f"grant_type=authorization_code&code={ID}"
         f"&client_id={ID}&client_secret={SECRET}&redirect_uri=http://127.0.0.1/{TEXT_MARK}&code_verifier={SECRET}",
         headers=FORM),
    Case("oauth-authorize", "none", 400, "GET", f"/authorize?client_id={ID}&response_type=code&state={TEXT_MARK}"
         f"&code_challenge={SECRET}&code_challenge_method=S256&redirect_uri=http://127.0.0.1/cb"),
    Case("oauth-login", "none", 400, "POST", "/oauth/login", content=f"email={ID}%40example.test&password={SECRET}"
         f"&state={TEXT_MARK}", headers=FORM),
    Case("oauth-feishu", "none", 400, "GET", f"/oauth/feishu/callback?code={SECRET}&state={ID}"),
    Case("oauth-google", "none", 400, "GET", f"/oauth/google/callback?code={SECRET}&state={ID}"),
    Case("oauth-microsoft", "none", 400, "GET", f"/oauth/microsoft/callback?code={SECRET}&state={ID}"),
    Case("oauth-revoke", "none", 401, "POST", "/revoke", content=f"token={SECRET}&client_id={ID}", headers=FORM),
    # 没有这条路由（404）、方法不对（405）、没有这条路由又超长（413）
    Case("no-route", "full", 404, "GET", f"/v1/objects/{ID}/nowhere?token={SECRET}&q={TEXT_MARK}",
         headers={"Authorization": MEMBER}),
    Case("wrong-method", "full", 405, "DELETE", f"/v1/objects/{ID}", headers={"Authorization": MEMBER}),
    Case("no-route-too-large", "none", 413, "POST", f"/v1/objects/{ID}/nowhere", BIG,
         headers={"Authorization": MEMBER}),
)


class _EmptyConn:
    """空库的假连接：查询都查不到行，SQL 函数（SELECT public.f(...) AS result）答 null；表汇总只看得到读过一次
    gov_credentials（反方向用：表名里有 credential，计数照留）。"""

    def __init__(self) -> None:
        self.info = SimpleNamespace(transaction_status=TransactionStatus.INTRANS)
        self.reads = 0

    @contextmanager
    def transaction(self):
        yield

    def execute(self, query, params=()):
        self.function = "AS result" in query
        return self

    def fetchone(self):
        return {"result": None} if self.function else None

    def fetchall(self):
        return []

    @contextmanager
    def cursor(self, row_factory=None):
        conn = self

        class Cursor:
            def execute(self, query):
                return self

            def fetchall(self):
                conn.reads += 1
                return [(1, "gov_credentials", conn.reads - 1, 0, 0, 0)]

        yield Cursor()


class _Pool:
    def get_stats(self):
        return {}

    @contextmanager
    def connection(self, timeout):
        yield _EmptyConn()


def _authenticate(conn, token):
    if token != MEMBER.removeprefix("Bearer "):
        raise GovernedError("UNAUTHENTICATED")
    return db.AuthContext(scope_id=SCOPE, tenant_id="t", company_id="c", principal_id=PRINCIPAL,
                          principal_type="agent", auth_epoch=1, assignments=[])


class _Lines(logging.Handler):
    """进程里每个 logger 交出的每一行（挂在根 logger 与不往上传的 world.runtime 上，同一行只记一次）；测试客户端自己的
    请求日志（它记的是发出去的 URL）不算。"""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: list[tuple[str, str]] = []
        self.seen: set[int] = set()

    def emit(self, record: logging.LogRecord) -> None:
        if id(record) not in self.seen and record.name != testclient.httpx.__name__:
            self.seen.add(id(record))
            self.lines.append((record.name, record.getMessage()))


def _value(value) -> Any:
    kind = value.WhichOneof("value")
    if kind == "array_value":
        return [_value(item) for item in value.array_value.values]
    if kind == "kvlist_value":
        return {item.key: _value(item.value) for item in value.kvlist_value.values}
    return getattr(value, kind) if kind else None


def _exits(span) -> dict[str, str]:
    """一个 span 交给 Langfuse 的每一处：名字、状态、事件、每个属性（键 → 文本）。"""
    exits = {"name": span.name, "status": span.status.message,
             "events": json.dumps([[event.name, {a.key: _value(a.value) for a in event.attributes}]
                                   for event in span.events], ensure_ascii=False, default=str)}
    exits.update({attribute.key: json.dumps(_value(attribute.value), ensure_ascii=False, default=str)
                  for attribute in span.attributes})
    return exits


def _marks(text: str) -> set[str]:
    return {name for name, forms in MARKS.items() if any(form in text for form in forms)}


@pytest.fixture(scope="module")
def observed(tmp_path_factory):
    """把 CASES 发给真 app，交回 {case 名: 答复}、每行日志（logger 名, 文本）、按请求编号分好的 span。"""
    langfuse = FakeLangfuseServer()
    secret = tmp_path_factory.mktemp("langfuse") / "secret-key"
    secret.write_text(f"sk-lf-{uuid4()}\n")
    lines, root = _Lines(), logging.getLogger()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {"WORLD_RUNTIME_API_TRACING": "langfuse", "WORLD_LANGFUSE_BASE_URL": langfuse.url,
                            "WORLD_LANGFUSE_PUBLIC_KEY": f"pk-lf-{uuid4()}", "WORLD_LANGFUSE_SECRET_KEY_FILE": str(secret),
                            "WORLD_LANGFUSE_ENVIRONMENT": "test", "WORLD_RUNTIME_API_TRACING_READ_SAMPLE_RATE": "1",
                            "WORLD_PUBLIC_URL": "https://world.example.test", "GOVERNED_MAX_BODY_BYTES": str(LIMIT),
                            "DATABASE_URL": "postgresql://unused@127.0.0.1:1/unused"}.items():
            patch.setenv(name, value)
        patch.delenv("WORLD_RUNTIME_API_TRACING_CALLERS", raising=False)
        patch.setattr(db, "_pool", lambda *args: _Pool())
        patch.setattr(db, "authenticate", _authenticate)
        patch.setattr(db, "set_timeouts", lambda conn: None)
        patch.setattr(db, "_record_credential_usage", lambda conn, token: None)
        patch.setitem(oauth_routes._SETTINGS, "https", oauth_routes._SETTINGS.get("https", False))  # main.py 会改它
        level = root.level
        # 开了追踪会改进程全局的 SDK logger（tracing.quiet_sdk_logs）：用完复原，免得后面的用例接着收它们的日志。
        sdk = {name: (list(logging.getLogger(name).handlers), logging.getLogger(name).propagate)
               for name in tracing.SDK_LOGGERS}
        root.setLevel(logging.INFO)
        root.addHandler(lines)
        observability.LOGGER.addHandler(lines)
        try:
            spec = importlib.util.spec_from_file_location(
                "canary_main", importlib.util.find_spec("memory_service_app.main").origin)
            main = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(main)  # main.py 原样：开了追踪、挂了 OAuth
            answers = {}
            with TestClient(main.app, raise_server_exceptions=False) as client:  # 关 app 时 SDK 发完缓冲
                for case in CASES:
                    request_id = uuid4().hex
                    headers = {"X-Request-ID": request_id, "Cookie": f"session={SECRET}",
                               "X-Canary": f"{ID} {TEXT_MARK}", **case.headers}
                    answers[case.name] = (request_id, client.request(
                        case.method, case.url, json=case.body, content=case.content, headers=headers))
        finally:
            root.removeHandler(lines)
            root.setLevel(level)
            observability.LOGGER.removeHandler(lines)
            for name, (handlers, propagate) in sdk.items():
                logging.getLogger(name).handlers[:] = handlers
                logging.getLogger(name).propagate = propagate
            langfuse.close()
    spans: dict[str, list] = {}
    for span in langfuse.spans:
        spans.setdefault(span.trace_id.hex(), []).append(span)
    return SimpleNamespace(answers=answers, lines=lines.lines, spans=spans,
                           traced={name: spans.get(request_id, []) for name, (request_id, _) in answers.items()})


def test_every_canary_request_reached_the_path_it_was_written_for(observed):
    """对照：每个请求都得到了该得的答复，追踪是开着的，trace 也收到了：下面几条「没有」才有意义。"""
    assert {name: answer.status_code for name, (_, answer) in observed.answers.items()} == {
        case.name: case.status for case in CASES}
    assert [text for name, text in observed.lines if name == "world.runtime" and '"tracing_on"' in text]
    requests = [json.loads(text) for name, text in observed.lines if '"http_request"' in text]
    assert sorted(line["request_id"] for line in requests) == sorted(given for given, _ in observed.answers.values())
    # 事务里失败的、带凭证在事务前被拒的（422、路由里的 413）都记 trace；没有这条路由的 404、OAuth 不进治理事务，不记。
    assert {"action-denied", "action-member", "action-schema", "context-schema", "context-too-large", "source-import",
            "source-schema", "whoami-denied"} <= {name for name, spans in observed.traced.items() if spans}
    assert not observed.traced["no-route"] and not observed.traced["oauth-token"]
    # 记号确实到了服务端：记全文的路由把它记进了 input（扫得到 JSON 编码后的属性值）
    [root] = [span for span in observed.traced["action-member"] if span.name == "POST /v1/actions"]
    assert _marks(_exits(root)["langfuse.observation.input"]) == {"ID", "TEXT"}


def _report(leaks: list[tuple]) -> str:
    return "带出了记号：\n" + "\n".join("  " + " | ".join(map(str, leak)) for leak in leaks)


def test_no_log_line_carries_a_canary(observed):
    leaks = [(name, sorted(_marks(text)), text) for name, text in observed.lines if _marks(text)]
    assert not leaks, _report(leaks)


def test_no_span_name_metadata_or_other_attribute_carries_a_canary(observed):
    leaks = [(case, span.name, key, sorted(_marks(text)))
             for case, spans in observed.traced.items() for span in spans
             for key, text in _exits(span).items() if key not in BODY_KEYS and _marks(text)]
    assert not leaks, _report(leaks)


def test_span_bodies_carry_only_what_their_route_records(observed):
    rules = {case.name: case.rule for case in CASES}
    def allowed(case: str, span) -> set[str]:  # 原文只许进请求节点（名字是「方法 路由」）；事务、阶段节点最多带编号
        request = span.name.split(" ", 1)[0] in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
        return BODY_ALLOWS[rules[case]] if request else BODY_ALLOWS[rules[case]] & {"ID"}

    leaks = [(case, span.name, key, sorted(_marks(text) - allowed(case, span)))
             for case, spans in observed.traced.items() for span in spans
             for key, text in _exits(span).items() if key in BODY_KEYS and _marks(text) - allowed(case, span)]
    assert not leaks, _report(leaks)


def _node(observed, case: str, name: str) -> dict[str, Any]:
    [span] = [span for span in observed.traced[case] if span.name == name]
    return {key: json.loads(text) for key, text in _exits(span).items() if key.startswith("langfuse.observation.")}


def test_counts_are_kept_while_credentials_beside_them_are_wiped(observed):
    """#460：抹凭证按键名整项换掉，曾把 token 计数也抹了。同一份请求体里 access_token 抹掉、estimated_tokens 照留；
    表汇总里的 gov_credentials、413 的字节数、耗时与事务数都是数。"""
    refused = _node(observed, "context-schema", "POST /v1/world/objects/{object_id}/context")
    body = json.loads(refused["langfuse.observation.input"])["body"]
    assert (body["access_token"], body["estimated_tokens"]) == ("[redacted]", 191)
    metadata = {key.rsplit(".", 1)[1]: json.loads(value) for key, value in refused.items() if ".metadata." in key}
    assert isinstance(metadata["duration_ms"], float) and metadata["transactions"] == 0 and metadata["status"] == 422
    failed = _node(observed, "action-member", "事务 1 · 失败")
    assert json.loads(failed["langfuse.observation.output"])["tables"] == {"read": {"gov_credentials": 1}}
    too_large = _node(observed, "context-too-large", "POST /v1/world/objects/{object_id}/context")
    assert json.loads(too_large["langfuse.observation.input"])["body"]["bytes"] > LIMIT
    governed = [json.loads(text) for name, text in observed.lines if '"governed_transaction"' in text]
    assert governed and all(isinstance(line["held_ms"], float) for line in governed)
    requests = [json.loads(text) for name, text in observed.lines if '"http_request"' in text]
    assert all(isinstance(line["duration_ms"], float) and isinstance(line["status"], int) for line in requests)


def test_a_wrong_method_keeps_the_route_template_and_an_unknown_path_is_unrouted():
    from fastapi import FastAPI
    from starlette.routing import Route

    app = FastAPI()
    app.router.routes.append(Route("/token", lambda request: None, methods=["POST"]))
    app.post("/v1/objects/{object_id}")(lambda object_id: None)
    scope = {"type": "http", "root_path": "", "app": app}
    assert observability.route_path({**scope, "method": "GET", "path": "/token"}) == "/token"
    assert observability.route_path({**scope, "method": "GET", "path": f"/v1/objects/{ID}"}) == "/v1/objects/{object_id}"
    assert observability.route_path({**scope, "method": "POST", "path": f"/nowhere/{ID}"}) == observability.UNROUTED
