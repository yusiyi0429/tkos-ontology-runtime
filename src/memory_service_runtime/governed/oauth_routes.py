"""world 自己的 OAuth 授权服务与登录页（ADR-0017 决定二，#262）。只在设了 TKOS_WORLD_PUBLIC_URL 时挂进 API。

授权、发令牌、客户端注册与授权服务元数据用 mcp 库的处理器（PKCE、跳转地址、客户端核对都在那里）；本模块是它要的
provider，加上三张页：登录（/oauth/login）、凭邀请码设密码（/oauth/setup）、改密码（/oauth/password）。
- /authorize 核过客户端与跳转地址后转到登录页，待办的授权参数放在查询串与表单的隐藏字段里；落授权码时库再核一次
  客户端与跳转地址，所以改隐藏字段只会让自己的登录失败。
- 发出的令牌就是一枚 world 凭证（90 天），没有刷新令牌。同一人经同一 client 再登录，库在同一事务里吊销这个 client
  先前签给他的凭证（迁移 0056），别的 client 与控制面签的不动；所以每台设备登记一个长期 client，不累积有效的旧凭证。
- 登记的跳转地址是回环 IP 字面量（http://127.0.0.1、http://[::1]）时，授权请求可以换任意端口（RFC 8252 §7.3；
  1–65535、无前导零），其余部分逐字一致；localhost 与别的地址照旧逐字比；没登记跳转地址的客户端哪儿都跳不了。令牌交换仍按授权时实际用的地址逐字核对（库做）。
- /revoke（RFC 7009）只吊销呈交的这一枚，且须是这个 client 领的；未知、已吊销或别人的令牌也答 200。public client
  不带 client_secret（元数据的吊销认证方式含 none），CORS 同 /token。控制面 revoke-credential 照旧可用。
- 登录、设密码、选公司页只有表单（本人 2026-11-09 定，ADR-0017 补记）。跳转地址不是本机的（回环 IP 字面量与 localhost 之外），
  密码对了、选好 scope 以后先出确认页，写明发起请求的客户端（客户端自报的名字）和授权码要送到的 scheme://host[:port]，
  本人点“允许”才落授权码（#311）：库把待办请求绑在一张一次性的确认票据上，落码时逐项核对（迁移 0057）；点“拒绝”
  不跳往那个地址（RFC 9700 §4.11.2：不可信的跳转地址不自动跳转），只在本页说已拒绝。
  允许后网页地址照旧 303；应用自己的 scheme（如桌面端 Claude 的 claude://）浏览器交给系统去开、自己停在原页，
  所以改答一张“授权成功”页，由页面跳转把授权码交给应用。
- 表单带防伪造的令牌（同值的 cookie 与隐藏字段），页面禁止被嵌入，不缓存。
- 资源只认整个 world、/mcp 与独立本人应用 /app/mcp：令牌的受众是整个 world（ADR-0017 决定五、ADR-0018）。
"""
from __future__ import annotations

import html
import re
import secrets
import time
from typing import Any
import unicodedata
from urllib.parse import urlencode, urlsplit

import anyio
from mcp.server.auth.middleware.client_auth import AuthenticationError, ClientAuthenticator
from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError,
                                      RegistrationError, TokenError, construct_redirect_uri)
from mcp.server.auth.handlers.metadata import MetadataHandler
from mcp.server.auth.routes import REVOCATION_PATH, build_metadata, cors_middleware, create_auth_routes
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE, RequestBodyLimitMiddleware
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp.shared.inbound import MCP_PROTOCOL_VERSION_HEADER
from pydantic import AnyUrl
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route, request_response

from . import login_accounts
from .errors import GovernedError

CSRF = "tkos_login_csrf"
METADATA_PATH = "/.well-known/oauth-authorization-server"
PENDING = ("client_id", "redirect_uri", "redirect_uri_provided_explicitly", "code_challenge", "state", "resource")
_HEADERS = {"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"}
_FAILED = {"LOGIN_FAILED": "邮箱或密码不对。连续输错 10 次会锁 15 分钟。",
           "LOGIN_RATE_LIMITED": "尝试太频繁，过一分钟再试。",
           "INVITE_UNAVAILABLE": "邀请码用过、过期了，或者不是设密码用的码。找管理员重签一个。",
           "LOGIN_EXPIRED": "登录超时了，重新登录。",
           "CLIENT_UNAVAILABLE": "发起登录的客户端没登记，回到 Codex 或 Claude Code 重新连接。",
           "SCOPE_UNAVAILABLE": "这家公司现在进不去（身份停用或角色到期）。找管理员。",
           "CONSENT_REQUIRED": "这个地址要你在确认页点“允许”才发授权码，重新登录一次。"}


