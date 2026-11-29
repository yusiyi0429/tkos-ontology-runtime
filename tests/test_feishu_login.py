"""ADR-0023：用飞书登录里不碰数据库的部分。飞书一律是假服务（httpx.MockTransport），库的入口换成桩。

按钮默认关；飞书两个接口的答复怎么归类；令牌和飞书的出错正文不往外带；start 种的 cookie 的属性；callback 的查询串
不留在请求上；没有同名 cookie 的 callback 不碰库。用库的流程在 test_feishu_login_db.py。
"""
from __future__ import annotations

import hashlib
import json
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
import httpx
import pytest

pytest.importorskip("mcp")
from starlette.applications import Starlette  # noqa: E402

from memory_service_runtime.governed import feishu_login, login_accounts, oauth_routes  # noqa: E402

PUBLIC = "https://world.example.invalid"
TOKEN = "synthetic-user-access-token-not-real"
SECRET = "synthetic-app-secret-not-real"


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("WORLD_FEISHU_APP_ID", "cli_synthetic_login")
    monkeypatch.setenv("WORLD_FEISHU_APP_SECRET", SECRET)
    monkeypatch.delenv("WORLD_FEISHU_APP_SECRET_FILE", raising=False)
    monkeypatch.setenv("WORLD_FEISHU_TENANT_KEY", "synthetic-tenant")
    monkeypatch.setenv("WORLD_PUBLIC_URL", PUBLIC)
    return feishu_login.settings()


def _fake(monkeypatch, handler):
    monkeypatch.setattr(feishu_login, "HTTP", lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handler),
                                                                           **kwargs))


def _feishu(user=None, token_status=200, token_body=None, info_status=200):
    seen = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url == feishu_login.TOKEN_URL:
            return httpx.Response(token_status, json=token_body if token_body is not None else
                                  {"code": 0, "access_token": TOKEN, "expires_in": 7200, "token_type": "Bearer"})
        if request.url == feishu_login.USER_INFO_URL:
            assert request.headers["authorization"] == f"Bearer {TOKEN}"
            return httpx.Response(info_status, json={"code": 0, "data": user or {
                "tenant_key": "synthetic-tenant", "union_id": "on_synthetic", "open_id": "ou_synthetic",
                "email": "", "enterprise_email": "Synthetic@Example.com"}})
        raise AssertionError("only the two Feishu login endpoints are allowed")
    return handle, seen


def test_nothing_is_on_unless_all_three_settings_and_the_public_url_are_given(monkeypatch, configured):
    assert configured.redirect_uri == f"{PUBLIC}/oauth/feishu/callback"
    for name in ("WORLD_FEISHU_APP_ID", "WORLD_FEISHU_APP_SECRET", "WORLD_FEISHU_TENANT_KEY", "WORLD_PUBLIC_URL"):
        with monkeypatch.context() as patch:
            patch.delenv(name)
            assert feishu_login.settings() is None, name


def test_the_secret_can_come_from_a_file_and_an_unreadable_file_means_off(monkeypatch, configured, tmp_path):
    monkeypatch.delenv("WORLD_FEISHU_APP_SECRET")
    (tmp_path / "secret").write_text(SECRET + "\n", encoding="utf-8")
    monkeypatch.setenv("WORLD_FEISHU_APP_SECRET_FILE", str(tmp_path / "secret"))
    assert feishu_login.settings().secret == SECRET
    monkeypatch.setenv("WORLD_FEISHU_APP_SECRET_FILE", str(tmp_path / "missing"))
    assert feishu_login.settings() is None


def test_the_authorize_link_carries_only_the_app_the_callback_and_the_state(configured):
    query = parse_qs(urlsplit(feishu_login.authorization_url(configured, "synthetic-state")).query)
    assert query == {"client_id": ["cli_synthetic_login"], "response_type": ["code"],
                     "redirect_uri": [f"{PUBLIC}/oauth/feishu/callback"], "state": ["synthetic-state"]}


