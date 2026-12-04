"""#42：授权服务接 CIMD 客户端在 HTTP 层的规则，不连库（库的读写换成假的 login_accounts，抓取换成假的 cimd.fetch；
有库的完整流程在 tests/test_oauth_cimd_db.py，抓取本身在 tests/test_cimd.py）。

- 元数据：白名单不空时宣告 client_id_metadata_document_supported，token_endpoint_auth_methods_supported 补 none。
- /authorize：https 的 client_id 不在白名单里，答 400 invalid_client、不跳转、不抓取、不读库；在名单里的先看库里的缓存，
  过期了才抓（同一 URL 10 秒内只抓一次），抓到就写库；偶发失败照用旧行，确定的失败与没有旧行都答 400 invalid_client。
- /token、/revoke 只读库，不抓取。
- CIMD 客户端登记的 http://localhost 可以换端口；本机登录也出确认页，页上有 client_id 的主机与本机提醒。DCR 客户端照旧。
"""
from __future__ import annotations

import secrets
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
import pytest

pytest.importorskip("mcp")
from starlette.applications import Starlette  # noqa: E402

from memory_service_runtime.governed import cimd, login_accounts, oauth_routes  # noqa: E402
from tests.test_oauth_consent_page import CHALLENGE, PUBLIC, _addresses, _framing, _hidden, _pending, _plain  # noqa: E402

CLAUDE = "https://claude.ai/oauth/claude-code-client-metadata"
LOCAL = "http://localhost:54321/callback"
REMINDER = "本机地址：这台电脑上的任何程序都能借这个客户端的名义发起登录"


def document(client_id=CLAUDE, redirects=("http://localhost/callback", "http://127.0.0.1/callback")):
    return {"client_id": client_id, "client_name": "Claude Code", "redirect_uris": list(redirects),
            "token_endpoint_auth_method": "none", "grant_types": ["authorization_code"], "response_types": ["code"]}


class Store:
    """假的库：DCR 与 CIMD 的客户端、CIMD 行是否还新鲜；记下每次读写与抓取。"""

    def __init__(self):
        self.dcr = {"loop": {"client_id": "loop", "client_name": "Synthetic Codex",
                             "redirect_uris": ["http://localhost/callback"], "token_endpoint_auth_method": "none"}}
        self.cimd, self.calls, self.fetched = {}, [], []
        self.answers: list[cimd.Document | cimd.Failure] = []

    def row(self, client_id, fresh, info=None):
        self.cimd[client_id] = {"client_info": info or document(client_id), "cache_until": 0, "fresh": fresh}

    def client(self, client_id):
        self.calls.append(("client", client_id))
        row = self.cimd.get(client_id)
        return row["client_info"] if row else self.dcr.get(client_id)

    def cimd_client(self, client_id):
        self.calls.append(("cimd_client", client_id))
        return self.cimd.get(client_id)

    def cimd_upsert(self, client_id, info, seconds):
        self.calls.append(("cimd_upsert", client_id, seconds))
        self.row(client_id, True, info)
        return {"client_id": client_id, "cache_until": 0}

    async def fetch(self, url, issuer):
        self.fetched.append((url, issuer))
        return self.answers.pop(0)


@pytest.fixture
def store(monkeypatch):
    monkeypatch.delenv("WORLD_CIMD_HOSTS", raising=False)
    fake = Store()
    for name in ("client", "cimd_client", "cimd_upsert"):
        monkeypatch.setattr(login_accounts, name, getattr(fake, name))
    monkeypatch.setattr(cimd, "fetch", fake.fetch)
    monkeypatch.setattr(login_accounts, "check", lambda email, password, host: {
        "scopes": [{"scope_id": "s1", "tenant_id": "t", "display_name": "p", "access_level": "full"}], "ticket": "T"})
    monkeypatch.setattr(login_accounts, "authorize", lambda *args: fake.calls.append(("authorize", args)) or {
        "code": "LOOPCODE", "expires_at": 0})
    monkeypatch.setattr(login_accounts, "consent_prepare", lambda *args: fake.calls.append(("prepare", args)) or {
        "consent": "C", "client_name": "Claude Code", "access_level": "full", "expires_at": 0})
    monkeypatch.setattr(login_accounts, "revoke", lambda token, client_id: fake.calls.append(("revoke", client_id)) or {
        "revoked": False})
    return fake


