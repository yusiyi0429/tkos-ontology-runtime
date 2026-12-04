"""#311 登录页与确认页在 HTTP 层的规则，不连库（库的读写换成假的 login_accounts；有库的完整流程在 tests/test_oauth_consent_db.py）。

- 登录、设密码、选公司页只有表单（本人 2026-11-09 定，ADR-0017 补记）；确认页显示发起请求的客户端（它自报的名字，放在不加粗的灰框里）
  与授权码要送到的 scheme://host[:port]。名字去掉控制字符与方向控制符、限长、转义；地址只取主机与端口，不显示 userinfo；
  本机（回环 IP 字面量与 localhost）写“本机”。
- 本机的跳转照旧直接落码；别的跳转先出确认页，“允许”才落码，“拒绝”不跳转。页面都不许被嵌入。
- 允许后网页地址 303；应用自己的 scheme（如 claude://）出“授权成功”页，由页面把授权码交给应用。
"""
from __future__ import annotations

import html
import re
from urllib.parse import urlencode

from fastapi.testclient import TestClient
import pytest

pytest.importorskip("mcp")
from starlette.applications import Starlette  # noqa: E402

from memory_service_runtime.governed import login_accounts, oauth_routes  # noqa: E402

PUBLIC = "http://127.0.0.1:8050"
CHALLENGE = "A" * 43
LONG = "https://world.example.com." + "a" * 60 + "." + "b" * 60 + ".evil.example/cb"


@pytest.mark.parametrize(("uri", "shown"), [
    ("https://attacker.example/cb", "https://attacker.example"),
    ("https://attacker.example:8443/cb?x=1#y", "https://attacker.example:8443"),
    ("https://world.example.com@attacker.example/cb", "https://attacker.example"),
    ("https://user:pass@ATTACKER.example/cb", "https://attacker.example"),
    ("https://exämple.com/cb", "https://xn--exmple-cua.com"),
    ("http://127.0.0.1:51234/oauth/callback", "本机 http://127.0.0.1:51234"),
    ("http://127.0.0.1/oauth/callback", "本机 http://127.0.0.1"),
    ("http://[::1]:51234/oauth/callback", "本机 http://[::1]:51234"),
    ("http://localhost:47123/callback", "本机 http://localhost:47123"),
    ("http://LocalHost/callback", "本机 http://localhost"),
    ("http://localhost.attacker.example:47123/callback", "http://localhost.attacker.example:47123"),
    ("http://localhost@attacker.example/callback", "http://attacker.example"),
    ("http://127.0.0.1:005/oauth/callback", "http://127.0.0.1:005"),
    ("https://127.0.0.1:51234/oauth/callback", "https://127.0.0.1:51234"),
    ("http://[::1/oauth/callback", "http://[::1/oauth/callback"),
    ("com.example.app:/callback\u202e", "com.example.app:/callback"),
    # 多级子域很长时 host 整体显示、不截断：最右侧的注册域必须在（P2）。
    (LONG, LONG.rsplit("/", 1)[0]),
    ("https://" + "a" * 63 + "." + "b" * 63 + "." + "c" * 63 + ".evil.example:8443/cb",
     "https://" + "a" * 63 + "." + "b" * 63 + "." + "c" * 63 + ".evil.example:8443"),
])
def test_the_destination_shows_scheme_host_and_port_only(uri, shown):
    assert oauth_routes.destination(uri) == shown
    assert "…" not in oauth_routes.destination(uri)


