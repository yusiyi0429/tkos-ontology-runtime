"""授权服务的回环端口放宽（RFC 8252 §7.3，CIMD 客户端另放宽 localhost，#42）与令牌自助吊销（RFC 7009）在 HTTP 层的规则，不连库。

库的读写换成假的 login_accounts；有库的完整流程在 tests/test_oauth_client_credentials_db.py。
"""
from __future__ import annotations

from fastapi.testclient import TestClient
import pytest

pytest.importorskip("mcp")
from mcp.shared.auth import InvalidRedirectUriError  # noqa: E402
from pydantic import AnyUrl  # noqa: E402
from starlette.applications import Starlette  # noqa: E402

from memory_service_runtime.governed import login_accounts, oauth_routes  # noqa: E402
from memory_service_runtime.governed.errors import GovernedError  # noqa: E402

PUBLIC = "http://127.0.0.1:8050"
PORTLESS = "http://127.0.0.1/oauth/callback"

# (登记的 redirect_uri, 授权请求里的 redirect_uri, 是否接受)；有库测试拿同一张表核数据库函数。
CASES = [
    (PORTLESS, "http://127.0.0.1:51234/oauth/callback", True),
    (PORTLESS, PORTLESS, True),
    ("http://[::1]/oauth/callback", "http://[::1]:51234/oauth/callback", True),
    # RFC 8252 §7.3：回环 IP 的跳转地址在请求时可以用任意端口，登记时带了端口也一样。
    ("http://127.0.0.1:47123/callback", "http://127.0.0.1:5000/callback", True),
    ("http://127.0.0.1/oauth/callback?a=1", "http://127.0.0.1:5000/oauth/callback?a=1", True),
    (PORTLESS, "http://127.0.0.1:51234/oauth/callback/", False),
    (PORTLESS, "http://127.0.0.1:51234/oauth/other", False),
    (PORTLESS, "http://127.0.0.1:51234/oauth/callback?a=1", False),
    ("http://127.0.0.1/oauth/callback?a=1", "http://127.0.0.1:5000/oauth/callback?a=2", False),
    (PORTLESS, "http://127.0.0.1:51234/oauth/callback#x", False),
    (PORTLESS, "https://127.0.0.1:51234/oauth/callback", False),
    ("https://127.0.0.1/oauth/callback", "https://127.0.0.1:51234/oauth/callback", False),
    (PORTLESS, "http://[::1]:51234/oauth/callback", False),
    ("http://[::1]/oauth/callback", "http://127.0.0.1:51234/oauth/callback", False),
    ("http://localhost/oauth/callback", "http://localhost:51234/oauth/callback", False),
    (PORTLESS, "http://localhost:51234/oauth/callback", False),
    ("http://127.0.0.2/oauth/callback", "http://127.0.0.2:51234/oauth/callback", False),
    ("http://example.com/oauth/callback", "http://example.com:8080/oauth/callback", False),
    ("http://127.0.0.1.example.com/oauth/callback", "http://127.0.0.1.example.com:8080/oauth/callback", False),
    (PORTLESS, "http://127.0.0.1@evil.example/oauth/callback", False),
    (PORTLESS, "http://127.0.0.1:51234@evil.example/oauth/callback", False),
    (PORTLESS, "http://127.0.0.1:0/oauth/callback", False),
    (PORTLESS, "http://127.0.0.1:65535/oauth/callback", True),
    (PORTLESS, "http://127.0.0.1:1/oauth/callback", True),
]

