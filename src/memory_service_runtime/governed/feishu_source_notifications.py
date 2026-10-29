"""Finite official Feishu OAuth/IM adapter; secrets and provider bodies never escape."""
from dataclasses import dataclass
import os
import re
from urllib.parse import urlencode, urlsplit

import httpx

from memory_service_runtime.config import env_value, RuntimeConfigError


TOKEN_URL = "https://accounts.feishu.cn/oauth/v3/token"
API = "https://open.feishu.cn/open-apis"
HTTP = httpx.Client
_OPEN_ID = re.compile(r"ou_[A-Za-z0-9_]{1,128}\Z")
_MESSAGE_ID = re.compile(r"om_[A-Za-z0-9_]{1,128}\Z")
_RATE = {99991400, 99991401, 230020, 11232, 11233}


class FeishuFailure(RuntimeError):
    def __init__(self, code, *, retryable=False, unknown=False):
        super().__init__(code)
        self.code, self.retryable, self.unknown = code, retryable, unknown


@dataclass(frozen=True)
class Settings:
    app_id: str
    secret: str
    scope_id: str
    tenant_key: str
    redirect_uri: str


def settings(scope_id):
    app = os.environ.get("TKOS_SOURCE_FEISHU_APP_ID", "").strip()
    scope = os.environ.get("TKOS_SOURCE_FEISHU_SCOPE_ID", "").strip()
    tenant = os.environ.get("TKOS_SOURCE_FEISHU_TENANT_KEY", "").strip()
    public = os.environ.get("TKOS_WORLD_PUBLIC_URL", "").rstrip("/")
    if not app or not scope or not tenant or not public or scope != str(scope_id):
        return None
    parsed = urlsplit(public)
    if not re.fullmatch(r"cli_[A-Za-z0-9_]{1,100}", app) or parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise FeishuFailure("feishu_configuration_invalid")
    try:
        secret = env_value("TKOS_SOURCE_FEISHU_APP_SECRET")
    except RuntimeConfigError:
        raise FeishuFailure("feishu_configuration_invalid") from None
    return Settings(app, secret, scope, tenant, f"{public}/v1/world-app/source-notifications/oauth/callback") if secret else None


def authorization_url(config, state):
    return "https://accounts.feishu.cn/open-apis/authen/v1/authorize?" + urlencode({
        "client_id": config.app_id, "response_type": "code", "redirect_uri": config.redirect_uri,
        "scope": "auth:user.id:read", "prompt": "consent", "state": state})


def _request(method, url, *, data=None, body=None, token=None, sending=False, updating=False):
    try:
        with HTTP(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(5, connect=3)) as client:
            response = client.request(method, url, data=data, json=body,
                headers={"Authorization": f"Bearer {token}"} if token else {})
        if response.status_code == 429:
            raise FeishuFailure("feishu_rate_limited", retryable=True)
        if len(response.content) > 65536:
            raise ValueError()
        payload = response.json()
        if not isinstance(payload, dict) or type(payload.get("code")) is not int:
            raise ValueError()
        if payload["code"] in _RATE:
            raise FeishuFailure("feishu_rate_limited", retryable=True)
        if response.status_code >= 500:
            raise FeishuFailure("delivery_unknown" if sending else "feishu_unavailable", retryable=not sending, unknown=sending)
        if not 200 <= response.status_code < 300 or payload["code"] != 0:
            raise FeishuFailure("feishu_rejected")
        return payload
    except FeishuFailure:
        raise
    except (httpx.HTTPError, ValueError, TypeError):
        raise FeishuFailure("delivery_unknown" if sending else "feishu_update_unverified" if updating else "feishu_unavailable",
                            retryable=not sending, unknown=sending) from None


def _access_token(config, **grant):
    result = _request("POST", TOKEN_URL, data={"client_id": config.app_id, "client_secret": config.secret, **grant})
    token = result.get("access_token")
    if not isinstance(token, str) or not token or type(result.get("expires_in")) is not int or result["expires_in"] <= 0:
        raise FeishuFailure("feishu_response_invalid")
    return token


def verify_identity(config, code):
    # No offline_access, refresh persistence, profile backfill or recipient lookup.
    token = _access_token(config, grant_type="authorization_code", code=code, redirect_uri=config.redirect_uri)
    result = _request("GET", f"{API}/authen/v1/user_info", token=token).get("data")
    if not isinstance(result, dict) or not isinstance(result.get("open_id"), str) or not _OPEN_ID.fullmatch(result["open_id"]) or result.get("tenant_key") != config.tenant_key:
        raise FeishuFailure("feishu_identity_mismatch")
    return {"app_id": config.app_id, "open_id": result["open_id"], "tenant_key": config.tenant_key}


def deliver(config, open_id, text, key, *, message_id=None):
    if not _OPEN_ID.fullmatch(open_id) or (message_id is not None and not _MESSAGE_ID.fullmatch(message_id)):
        raise FeishuFailure("feishu_destination_invalid")
    token = _access_token(config, grant_type="client_credentials", scope="im:message:send_as_bot im:message:update")
    import json

    content = json.dumps({"text": text}, ensure_ascii=False, separators=(",", ":"))
    if message_id:
        _request("PUT", f"{API}/im/v1/messages/{message_id}", body={"content": content}, token=token, updating=True)
        return message_id
    result = _request("POST", f"{API}/im/v1/messages?receive_id_type=open_id", body={
        "receive_id": open_id, "msg_type": "text", "content": content, "uuid": key}, token=token, sending=True)
    data = result.get("data")
    identifier = data.get("message_id") if isinstance(data,dict) else None
    if not isinstance(identifier, str) or not _MESSAGE_ID.fullmatch(identifier):
        raise FeishuFailure("delivery_unknown", unknown=True)
    return identifier
