"""#42 governed/cimd.py：CIMD 的地址规则、文档校验、SSRF 防护、缓存时长与限频。不连库，也不连外网：
抓取用 httpx.MockTransport 和注入的解析器，真的 TLS 连接用本机现签证书的假服务器（只听 127.0.0.1）。"""
from __future__ import annotations

import datetime
import functools
import http.server
import json
import socket
import ssl
import threading

import anyio
import httpx
import pytest

from memory_service_runtime.governed import cimd

ISSUER = "https://world.example.com"
CLAUDE = "https://claude.ai/oauth/claude-code-client-metadata"
CODEX = "https://chatgpt.com/oauth/codex/client.json"
PUBLIC_V4, PUBLIC_V6 = "8.8.8.8", "2001:4860:4860::8888"
ABSENT = object()


@pytest.fixture(autouse=True)
def default_hosts(monkeypatch):
    monkeypatch.delenv("WORLD_CIMD_HOSTS", raising=False)


def document(client_id=CLAUDE, **changes):
    """Claude Code 实际发布的那份文档的形状（评估 #36 取过）；changes 里给 ABSENT 的键去掉。"""
    base = {"client_id": client_id, "client_name": "Claude Code",
            "redirect_uris": ["http://localhost/callback", "http://127.0.0.1/callback"],
            "token_endpoint_auth_method": "none", "grant_types": ["authorization_code"], "response_types": ["code"]}
    return {key: value for key, value in {**base, **changes}.items() if value is not ABSENT}


def stored(client_id=CLAUDE, name="Claude Code", redirects=("http://localhost/callback", "http://127.0.0.1/callback"),
           **more):
    return {"client_id": client_id, "client_name": name, "redirect_uris": list(redirects),
            "token_endpoint_auth_method": "none", "grant_types": ["authorization_code"], "response_types": ["code"], **more}


def body(value) -> bytes:
    return json.dumps(value).encode()


# ---- client_id 的地址 ----------------------------------------------------------------------------------------------

URLS = [
    (CLAUDE, "claude.ai"), (CODEX, "chatgpt.com"),
    ("https://chatgpt.com/oauth/codex/0123abcd/client.json", "chatgpt.com"),
    ("https://claude.ai:443/oauth/x", "claude.ai"),
    ("https://claude.ai/a/b%2Fc", "claude.ai"), ("https://claude.ai/.well-known/x", "claude.ai"),
    ("https://claude.ai/a/.../x", "claude.ai"), ("https://claude.ai//x", "claude.ai"),
    ("https://claude.ai/" + "a" * 182, "claude.ai"),
    ("https://claude.ai/" + "a" * 183, None),  # 超过 200 字（库里 client_id 的上限）
    ("http://claude.ai/oauth/x", None), ("HTTPS://claude.ai/oauth/x", None), ("https:/claude.ai/oauth/x", None),
    ("https://Claude.ai/oauth/x", None), ("https://CLAUDE.AI/oauth/x", None),
    ("https://claude.ai", None), ("https://claude.ai/", None), ("https://claude.ai:443", None),
    ("https://claude.ai/oauth/x?a=1", None), ("https://claude.ai/oauth/x?", None),
    ("https://claude.ai/oauth/x#f", None), ("https://claude.ai/oauth/x#", None),
    ("https://user@claude.ai/oauth/x", None), ("https://user:pw@claude.ai/oauth/x", None),
    ("https://claude.ai@evil.example/oauth/x", None), ("https://claude.ai\\@evil.example/oauth/x", None),
    ("https://claude.ai:8443/oauth/x", None), ("https://claude.ai:80/oauth/x", None), ("https://claude.ai:/oauth/x", None),
    ("https://claude.ai:0443/oauth/x", None),
    ("https://evil.example/oauth/x", None), ("https://sub.claude.ai/oauth/x", None), ("https://evilclaude.ai/x", None),
    ("https://claude.ai.evil.example/oauth/x", None), ("https://claude.ai./oauth/x", None),
    ("https://xn--claude-ai/x", None), ("https://claude%2eai/x", None),
    ("https://127.0.0.1/oauth/x", None), ("https://[::1]/oauth/x", None), ("https://8.8.8.8/oauth/x", None),
    ("https://claude.ai/./x", None), ("https://claude.ai/a/../x", None), ("https://claude.ai/a/..", None),
    ("https://claude.ai/a/.", None), ("https://claude.ai/%2e%2e/x", None), ("https://claude.ai/%2E/x", None),
    ("https://claude.ai/a/.%2E/x", None), ("https://claude.ai/a/%2e./x", None),
    ("https://claude.ai/a b", None), ("https://claude.ai/a\tb", None), ("https://claude.ai/x\n", None),
    ("https://claude.ai/café", None), ("https://clаude.ai/x", None), (" https://claude.ai/x", None), ("", None),
]


