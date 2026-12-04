"""Client ID Metadata Documents（CIMD，草案 draft-ietf-oauth-client-id-metadata-document-03）的抓取与校验，白名单模式
（#42，ADR-0017 2026-12-04 补记）。这里只回答「这个 https 地址能不能当 client_id、它的文档是什么」，不碰库；
什么时候抓、抓到的写不写库由 oauth_routes 定（只在 /authorize 抓）。

- 白名单：WORLD_CIMD_HOSTS，逗号分隔的主机名；没设是 claude.ai、chatgpt.com，设成空串就关掉。名单外的地址不解析、不外连。
- SSRF：只解析一次，所有地址都要是全局单播（内嵌 IPv4 的取出来再判，NAT64 一类自己拦）；连检查过的第一个地址，
  Host 头与 SNI 写原主机名、证书按原主机名核。只许 https 与 443，不跟随跳转，不走代理，不带 cookie；
  连接 3 秒、整个抓取 5 秒；只读 5 KB，不接受压缩编码（免得 5 KB 解压成很大）。
- 缓存时长按 Cache-Control 夹到 5 分钟到 24 小时。失败分偶发（5xx、429、超时、连不上）与确定两种，偶发的可以用旧缓存；
  原因只写类别，不带响应内容。
- Throttle：每个 URL 一把锁，同一 URL 10 秒内只抓一次。
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
import contextlib
from dataclasses import dataclass
import ipaddress
import json
import os
import re
import socket
import ssl
import time
from typing import Literal
import unicodedata

import anyio
import httpx
from pydantic import AnyUrl, ValidationError

DEFAULT_HOSTS = frozenset({"claude.ai", "chatgpt.com"})
MAX_URL, MAX_BODY, MAX_NAME = 200, 5120, 200
MAX_REDIRECTS, MAX_REDIRECT, MAX_SCOPE = 10, 2000, 1000
CACHE_MIN, CACHE_MAX = 300, 86400
TOTAL_SECONDS, CONNECT_SECONDS = 5.0, 3.0
USER_AGENT = "world-oauth-cimd/1"
# 本机跳转地址只认这三种主机（经 AnyUrl 规范化后比），同 oauth_routes 对 /register 的要求（#34）。
_LOOPBACK_HOSTS = {"127.0.0.1", "[::1]", "localhost"}
# 主机全小写，只有字母、数字、点与连字符；端口只许不写或 443。
_NETLOC = re.compile(r"([a-z0-9.-]+)(?::443)?")
# IPv6 只认全局单播 2000::/3：is_global 也会放过 IPv4 兼容（::/96）、IPv4 转换（::ffff:0:0:0/96）、NAT64、
# 废弃的站点本地（fec0::/10）、SRv6（5f00::/16）这类会落到别处的段，它们都不在 2000::/3 里。
_GLOBAL_UNICAST_V6 = ipaddress.ip_network("2000::/3")

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Reason = Literal["url", "resolve", "address", "timeout", "transport", "status", "redirect", "size", "encoding", "document"]
Resolve = Callable[[str], Awaitable[list[tuple[str, int]]]]


@dataclass(frozen=True)
class Document:
    """核过、规范化的文档，与按 Cache-Control 算出的缓存秒数。"""
    client_info: dict
    cache_seconds: int


@dataclass(frozen=True)
class Failure:
    """transient 为真的是偶发失败，可以照用旧缓存；reason 只是类别。"""
    transient: bool
    reason: Reason


def hosts() -> frozenset[str]:
    """白名单：WORLD_CIMD_HOSTS 没设是默认两家，设成空串是空（关掉 CIMD）。"""
    value = os.environ.get("WORLD_CIMD_HOSTS")
    if value is None:
        return DEFAULT_HOSTS
    return frozenset(host.strip().lower() for host in value.split(",") if host.strip())


def client_id_url(value: str, issuer: str) -> str | None:
    """能当 client_id 的 https 地址答它的主机，不能的答 None。规则见草案 §3，另加本服务的：只许 443、主机在白名单里。"""
    if (len(value) > MAX_URL or not value.startswith("https://") or value == issuer
            or any(not "!" <= ch <= "~" for ch in value) or "?" in value or "#" in value):
        return None
    netloc, _, path = value[len("https://"):].partition("/")
    match = _NETLOC.fullmatch(netloc)
    if match is None or match.group(1) not in hosts() or not path:
        return None
    if any(re.sub("%2e", ".", segment, flags=re.IGNORECASE) in (".", "..") for segment in path.split("/")):
        return None
    return match.group(1)


def address_ok(ip: Address) -> bool:
    """可以连的地址：全局单播；内嵌 IPv4 的（映射、6to4、Teredo）按内嵌的那个再判。"""
    if not ip.is_global or ip.is_multicast:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip not in _GLOBAL_UNICAST_V6 and ip.ipv4_mapped is None:
            return False
        embedded = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if embedded is not None:
            return address_ok(embedded)
    return True


def _redirect(uri: object) -> str | None:
    """文档里的一个跳转地址：https，或本机主机的 http；不带 fragment。答 AnyUrl 规范化后的写法，同 DCR 落库的样子。"""
    if not isinstance(uri, str) or len(uri) > MAX_REDIRECT or "#" in uri:
        return None
    try:
        parsed = AnyUrl(uri)
    except ValidationError:
        return None
    if parsed.scheme == "https" or (parsed.scheme == "http" and parsed.host in _LOOPBACK_HOSTS):
        return str(parsed)
    return None


def _has(values: object, wanted: str) -> bool:
    return isinstance(values, list) and wanted in values


def _public_methods(methods: object) -> bool:
    """草案 §4.1、§5：写了复数的认证方式，就要从里面选得出 none，也不许列共享密钥一类（client_secret_*）。"""
    return (isinstance(methods, list) and "none" in methods
            and not any(not isinstance(method, str) or method.startswith("client_secret") for method in methods))


def validate(url: str, body: bytes) -> dict | None:
    """文档合格就答规范化的一份（只留下面这几项与 scope），不合格答 None。world 只支持 public client：认证方式只收不写或 none。"""
    try:
        document = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(document, dict) or document.get("client_id") != url:
        return None
    name = document.get("client_name")
    name = ("".join(ch for ch in name if unicodedata.category(ch) not in ("Cc", "Cf")).strip()[:MAX_NAME]
            if isinstance(name, str) else "")
    redirects = document.get("redirect_uris")
    if (not name or not isinstance(redirects, list) or not 1 <= len(redirects) <= MAX_REDIRECTS
            or document.get("token_endpoint_auth_method", "none") != "none"
            or not _public_methods(document.get("token_endpoint_auth_methods_supported", ["none"]))
            or "client_secret" in document or "client_secret_expires_at" in document
            or not _has(document.get("grant_types", ["authorization_code"]), "authorization_code")
            or not _has(document.get("response_types", ["code"]), "code")):
        return None
    normalized = [_redirect(uri) for uri in redirects]
    if None in normalized:
        return None
    kept = {"client_id": url, "client_name": name, "redirect_uris": normalized, "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code"], "response_types": ["code"]}
    # mcp 库在 /authorize 要求请求里的 scope 都在登记的 scope 里（DCR 存的是客户端自报的那份）：文档写了就照留，
    # 不然声明了 scope 的客户端会被答 invalid_scope。world 不按 scope 发权限。只留可见 ASCII 与空格、不超过 1000 字的。
    scope = document.get("scope")
    if isinstance(scope, str) and scope.strip() and len(scope) <= MAX_SCOPE and all(" " <= ch <= "~" for ch in scope):
        kept["scope"] = scope
    return kept


def cache_seconds(cache_control: str | None) -> int:
    """按 max-age 夹到 5 分钟到 24 小时；no-store、no-cache、没有 max-age 都按下限。"""
    seconds = None
    for directive in (cache_control or "").split(","):
        name, _, value = directive.partition("=")
        name, value = name.strip().lower(), value.strip().strip('"')
        if name in ("no-store", "no-cache"):
            return CACHE_MIN
        if name == "max-age" and seconds is None:
            seconds = (CACHE_MAX if len(value) > 9 else int(value)) if re.fullmatch(r"[0-9]+", value) else CACHE_MIN
    return CACHE_MIN if seconds is None else min(max(seconds, CACHE_MIN), CACHE_MAX)


async def _resolve(host: str) -> list[tuple[str, int]]:
    return [(info[4][0], info[4][1]) for info in await anyio.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]


async def fetch(url: str, issuer: str, *, resolve: Resolve = _resolve, transport: httpx.AsyncBaseTransport | None = None,
                verify: ssl.SSLContext | bool = True, address_ok: Callable[[Address], bool] = address_ok,
                deadline: float = TOTAL_SECONDS) -> Document | Failure:
    """抓一次 client_id 的文档。resolve、transport、verify、address_ok 与 deadline 只给测试换。"""
    host = client_id_url(url, issuer)
    if host is None:
        return Failure(False, "url")
    try:
        with anyio.fail_after(deadline):
            return await _fetch(url, host, resolve, transport, verify, address_ok)
    except TimeoutError:
        return Failure(True, "timeout")


async def _fetch(url: str, host: str, resolve: Resolve, transport: httpx.AsyncBaseTransport | None,
                 verify: ssl.SSLContext | bool, address_ok: Callable[[Address], bool]) -> Document | Failure:
    try:
        resolved = await resolve(host)
    except OSError:
        return Failure(True, "resolve")
    try:
        addresses = [(ipaddress.ip_address(ip), port) for ip, port in resolved]
    except ValueError:
        return Failure(False, "address")
    if not addresses or not all(address_ok(ip) for ip, _ in addresses):
        return Failure(False, "address")
    ip, port = addresses[0]
    path = url[url.index("/", len("https://")):]
    target = f"https://{f'[{ip}]' if ip.version == 6 else ip}:{port}{path}"
    headers = {"Host": host, "Accept": "application/json", "Accept-Encoding": "identity", "User-Agent": USER_AGENT}
    try:
        async with httpx.AsyncClient(transport=transport, verify=verify, trust_env=False, follow_redirects=False,
                                     timeout=httpx.Timeout(TOTAL_SECONDS, connect=CONNECT_SECONDS)) as client:
            async with client.stream("GET", target, headers=headers, extensions={"sni_hostname": host}) as response:
                return await _read(url, response)
    except httpx.TimeoutException:
        return Failure(True, "timeout")
    except httpx.TransportError:
        return Failure(True, "transport")


async def _read(url: str, response: httpx.Response) -> Document | Failure:
    status = response.status_code
    if status != 200:
        if 300 <= status < 400:
            return Failure(False, "redirect")
        return Failure(status == 429 or status >= 500, "status")
    length = response.headers.get("content-length")
    if length is not None and (not re.fullmatch(r"[0-9]{1,9}", length.strip()) or int(length) > MAX_BODY):
        return Failure(False, "size")
    if response.headers.get("content-encoding", "identity").strip().lower() not in ("", "identity"):
        return Failure(False, "encoding")
    body = bytearray()  # 上面拒了压缩编码，aiter_bytes 不解压，读到的就是线上的字节
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > MAX_BODY:
            return Failure(False, "size")
    info = validate(url, bytes(body))
    if info is None:
        return Failure(False, "document")
    return Document(info, cache_seconds(response.headers.get("cache-control")))


class Throttle:
    """每个 URL 一把锁，记最近一次抓取的时刻与是否确定失败：同一 URL 10 秒内只抓一次，并发的请求在锁上排队；
    这 10 秒里上次是确定失败的，调用方不该再用旧缓存（refused）。
    没人在用的锁、过了 10 秒的记录随手清掉，两张表不随见过的 URL 个数一直长。"""

    def __init__(self, interval: float = 10.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.interval, self.clock = interval, clock
        self._locks: dict[str, tuple[anyio.Lock, int]] = {}
        self._fetched: dict[str, tuple[float, bool]] = {}  # URL → (抓取时刻, 是否确定失败)

    @contextlib.asynccontextmanager
    async def hold(self, url: str) -> AsyncIterator[None]:
        lock, users = self._locks.get(url) or (anyio.Lock(), 0)
        self._locks[url] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            lock, users = self._locks[url]
            if users == 1:
                del self._locks[url]
            else:
                self._locks[url] = (lock, users - 1)

    def take(self, url: str) -> bool:
        """这次可以抓：记下时刻、答 True；10 秒内抓过答 False。"""
        now = self.clock()
        self._fetched = {key: entry for key, entry in self._fetched.items() if now - entry[0] < self.interval}
        if url in self._fetched:
            return False
        self._fetched[url] = (now, False)
        return True

    def refuse(self, url: str) -> None:
        """这次抓取确定失败（不是偶发的）：10 秒内 refused 答 True。"""
        if url in self._fetched:
            self._fetched[url] = (self._fetched[url][0], True)

    def refused(self, url: str) -> bool:
        """10 秒内上次抓取是确定失败。"""
        entry = self._fetched.get(url)
        return entry is not None and entry[1] and self.clock() - entry[0] < self.interval
