"""#311：匿名登记的非回环跳转地址，登录后先停在确认页，本人点“允许”才落授权码；用真实的应用角色走完。

- 复现：攻击者匿名登记 https://attacker.example/cb、自己构造授权链接、成员在真实登录页登录。修复前授权码 303 到攻击者，
  攻击者用自己的 PKCE verifier 换到成员 full 的凭证；修复后停在确认页、库里没有这个 client 的授权码，拒绝后仍没有、
  也不跳往那个地址，点“允许”才落码跳转。凭邀请码设密码的路径同样停在确认页。
- 绕过：跳过确认直接落码（页面层与库层各试一次）、拿密码票据当确认票据、重放确认、篡改确认里的待办参数、
  过期的确认票据、防伪造令牌不对，都拿不到授权码。
- 本机的跳转（回环 IP 字面量 127.0.0.1、[::1]，以及 localhost，如 Claude Code 的 http://localhost:<端口>/callback）
  照旧不出确认页；localhost 仍按登记值逐字比、不放宽端口；https://localhost 一类要确认，
  http://localhost.attacker.example 一类登记时就被拒（#34）。
"""
from __future__ import annotations

import base64
import hashlib
import html
import re
import secrets
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

pytest.importorskip("mcp")
from memory_service_runtime.governed import control, login_accounts  # noqa: E402
from tests.test_login_accounts import (CALLBACK, PASSWORD, PUBLIC, _form, _invite, _oauth,  # noqa: E402,F401
                                       _register as _register_loopback, _setup_and_log_in, seeded)
from tests.test_oauth_consent_page import LOOPBACK_CASES  # noqa: E402

pytestmark = [pytest.mark.db, pytest.mark.owner]

ATTACKER = "https://attacker.example/cb"
CONSENT = "不认识上面的地址就拒绝"


def _register(client, redirects=(ATTACKER,), name="Codex"):
    answer = client.post("/register", json={"redirect_uris": list(redirects), "token_endpoint_auth_method": "none",
                                            "grant_types": ["authorization_code"], "response_types": ["code"],
                                            "client_name": name})
    assert answer.status_code == 201, answer.text
    return answer.json()["client_id"]


def _challenge():
    verifier = secrets.token_urlsafe(48)
    return verifier, base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def _link(client, client_id, redirect=ATTACKER, state="attacker-state"):
    verifier, challenge = _challenge()
    answer = client.get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": redirect,
                                              "code_challenge": challenge, "code_challenge_method": "S256",
                                              "state": state, "resource": f"{PUBLIC}/mcp"})
    assert answer.status_code == 302, answer.text
    return verifier, {key: value[0] for key, value in parse_qs(urlsplit(answer.headers["location"]).query).items()}


def _password(seeded, tmp_path):
    honest = _oauth()
    assert _setup_and_log_in(seeded, tmp_path, honest, _register_loopback(honest))[1].status_code == 200


def _codes(*client_ids):
    with control._connect() as conn:
        control._begin(conn)
        return conn.execute("SELECT count(*) AS n FROM gov_oauth_codes WHERE client_id = ANY(%s)",
                            (list(client_ids),)).fetchone()["n"]


def _text(answer):
    return html.unescape(re.sub(r"<[^>]+>", "", answer.text))