@pytest.mark.parametrize(("url", "host"), URLS)
def test_only_https_urls_on_the_allowlisted_hosts_can_be_client_ids(url, host):
    assert cimd.client_id_url(url, ISSUER) == host


def test_the_allowlist_comes_from_the_environment_and_an_empty_one_turns_cimd_off(monkeypatch):
    assert cimd.hosts() == {"claude.ai", "chatgpt.com"}
    monkeypatch.setenv("WORLD_CIMD_HOSTS", " Claude.AI , , example.org ")
    assert cimd.hosts() == {"claude.ai", "example.org"}
    assert cimd.client_id_url("https://example.org/client.json", ISSUER) == "example.org"
    assert cimd.client_id_url(CODEX, ISSUER) is None
    monkeypatch.setenv("WORLD_CIMD_HOSTS", "")
    assert cimd.hosts() == frozenset()
    assert cimd.client_id_url(CLAUDE, ISSUER) is None


def test_a_client_id_equal_to_this_servers_issuer_is_refused(monkeypatch):
    monkeypatch.setenv("WORLD_CIMD_HOSTS", "world.example.com")
    assert cimd.client_id_url("https://world.example.com/client.json", "https://world.example.com/client.json") is None
    assert cimd.client_id_url("https://world.example.com/client.json", ISSUER) == "world.example.com"


# ---- 地址 ----------------------------------------------------------------------------------------------------------

ADDRESSES = [
    ("8.8.8.8", True), ("2001:4860:4860::8888", True), ("::ffff:8.8.8.8", True),
    # 私网、回环、本网、共享地址（CGNAT）、链路本地（含云的元数据地址）、文档与测试网段、保留、广播、多播。
    ("10.0.0.1", False), ("172.16.0.1", False), ("172.31.255.255", False), ("192.168.1.1", False),
    ("127.0.0.1", False), ("127.1.2.3", False), ("0.0.0.0", False), ("100.64.0.1", False), ("169.254.169.254", False),
    ("192.0.2.1", False), ("198.51.100.1", False), ("203.0.113.1", False), ("198.18.0.1", False), ("240.0.0.1", False),
    ("255.255.255.255", False), ("224.0.0.1", False), ("239.255.255.250", False),
    ("::1", False), ("::", False), ("fe80::1", False), ("fc00::1", False), ("fd12:3456::1", False),
    ("ff02::1", False), ("ff0e::1", False), ("2001:db8::1", False), ("100::1", False),
    # 内嵌 IPv4 的：映射、6to4、Teredo 按内嵌的判；IPv4 兼容、IPv4 转换与 NAT64 直接拒（is_global 会放过它们）。
    ("::ffff:127.0.0.1", False), ("::ffff:10.0.0.1", False), ("::ffff:169.254.169.254", False), ("::ffff:224.0.0.1", False),
    ("2002:a00:1::1", False), ("2002:7f00:1::1", False), ("2002:808:808::1", False),
    ("2001:0:4136:e378:8000:63bf:3fff:fdd2", False),
    ("::127.0.0.1", False), ("::8.8.8.8", False), ("::ffff:0:a00:1", False), ("::ffff:0:808:808", False),
    ("64:ff9b::a00:1", False), ("64:ff9b::808:808", False), ("64:ff9b:1::a00:1", False),
    # IPv6 只认全局单播 2000::/3：废弃的站点本地、SRv6 等段 is_global 也会放过（#46 核验发现）。
    ("fec0::1", False), ("fec0::a00:1", False), ("5f00::1", False), ("4000::1", False), ("2a00:1450:4001::1", True),
]


