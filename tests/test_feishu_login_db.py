"""ADR-0023（迁移 0065）：用飞书登录，用真实的应用角色走完整流程，飞书是假服务。

先守住放开密码列的前提：没有密码的账号用任意密码都登不进去，也改不了密码。然后：控制面建账号连上人 → 登录页点
「用飞书登录」→ 回调 → 按企业邮箱第一次绑上 → 跳回带授权码 → 换出本人凭证；绑上以后只认飞书身份；邮箱对不上、
不是 @example.com、别家企业、账号停用、没有能进的公司、飞书不可用；state 被换、重放、过期、cookie 不带；两个
Agent 同时登录；控制面手工绑与解绑；start 限流；应用角色读不到两张新表；审计与库里没有飞书令牌和邮箱。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import psycopg
from psycopg.rows import dict_row
import pytest

pytest.importorskip("mcp")
from starlette.applications import Starlette  # noqa: E402

from memory_service_runtime.governed import bootstrap, control, db, feishu_login, login_accounts  # noqa: E402
from memory_service_runtime.governed.oauth_routes import routes  # noqa: E402

pytestmark = [pytest.mark.db, pytest.mark.owner]

PUBLIC = "http://127.0.0.1:8050"
CALLBACK = "http://127.0.0.1:47123/callback"
TENANT = "synthetic-feishu-tenant"
FEISHU_TOKEN = "synthetic-feishu-user-token-" + uuid4().hex


class Feishu:
    """两个接口：授权码换令牌、取用户信息。codes 把授权码映射到这次要答的用户；None 表示超时。"""

    def __init__(self):
        self.codes: dict[str, dict | None] = {}

    def code_for(self, union_id, email=None, tenant=TENANT):
        code = "synthetic-code-" + uuid4().hex
        self.codes[code] = {"tenant_key": tenant, "union_id": union_id, "open_id": "ou_" + uuid4().hex,
                            "email": "", **({"enterprise_email": email} if email else {})}
        return code

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url == feishu_login.TOKEN_URL:
            code = json.loads(request.read())["code"]
            assert code in self.codes, "Feishu was asked about a code no test handed out"
            if self.codes[code] is None:
                raise httpx.ReadTimeout("synthetic Feishu timeout", request=request)
            return httpx.Response(200, json={"code": 0, "access_token": f"{FEISHU_TOKEN}:{code}", "expires_in": 7200})
        if request.url == feishu_login.USER_INFO_URL:
            code = request.headers["authorization"].removeprefix(f"Bearer {FEISHU_TOKEN}:")
            return httpx.Response(200, json={"code": 0, "data": self.codes.pop(code)})
        raise AssertionError("only the two Feishu login endpoints are allowed")


@pytest.fixture
def seeded(monkeypatch):
    owner = os.environ["DATABASE_URL"]
    monkeypatch.setenv("MIGRATION_DATABASE_URL", owner)
    db._close_pool()
    label = uuid4().hex[:12]
    with psycopg.connect(owner, row_factory=dict_row) as conn:
        fixture = bootstrap.seed_scope(conn, f"runtime-acceptance-feishu-{label}", f"runtime-acceptance-feishu-company-{label}")
    with control._connect() as conn:
        control._begin(conn)
        conn.execute("DELETE FROM runtime_credential_claim_limits WHERE requester_digest=%s",
                     (hashlib.sha256(b"oauth-register").hexdigest(),))
    monkeypatch.setenv("DATABASE_URL", os.environ["APP_DATABASE_URL"])
    feishu = Feishu()
    monkeypatch.setattr(feishu_login, "HTTP", lambda **kwargs: httpx.Client(
        transport=httpx.MockTransport(feishu.handle), **kwargs))
    for key, value in {"APP_ID": "cli_synthetic_login", "APP_SECRET": "synthetic-app-secret-not-real",
                       "TENANT_KEY": TENANT}.items():
        monkeypatch.setenv(f"TKOS_FEISHU_{key}", value)
    monkeypatch.delenv("TKOS_FEISHU_APP_SECRET_FILE", raising=False)
    monkeypatch.setenv("TKOS_WORLD_PUBLIC_URL", PUBLIC)
    yield {**fixture, "label": label, "feishu": feishu, "email": f"synthetic-{label}@example.com",
           "union": "on_synthetic_" + label}
    db._close_pool()


def _run(handler, **kwargs):
    with control._connect() as conn:
        return handler(conn, SimpleNamespace(actor="synthetic-operator", reason="Synthetic Feishu login test", **kwargs))


def _add(seeded, actor="ceo", email=None, read_only=False):
    return _run(control.add_login_account, scope_id=seeded["scope_id"], principal_id=seeded["actors"][actor]["principal_id"],
                email=email or seeded["email"], read_only=read_only)


def _client():
    return TestClient(Starlette(routes=routes(PUBLIC)), base_url=PUBLIC, client=("synthetic-" + uuid4().hex, 1),
                      follow_redirects=False)


def _register(client):
    answer = client.post("/register", json={"redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none",
                                            "grant_types": ["authorization_code"], "response_types": ["code"],
                                            "client_name": "Synthetic Codex"})
    assert answer.status_code == 201, answer.text
    return answer.json()["client_id"]


def _authorize(client, client_id, agent_state="synthetic-agent-state"):
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    answer = client.get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": CALLBACK,
                                              "code_challenge": challenge, "code_challenge_method": "S256",
                                              "state": agent_state, "resource": f"{PUBLIC}/mcp"})
    assert answer.status_code == 302, answer.text
    return verifier, answer.headers["location"]


def _start(client, login_url):
    page = client.get(login_url.removeprefix(PUBLIC))
    assert page.status_code == 200 and "用飞书登录" in page.text
    start = re.search(r'href="(/oauth/feishu/start\?[^"]+)"', page.text).group(1).replace("&amp;", "&")
    answer = client.get(start)
    assert answer.status_code == 302, answer.text
    target = urlsplit(answer.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == feishu_login.AUTHORIZE_URL
    return parse_qs(target.query)["state"][0]


def _callback(client, state, code):
    return client.get("/oauth/feishu/callback", params={"code": code, "state": state})


def _code(answer, agent_state="synthetic-agent-state"):
    assert answer.status_code == 303, answer.text
    target = urlsplit(answer.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == CALLBACK
    query = parse_qs(target.query)
    assert query["state"] == [agent_state]
    return query["code"][0]


def _token(client, client_id, code, verifier):
    answer = client.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": CALLBACK,
                                         "client_id": client_id, "code_verifier": verifier})
    assert answer.status_code == 200, answer.text
    return answer.json()["access_token"]


def _whoami(token):
    from memory_service_app.main import app
    return TestClient(app).get("/v1/whoami", headers={"Authorization": f"Bearer {token}"})


def _feishu_login(seeded, client, client_id, union, email=None, tenant=TENANT):
    verifier, login_url = _authorize(client, client_id)
    state = _start(client, login_url)
    return verifier, _callback(client, state, seeded["feishu"].code_for(union, email, tenant))


def _owner(query, params=(), scope_id=None):
    with control._connect() as conn:
        control._begin(conn, scope_id)
        cursor = conn.execute(query, params)
        return cursor.fetchall() if cursor.description else None


def test_an_account_without_a_password_refuses_every_password_and_password_change(seeded):
    _add(seeded)
    assert _owner("SELECT password_salt, password_params, password_key_digest, password_set_at FROM gov_login_accounts"
                  " WHERE email=%s", (seeded["email"],)) == [
        {"password_salt": None, "password_params": None, "password_key_digest": None, "password_set_at": None}]
    host = "synthetic-" + uuid4().hex
    for password in ("synthetic correct horse battery", "", "x" * 300):
        assert login_accounts.check(seeded["email"], password, host + password[:3]) == {"error": "LOGIN_FAILED"}
    # 直接按库的入口给任意派生键，不经页面：同样答 LOGIN_FAILED，也不计错次。
    salted = login_accounts._call("gov_login_salt", seeded["email"])
    unknown = login_accounts._call("gov_login_salt", "nobody-" + seeded["email"])
    assert salted["params"] == unknown["params"] == "scrypt:17:8:1" and len(salted["salt"]) == 32
    for key in ("0" * 64, "f" * 64):
        assert login_accounts._call("gov_login_check", seeded["email"], key, login_accounts.requester(host + key[:1]),
                                    "a" * 64) == {"error": "LOGIN_FAILED"}
        assert login_accounts._call("gov_login_change_password", seeded["email"], key, "b" * 32, "scrypt:17:8:1",
                                    "c" * 64, login_accounts.requester(host + key[:2])) == {"error": "LOGIN_FAILED"}
    assert login_accounts.change_password(seeded["email"], "anything at all", "synthetic new password here",
                                          host + "change") == {"error": "LOGIN_FAILED"}
    assert _owner("SELECT password_key_digest, failed_attempts FROM gov_login_accounts WHERE email=%s",
                  (seeded["email"],)) == [{"password_key_digest": None, "failed_attempts": 0}]
    page = _client()
    fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page.get("/oauth/login").text))
    refused = page.post("/oauth/login", data={**fields, "email": seeded["email"], "password": "synthetic any password"})
    assert refused.status_code == 400 and "邮箱或密码不对" in refused.text


def test_a_half_set_password_is_refused_by_the_table(seeded):
    _add(seeded)
    with pytest.raises(psycopg.errors.CheckViolation):
        _owner("UPDATE gov_login_accounts SET password_key_digest=%s WHERE email=%s", ("d" * 64, seeded["email"]))


def test_first_feishu_login_binds_by_enterprise_email_and_gives_the_person_a_world_credential(seeded):
    _add(seeded)
    client = _client()
    client_id = _register(client)
    verifier, answer = _feishu_login(seeded, client, client_id, seeded["union"], seeded["email"].upper())
    token = _token(client, client_id, _code(answer), verifier)
    who = _whoami(token)
    assert who.status_code == 200
    assert who.json()["principal"]["principal_id"] == seeded["actors"]["ceo"]["principal_id"]
    assert who.json()["credential"]["access_level"] == "full"
    assert _owner("SELECT tenant_key, union_id, linked_via FROM gov_login_feishu_links l JOIN gov_login_accounts a"
                  " USING (account_id) WHERE a.email=%s", (seeded["email"],)) == [
        {"tenant_key": TENANT, "union_id": seeded["union"], "linked_via": "enterprise_email"}]
    events = _owner("SELECT event_type, detail FROM gov_protocol_control_events WHERE scope_id=%s ORDER BY recorded_at",
                    (seeded["scope_id"],))
    assert [e["event_type"] for e in events if e["event_type"].startswith("login_")] == [
        "login_account_added", "login_feishu_linked"]
    written = json.dumps(events, default=str) + json.dumps(_owner("SELECT * FROM gov_login_feishu_states"), default=str)
    assert FEISHU_TOKEN not in written and seeded["email"] not in written and token not in written


def test_once_bound_only_the_feishu_identity_counts_not_the_email(seeded):
    _add(seeded)
    client = _client()
    client_id = _register(client)
    _code(_feishu_login(seeded, client, client_id, seeded["union"], seeded["email"])[1])
    # 飞书邮箱后来变了或没给：照样凭 union_id 进来。
    _code(_feishu_login(seeded, client, client_id, seeded["union"], f"renamed-{seeded['label']}@example.com")[1])
    _code(_feishu_login(seeded, client, client_id, seeded["union"])[1])
    # 别的飞书身份拿着同一个企业邮箱：账号已绑，进不来。
    _, other = _feishu_login(seeded, client, client_id, "on_other_" + seeded["label"], seeded["email"])
    assert other.status_code == 403 and "还没连上 world" in other.text and "on_other_" + seeded["label"] in other.text


@pytest.mark.parametrize("case", ["no_email", "other_email", "not_company_domain"])
def test_an_unmatched_feishu_identity_is_told_to_ask_an_admin_and_keeps_the_agent_request(seeded, case):
    email = {"no_email": None, "other_email": f"someone-else-{seeded['label']}@example.com",
             "not_company_domain": f"synthetic-{seeded['label']}@example.test"}[case]
    _add(seeded, email=f"synthetic-{seeded['label']}@example.test" if case == "not_company_domain" else None)
    client = _client()
    client_id = _register(client)
    _, answer = _feishu_login(seeded, client, client_id, seeded["union"], email)
    assert answer.status_code == 403 and "还没连上 world" in answer.text and seeded["union"] in answer.text
    hidden = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', answer.text))
    assert hidden["client_id"] == client_id and hidden["state"] == "synthetic-agent-state"
    assert _owner("SELECT count(*) AS n FROM gov_login_feishu_links WHERE union_id=%s", (seeded["union"],)) == [{"n": 0}]


def test_another_company_feishu_account_is_refused(seeded):
    _add(seeded)
    client = _client()
    client_id = _register(client)
    _, answer = _feishu_login(seeded, client, client_id, seeded["union"], seeded["email"], tenant="another-tenant")
    assert answer.status_code == 400 and "不是本公司的" in answer.text
    assert _owner("SELECT count(*) AS n FROM gov_login_feishu_links WHERE union_id=%s", (seeded["union"],)) == [{"n": 0}]


def test_feishu_unavailable_says_so_and_spends_the_state(seeded):
    _add(seeded)
    client = _client()
    client_id = _register(client)
    _, login_url = _authorize(client, client_id)
    state = _start(client, login_url)
    code = "synthetic-timeout-" + uuid4().hex
    seeded["feishu"].codes[code] = None
    answer = _callback(client, state, code)
    assert answer.status_code == 400 and "飞书登录暂时不可用" in answer.text and "用飞书登录" in answer.text
    client.cookies.set(f"tkos_feishu_{hashlib.sha256(state.encode()).hexdigest()[:16]}", state, path="/oauth/feishu")
    again = _callback(client, state, seeded["feishu"].code_for(seeded["union"], seeded["email"]))
    assert again.status_code == 400 and "登录超时了" in again.text


def test_the_state_is_one_use_bound_to_its_cookie_and_expires(seeded):
    _add(seeded)
    client = _client()
    client_id = _register(client)
    _, login_url = _authorize(client, client_id)
    state = _start(client, login_url)
    cookie = f"tkos_feishu_{hashlib.sha256(state.encode()).hexdigest()[:16]}"
    stranger = _client()  # 没有这个 cookie 的浏览器
    assert _callback(stranger, state, seeded["feishu"].code_for(seeded["union"], seeded["email"])).status_code == 400
    swapped = _client()  # 换了 state：cookie 名对得上、值不对
    swapped.cookies.set(cookie, "synthetic-other-state", path="/oauth/feishu")
    assert _callback(swapped, state, seeded["feishu"].code_for(seeded["union"], seeded["email"])).status_code == 400
    _code(_callback(client, state, seeded["feishu"].code_for(seeded["union"], seeded["email"])))
    client.cookies.set(cookie, state, path="/oauth/feishu")  # 重放：带着 cookie 再来一次
    replay = _callback(client, state, seeded["feishu"].code_for(seeded["union"], seeded["email"]))
    assert replay.status_code == 400 and "登录超时了" in replay.text
    _, login_url = _authorize(client, client_id)
    late = _start(client, login_url)
    _owner("UPDATE gov_login_feishu_states SET expires_at=clock_timestamp()-interval '1 second' WHERE state_digest=%s",
           (hashlib.sha256(late.encode()).hexdigest(),))
    assert "登录超时了" in _callback(client, late, seeded["feishu"].code_for(seeded["union"], seeded["email"])).text


def test_two_agents_logging_in_at_once_each_get_their_own_request_back(seeded):
    _add(seeded)
    client = _client()
    client_id = _register(client)
    first_verifier, first_url = _authorize(client, client_id, "agent-one")
    second_verifier, second_url = _authorize(client, client_id, "agent-two")
    first, second = _start(client, first_url), _start(client, second_url)
    second_code = _code(_callback(client, second, seeded["feishu"].code_for(seeded["union"], seeded["email"])), "agent-two")
    first_code = _code(_callback(client, first, seeded["feishu"].code_for(seeded["union"], seeded["email"])), "agent-one")
    assert _whoami(_token(client, client_id, first_code, first_verifier)).status_code == 200
    assert _whoami(_token(client, client_id, second_code, second_verifier)).status_code == 200


def test_a_disabled_account_and_an_account_with_no_company_are_refused(seeded):
    _add(seeded)
    _add(seeded, actor="domain_dri", email=f"dri-{seeded['label']}@example.com")
    client = _client()
    client_id = _register(client)
    _code(_feishu_login(seeded, client, client_id, seeded["union"], seeded["email"])[1])
    _run(control.disable_account, scope_id=seeded["scope_id"], email=seeded["email"])
    _, disabled = _feishu_login(seeded, client, client_id, seeded["union"])
    assert disabled.status_code == 400 and "已停用" in disabled.text
    _owner("UPDATE gov_role_assignments SET valid_to=clock_timestamp() WHERE scope_id=%s AND principal_id=%s",
           (seeded["scope_id"], seeded["actors"]["domain_dri"]["principal_id"]), seeded["scope_id"])
    _, nowhere = _feishu_login(seeded, client, client_id, "on_dri_" + seeded["label"], f"dri-{seeded['label']}@example.com")
    assert nowhere.status_code == 403 and "没有能进的公司" in nowhere.text


def test_the_control_plane_links_and_unlinks_by_hand(seeded):
    email = f"handbound-{seeded['label']}@example.com"
    _add(seeded, email=email, read_only=True)
    client = _client()
    client_id = _register(client)
    _, unmatched = _feishu_login(seeded, client, client_id, seeded["union"], seeded["email"])
    assert unmatched.status_code == 403
    _run(control.link_feishu, scope_id=seeded["scope_id"], email=email, tenant_key=TENANT, union_id=seeded["union"])
    with pytest.raises(control.ControlError) as twice:
        _run(control.link_feishu, scope_id=seeded["scope_id"], email=email, tenant_key=TENANT, union_id="on_x")
    assert twice.value.code == "INVALID_STATE"
    verifier, answer = _feishu_login(seeded, client, client_id, seeded["union"], seeded["email"])
    who = _whoami(_token(client, client_id, _code(answer), verifier)).json()
    assert who["credential"]["access_level"] == "read"
    assert who["principal"]["principal_id"] == seeded["actors"]["ceo"]["principal_id"]
    _run(control.unlink_feishu, scope_id=seeded["scope_id"], email=email)
    _, after = _feishu_login(seeded, client, client_id, seeded["union"], seeded["email"])
    assert after.status_code == 403
    kinds = [row["event_type"] for row in _owner("SELECT event_type FROM gov_protocol_control_events WHERE scope_id=%s"
                                                 " ORDER BY recorded_at", (seeded["scope_id"],))]
    assert [kind for kind in kinds if kind.startswith("login_feishu")] == ["login_feishu_linked", "login_feishu_unlinked"]


def test_add_login_account_needs_an_active_human_and_does_not_relink(seeded):
    _add(seeded)
    with pytest.raises(control.ControlError) as again:
        _add(seeded)
    assert again.value.code == "INVALID_STATE"
    with pytest.raises(control.ControlError) as missing:
        _run(control.add_login_account, scope_id=seeded["scope_id"], principal_id=str(uuid4()),
             email=f"nobody-{seeded['label']}@example.com", read_only=False)
    assert missing.value.code == "PRINCIPAL_NOT_FOUND"


def _state_digest(answer):
    state = parse_qs(urlsplit(answer.headers["location"]).query)["state"][0]
    return hashlib.sha256(state.encode()).hexdigest()


def test_start_is_rate_limited_per_requester_and_clears_spent_states(seeded):
    client = _client()
    answers = [client.get("/oauth/feishu/start", params={"client_id": "synthetic"}) for _ in range(11)]
    assert [answer.status_code for answer in answers] == [302] * 10 + [400]
    assert "尝试太频繁" in answers[-1].text
    mine = [_state_digest(answer) for answer in answers[:10]]
    _owner("UPDATE gov_login_feishu_states SET expires_at=clock_timestamp()-interval '1 second'"
           " WHERE state_digest = ANY(%s)", (mine,))
    assert _client().get("/oauth/feishu/start").status_code == 302
    assert _owner("SELECT count(*) AS n FROM gov_login_feishu_states WHERE state_digest = ANY(%s)", (mine,)) == [{"n": 0}]


def test_a_forged_state_never_reaches_feishu_and_the_callback_is_rate_limited(seeded):
    client = _client()
    forged = "synthetic-forged-" + uuid4().hex
    client.cookies.set(f"tkos_feishu_{hashlib.sha256(forged.encode()).hexdigest()[:16]}", forged, path="/oauth/feishu")
    answers = [_callback(client, forged, "synthetic-unknown-code") for _ in range(11)]
    assert all(answer.status_code == 400 for answer in answers)
    assert "登录超时了" in answers[0].text and "尝试太频繁" in answers[-1].text


def test_the_application_role_cannot_read_or_write_the_feishu_tables(seeded):
    _add(seeded)
    client = _client()
    _code(_feishu_login(seeded, client, _register(client), seeded["union"], seeded["email"])[1])
    with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
        for table in ("gov_login_feishu_links", "gov_login_feishu_states"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("INSERT INTO gov_login_feishu_links(tenant_key,union_id,account_id,linked_via)"
                         " VALUES ('t','u',gen_random_uuid(),'control_plane')")