async def _off_loop(function, *args):
    """库与 scrypt 都是同步的：放到线程里，不卡住别的请求。"""
    return await anyio.to_thread.run_sync(lambda: function(*args))


# 回环 IP 字面量的 http 跳转地址：主机、端口（1–65535、无前导零，或没有）与其后必须以 / ? # 开头的余下部分。
# 迁移 0056 的 gov_oauth_redirect_ok 用同一个端口式子；tests/test_oauth_loopback_revocation.py 的 RAW_CASES 按原始字符串同时核两边。
_PORT = r"(?::(?:6553[0-5]|655[0-2][0-9]|65[0-4][0-9]{2}|6[0-4][0-9]{3}|[1-5][0-9]{4}|[1-9][0-9]{0,3}))?"
_LOOPBACK = re.compile(rf"^http://(127\.0\.0\.1|\[::1\]){_PORT}([/?#].*)$", re.DOTALL)


def loopback_redirect_matches(registered: str, requested: str) -> bool:
    """RFC 8252 §7.3：登记的是回环 IP 的 http 地址时，请求可以用任意端口，主机与端口之后的部分逐字相同。"""
    left, right = _LOOPBACK.match(registered), _LOOPBACK.match(requested)
    return bool(left and right and left.groups() == right.groups())


# 免确认的本机跳转（#311）：上面的回环 IP 字面量，加上 localhost（主机名不分大小写，只认 ASCII 字母）；端口同上，
# 主机与端口之后以 / ? # 开头。只管要不要确认页：跳转地址怎么比照旧是上面的规则，localhost 逐字比、不放宽端口。
# 迁移 0057 的 gov_oauth_redirect_loopback 同一个式子；tests/test_oauth_consent_page.py 的 LOOPBACK_CASES 按原始字符串同时核两边。
_LOCAL = re.compile(rf"http://(?:127\.0\.0\.1|\[::1\]|[Ll][Oo][Cc][Aa][Ll][Hh][Oo][Ss][Tt]){_PORT}[/?#]")


def loopback_redirect(uri: str) -> bool:
    """本机的跳转地址（回环 IP 字面量或 localhost）：照旧直接落码，不出确认页。"""
    return bool(_LOCAL.match(uri))


# 自报的文字里不显示的：格式符（方向控制、零宽字符）、代理、私用与未分配；控制符与换行当空白。
_INVISIBLE, _BLANK = {"Cf", "Cs", "Co", "Cn"}, {"Cc", "Zl", "Zp", "Zs"}


# 名字里去掉的引号与引号类括号：免得把名字括起来、冒充页面自己的文字。
_QUOTES = set("「」『』〈〉《》【】〔〕〖〗〘〙〚〛｢｣﹁﹂﹃﹄\"'`＂＇〝〞〟")
# 显示为空白却算作字母的填充字符：名字可以借它们显得是空的。
_FILLERS = set("\u115f\u1160\u2800\u3164\uffa0")


def _plain(value: str, limit: int | None = None) -> str:
    """去掉看不见的字符、空白并成一个空格；给了 limit 才限长。转义留给页面。"""
    kept = "".join(" " if unicodedata.category(ch) in _BLANK else ch for ch in value
                   if unicodedata.category(ch) not in _INVISIBLE)
    text = " ".join(kept.split())
    return text if limit is None or len(text) <= limit else text[:limit - 1] + "…"


def client_label(info: dict | None, client_id: str) -> str:
    """页面上的客户端名：登记时自报的 client_name（NFKC 折掉数学粗体、全角等形近字母，去掉引号类与填充字符），
    没有就是 client_id。"""
    name = "".join(ch for ch in unicodedata.normalize("NFKC", str((info or {}).get("client_name") or ""))
                   if ch not in _QUOTES and ch not in _FILLERS and unicodedata.category(ch) not in ("Pi", "Pf"))
    return _plain(name, 60) or _plain(client_id, 60)


def destination(uri: str) -> str:
    """授权码要送去的 scheme://host[:port]：不含 userinfo 与路径，主机转小写与 punycode；本机的写“本机”。
    不截断：截掉右侧就看不到注册域（world.example.com.<长子域>.evil.example），长地址由页面换行显示。"""
    try:
        parts = urlsplit(uri)
    except ValueError:  # 例如方括号不成对；登录页的查询串可以是手工拼的
        return _plain(uri)
    if not parts.netloc:
        return _plain(uri)
    host, port = re.fullmatch(r"(\[[^\]]*\]|[^:]*)(?::(.*))?", parts.netloc.rpartition("@")[2], re.DOTALL).groups()
    host = host.lower()
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        pass
    shown = _plain(f"{parts.scheme}://{host}" + (f":{port}" if port else ""))
    return f"本机 {shown}" if loopback_redirect(uri) else shown