# Raw strings exactly as they reach the database (login page hidden fields, hand-built login links): never normalised
# by AnyUrl, so ports out of range or with leading zeros must be refused on both sides.
RAW_CASES = [
    *CASES,
    (PORTLESS, "http://127.0.0.1:00/oauth/callback", False),
    (PORTLESS, "http://127.0.0.1:005/oauth/callback", False),
    (PORTLESS, "http://127.0.0.1:65536/oauth/callback", False),
    (PORTLESS, "http://127.0.0.1:99999/oauth/callback", False),
    (PORTLESS, "http://127.0.0.1:123456/oauth/callback", False),
    (PORTLESS, "http://127.0.0.1:/oauth/callback", False),
    ("http://127.0.0.1:0/oauth/callback", "http://127.0.0.1:5000/oauth/callback", False),
    ("http://127.0.0.1:005/oauth/callback", "http://127.0.0.1:5000/oauth/callback", False),
]


# CIMD 客户端（client_id 是 https:// 地址，#42）在上面的规则之外，登记的 http://localhost 也可以换端口（主机只认原样
# 小写的 localhost，端口之后的部分逐字相同）；DCR 客户端照旧按 CASES，localhost 逐字比。有库测试拿同一张表核三参的
# gov_oauth_redirect_ok。CIMD_CASES 的地址经 AnyUrl 规范化后不变；CIMD_RAW_CASES 加上只在原始字符串里出现的写法。
CLAUDE_CODE = "http://localhost/callback"
CIMD_CASES = [
    (CLAUDE_CODE, "http://localhost:54321/callback", True),
    (CLAUDE_CODE, CLAUDE_CODE, True),
    (CLAUDE_CODE, "http://localhost:1/callback", True),
    (CLAUDE_CODE, "http://localhost:65535/callback", True),
    ("http://localhost:3118/callback", "http://localhost:54321/callback", True),
    ("http://localhost:3118/callback", "http://localhost/callback", True),
    ("http://localhost/callback?a=1", "http://localhost:5000/callback?a=1", True),
    # 回环 IP 字面量的放宽照旧。
    ("http://127.0.0.1/callback", "http://127.0.0.1:54321/callback", True),
    ("http://[::1]/callback", "http://[::1]:54321/callback", True),
    (CLAUDE_CODE, "http://localhost:54321/callback/", False),
    (CLAUDE_CODE, "http://localhost:54321/other", False),
    (CLAUDE_CODE, "http://localhost:54321/callback?a=1", False),
    ("http://localhost/callback?a=1", "http://localhost:5000/callback?a=2", False),
    (CLAUDE_CODE, "http://localhost:54321/callback#x", False),
    (CLAUDE_CODE, "https://localhost:54321/callback", False),
    ("https://localhost/callback", "https://localhost:54321/callback", False),
    (CLAUDE_CODE, "http://127.0.0.1:54321/callback", False),
    ("http://127.0.0.1/callback", "http://localhost:54321/callback", False),
    (CLAUDE_CODE, "http://[::1]:54321/callback", False),
    (CLAUDE_CODE, "http://foo.localhost:54321/callback", False),
    ("http://localhost.example/callback", "http://localhost.example:8080/callback", False),
    (CLAUDE_CODE, "http://localhost@evil.example/callback", False),
    (CLAUDE_CODE, "http://localhost:54321@evil.example/callback", False),
    (CLAUDE_CODE, "http://localhost:0/callback", False),
    (CLAUDE_CODE, "https://evil.example/callback", False),
]
CIMD_RAW_CASES = [
    *CIMD_CASES,
    (CLAUDE_CODE, "http://LOCALHOST:54321/callback", False),
    (CLAUDE_CODE, "http://LocalHost/callback", False),
    ("http://LOCALHOST/callback", "http://LOCALHOST:54321/callback", False),
    (CLAUDE_CODE, "HTTP://localhost:54321/callback", False),
    (CLAUDE_CODE, "http://localhost.:54321/callback", False),
    (CLAUDE_CODE, "http://localhost:00/callback", False),
    (CLAUDE_CODE, "http://localhost:054321/callback", False),
    (CLAUDE_CODE, "http://localhost:65536/callback", False),
    (CLAUDE_CODE, "http://localhost:/callback", False),
    (CLAUDE_CODE, "http://localhost", False),
    ("http://localhost", "http://localhost:54321", False),
    (CLAUDE_CODE, "http://localhost:54321/callback\n", False),
    ("http://localhost/callback\n", "http://localhost:54321/callback\n", True),
    (CLAUDE_CODE, " http://localhost:54321/callback", False),
]