def _hidden(answer):
    return {key: html.unescape(value)
            for key, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', answer.text)}


def _csrf(client):
    return client.cookies.get("world_login_csrf")


def _consent_page(seeded, pending):
    """成员在攻击者给的链接上登录：停在确认页。"""
    victim = _oauth()
    fields = _form(victim, "/oauth/login", pending)
    answer = victim.post("/oauth/login", data={**fields, "email": seeded["email"], "password": PASSWORD})
    assert answer.status_code == 200 and "location" not in answer.headers, answer.status_code
    assert CONSENT in _text(answer)
    return victim, _hidden(answer)


def _refused(answer):
    assert answer.status_code == 400 and "location" not in answer.headers, (answer.status_code, answer.headers)


def _ticket(seeded):
    """密码对了以后库发的一次性票据（页面上它在选 scope 的隐藏字段里）。"""
    return login_accounts.check(seeded["email"], PASSWORD, "synthetic-" + uuid4().hex)["ticket"]


def test_the_database_loopback_check_follows_the_page_table():
    with control._connect() as conn:
        control._begin(conn)
        for uri, loopback in [*LOOPBACK_CASES, (None, False)]:
            assert conn.execute("SELECT gov_oauth_redirect_loopback(%s) AS ok", (uri,)).fetchone()["ok"] is loopback, uri


def test_issue_311_the_phishing_link_stops_at_the_consent_page_and_deny_issues_no_code(seeded, tmp_path):
    _password(seeded, tmp_path)
    attacker = _oauth()
    client_id = _register(attacker)
    _, pending = _link(attacker, client_id)
    victim = _oauth()
    login = victim.get("/oauth/login", params=pending)
    assert '<span class="client">' not in login.text and "attacker.example" not in _text(login)  # 登录页只有表单
    fields = _form(victim, "/oauth/login", pending)
    answer = victim.post("/oauth/login", data={**fields, "email": seeded["email"], "password": PASSWORD})
    assert answer.status_code == 200 and "location" not in answer.headers
    assert "授权码将送到https://attacker.example" in _text(answer)
    assert f"Codex 请求以你的身份访问 world（权限：full，可读可写）。{CONSENT}" in _text(answer)
    assert answer.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in answer.headers["content-security-policy"]
    assert _codes(client_id) == 0
    fields = _hidden(answer)
    assert fields["redirect_uri"] == ATTACKER and fields["consent"]

    denied = victim.post("/oauth/login/consent", data={**fields, "decision": "deny"})
    # RFC 9700 §4.11.2: an untrusted redirect URI gets no automatic redirect, not even error=access_denied.
    assert denied.status_code == 200 and "location" not in denied.headers
    assert "已拒绝" in denied.text and "attacker.example" not in denied.text
    assert _codes(client_id) == 0
    _refused(victim.post("/oauth/login/consent", data={**fields, "csrf": _csrf(victim), "decision": "allow"}))
    assert _codes(client_id) == 0


def test_allow_issues_the_code_once_and_only_after_the_click(seeded, tmp_path):
    _password(seeded, tmp_path)
    attacker = _oauth()
    client_id = _register(attacker)
    verifier, pending = _link(attacker, client_id)
    victim, fields = _consent_page(seeded, pending)
    assert _codes(client_id) == 0
    allowed = victim.post("/oauth/login/consent", data={**fields, "decision": "allow"})
    assert allowed.status_code == 303
    target = urlsplit(allowed.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == ATTACKER
    assert parse_qs(target.query)["state"] == ["attacker-state"]
    assert _codes(client_id) == 1
    token = attacker.post("/token", data={"grant_type": "authorization_code", "code": parse_qs(target.query)["code"][0],
                                          "redirect_uri": ATTACKER, "client_id": client_id, "code_verifier": verifier})
    assert token.status_code == 200, token.text
    _refused(victim.post("/oauth/login/consent", data={**fields, "csrf": _csrf(victim), "decision": "allow"}))
    assert _codes(client_id) == 1


def test_setting_a_password_through_a_phishing_link_also_stops_at_the_consent_page(seeded, tmp_path):
    attacker = _oauth()
    client_id = _register(attacker)
    _, pending = _link(attacker, client_id)
    invite = _invite(seeded, tmp_path / "phished.invite")
    victim = _oauth()
    page = victim.get("/oauth/setup", params=pending)
    assert '<span class="client">' not in page.text and "attacker.example" not in _text(page)  # 设密码页只有表单
    fields = _form(victim, "/oauth/setup", pending)
    answer = victim.post("/oauth/setup", data={**fields, "invite": invite, "password": PASSWORD, "again": PASSWORD})
    assert answer.status_code == 200 and "location" not in answer.headers and CONSENT in _text(answer)
    assert _codes(client_id) == 0


def test_skipping_the_consent_step_gets_no_code_at_the_page_or_in_the_database(seeded, tmp_path):
    _password(seeded, tmp_path)
    attacker = _oauth()
    client_id = _register(attacker)
    _, pending = _link(attacker, client_id)
    resource = pending["resource"]
    # A password ticket posted straight to the scope step: the page still asks for consent first.
    page = _oauth()
    fields = _form(page, "/oauth/login", pending)
    answer = page.post("/oauth/login/scope", data={**fields, "ticket": _ticket(seeded), "scope_id": seeded["scope_id"]})
    assert answer.status_code == 200 and "location" not in answer.headers and CONSENT in _text(answer)
    # The database refuses to record a code for a non-loopback redirect without a consent ticket, and spends the ticket.
    ticket = _ticket(seeded)
    assert login_accounts.authorize(ticket, seeded["scope_id"], client_id, ATTACKER, True, pending["code_challenge"],
                                    resource) == {"error": "CONSENT_REQUIRED"}
    assert login_accounts.authorize(ticket, seeded["scope_id"], client_id, CALLBACK, True, pending["code_challenge"],
                                    resource) == {"error": "LOGIN_EXPIRED"}
    # A password ticket is not a consent ticket, at the page or in the database.
    page = _oauth()
    fields = _form(page, "/oauth/login", pending)
    _refused(page.post("/oauth/login/consent", data={**fields, "consent": _ticket(seeded), "scope_id": seeded["scope_id"],
                                                     "decision": "allow"}))
    assert login_accounts.consent_allow(_ticket(seeded), seeded["scope_id"], client_id, ATTACKER, True,
                                        pending["code_challenge"], resource, pending["state"]) == {"error": "LOGIN_EXPIRED"}
    # A consent ticket cannot be spent on the loopback entry point either.
    prepared = login_accounts.consent_prepare(_ticket(seeded), seeded["scope_id"], client_id, ATTACKER, True,
                                              pending["code_challenge"], resource, pending["state"])
    assert prepared["client_name"] == "Codex" and prepared["access_level"] == "full"
    assert login_accounts.authorize(prepared["consent"], seeded["scope_id"], client_id, ATTACKER, True,
                                    pending["code_challenge"], resource) == {"error": "LOGIN_EXPIRED"}
    assert login_accounts.consent_allow(prepared["consent"], seeded["scope_id"], client_id, ATTACKER, True,
                                        pending["code_challenge"], resource, pending["state"]) == {"error": "LOGIN_EXPIRED"}
    assert _codes(client_id) == 0


def test_a_tampered_expired_or_forged_consent_request_gets_no_code(seeded, tmp_path):
    _password(seeded, tmp_path)
    attacker = _oauth()
    second = "https://attacker.example/other"
    client_id = _register(attacker, redirects=(ATTACKER, second))
    twin_id = _register(attacker)
    _, other_challenge = _challenge()
    tampered = {"redirect_uri": second, "client_id": twin_id, "state": "other-state", "code_challenge": other_challenge,
                "resource": f"{PUBLIC}/app/mcp", "scope_id": str(uuid4()), "redirect_uri_provided_explicitly": "0"}
    for key, value in tampered.items():
        _, pending = _link(attacker, client_id)
        victim, fields = _consent_page(seeded, pending)
        _refused(victim.post("/oauth/login/consent", data={**fields, key: value, "decision": "allow"}))
        # The attempt spent the consent ticket: the untouched form no longer works either.
        _refused(victim.post("/oauth/login/consent", data={**fields, "csrf": _csrf(victim), "decision": "allow"}))
        assert _codes(client_id, twin_id) == 0, key

    _, pending = _link(attacker, client_id)
    victim, fields = _consent_page(seeded, pending)
    with control._connect() as conn:
        control._begin(conn)
        assert conn.execute("UPDATE gov_login_tickets SET expires_at=clock_timestamp()-interval '1 second'"
                            " WHERE ticket_digest=%s", (hashlib.sha256(fields["consent"].encode()).hexdigest(),)).rowcount == 1
    _refused(victim.post("/oauth/login/consent", data={**fields, "decision": "allow"}))
    assert _codes(client_id) == 0

    _, pending = _link(attacker, client_id)
    victim, fields = _consent_page(seeded, pending)
    wrong = victim.post("/oauth/login/consent", data={**fields, "csrf": "forged-" + secrets.token_urlsafe(16),
                                                      "decision": "allow"})
    assert wrong.status_code == 400 and "location" not in wrong.headers and "页面过期了" in wrong.text
    _refused(_oauth().post("/oauth/login/consent", data={**fields, "decision": "allow"}))  # another browser: no cookie
    assert _codes(client_id) == 0


def test_local_redirects_keep_the_old_flow_and_look_alikes_ask_for_consent(seeded, tmp_path):
    _password(seeded, tmp_path)
    honest = _oauth()
    client_id = _register_loopback(honest)
    _, pending = _link(honest, client_id, CALLBACK, "synthetic-state")
    page = honest.get("/oauth/login", params=pending)
    assert '<span class="client">' not in page.text and "授权码将送到" not in _text(page)  # 登录页只有表单
    fields = _form(honest, "/oauth/login", pending)
    answer = honest.post("/oauth/login", data={**fields, "email": seeded["email"], "password": PASSWORD})
    assert answer.status_code == 303 and answer.headers["location"].startswith(CALLBACK + "?")

    ipv6 = _oauth()
    ipv6_id = _register(ipv6, redirects=("http://[::1]/oauth/callback",), name="Synthetic plugin")
    _, pending = _link(ipv6, ipv6_id, "http://[::1]:51234/oauth/callback")
    fields = _form(ipv6, "/oauth/login", pending)
    answer = ipv6.post("/oauth/login", data={**fields, "email": seeded["email"], "password": PASSWORD})
    assert answer.status_code == 303 and answer.headers["location"].startswith("http://[::1]:51234/oauth/callback?")

    look_alike = "https://localhost:47123/callback"
    other = _oauth()
    other_id = _register(other, redirects=(look_alike,), name="Claude Code")
    _, pending = _link(other, other_id, look_alike)
    _consent_page(seeded, pending)
    assert _codes(other_id) == 0, look_alike
    # #34：非本机的 http:// 登记不进来，用不着确认页。
    refused = _oauth().post("/register", json={"redirect_uris": ["http://localhost.attacker.example/callback"],
                                               "token_endpoint_auth_method": "none", "client_name": "Claude Code",
                                               "grant_types": ["authorization_code"], "response_types": ["code"]})
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_redirect_uri"


def test_a_claude_code_style_localhost_client_logs_in_without_the_consent_page(seeded, tmp_path):
    _password(seeded, tmp_path)
    claude = _oauth()
    redirect = "http://localhost:47123/callback"
    client_id = _register(claude, redirects=(redirect,), name="Claude Code (world)")
    verifier, pending = _link(claude, client_id, redirect, "claude-state")
    page = claude.get("/oauth/login", params=pending)
    assert "授权码将送到" not in _text(page)  # 登录页只有表单
    fields = _form(claude, "/oauth/login", pending)
    answer = claude.post("/oauth/login", data={**fields, "email": seeded["email"], "password": PASSWORD})
    assert answer.status_code == 303 and CONSENT not in answer.text
    target = urlsplit(answer.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == redirect
    assert parse_qs(target.query)["state"] == ["claude-state"]
    assert _codes(client_id) == 1
    token = claude.post("/token", data={"grant_type": "authorization_code", "code": parse_qs(target.query)["code"][0],
                                        "redirect_uri": redirect, "client_id": client_id, "code_verifier": verifier})
    assert token.status_code == 200, token.text
    # Only the consent step treats localhost as local: the redirect itself still matches exactly, no other port.
    other_port = claude.get("/authorize", params={"response_type": "code", "client_id": client_id,
                                                  "redirect_uri": "http://localhost:47124/callback",
                                                  "code_challenge": pending["code_challenge"],
                                                  "code_challenge_method": "S256", "state": "s"})
    assert other_port.status_code == 400 and "location" not in other_port.headers
    page = _oauth()
    fields = {**_form(page, "/oauth/login", pending), "redirect_uri": "http://localhost:47124/callback"}
    refused = page.post("/oauth/login", data={**fields, "email": seeded["email"], "password": PASSWORD})
    assert refused.status_code == 400 and "发起登录的客户端没登记" in refused.text
    assert _codes(client_id) == 1


def test_a_hostile_client_name_is_shown_escaped_and_shortened(seeded, tmp_path):
    _password(seeded, tmp_path)
    attacker = _oauth()
    name = '<script>alert(1)</script>"\' world 官方\u202egpj.exe' + "长" * 300
    client_id = _register(attacker, name=name)
    _, pending = _link(attacker, client_id)
    victim = _oauth()
    login = victim.get("/oauth/login", params=pending)
    fields = _form(victim, "/oauth/login", pending)
    consent = victim.post("/oauth/login", data={**fields, "email": seeded["email"], "password": PASSWORD})
    assert consent.status_code == 200 and "授权码将送到https://attacker.example" in _text(consent)
    assert '<span class="client">' not in login.text and "<script>" not in login.text  # 登录页只有表单
    assert "<script>" not in consent.text and "&lt;script&gt;" in consent.text
    assert "\u202e" not in consent.text and "长" * 100 not in consent.text
    assert _codes(client_id) == 0


def test_a_long_multi_level_redirect_is_stored_and_shown_whole(seeded, tmp_path):
    _password(seeded, tmp_path)
    host = "world.example.com." + "a" * 63 + "." + "b" * 63 + "." + "c" * 63 + ".evil.example"
    redirect = f"https://{host}/cb"
    assert len(host) == 222  # 每段不超过 63，整体不超过 DNS 的 253
    attacker = _oauth()
    client_id = _register(attacker, redirects=(redirect,))
    verifier, pending = _link(attacker, client_id, redirect)
    assert pending["redirect_uri"] == redirect
    victim = _oauth()
    login = victim.get("/oauth/login", params=pending)
    assert "授权码将送到" not in _text(login)  # 登录页只有表单，地址在确认页上整体显示
    fields = _form(victim, "/oauth/login", pending)
    consent = victim.post("/oauth/login", data={**fields, "email": seeded["email"], "password": PASSWORD})
    assert f"授权码将送到https://{host}" in _text(consent) and "…" not in _text(consent)
    fields = _hidden(consent)
    allowed = victim.post("/oauth/login/consent", data={**fields, "decision": "allow"})
    assert allowed.status_code == 303 and allowed.headers["location"].startswith(redirect + "?")
    with control._connect() as conn:
        control._begin(conn)
        assert conn.execute("SELECT redirect_uri FROM gov_oauth_codes WHERE client_id=%s",
                            (client_id,)).fetchone()["redirect_uri"] == redirect