class WorldClient(OAuthClientInformationFull):
    """库在 /authorize 按登记值逐字核对 redirect_uri；这里只多放过回环 IP 的端口差别。"""

    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        if redirect_uri is not None and redirect_uri not in (self.redirect_uris or []) and any(
                loopback_redirect_matches(str(registered), str(redirect_uri)) for registered in self.redirect_uris or []):
            return redirect_uri
        return super().validate_redirect_uri(redirect_uri)


class WorldProvider:
    """mcp 库的 OAuthAuthorizationServerProvider：客户端、授权码与令牌都经 login_accounts 落在库里。"""

    def __init__(self, public: str) -> None:
        self.public = public
        self.resources = {public, f"{public}/mcp", f"{public}/app/mcp"}

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        info = await _off_loop(login_accounts.client, client_id)
        return WorldClient.model_validate(info) if info else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        result = await _off_loop(login_accounts.register, client_info.client_id,
                                 client_info.model_dump(mode="json", exclude_none=True))
        if "error" in result:
            raise RegistrationError("invalid_client_metadata", "Registration is refused or rate limited; retry later.")

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource is not None and params.resource.rstrip("/") not in self.resources:
            raise AuthorizeError("invalid_target", "This server only issues tokens for world.")
        pending = {"client_id": client.client_id, "redirect_uri": str(params.redirect_uri),
                   "redirect_uri_provided_explicitly": "1" if params.redirect_uri_provided_explicitly else "0",
                   "code_challenge": params.code_challenge, "state": params.state or "",
                   "resource": params.resource or ""}
        return f"{self.public}/oauth/login?{urlencode(pending)}"

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        row = await _off_loop(login_accounts.authorization_code, authorization_code)
        if not row:
            return None
        return AuthorizationCode(code=authorization_code, scopes=[], expires_at=float(row["expires_at"]),
                                 client_id=row["client_id"], code_challenge=row["code_challenge"],
                                 redirect_uri=AnyUrl(row["redirect_uri"]),
                                 redirect_uri_provided_explicitly=row["redirect_uri_explicit"],
                                 resource=row["resource"], subject=row["subject"])

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        result = await _off_loop(login_accounts.exchange, authorization_code.code, client.client_id,
                                 client.client_name or client.client_id)
        if "error" in result:
            raise TokenError("invalid_grant", "The authorization code is used, expired or no longer valid.")
        return OAuthToken(access_token=result["token"], token_type="Bearer",
                          expires_in=max(int(float(result["expires_at"]) - time.time()), 1))

    async def load_refresh_token(self, client, refresh_token):  # 第一版不发刷新令牌
        return None

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        raise TokenError("invalid_grant", "Refresh tokens are not issued; log in again.")

    async def load_access_token(self, token):  # 令牌由 world 的 HTTP 面按库校验；吊销不经这里查令牌
        return None

    async def revoke_token(self, token: AccessToken) -> None:
        """吊销呈交的令牌；client_id 是请求里核过身份的客户端，数据库只在令牌是它领的时才吊销。"""
        await _off_loop(login_accounts.revoke, token.token, token.client_id)


def _revocation(provider: WorldProvider):
    """RFC 7009 端点。mcp 库的 RevocationHandler 要求表单带 client_secret 字段，public client 不带就答 400；
    这里用库的 ClientAuthenticator 核客户端，client_secret 可省，令牌是否存在、是谁的都答 200。"""
    authenticator = ClientAuthenticator(provider)
    headers = {"Cache-Control": "no-store", "Pragma": "no-cache"}

    async def revoke(request: Request) -> Response:
        try:
            client = await authenticator.authenticate_request(request)
        except AuthenticationError as error:
            return JSONResponse({"error": "invalid_client", "error_description": error.message}, 401, headers)
        token = (await request.form()).get("token")
        if not isinstance(token, str) or not token:
            return JSONResponse({"error": "invalid_request", "error_description": "token is required"}, 400, headers)
        try:
            await provider.revoke_token(AccessToken(token=token, client_id=client.client_id, scopes=[]))
        except GovernedError:
            return JSONResponse({"error": "temporarily_unavailable"}, 503, headers)
        return Response(status_code=200, headers=headers)

    # 同库的 /token：CORS 在最外层（含 OPTIONS 预检），里面限请求体大小。
    return CORSMiddleware(RequestBodyLimitMiddleware(request_response(revoke), DEFAULT_MAX_REQUEST_BODY_SIZE),
                          allow_origins="*", allow_methods=["POST", "OPTIONS"], allow_headers=[MCP_PROTOCOL_VERSION_HEADER])