@pytest.mark.parametrize(("address", "allowed"), ADDRESSES)
def test_only_global_unicast_addresses_may_be_fetched(address, allowed):
    import ipaddress
    assert cimd.address_ok(ipaddress.ip_address(address)) is allowed


# ---- 文档 ----------------------------------------------------------------------------------------------------------

GOOD = [
    (document(), stored()),
    (document(token_endpoint_auth_method=ABSENT, grant_types=ABSENT, response_types=ABSENT), stored()),
    (document(grant_types=["authorization_code", "refresh_token"], response_types=["code", "token"]), stored()),
    (document(client_uri="https://claude.ai", logo_uri="https://claude.ai/logo.png", software_id="y", jwks={"keys": []}),
     stored()),
    # scope 是字符串才留（mcp 库在 /authorize 按它核请求里的 scope）；别的写法去掉，文档照收。
    (document(scope="openid world:read"), stored(scope="openid world:read")),
    *((document(scope=value), stored()) for value in (["x"], 1, "", "  ", "a\nb", "\u00e9", "x" * 1001)),
    (document(client_name="Claude\x00 Code\n\u0085"), stored()),
    (document(client_name="Claude\u202e Code\u200b"), stored()),  # 方向控制、零宽这类格式符也去掉
    # 草案 §5：写了 token_endpoint_auth_methods_supported 就要从里面选得出 none。
    *((document(token_endpoint_auth_methods_supported=value), stored()) for value in (["none"], ["none", "private_key_jwt"])),
    (document(client_name="  长" * 150), stored(name=("  长" * 150).strip()[:200])),
    (document(redirect_uris=["https://claude.ai/api/mcp/auth_callback", "http://[::1]:3118/cb", "http://LOCALHOST/cb"]),
     stored(redirects=("https://claude.ai/api/mcp/auth_callback", "http://[::1]:3118/cb", "http://localhost/cb"))),
    (document(redirect_uris=[f"http://127.0.0.1/cb{index}" for index in range(10)]),
     stored(redirects=[f"http://127.0.0.1/cb{index}" for index in range(10)])),
]


@pytest.mark.parametrize(("value", "expected"), GOOD)
def test_a_good_document_is_kept_in_a_normalised_form_with_only_the_fields_world_uses(value, expected):
    assert cimd.validate(CLAUDE, body(value)) == expected


BAD = [
    b"", b"not json", b"\xff\xfe{}", body([document()]), body("x"), body(None), b"[" * 3000 + b"]" * 3000,
    # client_id 与地址逐字相同。
    body(document(client_id=CLAUDE + "/")), body(document(client_id="https://Claude.ai/oauth/claude-code-client-metadata")),
    body(document(client_id=ABSENT)), body(document(client_id=None)),
    body(document(client_name=ABSENT)), body(document(client_name="")), body(document(client_name="  \x00\n ")),
    body(document(client_name=123)), body(document(client_name=None)),
    body(document(redirect_uris=ABSENT)), body(document(redirect_uris=[])), body(document(redirect_uris="http://localhost/callback")),
    body(document(redirect_uris=[f"http://127.0.0.1/cb{index}" for index in range(11)])),
    *(body(document(redirect_uris=[uri])) for uri in (
        123, None, "http://evil.example/cb", "http://localhost.evil.example/cb", "http://127.0.0.2/cb",
        "claude://claude.ai/callback", "javascript:alert(1)", "ftp://claude.ai/cb", "not a url",
        "https://claude.ai/cb#frag", "https://claude.ai/cb#", "https://claude.ai/" + "a" * 2000)),
    # world 只支持 public client：认证方式只收不写或 none，任何秘密都不许出现。
    *(body(document(token_endpoint_auth_method=method))
      for method in ("client_secret_basic", "client_secret_post", "private_key_jwt", "tls_client_auth", None, "")),
    body(document(client_secret="s")), body(document(client_secret=None)), body(document(client_secret_expires_at=0)),
    # 草案 §4.1、§5：复数的认证方式里不许有共享密钥一类，也得选得出 none。
    *(body(document(token_endpoint_auth_methods_supported=value)) for value in (
        ["client_secret_basic"], ["private_key_jwt"], ["none", "client_secret_post"], [], "none", None, [None])),
    *(body(document(grant_types=value)) for value in (["refresh_token"], [], "authorization_code", None)),
    *(body(document(response_types=value)) for value in (["token"], [], "code", None)),
]