def raw_rule(registered: str, requested: str) -> bool:
    """The rule on raw strings: exact, or the loopback port relaxation (what gov_oauth_redirect_ok checks)."""
    return registered == requested or oauth_routes.loopback_redirect_matches(registered, requested)


def normalized(value: str) -> str:
    """登记与授权请求里的地址都先经 AnyUrl（mcp 库的模型）再落库、再比较。"""
    return str(AnyUrl(value))


@pytest.mark.parametrize(("registered", "requested", "accepted"), CASES)
def test_registered_loopback_ip_redirects_accept_any_port_and_nothing_else(registered, requested, accepted):
    client = oauth_routes.WorldClient.model_validate({"client_id": "synthetic", "redirect_uris": [registered]})
    if accepted:
        # 用的是请求里实际的地址（带端口）：授权码记下它，令牌交换按它逐字核对。
        assert str(client.validate_redirect_uri(AnyUrl(requested))) == normalized(requested)
    else:
        with pytest.raises(InvalidRedirectUriError):
            client.validate_redirect_uri(AnyUrl(requested))
    assert oauth_routes.loopback_redirect_matches(normalized(registered), normalized(requested)) is accepted


@pytest.mark.parametrize(("registered", "requested", "accepted"), RAW_CASES)
def test_the_rule_on_raw_strings_refuses_ports_outside_1_to_65535_and_leading_zeros(registered, requested, accepted):
    assert raw_rule(registered, requested) is accepted


@pytest.mark.parametrize("info", [{}, {"redirect_uris": None}, {"redirect_uris": []}])
def test_a_client_registered_without_redirect_uris_accepts_no_redirect(info):
    client = oauth_routes.WorldClient.model_validate({"client_id": "synthetic", **info})
    for requested in ("https://evil.example/steal", "http://127.0.0.1:51234/oauth/callback", None):
        with pytest.raises(InvalidRedirectUriError):
            client.validate_redirect_uri(AnyUrl(requested) if requested else None)


def test_a_client_with_one_registered_redirect_still_defaults_to_it():
    client = oauth_routes.WorldClient.model_validate({"client_id": "synthetic", "redirect_uris": [PORTLESS]})
    assert str(client.validate_redirect_uri(None)) == PORTLESS


@pytest.mark.parametrize(("registered", "requested", "accepted"), CIMD_CASES)
def test_a_cimd_client_also_accepts_any_port_on_its_registered_localhost(registered, requested, accepted):
    client = oauth_routes.CimdClient.model_validate({"client_id": "https://claude.ai/oauth/x", "redirect_uris": [registered]})
    if accepted:
        assert str(client.validate_redirect_uri(AnyUrl(requested))) == normalized(requested)
    else:
        with pytest.raises(InvalidRedirectUriError):
            client.validate_redirect_uri(AnyUrl(requested))
    assert oauth_routes.loopback_redirect_matches(normalized(registered), normalized(requested), localhost=True) is accepted


@pytest.mark.parametrize(("registered", "requested", "accepted"), CIMD_RAW_CASES)
def test_the_cimd_rule_on_raw_strings_is_the_one_the_database_checks(registered, requested, accepted):
    assert (registered == requested
            or oauth_routes.loopback_redirect_matches(registered, requested, localhost=True)) is accepted