# 页面样式：配色取自 World Capture 桌面组件（packages/world-capture-host/app/style.css），系统是深色时换深色一套。
# CSP 只放行内联样式，所以不加载字体、图片与脚本，标识与图标是内联 SVG。
# 确认页上地址加粗、客户端名放进不加粗的灰框（等宽字、方向隔离），见 _consent_form。
_STYLE = """:root{color-scheme:light;--ground:#eef4f7;--surface:#fff;--raised:#f4f8fa;--field:#fff;--border:#dbe6ec;
--control:#c3d3dc;--control-hover:#9fb6c3;--text:#123348;--muted:#5c7483;--primary:#18546b;--primary-down:#113f51;
--on-primary:#fff;--link-line:#9fb6c3;--warn:#87500f;--bad:#8c1d18;--bad-bg:#fdf0ee;--chip:#e8eff3;--chip-line:#c3d3dc}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--ground:#0d1012;--surface:#161a1d;--raised:#1d2226;--field:#111417;
--border:#262c31;--control:#38414a;--control-hover:#4f5b66;--text:#e6eef2;--muted:#9aabb6;--primary:#7cc0d6;
--primary-down:#9dd2e3;--on-primary:#06222c;--link-line:#4f6f7c;--warn:#f0b866;--bad:#ffb4a9;--bad-bg:#3a1f1c;
--chip:#22292e;--chip-line:#3a444c}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;min-height:100vh;display:flex;background:var(--ground);color:var(--text);
font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",system-ui,sans-serif}
.frame{width:100%;max-width:432px;margin:auto;padding:24px 16px 72px}
.bar{display:flex;align-items:center;justify-content:center;gap:10px;height:56px;margin-bottom:12px}
.mark{flex:none}.mark circle{fill:var(--primary)}.mark path{stroke:var(--on-primary)}
.word{font-size:20px;font-weight:700;letter-spacing:-.02em}
.sheet{background:var(--surface);border:1px solid var(--border);border-radius:16px;padding:36px 32px 32px}
h1{margin:0 0 24px;font-size:24px;line-height:1.3;font-weight:600}
p{margin:0}
.context{margin-bottom:24px;padding:14px 16px;background:var(--raised);border-radius:12px;font-size:13px;line-height:1.5}
.label{display:block;color:var(--muted)}
.address{font-weight:600;overflow-wrap:anywhere}
.destination .address{display:block;margin-top:2px;font-size:16px;line-height:1.45}
.client{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12.5px;font-weight:normal;color:var(--text);
background:var(--chip);border:1px solid var(--chip-line);border-radius:6px;padding:1px 6px;
overflow-wrap:anywhere;unicode-bidi:isolate;-webkit-box-decoration-break:clone;box-decoration-break:clone}
.warn{display:flex;gap:6px;align-items:flex-start;margin-top:8px;color:var(--warn)}
.warn svg,.alert svg{flex:none;margin-top:2px}
.lead{margin-bottom:12px}
.field+.field{margin-top:16px}
label{display:block;margin:0 0 6px;font-size:13px;font-weight:500}
input[type=email],input[type=password]{display:block;width:100%;height:46px;padding:0 14px;font:inherit;font-size:16px;
color:var(--text);background:var(--field);border:1px solid var(--control);border-radius:10px;transition:border-color .15s}
input[type=email]:hover,input[type=password]:hover{border-color:var(--control-hover)}
.hint{margin-top:6px;color:var(--muted);font-size:12.5px}
input:focus-visible,button:focus-visible,a:focus-visible,.choice:focus-within{outline:2px solid var(--primary);outline-offset:2px}
input[type=email]:focus-visible,input[type=password]:focus-visible{outline-offset:0;border-color:var(--primary)}
fieldset{margin:0;padding:0;border:0;min-width:0}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.choice{display:flex;gap:12px;align-items:flex-start;padding:14px 16px;border:1px solid var(--border);border-radius:10px;cursor:pointer}
.choice+.choice{margin-top:8px}
.choice:hover{background:var(--raised)}
.choice:has(input:checked){border-color:var(--primary);background:var(--raised)}
.choice input{flex:none;width:18px;height:18px;margin:3px 0 0;accent-color:var(--primary)}
.choice input:focus-visible{outline:none}
.name{display:block;font-weight:600;overflow-wrap:anywhere}
.meta{display:block;color:var(--muted);font-size:13px}
.actions{display:flex;gap:10px;margin-top:24px}
button{display:inline-flex;flex:1;align-items:center;justify-content:center;min-height:46px;padding:0 20px;font:inherit;
font-weight:600;border-radius:10px;border:1px solid transparent;cursor:pointer;
transition:background-color .15s,border-color .15s,transform .1s}
button:active{transform:translateY(1px)}
.primary{background:var(--primary);color:var(--on-primary)}
.primary:hover{background:var(--primary-down)}
.secondary{background:var(--surface);color:var(--primary);border-color:var(--control)}
.secondary:hover{background:var(--raised);border-color:var(--control-hover)}
a{color:var(--primary);text-underline-offset:3px;text-decoration-color:var(--link-line)}
a:hover{text-decoration-color:currentColor}
.links{display:flex;flex-wrap:wrap;justify-content:center;gap:4px 10px;margin-top:20px;font-size:13.5px;color:var(--muted)}
.links a{text-decoration:none}.links a:hover{text-decoration:underline}
.alert{display:flex;gap:10px;align-items:flex-start;margin-bottom:20px;padding:12px 14px;font-size:13.5px;line-height:1.55;
color:var(--bad);background:var(--bad-bg);border-radius:10px}
.alert-title{display:block;font-weight:600}
.sheet>p+p{margin-top:8px}
@media (max-width:519px){body{display:block;background:var(--surface)}.frame{max-width:none;padding:0 20px 48px}
.bar{justify-content:flex-start;margin:0}.sheet{border:0;border-radius:0;padding:16px 0 0}h1{font-size:22px}}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}"""
# 标识：world 的 w 写在一枚实心圆（地球）里。
_MARK = ('<svg class="mark" width="28" height="28" viewBox="0 0 28 28" aria-hidden="true"><circle cx="14" cy="14" r="14"/>'
         '<path d="M7.4 10.2 10.3 18l3.7-6.9 3.7 6.9 2.9-7.8" fill="none" stroke-width="2.3" stroke-linecap="round" '
         'stroke-linejoin="round"/></svg>')
