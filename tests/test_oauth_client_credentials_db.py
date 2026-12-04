"""每台设备一个长期 OAuth client：回环端口放宽、新签发吊销同一 client 的旧凭证、令牌自助吊销，用真实的应用角色走完。

- 登记无端口的 http://127.0.0.1/oauth/callback，授权请求带任意端口；令牌交换的 redirect_uri 必须是授权时实际用的那个；
- 登录页落授权码时数据库再核一次跳转地址，规则与 HTTP 层同一张表；
- CIMD 客户端（#42）另外放宽 localhost 的端口，库的三参复核按 CIMD 那张表核；DCR 客户端照旧；
- 同一人经同一 client 再登录，旧凭证当场吊销（行保留）；别的 client、别的人、控制面签的凭证不动；并发两次交换只留一枚；
- /revoke 只吊销呈交的这一枚，且必须是这个 client 领的；未知、已吊销、别人的令牌都答 200 而什么也不做。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
import pytest

pytest.importorskip("mcp")
from memory_service_runtime.governed import control, login_accounts  # noqa: E402
from tests.test_login_accounts import (PASSWORD, PUBLIC, _api, _events, _form, _invite, _oauth, _run,  # noqa: E402,F401
                                       seeded)
from tests.test_oauth_loopback_revocation import (CASES, CIMD_CASES, CIMD_RAW_CASES, PORTLESS, RAW_CASES,  # noqa: E402
                                                  normalized, raw_rule)

pytestmark = [pytest.mark.db, pytest.mark.owner]


def _register(client, redirect=PORTLESS, name="world-local-capture/synthetic-device"):
    answer = client.post("/register", json={"redirect_uris": [redirect], "token_endpoint_auth_method": "none",
                                            "grant_types": ["authorization_code"], "response_types": ["code"],
                                            "client_name": name})
    assert answer.status_code == 201, answer.text
    assert answer.json()["redirect_uris"] == [redirect]
    return answer.json()["client_id"]


def _authorize(client, client_id, redirect):
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    answer = client.get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": redirect,
                                              "code_challenge": challenge, "code_challenge_method": "S256",
                                              "state": "synthetic-state", "resource": f"{PUBLIC}/mcp"})
    return verifier, answer


def _start(client, client_id, redirect):
    verifier, answer = _authorize(client, client_id, redirect)
    assert answer.status_code == 302, answer.text
    return verifier, {key: value[0] for key, value in parse_qs(urlsplit(answer.headers["location"]).query).items()}


def _code(answer, redirect):
    assert answer.status_code == 303, answer.text
    target = urlsplit(answer.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == redirect
    return parse_qs(target.query)["code"][0]


def _token(client, client_id, code, verifier, redirect):
    return client.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
                                       "client_id": client_id, "code_verifier": verifier})


def _setup(seeded, tmp_path, client, client_id, redirect, actor="ceo", email=None):
    invite = _invite(seeded, tmp_path / f"{actor}-{uuid4().hex}.invite", actor=actor, email=email)
    verifier, pending = _start(client, client_id, redirect)
    fields = _form(client, "/oauth/setup", pending)
    answer = client.post("/oauth/setup", data={**fields, "invite": invite, "password": PASSWORD, "again": PASSWORD})
    return verifier, answer


def _login_code(client, client_id, redirect, email):
    verifier, pending = _start(client, client_id, redirect)
    fields = _form(client, "/oauth/login", pending)
    answer = client.post("/oauth/login", data={**fields, "email": email, "password": PASSWORD})
    return verifier, _code(answer, redirect)


def _login(client, client_id, redirect, email):
    verifier, code = _login_code(client, client_id, redirect, email)
    answer = _token(client, client_id, code, verifier, redirect)
    assert answer.status_code == 200, answer.text
    return answer.json()["access_token"]


def _whoami(token):
    return _api().get("/v1/whoami", headers={"Authorization": f"Bearer {token}"}).status_code


def _credential(seeded, token):
    digest = hashlib.sha256(token.encode()).hexdigest()
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        return conn.execute("SELECT credential_id::text, principal_id::text, revoked_at, expires_at FROM gov_credentials"
                            " WHERE credential_digest=%s", (digest,)).fetchone()


def _epoch(seeded):
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        return conn.execute("SELECT auth_epoch FROM gov_scopes WHERE scope_id=%s", (seeded["scope_id"],)).fetchone()["auth_epoch"]


def test_a_portless_loopback_client_logs_in_on_any_port_and_the_token_needs_the_port_it_used(seeded, tmp_path):
    client = _oauth()
    client_id = _register(client)
    used = "http://127.0.0.1:51234/oauth/callback"
    verifier, answer = _setup(seeded, tmp_path, client, client_id, used)
    code = _code(answer, used)
    other_port = _token(client, client_id, code, verifier, "http://127.0.0.1:51235/oauth/callback")
    assert other_port.status_code == 400 and "redirect_uri" in other_port.json()["error_description"]
    assert _token(client, client_id, code, verifier, PORTLESS).status_code == 400
    issued = _token(client, client_id, code, verifier, used)
    assert issued.status_code == 200, issued.text
    assert _whoami(issued.json()["access_token"]) == 200
    for refused in ("http://127.0.0.1:51234/oauth/callback/", "http://127.0.0.1:51234/other",
                    "https://127.0.0.1:51234/oauth/callback", "http://localhost:51234/oauth/callback",
                    "http://[::1]:51234/oauth/callback", "http://world.example:51234/oauth/callback"):
        _, answer = _authorize(client, client_id, refused)
        # Not a registered redirect: the library answers here and never redirects to it.
        assert answer.status_code == 400 and "location" not in answer.headers, refused


def test_the_login_page_rechecks_a_changed_redirect_with_the_same_loopback_rule(seeded, tmp_path):
    client = _oauth()
    client_id = _register(client)
    invite = _invite(seeded, tmp_path / "setup.invite")
    _, pending = _start(client, client_id, "http://127.0.0.1:51234/oauth/callback")
    fields = _form(client, "/oauth/setup", pending)
    forged = {**fields, "redirect_uri": "http://127.0.0.1:51234/elsewhere"}
    refused = client.post("/oauth/setup", data={**forged, "invite": invite, "password": PASSWORD, "again": PASSWORD})
    assert refused.status_code == 400 and "发起登录的客户端没登记" in refused.text
    _, pending = _start(client, client_id, "http://127.0.0.1:51234/oauth/callback")
    fields = _form(client, "/oauth/login", pending)
    moved = {**fields, "redirect_uri": "http://127.0.0.1:60000/oauth/callback"}
    answer = client.post("/oauth/login", data={**moved, "email": seeded["email"], "password": PASSWORD})
    assert _code(answer, "http://127.0.0.1:60000/oauth/callback")
    # Raw hidden-field values that AnyUrl would refuse or rewrite reach the database as typed.
    for forged, accepted in (("http://127.0.0.1:0/oauth/callback", False), ("http://127.0.0.1:005/oauth/callback", False),
                             ("http://127.0.0.1:99999/oauth/callback", False), ("http://127.0.0.1:65536/oauth/callback", False),
                             ("http://127.0.0.1:65535/oauth/callback", True)):
        page = _oauth()
        _, pending = _start(page, client_id, "http://127.0.0.1:51234/oauth/callback")
        fields = {**_form(page, "/oauth/login", pending), "redirect_uri": forged}
        answer = page.post("/oauth/login", data={**fields, "email": seeded["email"], "password": PASSWORD})
        if accepted:
            assert _code(answer, forged)
        else:
            assert answer.status_code == 400 and "发起登录的客户端没登记" in answer.text, forged


def test_the_database_redirect_check_follows_the_same_table():
    def ok(registered, requested):
        return conn.execute("SELECT gov_oauth_redirect_ok(%s, %s) AS ok", (registered, requested)).fetchone()["ok"]

    with control._connect() as conn:
        control._begin(conn)
        for registered, requested, accepted in CASES:
            assert ok(Jsonb([normalized(registered)]), normalized(requested)) is accepted, (registered, requested)
        # The strings the login page hands over are raw (hidden fields, hand-built links), not AnyUrl-normalised.
        for registered, requested, accepted in RAW_CASES:
            assert ok(Jsonb([registered]), requested) is raw_rule(registered, requested) is accepted, (registered, requested)
        # No redirect_uris registered: a definite false, never NULL.
        for registered in (None, Jsonb(None), Jsonb({}), Jsonb([]), Jsonb("http://127.0.0.1/oauth/callback")):
            assert ok(registered, PORTLESS) is False, registered
        assert ok(Jsonb([PORTLESS]), None) is False


def test_the_database_relaxes_the_localhost_port_only_for_cimd_clients():
    """#42：三参版本对 CIMD 客户端（p_localhost=true）按 CIMD 表放宽 localhost 的端口；不是 true 时就是两参版本，DCR 照旧。"""
    def ok(registered, requested, localhost):
        return conn.execute("SELECT gov_oauth_redirect_ok(%s, %s, %s) AS ok",
                            (registered, requested, localhost)).fetchone()["ok"]

    with control._connect() as conn:
        control._begin(conn)
        for registered, requested, accepted in CIMD_CASES:
            assert ok(Jsonb([normalized(registered)]), normalized(requested), True) is accepted, (registered, requested)
        for registered, requested, accepted in CIMD_RAW_CASES:
            assert ok(Jsonb([registered]), requested, True) is accepted, (registered, requested)
        for registered, requested, _ in [*RAW_CASES, *CIMD_RAW_CASES]:
            for localhost in (False, None):
                assert ok(Jsonb([registered]), requested, localhost) is raw_rule(registered, requested), (registered, requested)
        for registered in (None, Jsonb(None), Jsonb({}), Jsonb([]), Jsonb("http://localhost/callback")):
            assert ok(registered, "http://localhost:54321/callback", True) is False, registered
        assert ok(Jsonb(["http://localhost/callback"]), None, True) is False


