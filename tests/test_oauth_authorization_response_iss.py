"""#35：授权响应带 iss（RFC 9207），元数据不再写 refresh_token；不连库。

MCP 规范 2026-07-28（总章 §Authorization Response Validation）：授权服务在授权响应里带 `iss`，成功与错误都带，
值与授权服务元数据的 `issuer` 逐字相同，并在元数据声明 `authorization_response_iss_parameter_supported`。
world 不发刷新令牌（ADR-0017、ADR-0028），元数据的 `grant_types_supported` 只写 `authorization_code`。
库的读写换成假的 login_accounts。
"""
from __future__ import annotations

import html
import re
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
import pytest

pytest.importorskip("mcp")
from starlette.applications import Starlette  # noqa: E402

from memory_service_runtime.governed import login_accounts, oauth_routes  # noqa: E402

PUBLICS = ["http://127.0.0.1:8050", "https://world.example.test", "https://world.example.test/"]  # 结尾斜杠由 routes() 去掉
CHALLENGE = "A" * 43
LOOPBACK = "http://127.0.0.1:51234/oauth/callback"
REMOTE = "https://client.example/cb"
APP = "claude://claude.ai/api/mcp/auth_callback"


@pytest.fixture
def fake(monkeypatch):
    clients = {"c": {"client_id": "c", "client_name": "Synthetic", "redirect_uris": [LOOPBACK, REMOTE, APP]}}
    monkeypatch.setattr(login_accounts, "client", lambda client_id: clients.get(client_id))
    monkeypatch.setattr(login_accounts, "check", lambda email, password, host: {
        "scopes": [{"scope_id": "s1", "tenant_id": "t", "display_name": "p", "access_level": "read"}], "ticket": "T"})
    monkeypatch.setattr(login_accounts, "authorize", lambda *args: {"code": "LOOPCODE", "expires_at": 0})
    monkeypatch.setattr(login_accounts, "consent_prepare", lambda *args: {
        "consent": "C", "client_name": "Synthetic", "access_level": "read", "expires_at": 0})
    monkeypatch.setattr(login_accounts, "consent_allow", lambda *args: {"code": "CODE", "expires_at": 0})


def _client(public):
    return TestClient(Starlette(routes=oauth_routes.routes(public)), base_url=public.rstrip("/"),
                      follow_redirects=False)


def _metadata(client):
    answer = client.get("/.well-known/oauth-authorization-server")
    assert answer.status_code == 200
    return answer.json()


def _query(uri):
    return parse_qs(urlsplit(uri).query, keep_blank_values=True)


def _hidden(text):
    return {key: html.unescape(value) for key, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', text)}


def _signed_in(client, public, redirect):
    pending = {"client_id": "c", "redirect_uri": redirect, "redirect_uri_provided_explicitly": "1",
               "code_challenge": CHALLENGE, "state": "st", "resource": f"{public.rstrip('/')}/mcp"}
    page = client.get("/oauth/login", params=pending)
    return client.post("/oauth/login", data={**_hidden(page.text), "email": "e@example.test", "password": "p"})


def _allowed(client, public, redirect):
    consent = _signed_in(client, public, redirect)
    return client.post("/oauth/login/consent", data={**_hidden(consent.text), "decision": "allow"})


@pytest.mark.parametrize("public", PUBLICS)
def test_the_metadata_offers_only_the_authorization_code_grant_and_declares_iss(public):
    metadata = _metadata(_client(public))
    assert metadata["grant_types_supported"] == ["authorization_code"]
    assert metadata["authorization_response_iss_parameter_supported"] is True
    assert metadata["issuer"] == public.rstrip("/")


@pytest.mark.parametrize("public", PUBLICS)
def test_a_loopback_success_redirect_carries_the_issuer_verbatim(fake, public):
    client = _client(public)
    answer = _signed_in(client, public, LOOPBACK)
    assert answer.status_code == 303 and answer.headers["location"].startswith(LOOPBACK + "?")
    query = _query(answer.headers["location"])
    assert query["code"] == ["LOOPCODE"] and query["state"] == ["st"]
    assert query["iss"] == [_metadata(client)["issuer"]]


@pytest.mark.parametrize("public", PUBLICS)
def test_a_success_redirect_after_consent_carries_the_issuer_verbatim(fake, public):
    client = _client(public)
    answer = _allowed(client, public, REMOTE)
    assert answer.status_code == 303 and answer.headers["location"].startswith(REMOTE + "?")
    query = _query(answer.headers["location"])
    assert query["code"] == ["CODE"] and query["iss"] == [_metadata(client)["issuer"]]


def test_the_app_scheme_success_page_hands_over_the_issuer_too(fake):
    public = PUBLICS[1]
    client = _client(public)
    answer = _allowed(client, public, APP)
    [target] = re.findall(r'<meta http-equiv="refresh" content="0;url=([^"]+)">', answer.text)
    query = _query(html.unescape(target))
    assert query["code"] == ["CODE"] and query["iss"] == [_metadata(client)["issuer"]]


def _authorize(client, **changes):
    params = {"client_id": "c", "redirect_uri": REMOTE, "response_type": "code", "code_challenge": CHALLENGE,
              "code_challenge_method": "S256", "state": "st", **changes}
    return client.get("/authorize", params={key: value for key, value in params.items() if value is not None})


@pytest.mark.parametrize("public", PUBLICS)
@pytest.mark.parametrize("changes, error", [
    ({"resource": "https://elsewhere.example/mcp"}, "invalid_target"),  # world 的 provider 拒绝
    ({"code_challenge": None}, "invalid_request"),  # 库的参数校验
    ({"response_type": "token"}, "unsupported_response_type"),
])
def test_error_redirects_from_authorize_carry_the_issuer_verbatim(fake, public, changes, error):
    client = _client(public)
    answer = _authorize(client, **changes)
    assert answer.status_code == 302 and answer.headers["location"].startswith(REMOTE + "?")
    query = _query(answer.headers["location"])
    assert query["error"] == [error] and query["state"] == ["st"]
    assert query["iss"] == [_metadata(client)["issuer"]]


def test_an_error_redirect_without_state_still_carries_the_issuer(fake):
    client = _client(PUBLICS[0])
    query = _query(_authorize(client, resource="https://elsewhere.example/mcp", state=None).headers["location"])
    assert "state" not in query and query["iss"] == [PUBLICS[0]]


def test_the_hop_to_the_login_page_and_direct_errors_are_left_alone(fake):
    client = _client(PUBLICS[0])
    hop = _authorize(client)
    assert hop.status_code == 302 and hop.headers["location"].startswith(f"{PUBLICS[0]}/oauth/login?")
    assert "iss" not in _query(hop.headers["location"])
    unknown = _authorize(client, client_id="nobody")
    assert unknown.status_code == 400 and unknown.json()["error"] == "invalid_request" and "location" not in unknown.headers