_ICON = '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">'
_WARN = f'{_ICON}<path d="M8 1.8 15 14H1z" stroke-linejoin="round"/><path d="M8 6.2v3.6M8 11.6v.1"/></svg>'
_ALERT = f'{_ICON}<circle cx="8" cy="8" r="6.5"/><path d="M8 4.6v4.2M8 11v.1"/></svg>'


def _page(title: str, body: str, csrf: str, status: int = 200, head: str = "") -> HTMLResponse:
    document = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)} · world</title>{head}
<style>{_STYLE}</style>
</head><body><div class="frame"><header class="bar">{_MARK}<span class="word">world</span></header>
<main class="sheet"><h1>{html.escape(title)}</h1>{body}</main></div></body></html>"""
    response = HTMLResponse(document, status_code=status, headers=_HEADERS)
    response.set_cookie(CSRF, csrf, httponly=True, samesite="strict", path="/oauth",
                        secure=_SETTINGS.get("https", False))
    return response


_SETTINGS: dict[str, Any] = {}  # routes() 设一次：对外地址是 https 时 cookie 带 Secure


def _hidden(values: dict[str, str]) -> str:
    return "".join(f'<input type="hidden" name="{html.escape(key)}" value="{html.escape(value)}">'
                   for key, value in values.items())


def _pending(source: Any) -> dict[str, str]:
    """待办的授权参数（查询串或表单里），只取认识的字段、限长。"""
    return {key: str(source.get(key, ""))[:2000] for key in PENDING if source.get(key)}


def _error(message: str | None) -> str:
    """出错提示：第一句是出了什么事，其后（如“连续输错 10 次会锁 15 分钟”）是接下来怎么办。"""
    if not message:
        return ""
    head, stop, rest = message.partition("。")
    text = f'<span class="alert-title">{html.escape(head + stop)}</span>{html.escape(rest)}' if rest else html.escape(message)
    return f'<div class="alert" role="alert">{_ALERT}<p>{text}</p></div>'


async def _login_form(pending: dict[str, str], csrf: str, message: str | None = None, status: int = 200) -> HTMLResponse:
    setup = f"/oauth/setup?{urlencode(pending)}" if pending else "/oauth/setup"
    body = f"""{_error(message)}<form method="post" action="/oauth/login">{_hidden({**pending, "csrf": csrf})}