def test_a_client_registered_without_redirect_uris_cannot_send_a_code_anywhere(seeded, tmp_path):
    honest = _oauth()
    honest_id = _register(honest)
    redirect = "http://127.0.0.1:51234/oauth/callback"
    _, answer = _setup(seeded, tmp_path, honest, honest_id, redirect)
    _code(answer, redirect)
    attacker = _oauth()
    registered = attacker.post("/register", json={"redirect_uris": None, "token_endpoint_auth_method": "none",
                                                  "grant_types": ["authorization_code"], "response_types": ["code"],
                                                  "client_name": "Synthetic attacker"})
    assert registered.status_code == 201, registered.text
    attacker_id = registered.json()["client_id"]
    assert not registered.json().get("redirect_uris")
    stolen = "https://evil.example/steal"
    _, refused = _authorize(attacker, attacker_id, stolen)
    assert refused.status_code == 400 and "location" not in refused.headers
    # The attacker hands the victim a login link of its own making; the login page's database check must refuse it.
    challenge = base64.urlsafe_b64encode(hashlib.sha256(b"attacker-verifier-" * 3).digest()).decode().rstrip("=")
    pending = {"client_id": attacker_id, "redirect_uri": stolen, "redirect_uri_provided_explicitly": "1",
               "code_challenge": challenge, "state": "s", "resource": f"{PUBLIC}/mcp"}
    for redirect_uri in (stolen, "http://127.0.0.1:51234/oauth/callback"):
        victim = _oauth()
        fields = _form(victim, "/oauth/login", {**pending, "redirect_uri": redirect_uri})
        answer = victim.post("/oauth/login", data={**fields, "email": seeded["email"], "password": PASSWORD})
        assert answer.status_code == 400 and "location" not in answer.headers, redirect_uri
        assert "发起登录的客户端没登记" in answer.text
    with control._connect() as conn:
        control._begin(conn)
        assert conn.execute("SELECT count(*) AS n FROM gov_oauth_codes WHERE client_id=%s", (attacker_id,)).fetchone()["n"] == 0


