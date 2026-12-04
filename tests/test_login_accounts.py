"""ADR-0017（#262）：邮箱加密码登录与 world 自己的 OAuth 授权服务，用真实的应用角色走完整流程。

控制面签绑邮箱的邀请码 → 注册客户端 → /authorize 转到登录页 → 凭码设密码 → 跳回带授权码 → /token 换出凭证 →
凭证就是本人的一枚 world 凭证、不替换别的；以及：授权码只能用一次、密码登录、选 scope、连续输错锁定与解锁、
停用账号、只读码、用过的设密码码领不了凭证、应用角色读不到账号表、审计里没有秘密。
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
import pytest

pytest.importorskip("mcp")
from starlette.applications import Starlette  # noqa: E402

from memory_service_runtime.governed import bootstrap, control, db  # noqa: E402
from memory_service_runtime.governed.oauth_routes import routes  # noqa: E402

pytestmark = [pytest.mark.db, pytest.mark.owner]

PUBLIC = "http://127.0.0.1:8050"
CALLBACK = "http://127.0.0.1:47123/callback"
PASSWORD = "synthetic correct horse battery"


@pytest.fixture
def seeded(monkeypatch):
    owner = os.environ["DATABASE_URL"]
    monkeypatch.setenv("MIGRATION_DATABASE_URL", owner)
    db._close_pool()
    label = uuid4().hex[:12]
    with psycopg.connect(owner, row_factory=dict_row) as conn:
        fixture = bootstrap.seed_scope(conn, f"runtime-acceptance-login-{label}", f"runtime-acceptance-login-company-{label}")
    with control._connect() as conn:  # 客户端注册全站共用一个限流桶（每分钟 10 次）：每个用例从空桶开始
        control._begin(conn)
        conn.execute("DELETE FROM runtime_credential_claim_limits WHERE requester_digest=%s",
                     (hashlib.sha256(b"oauth-register").hexdigest(),))
    monkeypatch.setenv("DATABASE_URL", os.environ["APP_DATABASE_URL"])
    yield {**fixture, "email": f"synthetic-{label}@example.test"}
    db._close_pool()


def _run(handler, **kwargs):
    with control._connect() as conn:
        return handler(conn, SimpleNamespace(actor="synthetic-operator", reason="Synthetic login test", **kwargs))


def _invite(seeded, path, actor="ceo", email=None, **kwargs):
    _run(control.issue_invite, scope_id=seeded["scope_id"], principal_id=seeded["actors"][actor]["principal_id"],
         label="Synthetic login", expires_in_days=30, invite_file=str(path), grace_minutes=5, read_only=False,
         issued_to=None, purpose=None, email=email or seeded["email"], **kwargs)
    return path.read_text().strip()


def _oauth():
    return TestClient(Starlette(routes=routes(PUBLIC)), base_url=PUBLIC, client=("synthetic-" + uuid4().hex, 1),
                      follow_redirects=False)


def _api():
    from memory_service_app.main import app
    return TestClient(app)


def _register(client, name="Synthetic Codex"):
    answer = client.post("/register", json={"redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none",
                                            "grant_types": ["authorization_code"], "response_types": ["code"],
                                            "client_name": name})
    assert answer.status_code == 201, answer.text
    return answer.json()["client_id"]


def _start(client, client_id, resource=None):
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    answer = client.get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": CALLBACK,
                                              "code_challenge": challenge, "code_challenge_method": "S256",
                                              "state": "synthetic-state", "resource": resource or f"{PUBLIC}/mcp"})
    assert answer.status_code == 302, answer.text
    login = answer.headers["location"]
    assert login.startswith(f"{PUBLIC}/oauth/login?")
    return verifier, parse_qs(urlsplit(login).query)


def _form(client, path, query=None):
    page = client.get(path, params=query or {})
    assert page.status_code == 200 and page.headers["x-frame-options"] == "DENY"
    hidden = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page.text))
    return {key: value.replace("&amp;", "&") for key, value in hidden.items()}


def _code(answer):
    assert answer.status_code == 303, answer.text
    target = urlsplit(answer.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == CALLBACK
    query = parse_qs(target.query)
    assert query["state"] == ["synthetic-state"]
    return query["code"][0]


def _token(client, client_id, code, verifier, resource=None):
    return client.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": CALLBACK,
                                       "client_id": client_id, "code_verifier": verifier,
                                       **({"resource": resource} if resource else {})})


def _setup_and_log_in(seeded, tmp_path, client, client_id):
    invite = _invite(seeded, tmp_path / "setup.invite")
    verifier, pending = _start(client, client_id)
    fields = _form(client, "/oauth/setup", {key: value[0] for key, value in pending.items()})
    answer = client.post("/oauth/setup", data={**fields, "invite": invite, "password": PASSWORD, "again": PASSWORD})
    return invite, _token(client, client_id, _code(answer), verifier)


def _log_in(client, client_id, email, password):
    verifier, pending = _start(client, client_id)
    fields = _form(client, "/oauth/login", {key: value[0] for key, value in pending.items()})
    answer = client.post("/oauth/login", data={**fields, "email": email, "password": password})
    return verifier, answer


def _events(seeded):
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        return conn.execute("SELECT event_type, detail FROM gov_protocol_control_events WHERE scope_id=%s"
                            " ORDER BY recorded_at", (seeded["scope_id"],)).fetchall()


def test_setup_then_token_gives_the_person_a_new_world_credential_beside_their_old_ones(seeded, tmp_path):
    client = _oauth()
    client_id = _register(client)
    invite, answer = _setup_and_log_in(seeded, tmp_path, client, client_id)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    # 登录签的凭证不过期（ADR-0028）：令牌答复不带 expires_in（RFC 6749 §5.1 允许省略）
    assert body["token_type"].lower() == "bearer" and "expires_in" not in body
    assert "refresh_token" not in body or body["refresh_token"] is None
    api = _api()
    who = api.get("/v1/whoami", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert who.status_code == 200
    assert who.json()["principal"]["principal_id"] == seeded["actors"]["ceo"]["principal_id"]
    assert who.json()["credential"]["access_level"] == "full" and who.json()["credential"]["expires_at"] is None
    # 不替换：本人原来的凭证照旧能用；设密码的码再领凭证是 410。
    assert api.get("/v1/whoami", headers={"Authorization": f"Bearer {seeded['actors']['ceo']['token']}"}).status_code == 200
    assert api.post("/v1/credentials/claim", json={"invite_code": invite}).status_code == 410
    listed = [row for row in _run(control.list_credentials, scope_id=seeded["scope_id"], principal_id=None)["credentials"]
              if row["label"] == "remote-mcp"]
    assert len(listed) == 1 and listed[0]["issued_to"] == "Synthetic Codex" and listed[0]["expires_at"] is None
    written = json.dumps(_events(seeded), default=str)
    assert {"login_account_set", "credential_login_issued"} <= {e["event_type"] for e in _events(seeded)}
    [issued] = [e["detail"] for e in _events(seeded) if e["event_type"] == "credential_login_issued"]
    assert "expires_at" in issued and issued["expires_at"] is None
    assert not any(secret in written for secret in (invite, body["access_token"], PASSWORD, seeded["email"]))


def test_the_application_resource_completes_setup_authorization_and_token_exchange(seeded, tmp_path):
    client = _oauth()
    client_id = _register(client)
    resource = f"{PUBLIC}/app/mcp"
    invite = _invite(seeded, tmp_path / "application.invite")
    verifier, pending = _start(client, client_id, resource=resource)
    assert pending["resource"] == [resource]
    fields = _form(client, "/oauth/setup", {key: value[0] for key, value in pending.items()})
    answer = client.post("/oauth/setup", data={**fields, "invite": invite, "password": PASSWORD, "again": PASSWORD})
    token = _token(client, client_id, _code(answer), verifier, resource=resource)
    assert token.status_code == 200, token.text
    who = _api().get("/v1/whoami", headers={"Authorization": f"Bearer {token.json()['access_token']}"})
    assert who.status_code == 200
    assert who.json()["scope"]["scope_id"] == seeded["scope_id"]
    assert who.json()["principal"]["principal_id"] == seeded["actors"]["ceo"]["principal_id"]


def _hidden_of(page):
    return {key: html.unescape(value) for key, value in
            re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page)}


def test_choosing_a_company_shows_its_name_not_the_internal_tenant(seeded, tmp_path):
    """A27：控制面给 scope 设了公司名，选公司页显示公司名、不露 tenant_id；没设的那家照旧显示 tenant_id。
    whoami 的 scope 带上 company_name，tenant_id、company_id 照旧；审计记下改前改后。"""
    client = _oauth()
    client_id = _register(client)
    _setup_and_log_in(seeded, tmp_path, client, client_id)
    label = uuid4().hex[:12]
    with psycopg.connect(os.environ["MIGRATION_DATABASE_URL"], row_factory=dict_row) as conn:
        other = bootstrap.seed_scope(conn, f"runtime-acceptance-login-{label}", f"runtime-acceptance-login-company-{label}")
    # 同一个邮箱再连上第二家公司：之后登录要先选公司。
    invite = _invite({**other, "email": seeded["email"]}, tmp_path / "other.invite")
    _, pending = _start(client, client_id)
    fields = _form(client, "/oauth/setup", {key: value[0] for key, value in pending.items()})
    assert client.post("/oauth/setup", data={**fields, "invite": invite, "password": PASSWORD,
                                             "again": PASSWORD}).status_code == 200

    name = "示例公司（ExampleCo）"
    assert _run(control.set_company_name, scope_id=seeded["scope_id"], company_name=name) == {
        "scope_id": seeded["scope_id"], "company_name": name, "previous": None}
    verifier, choose = _log_in(client, client_id, seeded["email"], PASSWORD)
    assert choose.status_code == 200 and "<h1>选公司</h1>" in choose.text
    names = re.findall(r'<span class="name">([^<]*)</span>', choose.text)
    assert sorted(html.unescape(item) for item in names) == sorted([name, other["tenant_id"]])
    assert seeded["tenant_id"] not in choose.text

    answer = client.post("/oauth/login/scope", data={**_hidden_of(choose.text), "scope_id": seeded["scope_id"]})
    token = _token(client, client_id, _code(answer), verifier).json()["access_token"]
    scope = _api().get("/v1/whoami", headers={"Authorization": f"Bearer {token}"}).json()["scope"]
    assert scope == {"scope_id": seeded["scope_id"], "tenant_id": seeded["tenant_id"],
                     "company_id": seeded["company_id"], "company_name": name}
    other_scope = _api().get("/v1/whoami", headers={"Authorization": f"Bearer {other['actors']['ceo']['token']}"})
    assert other_scope.json()["scope"]["company_name"] is None

    renamed = _run(control.set_company_name, scope_id=seeded["scope_id"], company_name="示例公司")
    assert renamed["previous"] == name
    named = [e["detail"] for e in _events(seeded) if e["event_type"] == "scope_company_name_set"]
    assert [(e["previous"], e["company_name"]) for e in named] == [(None, name), (name, "示例公司")]
    for bad in ("", "  ", " 示例公司", "x" * 201):
        with pytest.raises(control.ControlError) as refused:
            _run(control.set_company_name, scope_id=seeded["scope_id"], company_name=bad)
        assert refused.value.code == "INVALID_REQUEST"


def test_an_authorization_code_works_once_and_only_with_its_verifier(seeded, tmp_path):
    client = _oauth()
    client_id = _register(client)
    _setup_and_log_in(seeded, tmp_path, client, client_id)
    verifier, answer = _log_in(client, client_id, seeded["email"], PASSWORD)
    code = _code(answer)
    assert _token(client, client_id, code, "wrong-" + verifier).json()["error"] == "invalid_grant"
    assert _token(client, client_id, code, verifier).status_code == 200
    assert _token(client, client_id, code, verifier).json()["error"] == "invalid_grant"


def test_ten_wrong_passwords_lock_the_account_until_an_operator_unlocks_it(seeded, tmp_path):
    client = _oauth()
    client_id = _register(client)
    _setup_and_log_in(seeded, tmp_path, client, client_id)
    for attempt in range(10):
        # 每个来源每分钟 10 次：换来源，只测账号锁定。
        client = TestClient(client.app, base_url=PUBLIC, client=(f"synthetic-{attempt}-" + uuid4().hex, 1),
                            follow_redirects=False)
        _, answer = _log_in(client, client_id, seeded["email"], "synthetic wrong password " + str(attempt))
        assert answer.status_code == 400 and "邮箱或密码不对" in answer.text
    _, locked = _log_in(_oauth(), client_id, seeded["email"], PASSWORD)
    assert locked.status_code == 400 and "邮箱或密码不对" in locked.text
    _run(control.unlock_account, scope_id=seeded["scope_id"], email=seeded["email"])
    _, unlocked = _log_in(_oauth(), client_id, seeded["email"], PASSWORD)
    assert unlocked.status_code == 303


def test_unknown_email_and_wrong_password_look_the_same(seeded, tmp_path):
    client = _oauth()
    client_id = _register(client)
    _setup_and_log_in(seeded, tmp_path, client, client_id)
    _, unknown = _log_in(_oauth(), client_id, "nobody-" + seeded["email"], PASSWORD)
    _, wrong = _log_in(_oauth(), client_id, seeded["email"], "synthetic wrong password here")
    assert unknown.status_code == wrong.status_code == 400
    def page(answer):  # 去掉每次不同的部分：隐藏字段的值与设密码链接里的 PKCE 参数
        return re.sub(r'(value|href)="[^"]*"', "", answer.text)
    assert page(unknown) == page(wrong)


def test_a_disabled_account_cannot_log_in_and_a_read_only_invite_gives_a_read_credential(seeded, tmp_path):
    client = _oauth()
    client_id = _register(client)
    invite = _invite(seeded, tmp_path / "read.invite", actor="domain_dri", email="read-" + seeded["email"])
    with control._connect() as conn:  # 只读码：改这一张码的访问级别（控制面 --read-only 同一列）
        control._begin(conn, seeded["scope_id"])
        conn.execute("UPDATE gov_credential_invites SET access_level='read' WHERE invite_digest=%s",
                     (hashlib.sha256(invite.encode()).hexdigest(),))
    verifier, pending = _start(client, client_id)
    fields = _form(client, "/oauth/setup", {key: value[0] for key, value in pending.items()})
    answer = client.post("/oauth/setup", data={**fields, "invite": invite, "password": PASSWORD, "again": PASSWORD})
    token = _token(client, client_id, _code(answer), verifier).json()["access_token"]
    who = _api().get("/v1/whoami", headers={"Authorization": f"Bearer {token}"}).json()
    assert who["credential"]["access_level"] == "read"
    _run(control.disable_account, scope_id=seeded["scope_id"], email="read-" + seeded["email"])
    _, refused = _log_in(_oauth(), client_id, "read-" + seeded["email"], PASSWORD)
    assert refused.status_code == 400


def test_forms_need_the_csrf_cookie_and_short_passwords_are_refused(seeded, tmp_path):
    client = _oauth()
    fields = _form(client, "/oauth/setup")
    other = _oauth()
    assert other.post("/oauth/setup", data={**fields, "invite": "x", "password": PASSWORD, "again": PASSWORD}).status_code == 400
    short = client.post("/oauth/setup", data={**fields, "invite": "x", "password": "short", "again": "short"})
    assert short.status_code == 400 and "至少 8 个字符" in short.text
    fields = _form(client, "/oauth/setup")  # 每次答复都换一个防伪造令牌
    common = client.post("/oauth/setup", data={**fields, "invite": "x", "password": "password1", "again": "password1"})
    assert common.status_code == 400 and "太常见" in common.text


def test_the_application_role_cannot_read_accounts_codes_or_clients(seeded, tmp_path):
    client = _oauth()
    client_id = _register(client)
    _setup_and_log_in(seeded, tmp_path, client, client_id)
    with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
        for table in ("gov_login_accounts", "gov_login_account_principals", "gov_login_tickets", "gov_oauth_clients",
                      "gov_oauth_codes", "gov_login_secrets", "gov_login_feishu_links", "gov_login_feishu_states",
                      "gov_login_enrollments"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("INSERT INTO gov_oauth_clients(client_id, client_info) VALUES ('x', '{}')")


def test_metadata_points_to_this_server_and_foreign_resources_are_refused(seeded):
    client = _oauth()
    metadata = client.get("/.well-known/oauth-authorization-server").json()
    assert metadata["issuer"] == PUBLIC and metadata["token_endpoint"] == f"{PUBLIC}/token"  # 逐字，不带结尾斜杠
    assert metadata["code_challenge_methods_supported"] == ["S256"]
    client_id = _register(client)
    answer = client.get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": CALLBACK,
                                              "code_challenge": "A" * 43, "code_challenge_method": "S256",
                                              "state": "s", "resource": "https://elsewhere.example/mcp"})
    assert answer.status_code == 302 and "error=invalid_target" in answer.headers["location"]


def test_client_registration_is_rate_limited(seeded):
    client = _oauth()
    answers = [client.post("/register", json={"redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none",
                                              "grant_types": ["authorization_code"]}) for _ in range(11)]
    assert [answer.status_code for answer in answers] == [201] * 10 + [400]
