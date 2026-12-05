"""ADR-0032（迁移 0073，#50）：用 Google、Microsoft 账号登录，用真实的应用角色走完整流程，提供方是假服务（本地 RSA
钥匙签 id_token）。

已连上的外部身份登录，和密码登录拿到一样的票据、一样往下走；没连过的身份就算邮箱和某个账号一样也进不去，只记一个
hold；带着 hold 用密码登录一次就连上；「第一次使用」用外部身份留申请、经结构核心开通登录，建出没有密码、连着这个身份
的账号；一个账号每家只连一个、一个身份只连一个账号；控制面手工连与解；state 一次性、绑提供方、会过期；hold 过期；
停用的账号；应用角色读不到三张新表；库与审计里没有令牌和邮箱。
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import psycopg
from psycopg.rows import dict_row
import pytest

pytest.importorskip("mcp")
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
import jwt  # noqa: E402
from starlette.applications import Starlette  # noqa: E402

from memory_service_runtime.governed import bootstrap, control, db, external_login, login_accounts  # noqa: E402
from memory_service_runtime.governed.errors import GovernedError  # noqa: E402
from memory_service_runtime.governed.oauth_routes import HOLD, routes  # noqa: E402
from tests import test_login_enroll_db as enroll_db  # noqa: E402
from tests.test_world_structure_db import _apply, _intent  # noqa: E402

pytestmark = [pytest.mark.db, pytest.mark.owner]
world = enroll_db.world  # 经结构核心开通登录用的随机 scope（同 test_login_enroll_db.py）

PUBLIC = "http://127.0.0.1:8050"
CALLBACK = "http://127.0.0.1:47123/callback"
CLIENT = "synthetic-client-id.apps.example.invalid"
PASSWORD = "synthetic correct horse battery"
GOOGLE = "https://accounts.google.com"
TID = "9188040d-6c67-4c5b-b112-36a304b66dad"
MICROSOFT = f"https://login.microsoftonline.com/{TID}/v2.0"
PROVIDER_TOKEN = "synthetic-provider-access-token-" + uuid4().hex


class Idp:
    """两家假提供方：发现文档、授权码换令牌、公钥集。codes 把授权码映射到这次要签的 id_token 声明。"""

    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.codes: dict[str, dict] = {}
        self.tokens: list[str] = []

    def meta(self, name):
        return {"authorization_endpoint": f"https://idp.example.invalid/{name}/authorize",
                "token_endpoint": f"https://idp.example.invalid/{name}/token",
                "jwks_uri": "https://idp.example.invalid/keys"}

    def code_for(self, provider, subject, nonce, email=None):
        now = int(time.time())
        claims = {"aud": CLIENT, "iat": now, "exp": now + 600, "nonce": nonce}
        if provider == "google":
            claims.update(iss=GOOGLE, azp=CLIENT, sub=subject, **({"email": email} if email else {}))
        else:
            claims.update(iss=MICROSOFT, tid=TID, oid=subject, sub="pairwise-" + uuid4().hex,
                          **({"preferred_username": email} if email else {}))
        code = "synthetic-code-" + uuid4().hex
        self.codes[code] = claims
        return code

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        for name, provider in external_login.PROVIDERS.items():
            if url == provider.discovery:
                return httpx.Response(200, json=self.meta(name))
            if url == self.meta(name)["token_endpoint"]:
                code = parse_qs(request.content.decode())["code"][0]
                token = jwt.encode(self.codes.pop(code), self.key, algorithm="RS256", headers={"kid": "synthetic-kid"})
                self.tokens.append(token)
                return httpx.Response(200, json={"access_token": PROVIDER_TOKEN, "id_token": token})
        if url == "https://idp.example.invalid/keys":
            return httpx.Response(200, json={"keys": [{**jwt.algorithms.RSAAlgorithm.to_jwk(
                self.key.public_key(), as_dict=True), "kid": "synthetic-kid", "use": "sig", "alg": "RS256"}]})
        raise AssertionError(f"only the fake providers' endpoints are allowed, not {url}")


@pytest.fixture
def idp(monkeypatch):
    fake = Idp()
    monkeypatch.setattr(external_login, "HTTP", lambda **kwargs: httpx.Client(transport=httpx.MockTransport(fake.handle),
                                                                             **kwargs))
    monkeypatch.setattr(external_login, "_CACHE", {})
    for env in ("GOOGLE", "MICROSOFT"):
        monkeypatch.setenv(f"WORLD_{env}_CLIENT_ID", CLIENT)
        monkeypatch.setenv(f"WORLD_{env}_CLIENT_SECRET", "synthetic-client-secret-not-real")
        monkeypatch.delenv(f"WORLD_{env}_CLIENT_SECRET_FILE", raising=False)
    monkeypatch.setenv("WORLD_PUBLIC_URL", PUBLIC)
    return fake


@pytest.fixture
def seeded(monkeypatch, idp):
    owner = os.environ["DATABASE_URL"]
    monkeypatch.setenv("MIGRATION_DATABASE_URL", owner)
    db._close_pool()
    label = uuid4().hex[:12]
    with psycopg.connect(owner, row_factory=dict_row) as conn:
        fixture = bootstrap.seed_scope(conn, f"runtime-acceptance-external-{label}",
                                       f"runtime-acceptance-external-company-{label}")
    with control._connect() as conn:  # 客户端注册全站共用一个限流桶：每个用例从空桶开始
        control._begin(conn)
        conn.execute("DELETE FROM runtime_credential_claim_limits WHERE requester_digest=%s",
                     (hashlib.sha256(b"oauth-register").hexdigest(),))
    monkeypatch.setenv("DATABASE_URL", os.environ["APP_DATABASE_URL"])
    yield {**fixture, "label": label, "idp": idp, "email": f"synthetic-{label}@example.test",
           "subject": "synthetic-google-" + label}
    db._close_pool()


def _run(handler, **kwargs):
    with control._connect() as conn:
        return handler(conn, SimpleNamespace(actor="synthetic-operator", reason="Synthetic external login test",
                                             **kwargs))


def _account(seeded, tmp_path, actor="ceo", email=None):
    """凭邀请码设好密码的账号（同 test_oauth_cimd_db.py），答它的邮箱。"""
    path = tmp_path / f"{actor}-{uuid4().hex}.invite"
    _run(control.issue_invite, scope_id=seeded["scope_id"], principal_id=seeded["actors"][actor]["principal_id"],
         label="Synthetic external login", expires_in_days=30, invite_file=str(path), grace_minutes=5,
         read_only=False, issued_to=None, purpose=None, email=email or seeded["email"])
    return login_accounts.setup(path.read_text().strip(), PASSWORD, "synthetic-" + uuid4().hex)["email"]


def _owner(query, params=(), scope_id=None):
    with control._connect() as conn:
        control._begin(conn, scope_id)
        cursor = conn.execute(query, params)
        return cursor.fetchall() if cursor.description else None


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
    return verifier, answer.headers["location"].removeprefix(PUBLIC)


def _hidden(page):
    return dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page.text))


def _start(client, page, provider):
    """点页面上的「使用 X 账号…」：交回 state 与 nonce（假提供方签令牌要用）。"""
    start = re.search(rf'href="(/oauth/{provider}/start\?[^"]+)"', page.text).group(1).replace("&amp;", "&")
    answer = client.get(start)
    assert answer.status_code == 302, answer.text
    query = parse_qs(urlsplit(answer.headers["location"]).query)
    return query["state"][0], query["nonce"][0]


def _external(seeded, client, client_id, subject, provider="google", email=None, enroll=False):
    """从 Agent 发起的授权请求出发，在登录页（enroll 时在「第一次使用」页）点外部账号按钮、回调；交回 verifier 与回调的答复。"""
    verifier, login = _authorize(client, client_id)
    page = client.get(login)
    if enroll:
        page = client.get(re.search(r'href="(/oauth/enroll[^"]*)"', page.text).group(1).replace("&amp;", "&"))
    state, nonce = _start(client, page, provider)
    return verifier, client.get(f"/oauth/{provider}/callback",
                                params={"code": seeded["idp"].code_for(provider, subject, nonce, email), "state": state})


def _password(client, page, email):
    return client.post("/oauth/login", data={**_hidden(page), "email": email, "password": PASSWORD})


def _code(answer, agent_state="synthetic-agent-state"):
    assert answer.status_code == 303, answer.text
    target = urlsplit(answer.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == CALLBACK
    query = parse_qs(target.query)
    assert query["state"] == [agent_state]
    return query["code"][0]


def _whoami(client, client_id, code, verifier):
    answer = client.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": CALLBACK,
                                         "client_id": client_id, "code_verifier": verifier})
    assert answer.status_code == 200, answer.text
    from memory_service_app.main import app
    return TestClient(app).get("/v1/whoami", headers={"Authorization": f"Bearer {answer.json()['access_token']}"})


def _links(email):
    return _owner("SELECT l.provider, l.issuer, l.subject, l.linked_via FROM gov_login_external_links l"
                  " JOIN gov_login_accounts a USING (account_id) WHERE a.email=%s ORDER BY l.provider", (email,))


def _hold_link(seeded, client, client_id, subject, provider="google", email=None):
    """没连过的身份回调：403、种 hold，页面是「登录后连上」那一版。"""
    _, held = _external(seeded, client, client_id, subject, provider, email)
    assert held.status_code == 403 and "还没连到 world 账号" in held.text, held.text
    assert client.cookies.get(HOLD, path="/oauth").startswith(f"{provider}.")
    return held


# ------------------------------------------------------------------ 已连上的身份
def test_a_linked_identity_gets_the_same_ticket_and_flow_as_a_password_login(seeded, tmp_path):
    email = _account(seeded, tmp_path)
    _run(control.link_external, scope_id=seeded["scope_id"], email=email, provider="google", issuer=GOOGLE,
         subject=seeded["subject"])
    host = "synthetic-" + uuid4().hex
    checked = login_accounts.check(email, PASSWORD, host)
    started = login_accounts.external_start("google", "login", {"client_id": "c"}, host)
    assert login_accounts.external_open(started["state"], "google", host) == {"open": True}
    external = login_accounts.external_login(started["state"], "google", None, GOOGLE, seeded["subject"])
    assert set(external) == set(checked) | {"pending", "purpose"}
    assert external["scopes"] == checked["scopes"] and external["pending"] == {"client_id": "c"}
    assert external["purpose"] == "login" and external["ticket"] != checked["ticket"]
    tickets = _owner("SELECT account_id, consent, used_at, expires_at FROM gov_login_tickets WHERE ticket_digest = ANY(%s)",
                     ([hashlib.sha256(t.encode()).hexdigest() for t in (checked["ticket"], external["ticket"])],))
    assert len(tickets) == 2 and tickets[0]["account_id"] == tickets[1]["account_id"]
    assert [(row["consent"], row["used_at"]) for row in tickets] == [(None, None)] * 2
    assert abs((tickets[0]["expires_at"] - tickets[1]["expires_at"]).total_seconds()) < 30

    client = _client()
    client_id = _register(client)
    verifier, answer = _external(seeded, client, client_id, seeded["subject"])
    who = _whoami(client, client_id, _code(answer), verifier)
    assert who.status_code == 200
    assert who.json()["principal"]["principal_id"] == seeded["actors"]["ceo"]["principal_id"]
    assert who.json()["credential"]["access_level"] == "full"


def test_an_unlinked_identity_with_the_same_email_as_an_account_does_not_get_in(seeded, tmp_path):
    email = _account(seeded, tmp_path)
    client = _client()
    client_id = _register(client)
    held = _hold_link(seeded, client, client_id, seeded["subject"], email=email.upper())
    assert f"{GOOGLE} · {seeded['subject']}" in held.text
    assert _hidden(held)["client_id"] == client_id and _hidden(held)["state"] == "synthetic-agent-state"
    assert _links(email) == []
    holds = _owner("SELECT provider, issuer, subject, used_at FROM gov_login_external_holds WHERE subject=%s",
                   (seeded["subject"],))
    assert holds == [{"provider": "google", "issuer": GOOGLE, "subject": seeded["subject"], "used_at": None}]
    # Microsoft 也一样：邮箱一样不算数
    _, other = _external(seeded, _client(), client_id, "synthetic-oid-" + seeded["label"], "microsoft", email)
    assert other.status_code == 403 and _links(email) == []


def test_logging_in_with_the_password_while_holding_an_identity_links_it(seeded, tmp_path):
    email = _account(seeded, tmp_path)
    client = _client()
    client_id = _register(client)
    held = _hold_link(seeded, client, client_id, seeded["subject"], email="different-" + email)
    answer = _password(client, held, email)
    _code(answer)  # 登录照常往下走，跳回 Agent
    assert "Max-Age=0" in answer.headers["set-cookie"] and HOLD in answer.headers["set-cookie"]
    assert _links(email) == [{"provider": "google", "issuer": GOOGLE, "subject": seeded["subject"],
                              "linked_via": "login"}]
    # 之后只用 Google 账号就进得来
    verifier, again = _external(seeded, client, client_id, seeded["subject"])
    who = _whoami(client, client_id, _code(again), verifier)
    assert who.json()["principal"]["principal_id"] == seeded["actors"]["ceo"]["principal_id"]
    [event] = _owner("SELECT detail, actor FROM gov_protocol_control_events WHERE scope_id=%s"
                     " AND event_type='login_external_linked'", (seeded["scope_id"],))
    assert event["actor"] == "login-external"
    assert {key: event["detail"][key] for key in ("provider", "issuer", "subject", "linked_via", "principal_id")} == {
        "provider": "google", "issuer": GOOGLE, "subject": seeded["subject"], "linked_via": "login",
        "principal_id": seeded["actors"]["ceo"]["principal_id"]}
    written = json.dumps(_owner("SELECT * FROM gov_protocol_control_events WHERE scope_id=%s", (seeded["scope_id"],)),
                         default=str) + json.dumps(_owner("SELECT * FROM gov_login_external_states"), default=str) \
        + json.dumps(_owner("SELECT * FROM gov_login_external_holds"), default=str)
    assert PROVIDER_TOKEN not in written and "different-" + email not in written
    assert not any(token in written for token in seeded["idp"].tokens)


def test_a_hold_is_spent_once_and_expires(seeded, tmp_path):
    email = _account(seeded, tmp_path)
    client = _client()
    client_id = _register(client)
    held = _hold_link(seeded, client, client_id, seeded["subject"])
    hold = client.cookies.get(HOLD, path="/oauth").partition(".")[2]
    _owner("UPDATE gov_login_external_holds SET expires_at=clock_timestamp()-interval '1 second'"
           " WHERE hold_digest=%s", (hashlib.sha256(hold.encode()).hexdigest(),))
    late = _password(client, held, email)
    assert late.status_code == 409 and "等得太久" in late.text and "Max-Age=0" in late.headers["set-cookie"]
    assert _links(email) == []
    # 用过的 hold 再拿来用（cookie 自己留着）也不行
    held = _hold_link(seeded, client, client_id, seeded["subject"])
    hold = client.cookies.get(HOLD, path="/oauth")
    _code(_password(client, held, email))
    _run(control.unlink_external, scope_id=seeded["scope_id"], email=email, provider="google")
    client.cookies.set(HOLD, hold, path="/oauth")
    page = client.get(_authorize(client, client_id)[1])
    assert _password(client, page, email).status_code == 409 and _links(email) == []


# ------------------------------------------------------------------ 第一次使用
def test_an_identity_enrolls_and_opening_the_login_makes_a_password_less_linked_account(world, seeded):
    email, subject = enroll_db._email(), "synthetic-oid-" + seeded["label"]
    client = _client()
    client_id = _register(client)
    _, form = _external(seeded, client, client_id, subject, "microsoft", f"Prefill-{seeded['label']}@example.invalid",
                        enroll=True)
    assert form.status_code == 200 and 'action="/oauth/enroll/external"' in form.text
    assert f'value="Prefill-{seeded["label"]}@example.invalid"' in form.text
    page = client.post("/oauth/enroll/external", data={**_hidden(form), "email": email.upper()})
    assert page.status_code == 200, page.text
    code = html.unescape(re.search(r'<p class="pairing">([^<]+)</p>', page.text).group(1))
    assert "用 Microsoft 账号" in page.text
    [row] = _owner("SELECT email, password_key_digest, external_provider, external_issuer, external_subject"
                   " FROM gov_login_enrollments WHERE external_subject=%s", (subject,))
    assert row == {"email": email, "password_key_digest": None, "external_provider": "microsoft",
                   "external_issuer": MICROSOFT, "external_subject": subject}

    result = _apply(world.a, change=_intent(enroll_db._newcomer(world, {"email": email, "pairing_code": code})),
                    reason="新同事用 Microsoft 账号入职")
    newcomer, change_id = result["request"]["steps"][0]["principal_id"], result["change"]["change_id"]
    account = _owner("SELECT password_salt, password_key_digest, password_set_at, email_self_reported"
                     " FROM gov_login_accounts WHERE email=%s", (email,))
    assert account == [{"password_salt": None, "password_key_digest": None, "password_set_at": None,
                        "email_self_reported": True}]
    assert _links(email) == [{"provider": "microsoft", "issuer": MICROSOFT, "subject": subject,
                              "linked_via": "enrollment"}]
    [event] = _owner("SELECT detail, actor FROM gov_protocol_control_events WHERE scope_id=%s"
                     " AND event_type='login_external_linked' AND detail->>'change_id'=%s",
                     (world.a["scope_id"], change_id))
    assert event["actor"] == "structure-enroll" and event["detail"]["linked_via"] == "enrollment"
    assert event["detail"]["principal_id"] == newcomer

    # 本人用 Microsoft 账号登得进；没有密码，用什么密码都不行
    host = "synthetic-" + uuid4().hex
    started = login_accounts.external_start("microsoft", "login", {}, host)
    signed = login_accounts.external_login(started["state"], "microsoft", None, MICROSOFT, subject)
    assert [(item["scope_id"], item["display_name"]) for item in signed["scopes"]] == [
        (world.a["scope_id"], "Synthetic newcomer")]
    assert login_accounts.check(email, PASSWORD, host) == {"error": "LOGIN_FAILED"}


def test_an_enrollment_whose_identity_got_linked_meanwhile_rolls_the_change_back(world, seeded, tmp_path):
    email, subject = enroll_db._email(), "synthetic-google-late-" + seeded["label"]
    client = _client()
    client_id = _register(client)
    _, form = _external(seeded, client, client_id, subject, enroll=True)
    page = client.post("/oauth/enroll/external", data={**_hidden(form), "email": email})
    code = html.unescape(re.search(r'<p class="pairing">([^<]+)</p>', page.text).group(1))
    owner_email = _account(seeded, tmp_path)
    _run(control.link_external, scope_id=seeded["scope_id"], email=owner_email, provider="google", issuer=GOOGLE,
         subject=subject)
    with pytest.raises(GovernedError) as refused:
        _apply(world.a, change=_intent(enroll_db._newcomer(world, {"email": email, "pairing_code": code})),
               reason="这个 Google 账号已经连在别人那里")
    assert refused.value.code == "INVALID_STATE" and "already linked" in refused.value.message
    assert _owner("SELECT count(*) AS n FROM gov_login_accounts WHERE email=%s", (email,)) == [{"n": 0}]
    assert _links(owner_email)[0]["subject"] == subject


# ------------------------------------------------------------------ 一个账号每家一个、一个身份一个账号
def test_one_link_per_provider_per_account_and_one_account_per_identity(seeded, tmp_path):
    first = _account(seeded, tmp_path)
    second = _account(seeded, tmp_path, actor="domain_dri", email=f"dri-{seeded['label']}@example.test")
    client = _client()
    client_id = _register(client)
    _code(_password(client, _hold_link(seeded, client, client_id, seeded["subject"]), first))
    # 同一家的第二个身份连不到 first 上；登录停在登录页，hold 清掉
    taken = _password(client, _hold_link(seeded, client, client_id, "synthetic-google-other-" + seeded["label"]), first)
    assert taken.status_code == 409 and "已经连着另一个 Google 账号" in taken.text and "Max-Age=0" in taken.headers[
        "set-cookie"]
    # 另一家可以
    oid = "synthetic-oid-" + seeded["label"]
    _code(_password(client, _hold_link(seeded, client, client_id, oid, "microsoft"), first))
    assert [(link["provider"], link["subject"]) for link in _links(first)] == [
        ("google", seeded["subject"]), ("microsoft", oid)]
    # hold 记下时还没连上的身份，等 second 拿它来连时已经连在 first 上了：不覆盖
    late = "synthetic-google-late-" + seeded["label"]
    held = _hold_link(seeded, client, client_id, late)
    _run(control.unlink_external, scope_id=seeded["scope_id"], email=first, provider="google")
    _run(control.link_external, scope_id=seeded["scope_id"], email=first, provider="google", issuer=GOOGLE, subject=late)
    elsewhere = _password(client, held, second)
    assert elsewhere.status_code == 409 and "已经连在另一个 world 账号上" in elsewhere.text
    assert _links(second) == []
    # 表自己守着这两条
    for subject, email in (("synthetic-oid-third-" + seeded["label"], first), (oid, second)):
        with pytest.raises(psycopg.errors.UniqueViolation):
            _owner("INSERT INTO gov_login_external_links(provider,issuer,subject,account_id,linked_via)"
                   " SELECT 'microsoft',%s,%s,account_id,'control_plane' FROM gov_login_accounts WHERE email=%s",
                   (MICROSOFT, subject, email))


# ------------------------------------------------------------------ 控制面
def test_the_control_plane_links_and_unlinks_by_hand(seeded, tmp_path):
    email = _account(seeded, tmp_path)
    client = _client()
    client_id = _register(client)
    held = _hold_link(seeded, _client(), client_id, seeded["subject"])  # 管理员照页面上那两串连
    assert f"{GOOGLE} · {seeded['subject']}" in held.text
    linked = _run(control.link_external, scope_id=seeded["scope_id"], email=email, provider="google", issuer=GOOGLE,
                  subject=seeded["subject"])
    assert linked["linked_via"] == "control_plane"
    for provider, issuer, subject, code in (
            ("google", GOOGLE, "synthetic-another", "INVALID_STATE"),          # 这个账号已经连着 Google
            ("microsoft", GOOGLE, "synthetic-oid", "INVALID_REQUEST"),         # issuer 不是这一家的
            ("microsoft", "https://login.microsoftonline.com/common/v2.0", "synthetic-oid", "INVALID_REQUEST"),
            ("microsoft", MICROSOFT, "", "INVALID_REQUEST")):
        with pytest.raises(control.ControlError) as refused:
            _run(control.link_external, scope_id=seeded["scope_id"], email=email, provider=provider, issuer=issuer,
                 subject=subject)
        assert refused.value.code == code, (provider, issuer, subject)
    second = _account(seeded, tmp_path, actor="domain_dri", email=f"dri-{seeded['label']}@example.test")
    with pytest.raises(control.ControlError) as twice:
        _run(control.link_external, scope_id=seeded["scope_id"], email=second, provider="google", issuer=GOOGLE,
             subject=seeded["subject"])
    assert twice.value.code == "INVALID_STATE"
    verifier, answer = _external(seeded, client, client_id, seeded["subject"])
    assert _whoami(client, client_id, _code(answer), verifier).status_code == 200
    _run(control.unlink_external, scope_id=seeded["scope_id"], email=email, provider="google")
    with pytest.raises(control.ControlError) as gone:
        _run(control.unlink_external, scope_id=seeded["scope_id"], email=email, provider="google")
    assert gone.value.code == "INVALID_STATE"
    _, after = _external(seeded, _client(), client_id, seeded["subject"])
    assert after.status_code == 403
    kinds = [row["event_type"] for row in _owner("SELECT event_type FROM gov_protocol_control_events WHERE scope_id=%s"
                                                 " ORDER BY recorded_at", (seeded["scope_id"],))]
    assert [kind for kind in kinds if kind.startswith("login_external")] == [
        "login_external_linked", "login_external_unlinked"]


# ------------------------------------------------------------------ state、停用、应用角色
def _cookie(provider, state):
    return f"world_{provider}_" + hashlib.sha256(state.encode()).hexdigest()[:16]


def test_the_state_is_one_use_bound_to_its_provider_and_expires(seeded, tmp_path):
    email = _account(seeded, tmp_path)
    _run(control.link_external, scope_id=seeded["scope_id"], email=email, provider="google", issuer=GOOGLE,
         subject=seeded["subject"])
    client = _client()
    client_id = _register(client)
    page = client.get(_authorize(client, client_id)[1])
    state, nonce = _start(client, page, "google")
    kept = client.cookies.get(_cookie("google", state), path="/oauth/google")
    # 拿着 Google 的 state 去 Microsoft 的回调：cookie 照样给上，库认不得
    client.cookies.set(_cookie("microsoft", state), kept, path="/oauth/microsoft")
    wrong = client.get("/oauth/microsoft/callback", params={"code": "synthetic-unused", "state": state})
    assert wrong.status_code == 400 and "登录超时了" in wrong.text
    idp = seeded["idp"]
    _code(client.get("/oauth/google/callback", params={"code": idp.code_for("google", seeded["subject"], nonce),
                                                       "state": state}))
    client.cookies.set(_cookie("google", state), kept, path="/oauth/google")  # 重放：带着 cookie 再来一次
    replay = client.get("/oauth/google/callback", params={"code": "synthetic-unused", "state": state})
    assert replay.status_code == 400 and "登录超时了" in replay.text
    late, nonce = _start(client, client.get(_authorize(client, client_id)[1]), "google")
    _owner("UPDATE gov_login_external_states SET expires_at=clock_timestamp()-interval '1 second' WHERE state_digest=%s",
           (hashlib.sha256(late.encode()).hexdigest(),))
    expired = client.get("/oauth/google/callback", params={"code": "synthetic-unused", "state": late})
    assert expired.status_code == 400 and "登录超时了" in expired.text


def test_a_disabled_account_is_refused_and_a_refusal_spends_the_state(seeded, tmp_path):
    email = _account(seeded, tmp_path)
    _run(control.link_external, scope_id=seeded["scope_id"], email=email, provider="google", issuer=GOOGLE,
         subject=seeded["subject"])
    client = _client()
    client_id = _register(client)
    page = client.get(_authorize(client, client_id)[1])
    state, _ = _start(client, page, "google")
    kept = client.cookies.get(_cookie("google", state), path="/oauth/google")
    refused = client.get("/oauth/google/callback", params={"error": "access_denied", "state": state})
    assert refused.status_code == 400 and "Google 没有确认这次登录" in refused.text
    client.cookies.set(_cookie("google", state), kept, path="/oauth/google")
    assert "登录超时了" in client.get("/oauth/google/callback", params={"code": "x", "state": state}).text
    _run(control.disable_account, scope_id=seeded["scope_id"], email=email)
    _, disabled = _external(seeded, client, client_id, seeded["subject"])
    assert disabled.status_code == 400 and "已停用" in disabled.text


def test_start_is_rate_limited_per_requester(seeded):
    client = _client()
    answers = [client.get("/oauth/google/start", params={"client_id": "synthetic"}) for _ in range(11)]
    assert [answer.status_code for answer in answers] == [302] * 10 + [400]
    assert "尝试太频繁" in answers[-1].text


def test_the_application_role_cannot_read_or_write_the_external_tables(seeded, tmp_path):
    email = _account(seeded, tmp_path)
    client = _client()
    client_id = _register(client)
    _code(_password(client, _hold_link(seeded, client, client_id, seeded["subject"]), email))
    with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
        for table in ("gov_login_external_links", "gov_login_external_states", "gov_login_external_holds"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("INSERT INTO gov_login_external_links(provider,issuer,subject,account_id,linked_via)"
                         " VALUES ('google','i','s',gen_random_uuid(),'control_plane')")