def test_a_new_login_through_the_same_client_revokes_only_that_persons_earlier_credential(seeded, tmp_path):
    device = _oauth()
    device_id = _register(device)
    redirect = "http://127.0.0.1:51234/oauth/callback"
    verifier, answer = _setup(seeded, tmp_path, device, device_id, redirect)
    first = _token(device, device_id, _code(answer, redirect), verifier, redirect).json()["access_token"]
    other = _oauth()
    other_id = _register(other, "http://127.0.0.1:47123/callback", name="Synthetic Codex")
    codex = _login(other, other_id, "http://127.0.0.1:47123/callback", seeded["email"])
    # Another person on the same device client.
    colleague_email = "colleague-" + seeded["email"]
    verifier, answer = _setup(seeded, tmp_path, device, device_id, redirect, actor="domain_dri", email=colleague_email)
    colleague = _token(device, device_id, _code(answer, redirect), verifier, redirect).json()["access_token"]
    before = _epoch(seeded)

    second = _login(device, device_id, "http://127.0.0.1:60000/oauth/callback", seeded["email"])

    assert _whoami(first) == 401
    assert [_whoami(token) for token in (second, codex, colleague, seeded["actors"]["ceo"]["token"])] == [200] * 4
    replaced = _credential(seeded, first)
    assert replaced["revoked_at"] is not None  # the row stays, only revoked_at is set
    assert _epoch(seeded) == before + 1
    issued = [event["detail"] for event in _events(seeded) if event["event_type"] == "credential_login_issued"]
    assert issued[-1]["credential_id"] == _credential(seeded, second)["credential_id"]
    assert issued[-1]["replaced_credential_ids"] == [replaced["credential_id"]]
    assert issued[-1]["auth_epoch"] == before + 1
    assert [detail.get("replaced_credential_ids") for detail in issued[:-1]] == [[], [], []]
    listed = _run(control.list_credentials, scope_id=seeded["scope_id"], principal_id=None)["credentials"]
    assert sum(row["label"] == "remote-mcp" for row in listed) == 4
    written = json.dumps(_events(seeded), default=str)
    assert not any(token in written for token in (first, second, codex, colleague))


