"""「第一次使用」页 /oauth/enroll（ADR-0022 决定六）在 HTTP 层的规则，不连库：库的读写换成假的 login_accounts.enroll，
login_accounts.enroll 本身换掉的是库调用 _call。经库的完整流程（页面拿码 → structure-apply 加人带登录 → 用自己的密码登录）
在 tests/test_login_enroll_db.py。

- 登录页有「第一次使用」入口，带着这次的授权参数；页面只有表单：邮箱、密码、再输一遍。
- 邮箱形状不对、两次密码不同、密码太弱、防伪造令牌不对，都不碰库。
- 成功页大字显示配对码，说 7 天内有效、之后回登录页用这个邮箱和密码登录；限流、办不了、库不可用各有各的话。
- login_accounts.enroll 交给库的只有盐、派生键与配对码的摘要；配对码撞了换一个码再试一次，别的拒绝不再试。
"""
from __future__ import annotations

import hashlib
import html
import re
from urllib.parse import urlencode

from fastapi.testclient import TestClient
import pytest

pytest.importorskip("mcp")
from starlette.applications import Starlette  # noqa: E402

from memory_service_runtime.governed import login_accounts, oauth_routes  # noqa: E402
from memory_service_runtime.governed.world_structure_models import PAIRING_ALPHABET, pairing_digest  # noqa: E402

PUBLIC = "http://127.0.0.1:8050"
PASSWORD = "synthetic correct horse battery"
PENDING = {"client_id": "loop", "redirect_uri": "http://127.0.0.1/oauth/callback",
           "redirect_uri_provided_explicitly": "1", "code_challenge": "A" * 43, "state": "st",
           "resource": f"{PUBLIC}/mcp"}


@pytest.fixture
def enrolled(monkeypatch):
    calls, answers = [], []

    def enroll(email, password, host):
        calls.append((email, password, host))
        return answers.pop(0) if answers else {"pairing_code": "7K3M-9QXR-2D4F", "expires_at": 0}

    monkeypatch.setattr(login_accounts, "enroll", enroll)
    return calls, answers


def _client():
    return TestClient(Starlette(routes=oauth_routes.routes(PUBLIC)), base_url=PUBLIC, follow_redirects=False,
                      client=("203.0.113.9", 1))