def _client():
    return TestClient(Starlette(routes=oauth_routes.routes(PUBLIC)), base_url=PUBLIC, follow_redirects=False)


def _authorize(client, client_id=CLAUDE, redirect=LOCAL, method="GET"):
    params = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect, "code_challenge": CHALLENGE,
              "code_challenge_method": "S256", "state": "st", "resource": f"{PUBLIC}/mcp"}
    return client.get("/authorize", params=params) if method == "GET" else client.post("/authorize", data=params)


def _refused(answer):
    assert answer.status_code == 400 and "location" not in answer.headers, (answer.status_code, answer.headers)
    assert answer.json()["error"] == "invalid_client" and answer.headers["cache-control"] == "no-store"


def _to_login(answer):
    assert answer.status_code == 302, answer.text
    assert answer.headers["location"].startswith(f"{PUBLIC}/oauth/login?")
    return {key: value[0] for key, value in parse_qs(urlsplit(answer.headers["location"]).query).items()}


def test_metadata_announces_cimd_and_the_none_auth_method_unless_the_allowlist_is_empty(store, monkeypatch):
    metadata = _client().get("/.well-known/oauth-authorization-server").json()
    assert metadata["client_id_metadata_document_supported"] is True
    assert metadata["token_endpoint_auth_methods_supported"] == ["client_secret_post", "client_secret_basic", "none"]
    assert metadata["registration_endpoint"] == f"{PUBLIC}/register"  # DCR 照旧
    monkeypatch.setenv("WORLD_CIMD_HOSTS", "")
    metadata = _client().get("/.well-known/oauth-authorization-server").json()
    assert "client_id_metadata_document_supported" not in metadata
    assert metadata["token_endpoint_auth_methods_supported"] == ["client_secret_post", "client_secret_basic"]


@pytest.mark.parametrize("client_id", ["https://evil.example/client.json", "https://sub.claude.ai/oauth/x",
                                       "https://claude.ai:8443/oauth/x", "https://claude.ai/oauth/x?a=1",
                                       "https://claude.ai/", "https://claude.ai/a/../x"])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_client_id_url_off_the_allowlist_is_invalid_client_without_any_fetch(store, client_id, method):
    _refused(_authorize(_client(), client_id, method=method))
    assert store.fetched == [] and store.calls == []


def test_an_empty_allowlist_refuses_every_cimd_client_without_fetching(store, monkeypatch):
    monkeypatch.setenv("WORLD_CIMD_HOSTS", "")
    store.row(CLAUDE, True)
    _refused(_authorize(_client()))
    assert store.fetched == [] and store.calls == []


def test_a_new_client_is_fetched_once_stored_and_then_served_from_the_cache(store):
    store.answers = [cimd.Document(document(), 3600)]
    client = _client()
    pending = _to_login(_authorize(client))
    assert pending["client_id"] == CLAUDE and pending["redirect_uri"] == LOCAL
    assert store.fetched == [(CLAUDE, PUBLIC)]
    assert ("cimd_upsert", CLAUDE, 3600) in store.calls
    _to_login(_authorize(client, redirect="http://127.0.0.1:47123/callback", method="POST"))
    assert store.fetched == [(CLAUDE, PUBLIC)]  # 缓存还新鲜：不再抓