def test_two_concurrent_exchanges_through_one_client_leave_exactly_one_valid_credential(seeded, tmp_path):
    device = _oauth()
    device_id = _register(device)
    redirect = "http://127.0.0.1:51234/oauth/callback"
    verifier, answer = _setup(seeded, tmp_path, device, device_id, redirect)
    assert _token(device, device_id, _code(answer, redirect), verifier, redirect).status_code == 200
    codes = [_login_code(device, device_id, redirect, seeded["email"])[1] for _ in range(2)]
    results = [None, None]

    def exchange(index):
        results[index] = login_accounts.exchange(codes[index], device_id, "world-local-capture/synthetic-device")

    with control._connect() as holder:
        control._begin(holder, seeded["scope_id"])
        holder.execute("SELECT 1 FROM gov_scopes WHERE scope_id=%s FOR UPDATE", (seeded["scope_id"],))
        threads = [threading.Thread(target=exchange, args=(index,)) for index in range(2)]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 10
        with psycopg.connect(os.environ["MIGRATION_DATABASE_URL"], autocommit=True) as watcher:
            while watcher.execute(
                    "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a USING (pid)"
                    " WHERE NOT l.granted AND a.datname=current_database()").fetchone()[0] < 2:
                assert time.monotonic() < deadline, "both exchanges should wait on the scope lock"
                time.sleep(0.02)
    for thread in threads:
        thread.join(timeout=30)
    tokens = [result["token"] for result in results]
    assert sorted(_whoami(token) for token in tokens) == [200, 401]
    alive, dead = sorted(tokens, key=_whoami)
    issued = {event["detail"]["credential_id"]: event["detail"] for event in _events(seeded)
              if event["event_type"] == "credential_login_issued"}
    assert _credential(seeded, dead)["credential_id"] in issued[_credential(seeded, alive)["credential_id"]]["replaced_credential_ids"]
    remaining = [row for row in _run(control.list_credentials, scope_id=seeded["scope_id"], principal_id=None)["credentials"]
                 if row["label"] == "remote-mcp" and row["revoked_at"] is None]
    assert [row["credential_id"] for row in remaining] == [_credential(seeded, alive)["credential_id"]]


