"""#42：Client ID Metadata Documents（白名单模式）在库里的部分（迁移 0071），用真实的应用角色走。

- 表：DCR 的 client_id 不许以 https:// 开头；CIMD 的行必须以它开头、带抓取时刻和晚于它的缓存到期。
- gov_oauth_cimd_upsert 写或刷新 CIMD 的行，缓存夹到 5 分钟到 24 小时；形状不对、想盖 DCR 的行都答 invalid_client；
  不占匿名注册的限流桶。gov_oauth_cimd_client 只答 CIMD 的行。
- CIMD 客户端落码一定先确认：本机跳转也答 CONSENT_REQUIRED（票据用掉），走 consent_prepare / consent_allow 两步才拿到码；
  登记的 http://localhost 可以换端口，DCR 客户端照旧逐字比。
- 同一人经同一个 CIMD client_id 换令牌：前 5 枚互不影响（多台设备各登录一次都有效），第 6 次只吊销最早的那一枚。
- 端到端（HTTP 层加真实的库，抓取换成假的）：两台设备经 CIMD 登录、都出确认页、两枚都有效，第二台用缓存不再抓；
  缓存过期后 /token、/revoke 照读库里那一行、不抓取，下一次 /authorize 才重抓；白名单外的 client_id 不抓、不进库。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
import pytest

pytest.importorskip("mcp")
from memory_service_runtime.governed import cimd, control, login_accounts  # noqa: E402
from tests.test_login_accounts import (PASSWORD, PUBLIC, _api, _events, _form, _invite, _oauth,  # noqa: E402,F401
                                       _register as _register_loopback, seeded)
from tests.test_oauth_consent_db import _hidden, _text  # noqa: E402

pytestmark = [pytest.mark.db, pytest.mark.owner]

CLAUDE_CODE = "http://localhost/callback"


def _client_id():
    return f"https://claude.ai/oauth/synthetic-{uuid4().hex}"


def _document(client_id, redirects=(CLAUDE_CODE, "http://127.0.0.1/callback"), name="Claude Code"):
    """API 抓来、核过并规范化以后交给库的那份文档。"""
    return {"client_id": client_id, "client_name": name, "redirect_uris": list(redirects),
            "token_endpoint_auth_method": "none", "grant_types": ["authorization_code"], "response_types": ["code"]}


def _app(function, *args):
    """以应用角色调一个 SECURITY DEFINER 入口：发版授权给 API 角色的就是这几个。"""
    with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
        marks = ",".join(["%s"] * len(args))
        return conn.execute(f"SELECT public.{function}({marks})", args).fetchone()[0]


def _upsert(client_id, info, seconds=300):
    return _app("gov_oauth_cimd_upsert", client_id, Jsonb(info), seconds)


def _now():
    with control._connect() as conn:
        return float(conn.execute("SELECT extract(epoch FROM clock_timestamp()) AS now").fetchone()["now"])


def _challenge():
    verifier = secrets.token_urlsafe(48)
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def _account(seeded, tmp_path, actor="ceo", email=None):
    """凭邀请码设好密码，答登录用的邮箱。"""
    invite = _invite(seeded, tmp_path / f"{actor}-{uuid4().hex}.invite", actor=actor, email=email)
    return login_accounts.setup(invite, PASSWORD, "synthetic-" + uuid4().hex)["email"]


def _ticket(email):
    return login_accounts.check(email, PASSWORD, "synthetic-" + uuid4().hex)["ticket"]


def _consented_code(seeded, email, client_id, redirect):
    """确认页的两步：密码票据换确认票据，“允许”换授权码。"""
    challenge, resource, state = _challenge(), f"{PUBLIC}/mcp", "synthetic-state"
    prepared = login_accounts.consent_prepare(_ticket(email), seeded["scope_id"], client_id, redirect, True, challenge,
                                              resource, state)
    assert "consent" in prepared, prepared
    allowed = login_accounts.consent_allow(prepared["consent"], seeded["scope_id"], client_id, redirect, True,
                                           challenge, resource, state)
    assert "code" in allowed, allowed
    return allowed["code"]


def _login(seeded, email, client_id, redirect="http://localhost:54321/callback"):
    result = login_accounts.exchange(_consented_code(seeded, email, client_id, redirect), client_id, "Claude Code")
    assert "token" in result, result
    return result["token"]


def _whoami(token):
    return _api().get("/v1/whoami", headers={"Authorization": f"Bearer {token}"}).status_code


def _credential_id(seeded, token):
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        return conn.execute("SELECT credential_id::text FROM gov_credentials WHERE credential_digest=%s",
                            (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()["credential_id"]


def test_the_table_keeps_dcr_ids_off_https_and_cimd_rows_carry_their_fetch_and_cache_times():
    insert = "INSERT INTO gov_oauth_clients(client_id, client_info, source, fetched_at, cache_until) VALUES (%s,'{{}}',%s,{},{})"
    now, later = "clock_timestamp()", "clock_timestamp()+interval '5 minutes'"
    refused = [(_client_id(), "dcr", "NULL", "NULL"), ("HTTPS://claude.ai/x-" + uuid4().hex, "dcr", "NULL", "NULL"),
               (str(uuid4()), "dcr", now, "NULL"), (str(uuid4()), "dcr", "NULL", later),
               (str(uuid4()), "cimd", now, later), ("http://claude.ai/x-" + uuid4().hex, "cimd", now, later),
               (_client_id(), "cimd", "NULL", later), (_client_id(), "cimd", now, "NULL"),
               (_client_id(), "cimd", "NULL", "NULL"), (_client_id(), "cimd", later, now), (_client_id(), "cimd", now, now)]
    with control._connect() as conn:
        control._begin(conn)
        for client_id, source, fetched, until in refused:
            with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
                conn.execute(insert.format(fetched, until), (client_id, source))
        for client_id, source, fetched, until in ((str(uuid4()), "dcr", "NULL", "NULL"), (_client_id(), "cimd", now, later)):
            with conn.transaction():
                conn.execute(insert.format(fetched, until), (client_id, source))
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute("INSERT INTO gov_oauth_clients(client_id, client_info, source) VALUES (%s,'{}','other')",
                         (str(uuid4()),))
        conn.rollback()


def test_upsert_writes_and_refreshes_a_cimd_row_and_clamps_the_cache_between_5_minutes_and_a_day(seeded):
    client_id = _client_id()
    assert _app("gov_oauth_cimd_client", client_id) is None
    for seconds, kept in ((3600, 3600), (10, 300), (None, 300), (-5, 300), (10 ** 7, 86400), (86400, 86400)):
        before = _now()
        answer = _upsert(client_id, _document(client_id, name=f"Claude Code {seconds}"), seconds)
        assert answer["client_id"] == client_id
        assert before + kept - 1 < float(answer["cache_until"]) < _now() + kept + 1, (seconds, answer)
        row = _app("gov_oauth_cimd_client", client_id)
        assert row["client_info"] == _document(client_id, name=f"Claude Code {seconds}")
        assert row["fresh"] is True and float(row["cache_until"]) == float(answer["cache_until"])
    # /token 与 /revoke 照旧读的那个入口也看得见它。
    assert _app("gov_oauth_client", client_id) == _document(client_id, name="Claude Code 86400")
    with control._connect() as conn:
        control._begin(conn)
        conn.execute("UPDATE gov_oauth_clients SET fetched_at=clock_timestamp()-interval '2 days',"
                     " cache_until=clock_timestamp()-interval '1 second' WHERE client_id=%s", (client_id,))
        conn.commit()
    stale = _app("gov_oauth_cimd_client", client_id)
    assert stale["fresh"] is False and stale["client_info"]["client_id"] == client_id
    # 不占匿名注册的限流桶（seeded 已清空这个桶）：写了这么多次，桶里还是没有这一行。
    with control._connect() as conn:
        control._begin(conn)
        assert conn.execute("SELECT count(*) AS n FROM runtime_credential_claim_limits WHERE requester_digest=%s",
                            (hashlib.sha256(b"oauth-register").hexdigest(),)).fetchone()["n"] == 0


def test_upsert_refuses_malformed_documents_and_never_touches_a_dcr_client(seeded):
    client_id = _client_id()
    long_id = "https://claude.ai/" + "a" * 183
    assert len(long_id) == 201
    refused = [("http://claude.ai/x", _document("http://claude.ai/x")), ("claude.ai/x", _document("claude.ai/x")),
               ("HTTPS://claude.ai/x", _document("HTTPS://claude.ai/x")), (long_id, _document(long_id)),
               (client_id, _document(client_id + "/other")), (client_id, {**_document(client_id), "client_id": None}),
               (client_id, [_document(client_id)]), (client_id, "x"),
               (client_id, {key: value for key, value in _document(client_id).items() if key != "redirect_uris"}),
               (client_id, _document(client_id, redirects=())), (client_id, {**_document(client_id), "redirect_uris": CLAUDE_CODE}),
               (client_id, {**_document(client_id), "redirect_uris": None}),
               (client_id, _document(client_id, name="长" * 4000)), (None, _document(client_id))]
    for refused_id, info in refused:
        assert _upsert(refused_id, info) == {"error": "invalid_client"}, (refused_id, info)
    assert _app("gov_oauth_cimd_client", client_id) is None
    assert _upsert("https://claude.ai/" + "a" * 182, _document("https://claude.ai/" + "a" * 182))["cache_until"]
    # 动态注册的客户端：id 不是 https://，盖不了，CIMD 的读取入口也不答它。
    dcr_id = _register_loopback(_oauth())
    registered = _app("gov_oauth_client", dcr_id)
    assert _upsert(dcr_id, {**_document(dcr_id), "redirect_uris": ["https://evil.example/cb"]}) == {"error": "invalid_client"}
    assert _app("gov_oauth_client", dcr_id) == registered
    assert _app("gov_oauth_cimd_client", dcr_id) is None


def test_a_cimd_client_always_consents_first_and_may_change_the_localhost_port(seeded, tmp_path):
    email = _account(seeded, tmp_path)
    client_id = _client_id()
    _upsert(client_id, _document(client_id))
    challenge, resource = _challenge(), f"{PUBLIC}/mcp"
    for redirect in ("http://localhost:54321/callback", CLAUDE_CODE, "http://127.0.0.1:54321/callback"):
        ticket = _ticket(email)
        assert login_accounts.authorize(ticket, seeded["scope_id"], client_id, redirect, True, challenge,
                                        resource) == {"error": "CONSENT_REQUIRED"}, redirect
        # 票据照样用掉。
        assert login_accounts.authorize(ticket, seeded["scope_id"], client_id, redirect, True, challenge,
                                        resource) == {"error": "LOGIN_EXPIRED"}
    for refused in ("http://localhost:54321/other", "http://LOCALHOST:54321/callback", "https://localhost:54321/callback",
                    "http://localhost.:54321/callback", "http://127.0.0.1:54321/other", "https://evil.example/callback"):
        assert login_accounts.consent_prepare(_ticket(email), seeded["scope_id"], client_id, refused, True, challenge,
                                              resource, "s") == {"error": "CLIENT_UNAVAILABLE"}, refused
    prepared = login_accounts.consent_prepare(_ticket(email), seeded["scope_id"], client_id,
                                              "http://localhost:54321/callback", True, challenge, resource, "s")
    assert prepared["client_name"] == "Claude Code" and prepared["access_level"] == "full"
    token = _login(seeded, email, client_id)
    assert _whoami(token) == 200
    with control._connect() as conn:
        control._begin(conn)
        assert [row["redirect_uri"] for row in conn.execute(
            "SELECT redirect_uri FROM gov_oauth_codes WHERE client_id=%s AND used_at IS NOT NULL", (client_id,))] == [
            "http://localhost:54321/callback"]

    # 动态注册的客户端照旧：本机直接落码，localhost 不放宽端口。
    dcr = _oauth()
    answer = dcr.post("/register", json={"redirect_uris": [CLAUDE_CODE], "token_endpoint_auth_method": "none",
                                         "grant_types": ["authorization_code"], "response_types": ["code"],
                                         "client_name": "Claude Code"})
    dcr_id = answer.json()["client_id"]
    assert "code" in login_accounts.authorize(_ticket(email), seeded["scope_id"], dcr_id, CLAUDE_CODE, True, challenge,
                                              resource)
    assert login_accounts.authorize(_ticket(email), seeded["scope_id"], dcr_id, "http://localhost:54321/callback", True,
                                    challenge, resource) == {"error": "CLIENT_UNAVAILABLE"}
    assert login_accounts.consent_prepare(_ticket(email), seeded["scope_id"], dcr_id, "http://localhost:54321/callback",
                                          True, challenge, resource, "s") == {"error": "CLIENT_UNAVAILABLE"}


def test_one_person_keeps_the_latest_five_credentials_per_cimd_client(seeded, tmp_path):
    email = _account(seeded, tmp_path)
    colleague = _account(seeded, tmp_path, actor="domain_dri", email="colleague-" + seeded["email"])
    client_id, other_id = _client_id(), "https://chatgpt.com/oauth/codex/synthetic-" + uuid4().hex
    _upsert(client_id, _document(client_id))
    _upsert(other_id, _document(other_id, redirects=("http://127.0.0.1/callback",), name="Codex"))
    theirs = _login(seeded, colleague, client_id)
    codex = _login(seeded, email, other_id, "http://127.0.0.1:47123/callback")
    # 两台设备上的同一家客户端：同一个 client_id，各登录一次，两枚都有效。
    tokens = [_login(seeded, email, client_id, f"http://localhost:{port}/callback") for port in (50001, 50002)]
    assert [_whoami(token) for token in tokens] == [200, 200]
    tokens += [_login(seeded, email, client_id, f"http://localhost:{port}/callback") for port in (50003, 50004, 50005)]
    assert [_whoami(token) for token in tokens] == [200] * 5

    tokens.append(_login(seeded, email, client_id, "http://localhost:50006/callback"))

    assert [_whoami(token) for token in tokens] == [401] + [200] * 5
    assert [_whoami(token) for token in (theirs, codex, seeded["actors"]["ceo"]["token"])] == [200] * 3
    issued = [event["detail"] for event in _events(seeded) if event["event_type"] == "credential_login_issued"
              and event["detail"]["client_id"] == client_id and event["detail"]["principal_id"]
              == seeded["actors"]["ceo"]["principal_id"]]
    assert [detail["replaced_credential_ids"] for detail in issued] == [[]] * 5 + [[_credential_id(seeded, tokens[0])]]
    assert issued[-1]["auth_epoch"] is not None and all(detail["auth_epoch"] is None for detail in issued[:-1])
    written = json.dumps(_events(seeded), default=str)
    assert not any(token in written for token in (*tokens, theirs, codex))

    tokens.append(_login(seeded, email, client_id, "http://localhost:50007/callback"))
    assert [_whoami(token) for token in tokens] == [401, 401] + [200] * 5


# ---- 端到端：HTTP 层加真实的库，抓取换成假的（不连外网）-------------------------------------------------------------

REMINDER = "本机地址：这台电脑上的任何程序都能借这个客户端的名义发起登录"


def _fake_fetch(monkeypatch, info, seconds=300):
    """cimd.fetch 换成答固定文档的假抓取，记下每次抓的地址。"""
    fetched = []

    async def fetch(url, issuer):
        fetched.append(url)
        return cimd.Document(info, seconds)
    monkeypatch.setattr(cimd, "fetch", fetch)
    return fetched


def _device_login(client_id, email, redirect):
    """一台设备上的一次登录：/authorize → 登录 → 确认页点“允许” → /token。答 (令牌, 确认页的正文)。"""
    device = _oauth()
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    answer = device.get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": redirect,
                                              "code_challenge": challenge, "code_challenge_method": "S256",
                                              "state": "device-state", "resource": f"{PUBLIC}/mcp"})
    assert answer.status_code == 302 and answer.headers["location"].startswith(f"{PUBLIC}/oauth/login?"), answer.text
    pending = {key: value[0] for key, value in parse_qs(urlsplit(answer.headers["location"]).query).items()}
    fields = _form(device, "/oauth/login", pending)
    consent = device.post("/oauth/login", data={**fields, "email": email, "password": PASSWORD})
    assert consent.status_code == 200 and "location" not in consent.headers, consent.status_code
    allowed = device.post("/oauth/login/consent", data={**_hidden(consent), "decision": "allow"})
    assert allowed.status_code == 303 and allowed.headers["location"].startswith(redirect + "?"), allowed.status_code
    query = parse_qs(urlsplit(allowed.headers["location"]).query)
    assert query["state"] == ["device-state"] and query["iss"] == [PUBLIC]
    token = device.post("/token", data={"grant_type": "authorization_code", "code": query["code"][0],
                                        "redirect_uri": redirect, "client_id": client_id, "code_verifier": verifier})
    assert token.status_code == 200, token.text
    return token.json()["access_token"], _text(consent)


def test_a_claude_code_style_client_logs_in_through_cimd_on_two_devices(seeded, tmp_path, monkeypatch):
    monkeypatch.delenv("WORLD_CIMD_HOSTS", raising=False)
    email = _account(seeded, tmp_path)
    client_id = _client_id()
    fetched = _fake_fetch(monkeypatch, _document(client_id), 3600)
    first, page = _device_login(client_id, email, "http://localhost:54321/callback")
    assert "发起请求的客户端claude.ai" in page and "授权码将送到本机 http://localhost:54321" in page and REMINDER in page
    second, _ = _device_login(client_id, email, "http://localhost:61000/callback")
    assert [_whoami(token) for token in (first, second)] == [200, 200]
    assert fetched == [client_id]  # 第二台设备用的是库里的缓存
    row = _app("gov_oauth_cimd_client", client_id)
    assert row["client_info"] == _document(client_id) and row["fresh"] is True


def test_token_and_revoke_use_the_stored_row_after_it_expires_and_never_fetch(seeded, tmp_path, monkeypatch):
    monkeypatch.delenv("WORLD_CIMD_HOSTS", raising=False)
    email = _account(seeded, tmp_path)
    client_id = _client_id()
    _fake_fetch(monkeypatch, _document(client_id))
    device = _oauth()
    redirect = "http://localhost:54321/callback"
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    answer = device.get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": redirect,
                                              "code_challenge": challenge, "code_challenge_method": "S256",
                                              "state": "s", "resource": f"{PUBLIC}/mcp"})
    pending = {key: value[0] for key, value in parse_qs(urlsplit(answer.headers["location"]).query).items()}
    consent = device.post("/oauth/login", data={**_form(device, "/oauth/login", pending), "email": email,
                                                "password": PASSWORD})
    allowed = device.post("/oauth/login/consent", data={**_hidden(consent), "decision": "allow"})
    code = parse_qs(urlsplit(allowed.headers["location"]).query)["code"][0]
    with control._connect() as conn:
        control._begin(conn)
        conn.execute("UPDATE gov_oauth_clients SET fetched_at=clock_timestamp()-interval '2 days',"
                     " cache_until=clock_timestamp()-interval '1 day' WHERE client_id=%s", (client_id,))
        conn.commit()

    async def no_fetch(url, issuer):
        raise AssertionError("/token 与 /revoke 不该抓取")
    monkeypatch.setattr(cimd, "fetch", no_fetch)
    token = device.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
                                        "client_id": client_id, "code_verifier": verifier})
    assert token.status_code == 200, token.text
    assert _whoami(token.json()["access_token"]) == 200
    assert device.post("/revoke", data={"token": token.json()["access_token"], "client_id": client_id}).status_code == 200
    assert _whoami(token.json()["access_token"]) == 401
    # 过期以后的下一次 /authorize 才抓。
    refetched = _fake_fetch(monkeypatch, _document(client_id))
    again = _oauth().get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": redirect,
                                               "code_challenge": challenge, "code_challenge_method": "S256"})
    assert again.status_code == 302 and refetched == [client_id]
    assert _app("gov_oauth_cimd_client", client_id)["fresh"] is True


def test_a_client_id_off_the_allowlist_never_reaches_the_network_or_the_database(seeded, monkeypatch):
    monkeypatch.delenv("WORLD_CIMD_HOSTS", raising=False)
    fetched = _fake_fetch(monkeypatch, {})
    for client_id in ("https://evil.example/oauth/x-" + uuid4().hex, "https://sub.claude.ai/oauth/x-" + uuid4().hex):
        answer = _oauth().get("/authorize", params={"response_type": "code", "client_id": client_id,
                                                    "redirect_uri": "http://localhost:54321/callback",
                                                    "code_challenge": "A" * 43, "code_challenge_method": "S256"})
        assert answer.status_code == 400 and answer.json()["error"] == "invalid_client" and "location" not in answer.headers
        assert _app("gov_oauth_client", client_id) is None
    assert fetched == []