def _hidden(text):
    return {key: html.unescape(value) for key, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', text)}


def _plain(text):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def _submit(client, **fields):
    form = _hidden(client.get("/oauth/enroll", params=PENDING).text)
    return client.post("/oauth/enroll", data={**form, "email": "Newcomer@Example.TEST ", "password": PASSWORD,
                                              "again": PASSWORD, **fields})


def test_the_login_page_links_to_first_use_with_the_pending_request():
    page = _client().get("/oauth/login", params=PENDING)
    link = re.search(r'<a href="([^"]+)">第一次使用</a>', page.text)
    assert link and html.unescape(link.group(1)) == "/oauth/enroll?" + urlencode(PENDING)
    assert re.search(r'<a href="([^"]+)">第一次使用</a>', _client().get("/oauth/login").text).group(1) == "/oauth/enroll"


def test_the_form_asks_for_an_email_and_the_password_twice_and_leads_back_to_login():
    page = _client().get("/oauth/enroll", params=PENDING)
    assert page.status_code == 200 and "<h1>第一次使用</h1>" in page.text
    assert page.headers["x-frame-options"] == "DENY" and page.headers["cache-control"] == "no-store"
    assert '<form method="post" action="/oauth/enroll">' in page.text
    assert re.findall(r'<input id="\w+" name="(\w+)"', page.text) == ["email", "password", "again"]
    assert {key: value for key, value in _hidden(page.text).items() if key != "csrf"} == PENDING
    back = re.search(r'<a href="([^"]+)">已有账号，去登录</a>', page.text)
    assert back and html.unescape(back.group(1)) == "/oauth/login?" + urlencode(PENDING)


def test_enrolling_shows_the_pairing_code_and_what_to_do_with_it(enrolled):
    calls, _ = enrolled
    answer = _submit(_client())
    assert answer.status_code == 200 and "<h1>把配对码交给管理员</h1>" in answer.text
    assert re.search(r'<p class="pairing">([^<]+)</p>', answer.text).group(1) == "7K3M-9QXR-2D4F"
    assert "7 天内有效。管理员把你加进公司后，回登录页用这个邮箱和密码登录。" in _plain(answer.text)
    back = re.search(r'<a href="([^"]+)">回登录页</a>', answer.text)
    assert back and html.unescape(back.group(1)) == "/oauth/login?" + urlencode(PENDING)
    assert calls == [("newcomer@example.test", PASSWORD, "203.0.113.9")]


@pytest.mark.parametrize(("fields", "said"), [
    ({"email": "not an email"}, "邮箱格式不对。"),
    ({"email": "newcomer@"}, "邮箱格式不对。"),
    ({"again": PASSWORD + "!"}, "两次输的密码不一样。"),
    ({"password": "short", "again": "short"}, "密码至少 8 个字符。"),
    ({"password": "password1", "again": "password1"}, "这个密码太常见或太好猜，换一个。"),
    ({"password": "newcomer", "again": "newcomer"}, "这个密码太常见或太好猜，换一个。"),  # 邮箱的用户名
])
def test_a_form_that_does_not_hold_up_never_reaches_the_store(enrolled, fields, said):
    calls, _ = enrolled
    answer = _submit(_client(), **fields)
    assert answer.status_code == 400 and '<div class="alert" role="alert">' in answer.text
    assert said in _plain(answer.text) and calls == []


def test_a_post_without_the_csrf_cookie_is_refused(enrolled):
    calls, _ = enrolled
    form = _hidden(_client().get("/oauth/enroll", params=PENDING).text)
    answer = _client().post("/oauth/enroll", data={**form, "email": "newcomer@example.test", "password": PASSWORD,
                                                   "again": PASSWORD})
    assert answer.status_code == 400 and "页面过期了，重新填一次。" in _plain(answer.text) and calls == []


@pytest.mark.parametrize(("answer", "status", "said"), [
    ({"error": "LOGIN_RATE_LIMITED"}, 400, "试得太频繁了，过一分钟再来。"),
    ({"error": "ENROLL_UNAVAILABLE"}, 400, "现在办不了，过一会儿再试，或者找管理员。"),
    ({"error": "PAIRING_TAKEN"}, 400, "现在办不了，过一会儿再试，或者找管理员。"),  # 换了码再撞一次
    (oauth_routes.GovernedError("EVIDENCE_UNAVAILABLE", "Login is unavailable."), 503, "world 暂时不可用，过一会儿再试。"),
])
def test_the_store_saying_no_is_told_plainly(enrolled, monkeypatch, answer, status, said):
    calls, answers = enrolled
    if isinstance(answer, Exception):
        def unavailable(*args):
            raise answer
        monkeypatch.setattr(login_accounts, "enroll", unavailable)
    else:
        answers.append(answer)
    page = _submit(TestClient(Starlette(routes=oauth_routes.routes(PUBLIC)), base_url=PUBLIC, follow_redirects=False,
                              raise_server_exceptions=False))
    assert page.status_code == status and said in _plain(page.text) and '<p class="pairing">' not in page.text


def test_enroll_hands_the_store_only_digests_and_retries_a_taken_code_once(monkeypatch):
    sent, answers = [], [{"error": "PAIRING_TAKEN"}, {"expires_at": 1.5}]
    monkeypatch.setattr(login_accounts, "_call", lambda function, *args: sent.append((function, args)) or answers.pop(0))
    result = login_accounts.enroll("newcomer@example.test", PASSWORD, "203.0.113.9")
    code = result["pairing_code"]
    assert re.fullmatch(rf"[{PAIRING_ALPHABET}]{{4}}-[{PAIRING_ALPHABET}]{{4}}-[{PAIRING_ALPHABET}]{{4}}", code)
    assert result["expires_at"] == 1.5
    assert [function for function, _ in sent] == ["gov_login_enroll", "gov_login_enroll"]
    (_, first), (_, second) = sent
    email, salt, params, key, pairing, requester = second
    assert (email, params, requester) == ("newcomer@example.test", login_accounts.PARAMS,
                                          hashlib.sha256(b"enroll:203.0.113.9").hexdigest())
    assert key == login_accounts.derive(PASSWORD, salt, params) and first[1:4] == second[1:4]
    assert pairing == pairing_digest(code.replace("-", "")) and first[4] != pairing
    assert PASSWORD not in repr(sent) and code.replace("-", "") not in repr(sent)

    sent.clear()
    answers[:] = [{"error": "PAIRING_TAKEN"}, {"error": "PAIRING_TAKEN"}]
    assert login_accounts.enroll("newcomer@example.test", PASSWORD, "203.0.113.9") == {"error": "PAIRING_TAKEN"}
    assert len(sent) == 2
    for refused in ("LOGIN_RATE_LIMITED", "ENROLL_UNAVAILABLE"):  # 满了、限流了，再试一次只是多占一格限流
        answers[:] = [{"error": refused}]
        sent.clear()
        assert login_accounts.enroll("newcomer@example.test", PASSWORD, "203.0.113.9") == {"error": refused}
        assert len(sent) == 1