def test_a_holder_revokes_only_the_token_it_presents_and_only_through_its_own_client(seeded, tmp_path):
    device = _oauth()
    device_id = _register(device)
    redirect = "http://127.0.0.1:51234/oauth/callback"
    verifier, answer = _setup(seeded, tmp_path, device, device_id, redirect)
    mine = _token(device, device_id, _code(answer, redirect), verifier, redirect).json()["access_token"]
    other = _oauth()
    other_id = _register(other, "http://127.0.0.1:47123/callback", name="Synthetic Codex")
    codex = _login(other, other_id, "http://127.0.0.1:47123/callback", seeded["email"])
    control_plane = seeded["actors"]["ceo"]["token"]
    colleague = seeded["actors"]["domain_dri"]["token"]
    before = _epoch(seeded)

    def revoke(token, client_id=device_id):
        answer = device.post("/revoke", data={"token": token, "client_id": client_id})
        assert answer.status_code == 200 and answer.content == b""
        return answer

    for token in (codex, control_plane, colleague, "synthetic-unknown-" + secrets.token_urlsafe(24)):
        revoke(token)
    assert [_whoami(token) for token in (mine, codex, control_plane, colleague)] == [200] * 4
    assert _epoch(seeded) == before
    assert not [event for event in _events(seeded) if event["event_type"] == "credential_revoked"]

    revoke(mine, client_id=other_id)  # the right token through another client changes nothing
    assert _whoami(mine) == 200
    revoke(mine)
    assert _whoami(mine) == 401
    assert [_whoami(token) for token in (codex, control_plane, colleague)] == [200] * 3
    row = _credential(seeded, mine)
    assert row["revoked_at"] is not None
    assert _epoch(seeded) == before + 1
    [event] = [event["detail"] for event in _events(seeded) if event["event_type"] == "credential_revoked"]
    assert event["credential_id"] == row["credential_id"] and event["principal_id"] == row["principal_id"]
    assert event["auth_epoch"] == before + 1 and event["client_id"] == device_id and event["reason"]
    revoke(mine)  # already revoked: still 200, nothing more recorded
    assert len([event for event in _events(seeded) if event["event_type"] == "credential_revoked"]) == 1
    assert device.post("/revoke", data={"token": mine, "client_id": "nobody"}).status_code == 401
    written = json.dumps(_events(seeded), default=str)
    assert mine not in written and codex not in written


def test_the_login_service_sets_revoked_at_once_and_cannot_touch_a_revoked_credential(seeded):
    revoked = _credential(seeded, seeded["actors"]["ceo"]["token"])
    live = _credential(seeded, seeded["actors"]["domain_dri"]["token"])
    _run(control.revoke_credential, scope_id=seeded["scope_id"], credential_id=revoked["credential_id"])
    at = _credential(seeded, seeded["actors"]["ceo"]["token"])["revoked_at"]
    with psycopg.connect(os.environ["MIGRATION_DATABASE_URL"]) as conn:
        for name, value in (("app.login_service", "on"), ("app.runtime_write_capability", "world-runtime-a1"),
                            ("app.governed_scope_id", seeded["scope_id"])):
            conn.execute("SELECT set_config(%s, %s, true)", (name, value))
        update = "UPDATE gov_credentials SET revoked_at={} WHERE credential_id=%s"
        assert conn.execute(update.format("clock_timestamp()"), (revoked["credential_id"],)).rowcount == 0
        assert conn.execute(update.format("NULL"), (revoked["credential_id"],)).rowcount == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute(update.format("NULL"), (live["credential_id"],))
        assert conn.execute(update.format("clock_timestamp()"), (live["credential_id"],)).rowcount == 1
        conn.rollback()
    assert _credential(seeded, seeded["actors"]["ceo"]["token"])["revoked_at"] == at
    assert _credential(seeded, seeded["actors"]["domain_dri"]["token"])["revoked_at"] is None


def test_the_application_role_cannot_use_the_revocation_entry_point_for_other_credentials(seeded):
    digest = hashlib.sha256(seeded["actors"]["ceo"]["token"].encode()).hexdigest()
    with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
        result = conn.execute("SELECT gov_oauth_revoke(%s, %s)", (digest, "any-client")).fetchone()[0]
        assert result == {"revoked": False}
    assert _whoami(seeded["actors"]["ceo"]["token"]) == 200