# (跳转地址原样, 是否算本机、不出确认页)；有库测试拿同一张表核 gov_oauth_redirect_loopback，两侧必须一致。
# 只管要不要确认页：跳转地址怎么比照旧（localhost 逐字比、不放宽端口，见 tests/test_oauth_loopback_revocation.py）。
LOOPBACK_CASES = [
    # 回环 IP 字面量：http、可带 1–65535 无前导零的端口，主机与端口之后以 / ? # 开头，路径与 query 不限。
    ("http://127.0.0.1/oauth/callback", True), ("http://127.0.0.1:51234/oauth/callback", True),
    ("http://127.0.0.1:1/oauth/callback", True), ("http://127.0.0.1:65535/cb", True),
    ("http://[::1]/oauth/callback", True), ("http://[::1]:51234/oauth/callback", True),
    ("http://127.0.0.1?x=1", True), ("http://127.0.0.1#x", True),
    # localhost（主机名不分大小写），端口与之后的部分同上：Claude Code 的 http://localhost:<端口>/callback。
    ("http://localhost/callback", True), ("http://localhost:47123/callback", True),
    ("http://localhost:1/callback", True), ("http://localhost:65535/callback", True),
    ("http://localhost:47123/callback?a=1&b=2", True), ("http://localhost?x=1", True), ("http://localhost#frag", True),
    ("http://localhost:47123/a/../b/", True), ("http://LOCALHOST:47123/callback", True), ("http://LocalHost/callback", True),
    # 不算本机，要确认：
    ("https://localhost:47123/callback", False), ("https://localhost/callback", False),  # 只认 RFC 8252 的 http 回环形式
    ("https://127.0.0.1/cb", False), ("HTTP://localhost/callback", False), ("HTTP://127.0.0.1/cb", False),  # scheme 原样只认小写
    ("http://localhost", False), ("http://127.0.0.1", False),  # 主机后什么也没有：登记与授权里的地址经 AnyUrl 都带 /
    ("http://localhost.attacker.example/callback", False), ("http://localhost.attacker.example:47123/callback", False),
    ("http://localhost./callback", False), ("http://localhost.:47123/callback", False),  # 尾点
    ("http://foo.localhost/callback", False), ("http://localhost.localdomain/callback", False),
    ("http://localhost@attacker.example/callback", False), ("http://localhost:47123@attacker.example/callback", False),
    ("http://user@localhost/callback", False), ("http://user:pw@127.0.0.1/cb", False),  # 带 userinfo 一律要确认
    ("http://localhost\\@attacker.example/callback", False), ("http://localhost%2eattacker.example/callback", False),
    ("http://xn--localhost/callback", False), ("http://xn--lcalhost-9za/callback", False),  # punycode 变体
    ("http://localho\u017ft/callback", False), ("http://\uff4c\uff4f\uff43\uff41\uff4c\uff48\uff4f\uff53\uff54/callback", False),
    ("http://local\thost/callback", False), ("http://localhost\n", False), ("http://127.0.0.1/cb\n", True),
    (" http://localhost/callback", False), ("http://localhost:0/callback", False), ("http://localhost:005/callback", False),
    ("http://localhost:65536/callback", False), ("http://localhost:/callback", False), ("http://localhost:abc/callback", False),
    ("http://127.0.0.2/cb", False), ("http://127.1/cb", False), ("http://[0:0:0:0:0:0:0:1]/cb", False),
    ("http://127.0.0.1.example.com/cb", False), ("http://127.0.0.1@evil.example/cb", False),
    ("http://127.0.0.1:51234@evil.example/cb", False), ("http://[::1]:51234@evil.example/cb", False),
    ("http://127.0.0.1:0/cb", False), ("http://127.0.0.1:005/cb", False), ("http://127.0.0.1:65536/cb", False),
    ("http://127.0.0.1:/cb", False), ("https://attacker.example/cb", False), ("", False),
]


@pytest.mark.parametrize(("uri", "loopback"), LOOPBACK_CASES)
def test_only_loopback_ip_literals_and_localhost_skip_the_consent_step(uri, loopback):
    assert oauth_routes.loopback_redirect(uri) is loopback


def test_a_client_label_is_cleaned_shortened_and_falls_back_to_the_client_id():
    label = oauth_routes.client_label({"client_name": "Co\u202edex\u2066\u200b\n<b>" + "长" * 300}, "cid")
    assert label.startswith("Codex <b>") and label.endswith("…") and len(label) <= 60
    assert not any(ch in label for ch in "\u202e\u2066\u200b\n")
    assert oauth_routes.client_label({"client_name": " \u202e "}, "cid-1") == "cid-1"
    assert oauth_routes.client_label(None, "cid-2") == "cid-2"


def test_a_client_label_folds_look_alike_letters_and_drops_invisible_fillers():
    # 数学粗体与全角字母折成普通字母，看起来不再像加粗或别的字体；看不见的填充“字母”去掉。
    assert oauth_routes.client_label({"client_name": "\U0001d430\U0001d428\U0001d42b\U0001d425\U0001d41d ｗｏｒｌｄ"}, "cid") == "world world"
    assert oauth_routes.client_label({"client_name": "\u3164\u115f\u1160\uffa0\u2800"}, "cid-3") == "cid-3"
    assert "unicode-bidi:isolate" in oauth_routes._page("t", "", "csrf").body.decode()


