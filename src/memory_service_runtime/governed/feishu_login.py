"""用飞书登录（ADR-0023）：world 登录页上「填邮箱、密码」之外的另一条路，只管向飞书核身份。

- 配置：TKOS_FEISHU_APP_ID、TKOS_FEISHU_APP_SECRET（或 TKOS_FEISHU_APP_SECRET_FILE，部署用文件）、TKOS_FEISHU_TENANT_KEY，
  加上 TKOS_WORLD_PUBLIC_URL（回调是 <对外地址>/oauth/feishu/callback）。缺一项就当没开，登录页不出按钮。
- 只调飞书两个接口：授权码换 user_access_token（v2），再取 user_info。令牌只在这一次调用里用，不返回、不落库、不进日志；
  飞书的出错正文也不往外带。超时 5 秒，不重试；飞书不可用就答不可用，不降级。
- 身份是 (tenant_key, union_id)，外加企业邮箱 enterprise_email（只给第一次按邮箱绑定用，飞书资料里的 email 不认）。
  tenant_key 不是本公司的一律拒。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from urllib.parse import urlencode, urlsplit

import httpx

from memory_service_runtime.config import RuntimeConfigError, env_value

AUTHORIZE_URL = "https://accounts.feishu.cn/open-apis/authen/v1/authorize"
TOKEN_URL = "https://open.feishu.cn/open-apis/authen/v2/oauth/token"
USER_INFO_URL = "https://open.feishu.cn/open-apis/authen/v1/user_info"
CALLBACK_PATH = "/oauth/feishu/callback"
HTTP = httpx.Client


class FeishuLoginFailure(RuntimeError):
    """code 是 gov_login_feishu 认得的失败：FEISHU_UNAVAILABLE、FEISHU_REFUSED、FEISHU_OTHER_TENANT。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Settings:
    app_id: str
    secret: str = field(repr=False)
    tenant_key: str
    redirect_uri: str


@dataclass(frozen=True)
class Identity:
    tenant_key: str
    union_id: str
    enterprise_email: str | None


def settings() -> Settings | None:
    """开了就给配置；缺任一项、对外地址不像地址、密钥文件读不了，都当没开（None）。"""
    app_id = os.environ.get("TKOS_FEISHU_APP_ID", "").strip()
    tenant = os.environ.get("TKOS_FEISHU_TENANT_KEY", "").strip()
    public = os.environ.get("TKOS_WORLD_PUBLIC_URL", "").strip().rstrip("/")
    if not app_id or not tenant or not public:
        return None
    parsed = urlsplit(public)
    if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.query or parsed.fragment:
        return None
    try:
        secret = env_value("TKOS_FEISHU_APP_SECRET")
    except RuntimeConfigError:
        return None
    return Settings(app_id, secret, tenant, f"{public}{CALLBACK_PATH}") if secret else None


def authorization_url(config: Settings, state: str) -> str:
    return f"{AUTHORIZE_URL}?" + urlencode({"client_id": config.app_id, "response_type": "code",
                                            "redirect_uri": config.redirect_uri, "state": state})


def _json(response: httpx.Response) -> dict:
    if len(response.content) > 65536:
        raise ValueError()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError()
    return payload


def identity(config: Settings, code: str) -> Identity:
    """授权码换身份。飞书拒了（码过期、用过、不在可用范围）答 FEISHU_REFUSED，连不上或答得不对答 FEISHU_UNAVAILABLE。"""
    try:
        with HTTP(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(5, connect=3)) as client:
            granted = client.post(TOKEN_URL, json={"grant_type": "authorization_code", "client_id": config.app_id,
                                                   "client_secret": config.secret, "code": code,
                                                   "redirect_uri": config.redirect_uri})
            if granted.status_code >= 500:
                raise FeishuLoginFailure("FEISHU_UNAVAILABLE")
            payload = _json(granted)
            token = payload.get("access_token")
            if payload.get("code") != 0 or not isinstance(token, str) or not token:
                raise FeishuLoginFailure("FEISHU_REFUSED")
            answered = client.get(USER_INFO_URL, headers={"Authorization": f"Bearer {token}"})
            if answered.status_code >= 500:
                raise FeishuLoginFailure("FEISHU_UNAVAILABLE")
            payload = _json(answered)
    except FeishuLoginFailure:
        raise
    except (httpx.HTTPError, ValueError, TypeError):
        raise FeishuLoginFailure("FEISHU_UNAVAILABLE") from None
    data = payload.get("data")
    if payload.get("code") != 0 or not isinstance(data, dict):
        raise FeishuLoginFailure("FEISHU_REFUSED")
    tenant, union = data.get("tenant_key"), data.get("union_id")
    if not isinstance(tenant, str) or not isinstance(union, str) or not 0 < len(union) <= 200:
        raise FeishuLoginFailure("FEISHU_UNAVAILABLE")
    if tenant != config.tenant_key:
        raise FeishuLoginFailure("FEISHU_OTHER_TENANT")
    email = data.get("enterprise_email")
    return Identity(tenant, union, email if isinstance(email, str) and email else None)
