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
- 表单带防伪造的令牌（同值的 cookie 与隐藏字段），页面禁止被嵌入，不缓存。
- 资源只认整个 world、/mcp 与独立本人应用 /app/mcp：令牌的受众是整个 world（ADR-0017 决定五、ADR-0018）。
"""
from __future__ import annotations

import html
import re
import secrets
import time
from typing import Any
from urllib.parse import urlencode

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
           "SCOPE_UNAVAILABLE": "这个 scope 现在进不去（身份停用或角色到期），找管理员。"}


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


def _page(title: str, body: str, csrf: str, status: int = 200) -> HTMLResponse:
    document = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)} · tkos.world</title>
<style>body{{font:16px/1.6 system-ui,sans-serif;max-width:26rem;margin:3rem auto;padding:0 1rem;color:#222}}
label{{display:block;margin:.8rem 0 .2rem}}input,select{{width:100%;padding:.5rem;font:inherit;box-sizing:border-box}}
button{{margin-top:1.2rem;padding:.6rem 1.2rem;font:inherit}}.error{{color:#b00020}}.note{{color:#555;font-size:.9rem}}</style>
</head><body><h1>{html.escape(title)}</h1>{body}</body></html>"""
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
    return f'<p class="error">{html.escape(message)}</p>' if message else ""


def _login_form(pending: dict[str, str], csrf: str, message: str | None = None, status: int = 200) -> HTMLResponse:
    setup = f"/oauth/setup?{urlencode(pending)}" if pending else "/oauth/setup"
    body = f"""{_error(message)}<form method="post" action="/oauth/login">{_hidden({**pending, "csrf": csrf})}
<label for="email">邮箱</label><input id="email" name="email" type="email" autocomplete="username" required>
<label for="password">密码</label><input id="password" name="password" type="password" autocomplete="current-password" required>
<button type="submit">登录</button></form>
<p class="note">第一次用，或者忘了密码：<a href="{html.escape(setup)}">用管理员给的邀请码设密码</a>。
已经登录过、想换密码：<a href="/oauth/password">改密码</a>。</p>"""
    return _page("登录 tkos.world", body, csrf, status)


async def _csrf_ok(request: Request) -> tuple[Any, str] | None:
    form = await request.form()
    cookie, field = request.cookies.get(CSRF, ""), str(form.get("csrf", ""))
    if not cookie or not secrets.compare_digest(cookie, field):
        return None
    return form, secrets.token_urlsafe(24)


async def _finish(request: Request, pending: dict[str, str], ticket: str, scope_id: str, csrf: str) -> Response:
    """票据换授权码，跳回客户端。"""
    if not pending.get("client_id") or not pending.get("code_challenge"):
        return _page("已登录", "<p>密码对了，但这次不是从 Codex 或 Claude Code 发起的登录，没有可以跳回去的地方。</p>", csrf)
    result = await _off_loop(login_accounts.authorize, ticket, scope_id, pending["client_id"],
                             pending.get("redirect_uri", ""), pending.get("redirect_uri_provided_explicitly") == "1",
                             pending["code_challenge"], pending.get("resource") or None)
    if "error" in result:
        return _login_form(pending, csrf, _FAILED.get(result["error"], "登录没成功，重新试一次。"), 400)
    target = construct_redirect_uri(pending["redirect_uri"], code=result["code"], state=pending.get("state") or None)
    return RedirectResponse(target, status_code=303, headers=_HEADERS)


async def _after_password(request: Request, pending: dict[str, str], result: dict, csrf: str) -> Response:
    if "error" in result:
        return _login_form(pending, csrf, _FAILED.get(result["error"], "登录没成功，重新试一次。"), 400)
    scopes = result["scopes"]
    if not scopes:
        return _login_form(pending, csrf, "这个账号现在没有能进的 scope（身份停用或角色到期），找管理员。", 403)
    if len(scopes) == 1:
        return await _finish(request, pending, result["ticket"], scopes[0]["scope_id"], csrf)
    options = "".join(f'<option value="{html.escape(item["scope_id"])}">{html.escape(str(item["tenant_id"]))}'
                      f'（{html.escape(str(item["display_name"]))}{"，只读" if item["access_level"] == "read" else ""}）'
                      "</option>" for item in scopes)
    body = f"""<form method="post" action="/oauth/login/scope">{_hidden({**pending, "csrf": csrf, "ticket": result["ticket"]})}
<label for="scope_id">进哪个 scope</label><select id="scope_id" name="scope_id">{options}</select>
<button type="submit">继续</button></form>"""
    return _page("选 scope", body, csrf)