def test_the_registered_localhost_redirect_may_change_its_port_and_nothing_else(store):
    store.row(CLAUDE, True)
    client = _client()
    for redirect in (LOCAL, "http://localhost/callback", "http://localhost:1/callback", "http://127.0.0.1:5/callback"):
        assert _to_login(_authorize(client, redirect=redirect))["redirect_uri"] == redirect
    for redirect in ("http://localhost:54321/other", "https://localhost:54321/callback", "http://[::1]:54321/callback",
                     "https://evil.example/callback"):
        answer = _authorize(client, redirect=redirect)
        # 不是登记的地址：库的处理器直接答 400，不往那里跳。
        assert answer.status_code == 400 and "location" not in answer.headers, redirect
    assert store.fetched == []


@pytest.mark.parametrize(("stale", "answer", "served"), [
    (False, cimd.Failure(True, "timeout"), False), (False, cimd.Failure(False, "status"), False),
    (True, cimd.Failure(True, "timeout"), True), (True, cimd.Failure(True, "status"), True),
    (True, cimd.Failure(False, "document"), False), (True, cimd.Failure(False, "redirect"), False),
])
def test_a_failed_fetch_falls_back_to_the_old_row_only_when_it_is_transient(store, stale, answer, served):
    if stale:
        store.row(CLAUDE, False)
    store.answers = [answer]
    response = _authorize(_client())
    if served:
        _to_login(response)
    else:
        _refused(response)
    assert len(store.fetched) == 1 and not any(call[0] == "cimd_upsert" for call in store.calls)


def test_one_url_is_fetched_at_most_once_in_10_seconds(store):
    client = _client()
    store.answers = [cimd.Failure(False, "status")]
    _refused(_authorize(client))
    _refused(_authorize(client))  # 10 秒内：不再抓，也没有旧行可用
    assert len(store.fetched) == 1
    store.row(CLAUDE, False)
    _refused(_authorize(client))  # 10 秒内、上次是确定失败：旧行也不用
    assert len(store.fetched) == 1
    other = "https://chatgpt.com/oauth/codex/client.json"
    store.answers = [cimd.Document(document(other, redirects=("http://127.0.0.1/callback",)), 300)]
    _to_login(_authorize(client, other, "http://127.0.0.1:47123/callback"))  # 别的 URL 各算各的
    assert [url for url, _ in store.fetched] == [CLAUDE, other]


def test_an_unavailable_store_answers_503(store, monkeypatch):
    def unavailable(client_id):
        raise oauth_routes.GovernedError("EVIDENCE_UNAVAILABLE", "Login is unavailable.")
    monkeypatch.setattr(login_accounts, "cimd_client", unavailable)
    answer = _authorize(_client())
    assert answer.status_code == 503 and answer.json()["error"] == "temporarily_unavailable"
    assert "location" not in answer.headers and store.fetched == []


def test_token_and_revoke_read_the_stored_row_and_never_fetch(store, monkeypatch):
    store.row(CLAUDE, False)  # 过期了也照读
    monkeypatch.setattr(login_accounts, "authorization_code", lambda code: None)
    client = _client()
    assert client.post("/revoke", data={"token": "t", "client_id": CLAUDE}).status_code == 200
    token = client.post("/token", data={"grant_type": "authorization_code", "code": "unknown", "redirect_uri": LOCAL,
                                        "client_id": CLAUDE, "code_verifier": secrets.token_urlsafe(48)})
    # 客户端认出来了（不是 401），只是授权码不存在。
    assert token.status_code == 400 and token.json()["error"] == "invalid_grant" and store.fetched == []
    monkeypatch.setenv("WORLD_CIMD_HOSTS", "chatgpt.com")  # 名单里去掉以后，这个 client 也用不了 /revoke
    answer = _client().post("/revoke", data={"token": "t", "client_id": CLAUDE})
    assert answer.status_code == 401 and answer.json()["error"] == "invalid_client"
    assert store.fetched == [] and [call for call in store.calls if call[0] == "revoke"] == [("revoke", CLAUDE)]