@pytest.mark.parametrize("value", BAD)
def test_a_bad_document_is_refused(value):
    assert cimd.validate(CLAUDE, value) is None


# ---- 缓存时长 --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("header", "seconds"), [
    (None, 300), ("", 300), ("max-age=300", 300), ("max-age=3600", 3600), ("public, max-age=600", 600),
    ("MAX-AGE=900", 900), ('max-age="900"', 900), ("max-age=10", 300), ("max-age=0", 300), ("max-age=86400", 86400),
    ("max-age=604800", 86400), ("max-age=" + "9" * 40, 86400), ("max-age=900, max-age=60", 900),
    ("no-store", 300), ("no-cache", 300), ("max-age=900, no-store", 300), ('no-cache="set-cookie", max-age=900', 300),
    ("private", 300), ("s-maxage=900", 300), ("max-age=-5", 300), ("max-age=abc", 300), ("max-age=", 300),
    ("max-age=1e3", 300), ("max-age=²", 300),
])
def test_the_cache_follows_max_age_between_5_minutes_and_a_day(header, seconds):
    assert cimd.cache_seconds(header) == seconds


# ---- 抓取（MockTransport 与注入的解析器）----------------------------------------------------------------------------

def resolver(*answers):
    """每次调用依次答下一组地址（用完了一直答最后一组），记下被问了几次。"""
    calls = []

    async def resolve(host):
        calls.append(host)
        return list(answers[min(len(calls), len(answers)) - 1])
    resolve.calls = calls
    return resolve


class Server:
    """MockTransport 的处理器：记下收到的请求，答给定的回复。"""

    def __init__(self, respond):
        self.requests, self.respond = [], respond

    async def __call__(self, request):
        self.requests.append(request)
        answer = self.respond(request)
        return await answer if hasattr(answer, "__await__") else answer

    @property
    def transport(self):
        return httpx.MockTransport(self)


def fetch(url=CLAUDE, **kwargs):
    kwargs.setdefault("resolve", resolver([(PUBLIC_V4, 443)]))
    return anyio.run(functools.partial(cimd.fetch, url, ISSUER, **kwargs))


def ok(request):
    return httpx.Response(200, json=document(), headers={"Cache-Control": "max-age=3600", "Set-Cookie": "seen=1"})


def test_a_good_document_comes_from_the_checked_address_with_only_the_fixed_headers():
    server, resolve = Server(ok), resolver([(PUBLIC_V4, 443), (PUBLIC_V6, 443)])
    assert fetch(resolve=resolve, transport=server.transport) == cimd.Document(stored(), 3600)
    [request] = server.requests
    assert resolve.calls == ["claude.ai"]
    assert (request.method, request.url.scheme, request.url.host, request.url.port, request.url.path) == (
        "GET", "https", PUBLIC_V4, None, "/oauth/claude-code-client-metadata")
    assert request.headers["host"] == "claude.ai" and request.extensions["sni_hostname"] == "claude.ai"
    assert {name.lower() for name in request.headers} == {"host", "accept", "accept-encoding", "user-agent", "connection"}
    assert (request.headers["accept"], request.headers["accept-encoding"]) == ("application/json", "identity")
    assert request.headers["user-agent"] == cimd.USER_AGENT and "cookie" not in request.headers


def test_an_ipv6_first_answer_is_connected_by_its_literal_address():
    server = Server(ok)
    assert isinstance(fetch(resolve=resolver([(PUBLIC_V6, 443), (PUBLIC_V4, 443)]), transport=server.transport),
                      cimd.Document)
    [request] = server.requests
    assert request.url.host == PUBLIC_V6 and request.headers["host"] == "claude.ai"
    assert request.extensions["sni_hostname"] == "claude.ai"