def test_identity_is_tenant_union_and_the_enterprise_email_only(monkeypatch, configured):
    handle, seen = _feishu()
    _fake(monkeypatch, handle)
    person = feishu_login.identity(configured, "synthetic-code")
    assert person == feishu_login.Identity("synthetic-tenant", "on_synthetic", "Synthetic@Example.com")
    assert json.loads(seen[0].read()) == {"grant_type": "authorization_code", "client_id": "cli_synthetic_login",
                                          "client_secret": SECRET, "code": "synthetic-code",
                                          "redirect_uri": f"{PUBLIC}/oauth/feishu/callback"}
    handle, _ = _feishu({"tenant_key": "synthetic-tenant", "union_id": "on_synthetic", "email": "person@example.com"})
    _fake(monkeypatch, handle)
    assert feishu_login.identity(configured, "synthetic-code").enterprise_email is None


@pytest.mark.parametrize(("feishu", "code"), [
    ({"user": {"tenant_key": "another-tenant", "union_id": "on_synthetic"}}, "FEISHU_OTHER_TENANT"),
    ({"token_body": {"code": 20003, "error": "invalid_grant", "error_description": "do not echo provider text"}},
     "FEISHU_REFUSED"),
    ({"token_status": 400, "token_body": {"code": 20010, "error": "unauthorized_client"}}, "FEISHU_REFUSED"),
    ({"token_status": 503, "token_body": {}}, "FEISHU_UNAVAILABLE"),
    ({"info_status": 502}, "FEISHU_UNAVAILABLE"),
    ({"user": {"tenant_key": "synthetic-tenant"}}, "FEISHU_UNAVAILABLE"),
])
def test_feishu_answers_map_to_a_few_codes_without_its_text_or_the_token(monkeypatch, configured, feishu, code):
    handle, _ = _feishu(**feishu)
    _fake(monkeypatch, handle)
    with pytest.raises(feishu_login.FeishuLoginFailure) as failed:
        feishu_login.identity(configured, "synthetic-code")
    assert failed.value.code == code
    assert TOKEN not in repr(failed.value) and SECRET not in repr(failed.value)
    assert "do not echo" not in repr(failed.value) and failed.value.__cause__ is None


def test_a_timeout_is_unavailable(monkeypatch, configured):
    def handle(request):
        raise httpx.ConnectTimeout("synthetic timeout", request=request)
    _fake(monkeypatch, handle)
    with pytest.raises(feishu_login.FeishuLoginFailure) as failed:
        feishu_login.identity(configured, "synthetic-code")
    assert failed.value.code == "FEISHU_UNAVAILABLE"


def _client():
    return TestClient(Starlette(routes=oauth_routes.routes(PUBLIC)), base_url=PUBLIC, follow_redirects=False)


def test_the_login_page_has_the_feishu_button_only_when_configured(monkeypatch, configured):
    page = _client().get("/oauth/login", params={"client_id": "c", "state": "agent-state"})
    assert "用飞书登录" in page.text and "/oauth/feishu/start?client_id=c&amp;state=agent-state" in page.text
    monkeypatch.delenv("WORLD_FEISHU_APP_ID")
    page = _client().get("/oauth/login", params={"client_id": "c"})
    assert "用飞书登录" not in page.text and "/oauth/feishu" not in page.text
    assert _client().get("/oauth/feishu/start").status_code == 404


