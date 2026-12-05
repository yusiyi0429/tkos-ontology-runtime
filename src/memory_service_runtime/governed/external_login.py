"""用 Google、Microsoft 账号登录（ADR-0032，#50）：world 登录页上和密码平级的另一种凭据，本模块只管向提供方核身份。

- 一份通用的 OpenID Connect 授权码流程，两家的差别都在 PROVIDERS 这张表里：发现文档地址、怎么核 iss、拿哪个声明当不变 id。
  Google 是 (iss, sub)；Microsoft 是 (iss, oid)，iss 必须是 https://login.microsoftonline.com/{tid}/v2.0、tid 取这枚
  令牌自己的，授权地址用 /common（个人账号和公司、学校账号都收）。email、preferred_username 会变，只给「第一次使用」预填邮箱。
- 配置：WORLD_GOOGLE_CLIENT_ID、WORLD_GOOGLE_CLIENT_SECRET（或 _FILE），WORLD_MICROSOFT_CLIENT_ID、
  WORLD_MICROSOFT_CLIENT_SECRET（或 _FILE），加上 WORLD_PUBLIC_URL（回调是 <对外地址>/oauth/<家>/callback）。哪家缺一项
  就当那家没开，登录页不出那家的按钮。
- 授权码换令牌带 client_secret 与 PKCE（S256）的 code_verifier；id_token 只认 RS256，按发现文档里 jwks_uri 的公钥验签，
  核 iss、aud、exp、iat、nonce，有 azp 时它须是本应用。发现文档与公钥缓存在进程里，遇到不认识的 kid 重取一次公钥。
- 令牌只在这一次调用里用，不返回、不落库、不进日志；提供方的出错正文也不往外带。超时 5 秒，不重试，不降级。
  失败只分两类：提供方不可用或答得不对（EXTERNAL_UNAVAILABLE），提供方拒了或令牌没核过（EXTERNAL_REFUSED）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import base64
import hashlib
import os
import re
import secrets
import time
from typing import Any, Callable
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from memory_service_runtime.config import RuntimeConfigError, env_value

HTTP = httpx.Client
SCOPE = "openid email profile"
_CACHE_SECONDS = 3600
_TENANT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class ExternalLoginFailure(RuntimeError):
    """code 是 gov_login_external 认得的失败：EXTERNAL_UNAVAILABLE、EXTERNAL_REFUSED。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _google_issuer(claims: dict[str, Any]) -> str | None:
    """Google 的 iss 有带不带 https:// 两种写法，存库时规范成带的那个。"""
    return "https://accounts.google.com" if claims.get("iss") in ("https://accounts.google.com",
                                                                 "accounts.google.com") else None


def _microsoft_issuer(claims: dict[str, Any]) -> str | None:
    """/common 签的令牌，iss 随登录的租户变：只认和这枚令牌自己的 tid 对得上的那一个。"""
    tenant = claims.get("tid")
    if not isinstance(tenant, str) or not _TENANT.fullmatch(tenant):
        return None
    issuer = f"https://login.microsoftonline.com/{tenant}/v2.0"
    return issuer if claims.get("iss") == issuer else None


@dataclass(frozen=True)
class Provider:
    name: str            # 路径与库里的 provider
    label: str           # 页面上的名字
    env: str             # WORLD_<env>_CLIENT_ID 等配置的前缀
    discovery: str       # OpenID Connect 发现文档
    issuer: Callable[[dict[str, Any]], str | None]  # 令牌的 iss 可信时答存库的 issuer，不可信答 None
    subject: str         # 当不变 id 的声明


PROVIDERS: dict[str, Provider] = {
    "google": Provider("google", "Google", "GOOGLE", "https://accounts.google.com/.well-known/openid-configuration",
                       _google_issuer, "sub"),
    "microsoft": Provider("microsoft", "Microsoft", "MICROSOFT",
                          "https://login.microsoftonline.com/common/v2.0/.well-known/openid-configuration",
                          _microsoft_issuer, "oid"),
}


@dataclass(frozen=True)
class Settings:
    provider: Provider
    client_id: str
    secret: str = field(repr=False)
    redirect_uri: str


@dataclass(frozen=True)
class Identity:
    provider: str
    issuer: str
    subject: str
    email: str | None  # 只给「第一次使用」预填，不认人


def settings(name: str) -> Settings | None:
    """开了就给配置；缺任一项、对外地址不像地址、密钥文件读不了，都当没开（None）。"""
    provider = PROVIDERS[name]
    client_id = os.environ.get(f"WORLD_{provider.env}_CLIENT_ID", "").strip()
    public = os.environ.get("WORLD_PUBLIC_URL", "").strip().rstrip("/")
    if not client_id or not public:
        return None
    parsed = urlsplit(public)
    if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.query or parsed.fragment:
        return None
    try:
        secret = env_value(f"WORLD_{provider.env}_CLIENT_SECRET")
    except RuntimeConfigError:
        return None
    return Settings(provider, client_id, secret, f"{public}/oauth/{name}/callback") if secret else None


def challenge(verifier: str) -> str:
    """PKCE S256（RFC 7636 §4.2）。"""
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")