def test_dns_is_asked_once_so_a_rebinding_answer_never_becomes_the_connection():
    server, resolve = Server(ok), resolver([(PUBLIC_V4, 443)], [("127.0.0.1", 443)], [("10.0.0.1", 443)])
    assert isinstance(fetch(resolve=resolve, transport=server.transport), cimd.Document)
    assert resolve.calls == ["claude.ai"] and [request.url.host for request in server.requests] == [PUBLIC_V4]


@pytest.mark.parametrize("answers", [
    [("127.0.0.1", 443)], [("10.0.0.1", 443)], [("169.254.169.254", 443)], [("100.64.0.1", 443)], [("::1", 443)],
    [("fe80::1", 443)], [("fd00::1", 443)], [("::ffff:127.0.0.1", 443)], [("::ffff:10.0.0.1", 443)],
    [("64:ff9b::a00:1", 443)], [("2002:a00:1::1", 443)], [("224.0.0.1", 443)],
    [(PUBLIC_V4, 443), ("10.0.0.1", 443)], [(PUBLIC_V6, 443), ("::1", 443)], [("10.0.0.1", 443), (PUBLIC_V4, 443)],
    [], [("not-an-address", 443)],
])
def test_any_address_that_is_not_global_unicast_stops_the_fetch_before_a_connection(answers):
    server = Server(ok)
    assert fetch(resolve=resolver(answers), transport=server.transport) == cimd.Failure(False, "address")
    assert server.requests == []


def test_a_resolver_error_is_transient():
    async def broken(host):
        raise socket.gaierror(socket.EAI_AGAIN, "temporary failure in name resolution")
    server = Server(ok)
    assert fetch(resolve=broken, transport=server.transport) == cimd.Failure(True, "resolve")
    assert server.requests == []


@pytest.mark.parametrize("url", ["https://evil.example/client.json", "https://127.0.0.1/client.json",
                                 "https://claude.ai:8443/x", "http://claude.ai/x", "https://claude.ai/x?a=1"])
def test_a_url_off_the_allowlist_is_neither_resolved_nor_requested(url):
    server, resolve = Server(ok), resolver([(PUBLIC_V4, 443)])
    assert fetch(url, resolve=resolve, transport=server.transport) == cimd.Failure(False, "url")
    assert resolve.calls == [] and server.requests == []


def test_an_empty_allowlist_fetches_nothing(monkeypatch):
    monkeypatch.setenv("WORLD_CIMD_HOSTS", "")
    server, resolve = Server(ok), resolver([(PUBLIC_V4, 443)])
    assert fetch(resolve=resolve, transport=server.transport) == cimd.Failure(False, "url")
    assert resolve.calls == [] and server.requests == []


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_refused_and_not_followed(status):
    server = Server(lambda request: httpx.Response(status, headers={"Location": CLAUDE + "-moved"}))
    assert fetch(transport=server.transport) == cimd.Failure(False, "redirect")
    assert len(server.requests) == 1


@pytest.mark.parametrize(("status", "transient"), [
    (500, True), (502, True), (503, True), (504, True), (429, True),
    (400, False), (401, False), (403, False), (404, False), (410, False), (201, False), (204, False),
])
def test_server_errors_and_429_are_transient_and_other_statuses_are_not(status, transient):
    server = Server(lambda request: httpx.Response(status, json=document()))
    assert fetch(transport=server.transport) == cimd.Failure(transient, "status")


class Body(httpx.AsyncByteStream):
    """分块给出的响应体，记下实际被读走了几块。"""

    def __init__(self, chunks):
        self.chunks, self.read = chunks, 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.read += 1
            yield chunk


def test_a_declared_length_over_5_kb_is_refused_before_reading():
    stream = Body([body(document())])
    server = Server(lambda request: httpx.Response(200, headers={"Content-Length": "5121"}, stream=stream))
    assert fetch(transport=server.transport) == cimd.Failure(False, "size")
    assert stream.read == 0