<div class="field"><label for="email">邮箱</label><input id="email" name="email" type="email" autocomplete="username" required></div>
<div class="field"><label for="password">密码</label><input id="password" name="password" type="password" autocomplete="current-password" required></div>
<div class="actions"><button class="primary" type="submit">登录</button></div></form>
<p class="links"><a href="{html.escape(setup)}">用管理员给的邀请码设密码</a><span aria-hidden="true">·</span><a href="/oauth/password">改密码</a></p>"""
    return _page("登录", body, csrf, status)


async def _csrf_ok(request: Request) -> tuple[Any, str] | None:
    form = await request.form()
    cookie, field = request.cookies.get(CSRF, ""), str(form.get("csrf", ""))
    if not cookie or not secrets.compare_digest(cookie, field):
        return None
    return form, secrets.token_urlsafe(24)


def _request(pending: dict[str, str], scope_id: str) -> tuple:
    """落码或确认时交给库核对的待办请求：scope、client、跳转地址、是否显式、PKCE challenge、resource。"""
    return (scope_id, pending.get("client_id", ""), pending.get("redirect_uri", ""),
            pending.get("redirect_uri_provided_explicitly") == "1", pending.get("code_challenge", ""),
            pending.get("resource") or None)


def _redirect(pending: dict[str, str], code: str, csrf: str) -> Response:
    target = construct_redirect_uri(pending["redirect_uri"], code=code, state=pending.get("state") or None)
    if urlsplit(target).scheme in ("http", "https"):
        return RedirectResponse(target, status_code=303, headers=_HEADERS)
    refresh = f'<meta http-equiv="refresh" content="0;url={html.escape(target)}">'
    return _page("授权成功", "<p>可以关掉这个页面，回到发起请求的应用。</p>", csrf, head=refresh)


async def _failed(pending: dict[str, str], csrf: str, result: dict) -> HTMLResponse:
    return await _login_form(pending, csrf, _FAILED.get(result["error"], "登录没成功，重新试一次。"), 400)


async def _finish(request: Request, pending: dict[str, str], ticket: str, scope_id: str, csrf: str) -> Response:
    """票据换授权码，跳回客户端；跳转地址不是本机的，先换一张确认票据、出确认页。库不可用答 503。"""
    if not pending.get("client_id") or not pending.get("code_challenge"):
        return _page("已登录", "<p>这次登录不是从 Codex 或 Claude Code 发起的，没有要跳回的地方。</p>", csrf)
    try:
        if not loopback_redirect(pending.get("redirect_uri", "")):
            result = await _off_loop(login_accounts.consent_prepare, ticket, *_request(pending, scope_id),
                                     pending.get("state", ""))
            return await _failed(pending, csrf, result) if "error" in result else _consent_form(pending, scope_id, result, csrf)
        result = await _off_loop(login_accounts.authorize, ticket, *_request(pending, scope_id))
    except GovernedError:
        return await _login_form(pending, csrf, "world 暂时不可用，过一会儿再试。", 503)
    return await _failed(pending, csrf, result) if "error" in result else _redirect(pending, result["code"], csrf)


_LEVELS = {"full": "full，可读可写", "read": "read，只读"}


def _consent_form(pending: dict[str, str], scope_id: str, prepared: dict, csrf: str) -> HTMLResponse:
    name = html.escape(client_label({"client_name": prepared.get("client_name")}, pending["client_id"]))
    level = html.escape(_LEVELS.get(str(prepared.get("access_level")), str(prepared.get("access_level"))))
    shown = html.escape(destination(pending["redirect_uri"]))
    body = f"""<div class="context"><p class="destination"><span class="label">授权码将送到</span><strong class="address">{shown}</strong></p>
<p class="warn">{_WARN}<span>不是本机地址</span></p></div>
<p class="lead"><span class="client">{name}</span> 请求以你的身份访问 world（权限：{level}）。不认识上面的地址就拒绝。</p>
<form method="post" action="/oauth/login/consent">{_hidden({**pending, "csrf": csrf, "consent": prepared["consent"],
                                                            "scope_id": scope_id})}