@pytest.fixture
def fake_store(monkeypatch):
    clients = {
        "public": {"client_id": "public", "redirect_uris": [PORTLESS], "token_endpoint_auth_method": "none"},
        "confidential": {"client_id": "confidential", "redirect_uris": [PORTLESS], "client_secret": "s" * 32,
                         "token_endpoint_auth_method": "client_secret_post"},
    }
    calls = []
    monkeypatch.setattr(login_accounts, "client", lambda client_id: clients.get(client_id))
    monkeypatch.setattr(login_accounts, "revoke", lambda token, client_id: calls.append((token, client_id)) or {"revoked": False})
    return calls


def _client():
    return TestClient(Starlette(routes=oauth_routes.routes(PUBLIC)), base_url=PUBLIC)


def test_metadata_advertises_the_revocation_endpoint_with_public_clients():
    client = _client()
    answer = client.get("/.well-known/oauth-authorization-server", headers={"Origin": "https://inspector.example"})
    metadata = answer.json()
    assert metadata["revocation_endpoint"] == f"{PUBLIC}/revoke"
    assert set(metadata["revocation_endpoint_auth_methods_supported"]) == {"none", "client_secret_post", "client_secret_basic"}
    # Everything else is the library's metadata as before.
    assert metadata["issuer"] == PUBLIC and metadata["token_endpoint"] == f"{PUBLIC}/token"
    assert metadata["registration_endpoint"] == f"{PUBLIC}/register"
    assert metadata["code_challenge_methods_supported"] == ["S256"]
    assert answer.headers["access-control-allow-origin"] == "*"
    assert answer.headers["cache-control"] == "public, max-age=3600"


def test_the_revocation_endpoint_answers_cors_like_the_token_endpoint(fake_store):
    client = _client()
    preflight = {"Origin": "https://inspector.example", "Access-Control-Request-Method": "POST",
                 "Access-Control-Request-Headers": "mcp-protocol-version"}
    token, revoke = client.options("/token", headers=preflight), client.options("/revoke", headers=preflight)
    assert revoke.status_code == token.status_code == 200
    for header in ("access-control-allow-origin", "access-control-allow-methods", "access-control-allow-headers"):
        assert revoke.headers[header] == token.headers[header], header
    answer = client.post("/revoke", data={"token": "t", "client_id": "public"}, headers={"Origin": "https://inspector.example"})
    assert answer.status_code == 200 and answer.headers["access-control-allow-origin"] == "*"


def test_a_public_client_revokes_without_a_client_secret_and_always_hears_200(fake_store):
    answer = _client().post("/revoke", data={"token": "synthetic-token", "client_id": "public",
                                             "token_type_hint": "access_token"})
    assert answer.status_code == 200 and answer.content == b""
    assert answer.headers["cache-control"] == "no-store"
    assert fake_store == [("synthetic-token", "public")]


def test_revocation_needs_a_known_client_its_secret_and_a_token(fake_store):
    client = _client()
    unknown = client.post("/revoke", data={"token": "t", "client_id": "nobody"})
    assert unknown.status_code == 401 and unknown.json()["error"] == "invalid_client"
    assert client.post("/revoke", data={"token": "t"}).status_code == 401
    wrong = client.post("/revoke", data={"token": "t", "client_id": "confidential", "client_secret": "wrong"})
    assert wrong.status_code == 401
    missing = client.post("/revoke", data={"client_id": "public"})
    assert missing.status_code == 400 and missing.json()["error"] == "invalid_request"
    assert fake_store == []
    good = client.post("/revoke", data={"token": "t", "client_id": "confidential", "client_secret": "s" * 32})
    assert good.status_code == 200 and fake_store == [("t", "confidential")]


def test_revocation_says_503_when_world_cannot_record_it(monkeypatch, fake_store):
    def unavailable(token, client_id):
        raise GovernedError("EVIDENCE_UNAVAILABLE", "Login is unavailable.")
    monkeypatch.setattr(login_accounts, "revoke", unavailable)
    answer = _client().post("/revoke", data={"token": "t", "client_id": "public"})
    assert answer.status_code == 503 and answer.json()["error"] == "temporarily_unavailable"