@pytest.fixture
def fake(monkeypatch):
    clients = {"loop": {"client_id": "loop", "client_name": "Synthetic Codex",
                        "redirect_uris": ["http://127.0.0.1/oauth/callback"]},
               "evil": {"client_id": "evil", "client_name": '<script>alert(1)</script>"\u202e',
                        "redirect_uris": ["https://attacker.example/cb"]}}
    calls = []
    monkeypatch.setattr(login_accounts, "client", lambda client_id: clients.get(client_id))
    monkeypatch.setattr(login_accounts, "check", lambda email, password, host: {
        "scopes": [{"scope_id": "s1", "tenant_id": "t", "display_name": "p", "access_level": "read"}], "ticket": "T"})

    def authorize(*args):
        calls.append(("authorize", args))
        return {"code": "LOOPCODE", "expires_at": 0}

    def prepare(*args):
        calls.append(("prepare", args))
        return {"consent": "C", "client_name": clients[args[2]]["client_name"], "access_level": "read", "expires_at": 0}

    def allow(*args):
        calls.append(("allow", args))
        return {"code": "EVILCODE", "expires_at": 0}

    monkeypatch.setattr(login_accounts, "authorize", authorize)
    monkeypatch.setattr(login_accounts, "consent_prepare", prepare)
    monkeypatch.setattr(login_accounts, "consent_allow", allow)
    monkeypatch.setattr(login_accounts, "consent_deny", lambda consent: calls.append(("deny", (consent,))) or {"denied": True})
    return calls


def _client():
    return TestClient(Starlette(routes=oauth_routes.routes(PUBLIC)), base_url=PUBLIC, follow_redirects=False)


def _pending(client_id, redirect):
    return {"client_id": client_id, "redirect_uri": redirect, "redirect_uri_provided_explicitly": "1",
            "code_challenge": CHALLENGE, "state": "st", "resource": f"{PUBLIC}/mcp"}