def test_a_cimd_login_with_a_local_redirect_stops_at_the_consent_page_with_the_client_host(store):
    store.row(CLAUDE, True)
    client = _client()
    pending = _to_login(_authorize(client))
    page = client.get("/oauth/login", params=pending)
    consent = client.post("/oauth/login", data={**_hidden(page.text), "email": "e@example.test", "password": "p"})
    assert consent.status_code == 200 and "location" not in consent.headers
    _framing(consent)
    assert _addresses(consent.text) == ["claude.ai", "本机 http://localhost:54321"]
    text = _plain(consent.text)
    assert "发起请求的客户端claude.ai" in text and "授权码将送到本机 http://localhost:54321" in text
    assert REMINDER in text and "不是本机地址" not in text
    assert [call[0] for call in store.calls if call[0] in ("authorize", "prepare")] == ["prepare"]
    assert [call for call in store.calls if call[0] == "prepare"][0][1][2:4] == (CLAUDE, LOCAL)


def test_a_cimd_login_with_a_remote_redirect_says_it_is_not_local(store):
    store.row(CLAUDE, True, document(redirects=("https://claude.ai/api/mcp/auth_callback",)))
    client = _client()
    pending = _to_login(_authorize(client, redirect="https://claude.ai/api/mcp/auth_callback"))
    page = client.get("/oauth/login", params=pending)
    consent = client.post("/oauth/login", data={**_hidden(page.text), "email": "e@example.test", "password": "p"})
    assert _addresses(consent.text) == ["claude.ai", "https://claude.ai"]
    assert "不是本机地址" in _plain(consent.text) and REMINDER not in _plain(consent.text)


def test_a_dcr_client_with_a_local_redirect_still_skips_the_consent_page(store):
    client = _client()
    pending = _pending("loop", "http://localhost/callback")
    page = client.get("/oauth/login", params=pending)
    answer = client.post("/oauth/login", data={**_hidden(page.text), "email": "e@example.test", "password": "p"})
    assert answer.status_code == 303 and answer.headers["location"].startswith("http://localhost/callback?")
    assert [call[0] for call in store.calls if call[0] in ("authorize", "prepare")] == ["authorize"]


def test_a_hand_built_login_link_for_a_cimd_client_still_asks_for_consent(store):
    """登录页的隐藏字段可以手工拼：落码前的判断只看 client_id 是不是 https 地址，不看 /authorize 走没走过。"""
    client = _client()
    pending = _pending(CLAUDE, "http://127.0.0.1:5/callback")
    page = client.get("/oauth/login", params=pending)
    consent = client.post("/oauth/login", data={**_hidden(page.text), "email": "e@example.test", "password": "p"})
    assert consent.status_code == 200 and "location" not in consent.headers
    assert [call[0] for call in store.calls if call[0] in ("authorize", "prepare")] == ["prepare"]


def test_within_10_seconds_the_old_row_is_used_only_after_a_transient_failure(store):
    """同一 URL 10 秒内不再抓：上次是偶发失败（或抓成功）就照用库里的行，上次是确定失败就不用（#47 核验发现）。"""
    store.row(CLAUDE, False)
    store.answers = [cimd.Failure(True, "timeout")]
    client = _client()
    _to_login(_authorize(client))
    _to_login(_authorize(client))  # 10 秒内、上次是偶发失败：用旧行，不再抓
    assert len(store.fetched) == 1


def test_a_document_the_store_refuses_counts_as_a_definite_failure(store, monkeypatch):
    """抓到了、库却按形状拒收（迁移 0071 的检查）：答 invalid_client，10 秒内也不用旧行。"""
    store.row(CLAUDE, False)
    monkeypatch.setattr(login_accounts, "cimd_upsert", lambda client_id, info, seconds: {"error": "invalid_client"})
    store.answers = [cimd.Document(document(CLAUDE), 300)]
    client = _client()
    _refused(_authorize(client))
    _refused(_authorize(client))
    assert len(store.fetched) == 1