@pytest.mark.parametrize("headers", [{"Content-Length": "100"}, {"Transfer-Encoding": "chunked"}, {}])
def test_a_body_over_5_kb_is_refused_whatever_the_headers_say(headers):
    stream = Body([b"x" * 1000] * 50)
    server = Server(lambda request: httpx.Response(200, headers=headers, stream=stream))
    assert fetch(transport=server.transport) == cimd.Failure(False, "size")
    assert stream.read == 6  # 读到第 6 块就超过 5120 字节，后面的不再读


def test_a_document_of_exactly_5_kb_is_accepted():
    padded = document(software_statement="")
    padded["software_statement"] = "x" * (cimd.MAX_BODY - len(body(padded)))
    assert len(body(padded)) == cimd.MAX_BODY
    server = Server(lambda request: httpx.Response(200, stream=Body([body(padded)[:2000], body(padded)[2000:]])))
    assert fetch(transport=server.transport) == cimd.Document(stored(), 300)


@pytest.mark.parametrize("encoding", ["gzip", "br", "deflate", "zstd"])
def test_a_compressed_body_is_refused_without_reading_it(encoding):
    stream = Body([b"\x1f\x8b" + b"\x00" * 64])
    server = Server(lambda request: httpx.Response(200, headers={"Content-Encoding": encoding}, stream=stream))
    assert fetch(transport=server.transport) == cimd.Failure(False, "encoding")
    assert stream.read == 0


def test_a_slow_server_or_resolver_times_out_as_a_transient_failure():
    async def slow(request):
        await anyio.sleep(10)
        return ok(request)

    async def slow_resolve(host):
        await anyio.sleep(10)
        return [(PUBLIC_V4, 443)]
    assert fetch(transport=Server(slow).transport, deadline=0.2) == cimd.Failure(True, "timeout")
    assert fetch(resolve=slow_resolve, transport=Server(ok).transport, deadline=0.2) == cimd.Failure(True, "timeout")
    assert cimd.TOTAL_SECONDS == 5 and cimd.CONNECT_SECONDS == 3


@pytest.mark.parametrize(("error", "reason"), [
    (httpx.ConnectError("refused"), "transport"), (httpx.RemoteProtocolError("bad"), "transport"),
    (httpx.ConnectTimeout("slow"), "timeout"), (httpx.ReadTimeout("slow"), "timeout"),
])
def test_transport_errors_are_transient(error, reason):
    def raise_(request):
        raise error
    assert fetch(transport=Server(raise_).transport) == cimd.Failure(True, reason)


def test_an_invalid_document_is_a_definite_failure_and_its_content_is_not_echoed():
    server = Server(lambda request: httpx.Response(200, json=document(client_id=CODEX, client_name="<secret>")))
    failure = fetch(transport=server.transport)
    assert failure == cimd.Failure(False, "document") and "secret" not in repr(failure)


def test_the_cache_control_header_sets_the_cache_seconds():
    server = Server(lambda request: httpx.Response(200, json=document(), headers={"Cache-Control": "max-age=60"}))
    assert fetch(transport=server.transport) == cimd.Document(stored(), 300)


# ---- 限频 ----------------------------------------------------------------------------------------------------------

def test_the_throttle_lets_one_url_be_fetched_at_most_once_in_10_seconds():
    now = [1000.0]
    throttle = cimd.Throttle(clock=lambda: now[0])
    assert throttle.take(CLAUDE) is True and throttle.take(CLAUDE) is False and throttle.take(CODEX) is True
    now[0] += 9.9
    assert throttle.take(CLAUDE) is False
    now[0] += 0.1
    assert throttle.take(CLAUDE) is True and throttle.take(CLAUDE) is False


def test_the_throttle_queues_concurrent_requests_for_one_url_only():
    order = []

    async def main():
        throttle = cimd.Throttle()

        async def one(url, name, delay):
            async with throttle.hold(url):
                order.append(f"{name} in")
                await anyio.sleep(delay)
                order.append(f"{name} out")
        async with anyio.create_task_group() as group:
            group.start_soon(one, CLAUDE, "a", 0.1)
            await anyio.sleep(0.02)
            group.start_soon(one, CLAUDE, "b", 0)
            group.start_soon(one, CODEX, "c", 0)
        async with throttle.hold(CLAUDE):  # 用完的锁不留着挡后来的人
            order.append("d in")
    anyio.run(main)
    assert order.index("a out") < order.index("b in")
    assert order.index("c out") < order.index("a out")
    assert order[-1] == "d in"