async def login(request: Request) -> Response:
    if request.method == "GET":
        return _login_form(_pending(request.query_params), secrets.token_urlsafe(24))
    checked = await _csrf_ok(request)
    if checked is None:
        return _login_form(_pending(request.query_params), secrets.token_urlsafe(24), "页面过期了，重新填一次。", 400)
    form, csrf = checked
    pending = _pending(form)
    try:
        result = await _off_loop(login_accounts.check, str(form.get("email", "")), str(form.get("password", "")),
                                 request.client.host if request.client else "unknown")
    except GovernedError:
        return _login_form(pending, csrf, "world 暂时不可用，过一会儿再试。", 503)
    return await _after_password(request, pending, result, csrf)


async def choose_scope(request: Request) -> Response:
    checked = await _csrf_ok(request)
    if checked is None:
        return _login_form({}, secrets.token_urlsafe(24), "页面过期了，重新登录。", 400)
    form, csrf = checked
    try:
        return await _finish(request, _pending(form), str(form.get("ticket", "")), str(form.get("scope_id", "")), csrf)
    except GovernedError:
        return _login_form(_pending(form), csrf, "world 暂时不可用，过一会儿再试。", 503)


def _setup_form(pending: dict[str, str], csrf: str, message: str | None = None, status: int = 200) -> HTMLResponse:
    body = f"""{_error(message)}<form method="post" action="/oauth/setup">{_hidden({**pending, "csrf": csrf})}
<label for="invite">邀请码（管理员给的）</label><input id="invite" name="invite" type="password" autocomplete="off" required>
<label for="password">新密码（至少 8 个字符）</label>
<input id="password" name="password" type="password" autocomplete="new-password" required>
<label for="again">再输一遍</label><input id="again" name="again" type="password" autocomplete="new-password" required>
<button type="submit">设密码</button></form>
<p class="note">邀请码用一次就作废。设好以后，换电脑、换客户端都用邮箱和这个密码登录。</p>"""
    return _page("用邀请码设密码", body, csrf, status)


async def setup(request: Request) -> Response:
    if request.method == "GET":
        return _setup_form(_pending(request.query_params), secrets.token_urlsafe(24))
    checked = await _csrf_ok(request)
    if checked is None:
        return _setup_form(_pending(request.query_params), secrets.token_urlsafe(24), "页面过期了，重新填一次。", 400)
    form, csrf = checked
    pending, password = _pending(form), str(form.get("password", ""))
    if password != str(form.get("again", "")):
        return _setup_form(pending, csrf, "两次输的密码不一样。", 400)
    problem = login_accounts.password_problem(password)
    if problem:
        return _setup_form(pending, csrf, problem, 400)
    host = request.client.host if request.client else "unknown"
    try:
        result = await _off_loop(login_accounts.setup, str(form.get("invite", "")), password, host)
        if "error" in result:
            return _setup_form(pending, csrf, _FAILED.get(result["error"], "没设成，重新试一次。"), 400)
        if not pending:
            return _page("密码设好了", f"<p>{html.escape(result['email'])} 的密码设好了。回到 Codex 或 Claude Code 登录即可。</p>", csrf)
        checked_in = await _off_loop(login_accounts.check, result["email"], password, host)
    except GovernedError:
        return _setup_form(pending, csrf, "world 暂时不可用，过一会儿再试。", 503)
    return await _after_password(request, pending, checked_in, csrf)


def _password_form(csrf: str, message: str | None = None, status: int = 200) -> HTMLResponse:
    body = f"""{_error(message)}<form method="post" action="/oauth/password">{_hidden({"csrf": csrf})}
<label for="email">邮箱</label><input id="email" name="email" type="email" autocomplete="username" required>
<label for="current">现在的密码</label><input id="current" name="current" type="password" autocomplete="current-password" required>
<label for="password">新密码（至少 8 个字符）</label><input id="password" name="password" type="password" autocomplete="new-password" required>
<label for="again">再输一遍</label><input id="again" name="again" type="password" autocomplete="new-password" required>
<button type="submit">改密码</button></form>
<p class="note">忘了现在的密码，就找管理员签一个邀请码重设。改密码不影响已经登录的客户端。</p>"""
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
    """挂进 API 的路由：mcp 库的授权服务（元数据、/authorize、/token、/register）、本模块的 /revoke 加三张页。"""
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
            Route("/oauth/setup", setup, methods=["GET", "POST"]),
            Route("/oauth/password", change_password, methods=["GET", "POST"])]