<div class="actions"><button class="primary" type="submit" name="decision" value="deny" autofocus>拒绝</button>
<button class="secondary" type="submit" name="decision" value="allow">允许</button></div></form>"""
    return _page("确认授权", body, csrf)


async def consent(request: Request) -> Response:
    """确认页的答复：只有明确点了“允许”才落授权码；别的一律当拒绝，用掉确认票据，不跳转。"""
    checked = await _csrf_ok(request)
    if checked is None:
        return await _login_form({}, secrets.token_urlsafe(24), "页面过期了，重新登录。", 400)
    form, csrf = checked
    pending, ticket = _pending(form), str(form.get("consent", ""))
    try:
        if form.get("decision") != "allow":
            await _off_loop(login_accounts.consent_deny, ticket)
            return _page("已拒绝", "<p>没有发出授权码，也没有跳回发起请求的一方。可以关掉这个页面。</p>", csrf)
        result = await _off_loop(login_accounts.consent_allow, ticket, *_request(pending, str(form.get("scope_id", ""))),
                                 pending.get("state", ""))
    except GovernedError:
        return await _login_form(pending, csrf, "world 暂时不可用，过一会儿再试。", 503)
    return await _failed(pending, csrf, result) if "error" in result else _redirect(pending, result["code"], csrf)


async def _after_password(request: Request, pending: dict[str, str], result: dict, csrf: str) -> Response:
    if "error" in result:
        return await _failed(pending, csrf, result)
    scopes = result["scopes"]
    if not scopes:
        return await _login_form(pending, csrf, "这个账号现在没有能进的公司（身份停用或角色到期）。找管理员。", 403)
    if len(scopes) == 1:
        return await _finish(request, pending, result["ticket"], scopes[0]["scope_id"], csrf)
    # 每家公司一行单选（字段仍是 scope_id，默认选第一家，和原来的下拉框一样）：公司在上，下面是你在那里的身份与权限。
    options = "".join(f'<label class="choice"><input type="radio" name="scope_id" value="{html.escape(item["scope_id"])}"'
                      f'{" checked" if index == 0 else ""} required><span><span class="name">{html.escape(str(item["tenant_id"]))}'
                      f'</span><span class="meta">{html.escape(str(item["display_name"]))} · '
                      f'{"只读" if item["access_level"] == "read" else "可读可写"}</span></span></label>'
                      for index, item in enumerate(scopes))
    body = f"""<form method="post" action="/oauth/login/scope">{_hidden({**pending, "csrf": csrf, "ticket": result["ticket"]})}
<fieldset><legend class="sr">选公司</legend>{options}</fieldset>
<div class="actions"><button class="primary" type="submit">继续</button></div></form>"""
    return _page("选公司", body, csrf)


async def login(request: Request) -> Response:
    if request.method == "GET":
        return await _login_form(_pending(request.query_params), secrets.token_urlsafe(24))
    checked = await _csrf_ok(request)
    if checked is None:
        return await _login_form(_pending(request.query_params), secrets.token_urlsafe(24), "页面过期了，重新填一次。", 400)
    form, csrf = checked
    pending = _pending(form)
    try:
        result = await _off_loop(login_accounts.check, str(form.get("email", "")), str(form.get("password", "")),
                                 request.client.host if request.client else "unknown")
    except GovernedError:
        return await _login_form(pending, csrf, "world 暂时不可用，过一会儿再试。", 503)
    return await _after_password(request, pending, result, csrf)


async def choose_scope(request: Request) -> Response:
    checked = await _csrf_ok(request)
    if checked is None:
        return await _login_form({}, secrets.token_urlsafe(24), "页面过期了，重新登录。", 400)
    form, csrf = checked
    try:
        return await _finish(request, _pending(form), str(form.get("ticket", "")), str(form.get("scope_id", "")), csrf)
    except GovernedError:
        return await _login_form(_pending(form), csrf, "world 暂时不可用，过一会儿再试。", 503)


async def _setup_form(pending: dict[str, str], csrf: str, message: str | None = None, status: int = 200) -> HTMLResponse:
    login = f"/oauth/login?{urlencode(pending)}" if pending else "/oauth/login"
    body = f"""{_error(message)}<form method="post" action="/oauth/setup">{_hidden({**pending, "csrf": csrf})}
<div class="field"><label for="invite">邀请码</label><input id="invite" name="invite" type="password" autocomplete="off" required></div>
<div class="field"><label for="password">新密码</label>
<input id="password" name="password" type="password" autocomplete="new-password" required aria-describedby="password-hint">
<p class="hint" id="password-hint">至少 8 个字符</p></div>
<div class="field"><label for="again">再输一遍</label><input id="again" name="again" type="password" autocomplete="new-password" required></div>
<div class="actions"><button class="primary" type="submit">设密码</button></div></form>
<p class="links"><a href="{html.escape(login)}">已有密码，去登录</a></p>"""
    return _page("用邀请码设密码", body, csrf, status)


async def setup(request: Request) -> Response:
    if request.method == "GET":
        return await _setup_form(_pending(request.query_params), secrets.token_urlsafe(24))
    checked = await _csrf_ok(request)
    if checked is None:
        return await _setup_form(_pending(request.query_params), secrets.token_urlsafe(24), "页面过期了，重新填一次。", 400)
    form, csrf = checked
    pending, password = _pending(form), str(form.get("password", ""))
    if password != str(form.get("again", "")):
        return await _setup_form(pending, csrf, "两次输的密码不一样。", 400)
    problem = login_accounts.password_problem(password)
    if problem:
        return await _setup_form(pending, csrf, problem, 400)
    host = request.client.host if request.client else "unknown"
    try:
        result = await _off_loop(login_accounts.setup, str(form.get("invite", "")), password, host)
        if "error" in result:
            return await _setup_form(pending, csrf, _FAILED.get(result["error"], "没设成，重新试一次。"), 400)
        if not pending:
            return _page("密码设好了", f"<p>{html.escape(result['email'])} 的密码设好了。回到 Codex 或 Claude Code 登录即可。</p>", csrf)
        checked_in = await _off_loop(login_accounts.check, result["email"], password, host)
    except GovernedError:
        return await _setup_form(pending, csrf, "world 暂时不可用，过一会儿再试。", 503)
    return await _after_password(request, pending, checked_in, csrf)


def _password_form(csrf: str, message: str | None = None, status: int = 200) -> HTMLResponse:
    body = f"""{_error(message)}<form method="post" action="/oauth/password">{_hidden({"csrf": csrf})}