def test_the_throttle_forgets_idle_urls_so_its_tables_do_not_grow_with_every_url_seen():
    """名单里的主机下路径随便写：每个新 URL 都会进表，用完的锁和过了 10 秒的时刻要清掉，内存才有上限。"""
    now = [0.0]
    throttle = cimd.Throttle(clock=lambda: now[0])

    async def main():
        for index in range(100):
            async with throttle.hold(f"{CLAUDE}-{index}"):
                assert throttle.take(f"{CLAUDE}-{index}")
    anyio.run(main)
    assert throttle._locks == {}
    now[0] += 10
    assert throttle.take(CODEX) and list(throttle._fetched) == [CODEX]


# ---- 真的 TLS 连接 ----------------------------------------------------------------------------------------------------

def _certificates(directory, name):
    """现签一张 CA 和一张 SAN 为 name 的服务器证书，答 (CA 文件, 证书文件, 私钥文件)。"""
    x509 = pytest.importorskip("cryptography.x509")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    now = datetime.datetime.now(datetime.UTC)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "world test CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(hours=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(ca_key, hashes.SHA256()))
    leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(2).not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False).sign(ca_key, hashes.SHA256()))
    paths = directory / "ca.pem", directory / "leaf.pem", directory / "key.pem"
    paths[0].write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    paths[1].write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    paths[2].write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return paths


@pytest.fixture
def tls_server(tmp_path):
    """只听 127.0.0.1 的 HTTPS 假服务器，证书是 claude.ai 的；答 Claude Code 的文档，记下收到的请求头。"""
    ca, leaf, key = _certificates(tmp_path, "claude.ai")
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append({"path": self.path, "host": self.headers.get("Host"), "cookie": self.headers.get("Cookie"),
                         "accept": self.headers.get("Accept")})
            payload = body(document())
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(leaf, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], ssl.create_default_context(cafile=str(ca)), seen
    finally:
        server.shutdown()
        server.server_close()


def test_a_real_tls_fetch_is_pinned_to_the_checked_address_verifies_the_name_and_ignores_proxies(tls_server, monkeypatch):
    port, trusted, seen = tls_server
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")  # 没人听的端口：要是走了代理就连不上

    def loopback_allowed(ip):  # 假服务器在回环上；地址规则另有用例
        return True

    resolve = resolver([("127.0.0.1", port)])
    result = fetch(resolve=resolve, verify=trusted, address_ok=loopback_allowed)
    assert result == cimd.Document(stored(), 300)
    assert seen == [{"path": "/oauth/claude-code-client-metadata", "host": "claude.ai", "cookie": None,
                     "accept": "application/json"}]
    # 证书不是这个主机名的：握手失败，算偶发，服务器收不到请求。
    assert fetch(CODEX, resolve=resolver([("127.0.0.1", port)]), verify=trusted,
                 address_ok=loopback_allowed) == cimd.Failure(True, "transport")
    # 不信任这张 CA（默认的证书库）：同样连不上。
    assert fetch(resolve=resolver([("127.0.0.1", port)]), address_ok=loopback_allowed) == cimd.Failure(True, "transport")
    # 默认的地址规则拦下回环，连接之前就停了。
    assert fetch(resolve=resolver([("127.0.0.1", port)]), verify=trusted) == cimd.Failure(False, "address")
    assert len(seen) == 1


def test_throttle_remembers_a_definite_failure_for_its_window():
    now = [0.0]
    throttle = cimd.Throttle(clock=lambda: now[0])
    assert throttle.take(CLAUDE) and not throttle.refused(CLAUDE)
    throttle.refuse(CLAUDE)
    assert throttle.refused(CLAUDE) and not throttle.take(CLAUDE)
    now[0] = 10.0
    assert not throttle.refused(CLAUDE) and throttle.take(CLAUDE) and not throttle.refused(CLAUDE)