def _hidden(text):
    return {key: html.unescape(value) for key, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', text)}


def _plain(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def _names(text):
    """页面上客户端名所在的元素（只能是这一种、与地址分开）。"""
    return [html.unescape(name) for name in re.findall(r'<span class="client">(.*?)</span>', text)]


def _addresses(text):
    """页面上加粗显示的地址：只有 strong.address，名字不会出现在这里。"""
    return [html.unescape(value) for value in re.findall(r"<strong[^>]*>(.*?)</strong>", text)]


def _framing(answer):
    assert answer.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in answer.headers["content-security-policy"]


def test_a_loopback_login_goes_straight_back_and_its_pages_are_only_the_form(fake):
    client = _client()
    pending = _pending("loop", "http://127.0.0.1:51234/oauth/callback")
    for path in ("/oauth/login", "/oauth/setup"):
        page = client.get(path, params=pending)
        _framing(page)
        assert _names(page.text) == [] and _addresses(page.text) == [] and "授权码将送到" not in _plain(page.text)
    page = client.get("/oauth/login", params=pending)
    answer = client.post("/oauth/login", data={**_hidden(page.text), "email": "e@example.test", "password": "p"})
    assert answer.status_code == 303 and answer.headers["location"].startswith("http://127.0.0.1:51234/oauth/callback?")
    assert "code=LOOPCODE" in answer.headers["location"] and "state=st" in answer.headers["location"]
    assert [name for name, _ in fake] == ["authorize"]


def test_a_remote_redirect_needs_allow_and_deny_does_not_redirect(fake):
    client = _client()
    pending = _pending("evil", "https://world.example.com@attacker.example/cb")
    page = client.get("/oauth/login", params=pending)
    assert _names(page.text) == [] and "attacker.example" not in _plain(page.text)  # 登录页只有表单
    consent = client.post("/oauth/login", data={**_hidden(page.text), "email": "e@example.test", "password": "p"})
    assert consent.status_code == 200 and "location" not in consent.headers
    _framing(consent)
    assert "&lt;script&gt;" in consent.text and "world.example.com@" not in _plain(consent.text)
    assert "请求以你的身份访问 world（权限：read，只读）。不认识上面的地址就拒绝。" in _plain(consent.text)
    assert "<script>" not in consent.text and "\u202e" not in consent.text
    assert [name for name, _ in fake] == ["prepare"]
    assert fake[0][1] == ("T", "s1", "evil", pending["redirect_uri"], True, CHALLENGE, f"{PUBLIC}/mcp", "st")
    fields = _hidden(consent.text)
    assert fields["consent"] == "C" and fields["scope_id"] == "s1"
    assert re.search(r'name="decision" value="deny" autofocus', consent.text)

    denied = client.post("/oauth/login/consent", data={**fields, "decision": "deny"})
    assert denied.status_code == 200 and "location" not in denied.headers and "已拒绝" in denied.text
    _framing(denied)
    assert fake[-1] == ("deny", ("C",))
    # Anything but an explicit allow is a refusal.
    other = client.post("/oauth/login/consent", data={**fields, "csrf": client.cookies.get("world_login_csrf")})
    assert other.status_code == 200 and "location" not in other.headers and fake[-1][0] == "deny"

    page = client.get("/oauth/login", params=pending)
    consent = client.post("/oauth/login", data={**_hidden(page.text), "email": "e@example.test", "password": "p"})
    allowed = client.post("/oauth/login/consent", data={**_hidden(consent.text), "decision": "allow"})
    assert allowed.status_code == 303 and allowed.headers["location"].startswith(pending["redirect_uri"] + "?")
    assert "code=EVILCODE" in allowed.headers["location"] and "state=st" in allowed.headers["location"]
    assert fake[-1] == ("allow", ("C", "s1", "evil", pending["redirect_uri"], True, CHALLENGE, f"{PUBLIC}/mcp", "st"))
    assert "authorize" not in [name for name, _ in fake]


@pytest.mark.parametrize("redirect", ["claude://claude.ai/callback", 'com.example.app:/cb"><script>alert(1)</script>'])
def test_allow_for_an_app_scheme_shows_success_and_the_page_hands_the_code_to_the_app(fake, redirect):
    """桌面端 Claude 的跳转地址是 claude://：浏览器把 303 交给系统去开应用，自己停在确认页不动，本人看着像没反应。
    这类地址允许后答一张“授权成功”页，由页面把授权码交给应用；网页地址照旧 303（上一条）。
    登记收引号与尖括号，授权码又在正文里：地址冲不破 refresh 属性，页面不缓存、不带 Referer、不放行脚本。"""
    client = _client()
    pending = _pending("evil", redirect)
    page = client.get("/oauth/login", params=pending)
    consent = client.post("/oauth/login", data={**_hidden(page.text), "email": "e@example.test", "password": "p"})
    allowed = client.post("/oauth/login/consent", data={**_hidden(consent.text), "decision": "allow"})
    assert allowed.status_code == 200 and "location" not in allowed.headers
    _framing(allowed)
    assert allowed.headers["cache-control"] == "no-store" and allowed.headers["referrer-policy"] == "no-referrer"
    assert "default-src 'none'" in allowed.headers["content-security-policy"]
    assert "script-src" not in allowed.headers["content-security-policy"] and "<script" not in allowed.text
    assert "<h1>授权成功</h1>" in allowed.text and "可以关掉这个页面" in _plain(allowed.text)
    [target] = re.findall(r'<meta http-equiv="refresh" content="0;url=([^"]+)">', allowed.text)
    assert html.unescape(target) == f"{redirect}?code=EVILCODE&state=st&{urlencode({'iss': PUBLIC})}"
    assert [name for name, _ in fake] == ["prepare", "allow"]


def test_the_consent_step_needs_the_csrf_cookie(fake):
    client = _client()
    page = client.get("/oauth/login", params=_pending("evil", "https://attacker.example/cb"))
    consent = client.post("/oauth/login", data={**_hidden(page.text), "email": "e@example.test", "password": "p"})
    fields = _hidden(consent.text)
    for forged in ({**fields, "csrf": "forged"}, {key: value for key, value in fields.items() if key != "csrf"}):
        answer = client.post("/oauth/login/consent", data={**forged, "decision": "allow"})
        assert answer.status_code == 400 and "location" not in answer.headers and "页面过期了" in answer.text
    assert _client().post("/oauth/login/consent", data={**fields, "decision": "allow"}).status_code == 400
    assert [name for name, _ in fake] == ["prepare"]


def test_a_hand_built_link_or_an_unavailable_store_still_renders_the_login_page(fake, monkeypatch):
    page = _client().get("/oauth/login", params=_pending("evil", "http://[::1/cb"))
    assert page.status_code == 200 and _hidden(page.text)["redirect_uri"] == "http://[::1/cb"

    def unavailable(client_id):
        raise oauth_routes.GovernedError("EVIDENCE_UNAVAILABLE", "Login is unavailable.")
    monkeypatch.setattr(login_accounts, "client", unavailable)
    page = _client().get("/oauth/login", params=_pending("evil", "https://attacker.example/cb"))
    assert page.status_code == 200 and '<form method="post" action="/oauth/login">' in page.text


def test_a_long_subdomain_is_shown_whole_on_the_consent_page(fake, monkeypatch):
    client = _client()
    page = client.get("/oauth/login", params=_pending("evil", LONG))
    host = LONG.rsplit("/", 1)[0]
    assert _addresses(page.text) == []
    consent = client.post("/oauth/login", data={**_hidden(page.text), "email": "e@example.test", "password": "p"})
    assert _addresses(consent.text) == [host] and host.endswith(".evil.example") and "…" not in _plain(consent.text)
    assert "overflow-wrap:anywhere" in consent.text  # 长地址换行显示，不截断


def test_a_client_name_cannot_pass_for_the_address_or_the_page_text(fake, monkeypatch):
    forged = '「官方」授权码将送到：本机 http://127.0.0.1:1 『world』“Codex”"x"\'y\'‘z’«a»｢b｣〈c〉《d》'
    clients = {"evil": {"client_id": "evil", "client_name": forged, "redirect_uris": ["https://attacker.example/cb"]}}
    monkeypatch.setattr(login_accounts, "client", lambda client_id: clients.get(client_id))
    monkeypatch.setattr(login_accounts, "consent_prepare", lambda *args: {
        "consent": "C", "client_name": forged, "access_level": "full", "expires_at": 0})
    client = _client()
    page = client.get("/oauth/login", params=_pending("evil", "https://attacker.example/cb"))
    consent = client.post("/oauth/login", data={**_hidden(page.text), "email": "e@example.test", "password": "p"})
    assert _names(page.text) == []  # 登录页只有表单
    [name] = _names(consent.text)
    assert not any(mark in name for mark in "「」『』“”‘’\"'«»｢｣〈〉《》"), name
    assert "授权码将送到:本机 http://127.0.0.1:1" in name  # 名字里的字样只在名字的元素里（NFKC 把全角冒号折成半角）
    # 真实地址：固定在名字之前、单独一行加粗；名字不加粗，冒充不了它。
    assert _addresses(consent.text) == ["https://attacker.example"]
    assert consent.text.index('<p class="destination">') < consent.text.index('<span class="client">')
    assert oauth_routes.client_label({"client_name": "「」『』"}, "cid-3") == "cid-3"


def test_the_restyled_pages_keep_the_form_the_invite_entry_and_the_deny_button(fake, monkeypatch):
    """登录页换版式后关键元素都在，表单字段名与提交地址不变：登录页的邮箱密码与凭邀请码设密码的入口（带着这次的授权参数）、
    改密码、连续输错的锁定提示、选公司、确认页上授权码送往的地址与默认聚焦的“拒绝”。"""
    client = _client()
    pending = _pending("loop", "http://localhost:47123/callback")
    page = client.get("/oauth/login", params=pending)
    assert '<form method="post" action="/oauth/login">' in page.text
    assert re.findall(r'<input id="\w+" name="(\w+)"', page.text) == ["email", "password"]
    invite = re.search(r'<a href="([^"]+)">用管理员给的邀请码设密码</a>', page.text)
    assert invite and html.unescape(invite.group(1)) == "/oauth/setup?" + urlencode(pending)
    assert '<a href="/oauth/password">改密码</a>' in page.text
    setup = client.get("/oauth/setup", params=pending)
    assert re.findall(r'<input id="\w+" name="(\w+)"', setup.text) == ["invite", "password", "again"]
    back = re.search(r'<a href="([^"]+)">已有密码，去登录</a>', setup.text)
    assert back and html.unescape(back.group(1)) == "/oauth/login?" + urlencode(pending)

    consent = client.post("/oauth/login", data={
        **_hidden(client.get("/oauth/login", params=_pending("evil", "https://attacker.example/cb")).text),
        "email": "e@example.test", "password": "p"})
    assert ('<p class="destination"><span class="label">授权码将送到</span>'
            '<strong class="address">https://attacker.example</strong></p>') in consent.text
    assert '<form method="post" action="/oauth/login/consent">' in consent.text
    # 「允许」是主按钮（本人 2026-11-18 定：拒绝高亮不对）；默认焦点仍在「拒绝」，误按回车不落码（#311）。
    # 确认页只有地址、提醒、谁要什么权限、一句怎么办与两个按钮（本人 2026-11-11 定：去掉解释性的话）。
    sheet = re.search(r'<main class="sheet">(.*)</main>', consent.text, re.DOTALL).group(1)
    assert " ".join(_plain(sheet).split()) == ("确认授权授权码将送到https://attacker.example 不是本机地址 "
                                               "<script>alert(1)</script> 请求以你的身份访问 world（权限：read，只读）。"
                                               "不认识上面的地址就拒绝。 拒绝 允许")
    assert re.findall(r'<button class="(\w+)" type="submit" name="decision" value="(\w+)"( autofocus)?>(.*?)</button>',
                      consent.text) == [("secondary", "deny", " autofocus", "拒绝"), ("primary", "allow", "", "允许")]

    monkeypatch.setattr(login_accounts, "check", lambda email, password, host: {"error": "LOGIN_FAILED"})
    wrong = client.post("/oauth/login", data={**_hidden(client.get("/oauth/login", params=pending).text),
                                              "email": "e@example.test", "password": "p"})
    assert wrong.status_code == 400 and '<div class="alert" role="alert">' in wrong.text
    assert "邮箱或密码不对。连续输错 10 次会锁 15 分钟。" in _plain(wrong.text)

    # 有公司名的只显示公司名、不露内部标识（A27）；没有公司名的（控制面还没设）照旧显示 tenant_id。
    scopes = [{"scope_id": "s1", "tenant_id": "example-world-02", "company_name": "示例公司（ExampleCo）",
               "display_name": "p", "access_level": "full"},
              {"scope_id": "s2", "tenant_id": "t2", "company_name": None, "display_name": "p", "access_level": "read"},
              {"scope_id": "s3", "tenant_id": "t3", "company_name": "A&<b>B", "display_name": "p", "access_level": "read"}]
    monkeypatch.setattr(login_accounts, "check", lambda email, password, host: {"scopes": scopes, "ticket": "T"})
    choose = client.post("/oauth/login", data={**_hidden(client.get("/oauth/login", params=pending).text),
                                               "email": "e@example.test", "password": "p"})
    assert "<h1>选公司</h1>" in choose.text and '<form method="post" action="/oauth/login/scope">' in choose.text
    assert re.findall(r'<input type="radio" name="scope_id" value="(\w+)"( checked)?', choose.text) == [
        ("s1", " checked"), ("s2", ""), ("s3", "")]
    assert '<span class="name">A&amp;&lt;b&gt;B</span>' in choose.text
    assert "示例公司（ExampleCo）p · 可读可写" in _plain(choose.text) and "example-world-02" not in choose.text
    assert "t2p · 只读" in _plain(choose.text) and "授权码将送到" not in _plain(choose.text)
    assert [name for name, _ in fake] == ["prepare"]  # 只到确认页；本机那几次没落码


@pytest.mark.parametrize("path", ["/oauth/login", "/oauth/setup"])
@pytest.mark.parametrize("redirect", ["https://attacker.example/cb", "http://127.0.0.1:51234/oauth/callback"])
def test_an_unavailable_store_after_the_password_answers_503_not_500(fake, monkeypatch, path, redirect):
    def unavailable(*args):
        raise oauth_routes.GovernedError("EVIDENCE_UNAVAILABLE", "Login is unavailable.")
    monkeypatch.setattr(login_accounts, "consent_prepare", unavailable)
    monkeypatch.setattr(login_accounts, "authorize", unavailable)
    monkeypatch.setattr(login_accounts, "setup", lambda invite, password, host: {"email": "e@example.test"})
    client = TestClient(Starlette(routes=oauth_routes.routes(PUBLIC)), base_url=PUBLIC, follow_redirects=False,
                        raise_server_exceptions=False)
    page = client.get(path, params=_pending("evil" if redirect.startswith("https") else "loop", redirect))
    password = "synthetic correct horse battery"
    answer = client.post(path, data={**_hidden(page.text), "email": "e@example.test", "password": password,
                                     "invite": "i", "again": password})
    assert answer.status_code == 503 and "world 暂时不可用" in answer.text and "location" not in answer.headers