<div class="field"><label for="email">邮箱</label><input id="email" name="email" type="email" autocomplete="username" required></div>
<div class="field"><label for="current">现在的密码</label><input id="current" name="current" type="password" autocomplete="current-password" required></div>
<div class="field"><label for="password">新密码</label><input id="password" name="password" type="password" autocomplete="new-password" required aria-describedby="password-hint">
<p class="hint" id="password-hint">至少 8 个字符</p></div>
<div class="field"><label for="again">再输一遍</label><input id="again" name="again" type="password" autocomplete="new-password" required></div>
<div class="actions"><button class="primary" type="submit">改密码</button></div></form>
<p class="links">忘了密码，找管理员要邀请码重设。</p>"""
    return _page("改密码", body, csrf, status)


async def change_password(request: Request) -> Response:
    if request.method == "GET":
        return _password_form(secrets.token_urlsafe(24))
    checked = await _csrf_ok(request)
    if checked is None:
        return _password_form(secrets.token_urlsafe(24), "页面过期了，重新填一次。", 400)
    form, csrf = checked
    email, password = str(form.get("email", "")), str(form.get("password", ""))
    if password != str(form.get("again", "")):
        return _password_form(csrf, "两次输的新密码不一样。", 400)
    problem = login_accounts.password_problem(password, email)
    if problem:
        return _password_form(csrf, problem, 400)
    try:
        result = await _off_loop(login_accounts.change_password, email, str(form.get("current", "")), password,
                                 request.client.host if request.client else "unknown")
    except GovernedError:
        return _password_form(csrf, "world 暂时不可用，过一会儿再试。", 503)
    if "error" in result:
        return _password_form(csrf, _FAILED.get(result["error"], "没改成，重新试一次。"), 400)
    return _page("密码改好了", "<p>密码改好了。已经登录的客户端照常可用。</p>", csrf)


def routes(public_url: str) -> list[Route]:
    """挂进 API 的路由：mcp 库的授权服务（元数据、/authorize、/token、/register）、本模块的 /revoke、三张页与确认页。"""
    public = public_url.rstrip("/")
    _SETTINGS["https"] = public.startswith("https://")
    # issuer 按 RFC 8414 逐字比对：AnyUrl 会给没有路径的地址补结尾斜杠，和受保护资源元数据里的地址对不上；
    # AuthSettings 保留原样（mcp 库的做法）。
    issuer = AuthSettings(issuer_url=public, resource_server_url=f"{public}/mcp", required_scopes=[],
                          validate_token_resource=False).issuer_url
    provider = WorldProvider(public)
    registration, revocation = ClientRegistrationOptions(enabled=True), RevocationOptions(enabled=True)
    auth = create_auth_routes(provider, issuer_url=issuer, client_registration_options=registration,
                              revocation_options=revocation)
    # 库的元数据与 /revoke 处理器各换一处：元数据的吊销认证方式补上 public client 用的 none，/revoke 换成 _revocation。
    metadata = build_metadata(issuer, None, registration, revocation)
    metadata.revocation_endpoint_auth_methods_supported = ["client_secret_post", "client_secret_basic", "none"]
    replaced = {REVOCATION_PATH, METADATA_PATH}
    return [*(route for route in auth if route.path not in replaced),
            Route(METADATA_PATH, cors_middleware(MetadataHandler(metadata).handle, ["GET", "OPTIONS"]),
                  methods=["GET", "OPTIONS"]),
            Route(REVOCATION_PATH, _revocation(provider), methods=["POST", "OPTIONS"]),
            Route("/oauth/login", login, methods=["GET", "POST"]),
            Route("/oauth/login/scope", choose_scope, methods=["POST"]),
            Route("/oauth/login/consent", consent, methods=["POST"]),
            Route("/oauth/setup", setup, methods=["GET", "POST"]),
            Route("/oauth/password", change_password, methods=["GET", "POST"])]
