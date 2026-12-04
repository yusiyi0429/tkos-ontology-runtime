"""#34：匿名 /register 的跳转地址只收本机的 http、https 和应用自己的 scheme，不连库。

MCP 规范 2026-07-28（安全 §Communication Security 2）要求跳转地址是 localhost 或 HTTPS。非本机的 `http://`
在登记前就拒绝，按 RFC 7591 §3.2.2 答 `invalid_redirect_uri`，不写库。自定义 scheme（桌面端 Claude 的 `claude://`）
与规范字面不符，有意保留，见 ADR-0017。库的读写换成假的 login_accounts。
"""
from __future__ import annotations

from fastapi.testclient import TestClient
import pytest

pytest.importorskip("mcp")
from starlette.applications import Starlette  # noqa: E402

from memory_service_runtime.governed import login_accounts, oauth_routes  # noqa: E402

PUBLIC = "http://127.0.0.1:8050"

ACCEPTED = [
    "http://127.0.0.1:51234/callback",
    "http://127.0.0.1/oauth/callback",
    "http://localhost/cb",
    "http://localhost:47123/callback",
    "http://LOCALHOST:47123/callback",
    "http://[::1]/cb",
    "http://[::1]:51234/cb",
    # 主机是本机就收，不管后面有没有路径（mcp 库的 AnyUrl 不补结尾斜杠）。
    "http://127.0.0.1:5000",
    "http://localhost:5000",
    "http://[::1]",
    "https://client.example/cb",
    "https://localhost:47123/callback",
    "claude://claude.ai/api/mcp/auth_callback",
]

REFUSED = [
    "http://example.com/cb",
    "HTTP://example.com/cb",
    "http://localhost.attacker.example/callback",
    "http://foo.localhost/cb",
    "http://localhost@attacker.example/cb",
    "http://127.0.0.1.example.com/cb",
    "http://127.0.0.2/cb",
    "http://10.0.0.1/cb",
]


@pytest.fixture
def stored(monkeypatch):
    rows = []
    monkeypatch.setattr(login_accounts, "register",
                        lambda client_id, info: rows.append(info) or {"client_id": client_id})
    return rows


def _register(redirects):
    client = TestClient(Starlette(routes=oauth_routes.routes(PUBLIC)), base_url=PUBLIC)
    return client.post("/register", json={"redirect_uris": list(redirects), "token_endpoint_auth_method": "none",
                                          "grant_types": ["authorization_code"], "response_types": ["code"],
                                          "client_name": "synthetic"})


@pytest.mark.parametrize("redirect", ACCEPTED)
def test_local_http_https_and_app_schemes_register(stored, redirect):
    answer = _register([redirect])
    assert answer.status_code == 201, answer.text
    assert len(stored) == 1


@pytest.mark.parametrize("redirect", REFUSED)
def test_http_redirects_off_this_machine_are_refused_before_anything_is_stored(stored, redirect):
    answer = _register([redirect])
    assert answer.status_code == 400
    assert answer.json()["error"] == "invalid_redirect_uri"
    assert stored == []


def test_one_remote_http_redirect_refuses_the_whole_registration(stored):
    answer = _register(["http://127.0.0.1/cb", "https://client.example/cb", "http://example.com/cb"])
    assert answer.status_code == 400 and answer.json()["error"] == "invalid_redirect_uri"
    assert stored == []