def authorization_url(config: Settings, state: str, nonce: str, verifier: str) -> str:
    """提供方授权页的地址；授权端点取自发现文档，连不上或文档不对抛 ExternalLoginFailure。"""
    try:
        with _client() as client:
            endpoint = _discovery(client, config.provider)["authorization_endpoint"]
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        raise ExternalLoginFailure("EXTERNAL_UNAVAILABLE") from None
    return f"{endpoint}?" + urlencode({"client_id": config.client_id, "response_type": "code",
                                       "redirect_uri": config.redirect_uri, "scope": SCOPE, "state": state,
                                       "nonce": nonce, "code_challenge": challenge(verifier),
                                       "code_challenge_method": "S256"})


def identity(config: Settings, code: str, verifier: str, nonce: str) -> Identity:
    """授权码换 id_token、验过，交回外部身份。"""
    try:
        with _client() as client:
            meta = _discovery(client, config.provider)
            granted = client.post(meta["token_endpoint"], headers={"Accept": "application/json"},
                                  data={"grant_type": "authorization_code", "code": code,
                                        "redirect_uri": config.redirect_uri, "client_id": config.client_id,
                                        "client_secret": config.secret, "code_verifier": verifier})
            if granted.status_code >= 500:
                raise ExternalLoginFailure("EXTERNAL_UNAVAILABLE")
            token = _json(granted).get("id_token")
            if granted.status_code != 200 or not isinstance(token, str):
                raise ExternalLoginFailure("EXTERNAL_REFUSED")
            try:
                header = jwt.get_unverified_header(token)
            except jwt.PyJWTError:
                raise ExternalLoginFailure("EXTERNAL_REFUSED") from None
            kid = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(kid, str):
                raise ExternalLoginFailure("EXTERNAL_REFUSED")
            key = _signing_key(client, meta["jwks_uri"], kid)
    except ExternalLoginFailure:
        raise
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        raise ExternalLoginFailure("EXTERNAL_UNAVAILABLE") from None
    return _verified(config, key, token, nonce)


def _client() -> httpx.Client:
    return HTTP(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(5, connect=3))


def _json(response: httpx.Response) -> dict:
    if len(response.content) > 65536:
        raise ValueError()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError()
    return payload


_CACHE: dict[str, tuple[float, dict]] = {}


def _fetch(client: httpx.Client, url: str, fresh: bool = False) -> dict:
    """GET 一份 JSON（发现文档或公钥集），缓存一小时；fresh 时不看缓存。"""
    cached = _CACHE.get(url)
    if cached and not fresh and time.monotonic() - cached[0] < _CACHE_SECONDS:
        return cached[1]
    answered = client.get(url, headers={"Accept": "application/json"})
    if answered.status_code != 200:
        raise ValueError()
    payload = _json(answered)
    _CACHE[url] = (time.monotonic(), payload)
    return payload


def _discovery(client: httpx.Client, provider: Provider) -> dict:
    meta = _fetch(client, provider.discovery)
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not isinstance(meta.get(key), str) or urlsplit(meta[key]).scheme != "https":
            raise ValueError()
    return meta


def _signing_key(client: httpx.Client, jwks_uri: str, kid: str) -> Any:
    """kid 对应的 RSA 公钥；缓存里没有就重取一次公钥集（提供方轮换了钥匙），还没有就是令牌不对。"""
    for fresh in (False, True):
        for jwk in _fetch(client, jwks_uri, fresh).get("keys") or []:
            if isinstance(jwk, dict) and jwk.get("kid") == kid and jwk.get("kty") == "RSA" \
                    and jwk.get("use", "sig") == "sig" and jwk.get("alg", "RS256") == "RS256":
                try:
                    return jwt.PyJWK(jwk, algorithm="RS256").key
                except jwt.PyJWTError:
                    raise ExternalLoginFailure("EXTERNAL_UNAVAILABLE") from None
    raise ExternalLoginFailure("EXTERNAL_REFUSED")


def _verified(config: Settings, key: Any, token: str, nonce: str) -> Identity:
    """验签与声明：签名、aud=本应用、exp、iat 由 pyjwt 核（留 60 秒钟差），iss、nonce、azp、不变 id 在这里核。"""
    provider = config.provider
    try:
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=config.client_id, leeway=60,
                            options={"require": ["iss", "aud", "exp", "iat"]})
    except jwt.PyJWTError:
        raise ExternalLoginFailure("EXTERNAL_REFUSED") from None
    issuer, subject, said = provider.issuer(claims), claims.get(provider.subject), claims.get("nonce")
    if issuer is None or not isinstance(said, str) or not secrets.compare_digest(said, nonce) \
            or claims.get("azp", config.client_id) != config.client_id \
            or not isinstance(subject, str) or not 0 < len(subject) <= 255:
        raise ExternalLoginFailure("EXTERNAL_REFUSED")
    email = next((value for value in (claims.get("email"), claims.get("preferred_username"))
                  if isinstance(value, str) and "@" in value), None)
    return Identity(provider.name, issuer, subject, email)