def test_start_keeps_the_pending_request_in_the_database_and_sets_a_lax_cookie_named_after_the_state(
        monkeypatch, configured):
    stored = {}

    def start(pending, host):
        stored.update(pending)
        return {"state": "synthetic-feishu-state", "expires_at": 0}
    monkeypatch.setattr(login_accounts, "feishu_start", start)
    answer = _client().get("/oauth/feishu/start", params={"client_id": "c", "state": "agent-state",
                                                          "code_challenge": "x" * 43, "unknown": "dropped"})
    assert answer.status_code == 302
    assert stored == {"client_id": "c", "state": "agent-state", "code_challenge": "x" * 43}
    target = urlsplit(answer.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == feishu_login.AUTHORIZE_URL
    assert parse_qs(target.query)["state"] == ["synthetic-feishu-state"]
    cookie = answer.headers["set-cookie"]
    name = "world_feishu_" + hashlib.sha256(b"synthetic-feishu-state").hexdigest()[:16]
    assert cookie.startswith(f"{name}=synthetic-feishu-state;")
    for part in ("HttpOnly", "Max-Age=600", "Path=/oauth/feishu", "SameSite=lax", "Secure"):
        assert part in cookie, part
    assert answer.headers["referrer-policy"] == "no-referrer"


def test_a_callback_without_the_matching_cookie_never_reaches_the_database(monkeypatch, configured):
    def unexpected(*args):
        raise AssertionError("the database must not be asked")
    monkeypatch.setattr(login_accounts, "feishu_open", unexpected)
    monkeypatch.setattr(login_accounts, "feishu_login", unexpected)
    client = _client()
    assert client.get("/oauth/feishu/callback", params={"code": "c", "state": "s"}).status_code == 400
    client.cookies.set("world_feishu_" + hashlib.sha256(b"s").hexdigest()[:16], "other", path="/oauth/feishu")
    answer = client.get("/oauth/feishu/callback", params={"code": "c", "state": "s"})
    assert answer.status_code == 400 and "页面过期了" in answer.text


def test_the_callback_query_is_taken_off_the_request_before_anything_logs_it(monkeypatch, configured):
    seen = {}

    def callback(state, failure, tenant, union, email):
        seen.update(state=state, failure=failure)
        return {"error": "LOGIN_EXPIRED"}
    monkeypatch.setattr(login_accounts, "feishu_open", lambda state, host: {"open": True})
    monkeypatch.setattr(login_accounts, "feishu_login", callback)
    inner = Starlette(routes=oauth_routes.routes(PUBLIC))

    async def outer(scope, receive, send):  # 访问日志在外层，读的是同一个 scope
        await inner(scope, receive, send)
        if scope["type"] == "http":
            seen["logged_query"] = scope["query_string"]
    client = TestClient(outer, base_url=PUBLIC, follow_redirects=False)
    client.cookies.set("world_feishu_" + hashlib.sha256(b"s").hexdigest()[:16], "s", path="/oauth/feishu")
    answer = client.get("/oauth/feishu/callback", params={"error": "access_denied", "state": "s"})
    assert answer.status_code == 400
    assert seen == {"state": "s", "failure": "FEISHU_REFUSED", "logged_query": b""}
    assert "world_feishu_" in answer.headers["set-cookie"] and "Max-Age=0" in answer.headers["set-cookie"]


def test_feishu_is_not_asked_when_the_database_says_the_state_is_gone(monkeypatch, configured):
    def unexpected(*args):
        raise AssertionError("Feishu must not be asked for a state the database does not hold")
    _fake(monkeypatch, unexpected)
    monkeypatch.setattr(login_accounts, "feishu_open", lambda state, host: {"error": "LOGIN_RATE_LIMITED"})
    client = _client()
    client.cookies.set("world_feishu_" + hashlib.sha256(b"s").hexdigest()[:16], "s", path="/oauth/feishu")
    answer = client.get("/oauth/feishu/callback", params={"code": "c", "state": "s"})
    assert answer.status_code == 400 and "尝试太频繁" in answer.text


def test_a_callback_with_too_many_query_fields_is_a_plain_expired_page(configured):
    answer = _client().get("/oauth/feishu/callback?" + "&".join(f"f{n}=x" for n in range(30)))
    assert answer.status_code == 400 and "页面过期了" in answer.text


def test_the_app_secret_is_not_in_the_settings_repr(configured):
    assert SECRET not in repr(configured)
