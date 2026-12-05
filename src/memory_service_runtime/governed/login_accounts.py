"""邮箱加密码登录（ADR-0017 决定二，#262）与用飞书登录（ADR-0023，迁移 0065）：远程 MCP 的授权服务经这里读写账号、授权码与凭证。
飞书登录时库核不了飞书身份（App Secret 在 API 进程），它只要求身份出自一次 start 存下、没用过的 state。
「第一次使用」（ADR-0022 决定六，迁移 0072）在这里存下申请、交回配对码；申请变成账号在结构核心开通登录那一步。
用 Google、Microsoft 账号登录（ADR-0032，迁移 0073）同飞书：库核不了外部身份，只要求它出自一次 start 存下、没用过的 state；
没连过账号的身份先记成一次性的 hold，用密码或飞书登录后连上，或拿它在「第一次使用」留申请。

密码在这里用 scrypt 拉长（OWASP 参数 N=2^17、r=8、p=1），库里只存盐、参数与派生键的 SHA-256；每一步都调迁移 0044（0056 改了其中两个、加了吊销，0057 加了非回环跳转的确认）的
SECURITY DEFINER 入口，由库在一个事务里核派生键、一次性邀请码、票据或授权码，应用角色自己签不出凭证。
迁移 0071 加了 CIMD 客户端（#42）的写入与读取入口。
连库的写法同 credential_invites：连接池或直连，失败一律当作服务不可用。
"""
from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any
import unicodedata

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import PoolTimeout

from . import db
from .errors import GovernedError
from .world_structure_models import PAIRING_ALPHABET, pairing_digest

PARAMS = "scrypt:17:8:1"
# 至少 8 个字符（本人 10/28 定：15 位强制没必要）。NIST SP 800-63B-4 对单因素密码要 15 位，这里不满足；靠黑名单、
# 连续输错锁定与按来源限流兜住。黑名单只放最常见的一小撮与它们的模式，不是完整的泄露库。
MIN_LENGTH, MAX_LENGTH = 8, 256
_COMMON = {"12345678", "123456789", "1234567890", "87654321", "password", "password1", "password123", "passw0rd",
           "qwertyui", "qwerty123", "qwertyuiop", "1q2w3e4r", "1qaz2wsx", "iloveyou", "abcd1234", "abc12345",
           "11111111", "88888888", "66666666", "aaaaaaaa", "abcdefgh", "admin123", "welcome1", "examplecorp", "worldontology",
           "woaini1314", "a1234567", "zxcvbnm1", "123456789012345", "1234567890123456", "qwertyuiopasdfg", "qwertyuiopasdfgh", "passwordpassword",
           "password1234567", "iloveyouiloveyou", "aaaaaaaaaaaaaaa", "abcdefghijklmno", "abcdefghijklmnop",
           "qwertyuiop12345", "1q2w3e4r5t6y7u8", "examplecorpexamplecorp", "worldontologyworldontology"}


def password_problem(password: str, email: str = "") -> str | None:
    """新密码不合要求时说明为什么；合要求是 None。只看长度与黑名单，不设组成规则（NIST SP 800-63B-4）。"""
    password = unicodedata.normalize("NFC", password)
    if len(password) < MIN_LENGTH:
        return f"密码至少 {MIN_LENGTH} 个字符。"
    if len(password) > MAX_LENGTH:
        return f"密码最多 {MAX_LENGTH} 个字符。"
    folded = password.casefold()
    local = email.split("@")[0].casefold()
    if folded in _COMMON or len(set(folded)) <= 2 or folded in (email.casefold(), local):
        return "这个密码太常见或太好猜，换一个。"
    return None


def derive(password: str, salt: str, params: str) -> str:
    """scrypt 派生键（十六进制）。参数取自账号（或未知邮箱的诱饵），所以有没有这个账号花的时间一样。"""
    _, n, r, p = params.split(":")
    return hashlib.scrypt(unicodedata.normalize("NFC", password).encode("utf-8"), salt=bytes.fromhex(salt),
                          n=2 ** int(n), r=int(r), p=int(p), maxmem=512 * 1024 * 1024, dklen=32).hex()


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def requester(host: str) -> str:
    """限流桶：和领取邀请码共用一张表，按前缀分开。"""
    return _digest(f"login:{host}")


def _call(function: str, *args: Any) -> Any:
    url, max_size, timeout, connect_timeout = db._pool_config()
    if not url:
        raise GovernedError("EVIDENCE_UNAVAILABLE", "Login is unavailable.")
    marks = ",".join(["%s"] * len(args))
    try:
        connection = (db._pool(url, max_size, connect_timeout).connection(timeout=timeout) if max_size
                      else psycopg.connect(url, row_factory=dict_row, connect_timeout=connect_timeout))
        with connection as conn, conn.transaction():
            db.set_timeouts(conn)
            # 失败的尝试也要提交：限流与连续输错的计数才留得住。
            return conn.execute(f"SELECT public.{function}({marks}) AS result", args).fetchone()["result"]
    except (psycopg.Error, PoolTimeout):
        raise GovernedError("EVIDENCE_UNAVAILABLE", "Login is unavailable.") from None


def setup(invite_code: str, password: str, host: str) -> dict:
    """凭绑了邮箱的邀请码设密码：第一次、重设、连另一个 scope 都是这一步。"""
    salt = secrets.token_hex(16)
    return _call("gov_login_setup", _digest(invite_code.strip()), salt, PARAMS, derive(password, salt, PARAMS),
                 requester(host))


def _paired(function: str, *args: Any, host: str) -> dict:
    """「第一次使用」的两个入口共用：生成配对码（XXXX-XXXX-XXXX），库里只有它的摘要；摘要撞了库答 PAIRING_TAKEN，只在这时
    换一个码再试一次（别的拒绝再试也是白占限流）。"""
    for _ in range(2):
        code = "".join(secrets.choice(PAIRING_ALPHABET) for _ in range(12))
        result = _call(function, *args, pairing_digest(code), _digest(f"enroll:{host}"))
        if result.get("error") != "PAIRING_TAKEN":
            break
    return result if "error" in result else {**result, "pairing_code": f"{code[:4]}-{code[4:8]}-{code[8:]}"}


def enroll(email: str, password: str, host: str) -> dict:
    """「第一次使用」：存下邮箱（已规范化）、盐与派生键，交回配对码与到期时刻。不看邮箱有没有账号。"""
    salt = secrets.token_hex(16)
    return _paired("gov_login_enroll", email, salt, PARAMS, derive(password, salt, PARAMS), host=host)


def enroll_external(hold: str, provider: str, email: str, host: str) -> dict:
    """用刚核过、还没连上账号的外部身份（hold）留申请：只填邮箱、不设密码，交回配对码；成了 hold 用掉（迁移 0073）。"""
    return _paired("gov_login_enroll_external", _digest(hold), provider, email, host=host)


def check(email: str, password: str, host: str) -> dict:
    """核密码；对了交回一次性票据与能进的 scope。"""
    salted = _call("gov_login_salt", email)
    ticket = secrets.token_urlsafe(32)
    result = _call("gov_login_check", email, derive(password, salted["salt"], salted["params"]), requester(host),
                   _digest(ticket))
    return result if "error" in result else {**result, "ticket": ticket}


def change_password(email: str, current: str, new: str, host: str) -> dict:
    salted = _call("gov_login_salt", email)
    salt = secrets.token_hex(16)
    return _call("gov_login_change_password", email, derive(current, salted["salt"], salted["params"]),
                 salt, PARAMS, derive(new, salt, PARAMS), requester(host))


def feishu_start(pending: dict[str, str], host: str) -> dict:
    """用飞书登录的第一步（迁移 0065）：Agent 的待办授权请求存进库，交回飞书 state；库里只有它的摘要。"""
    state = secrets.token_urlsafe(32)
    result = _call("gov_login_feishu_start", _digest(state), Jsonb(pending), _digest(f"feishu-start:{host}"))
    return result if "error" in result else {**result, "state": state}


def feishu_open(state: str, host: str) -> dict:
    """飞书回调先过这一步（限流、state 还有效）才去问飞书；什么都不用掉。"""
    return _call("gov_login_feishu_open", _digest(state), _digest(f"feishu-callback:{host}"))


def feishu_login(state: str, failure: str | None, tenant_key: str | None, union_id: str | None,
                 enterprise_email: str | None) -> dict:
    """飞书回调：用掉 state，交回 start 存的待办请求，加上票据与能进的 scope，或出错的原因。"""
    ticket = secrets.token_urlsafe(32)
    result = _call("gov_login_feishu", _digest(state), failure, tenant_key, union_id, enterprise_email,
                   _digest(ticket))
    return result if "error" in result else {**result, "ticket": ticket}


def external_start(provider: str, purpose: str, pending: dict[str, str], host: str) -> dict:
    """用 Google、Microsoft 登录的第一步（迁移 0073）：待办授权请求与来意（login 或 enroll）存进库，交回 state。"""
    state = secrets.token_urlsafe(32)
    result = _call("gov_login_external_start", _digest(state), provider, purpose, Jsonb(pending),
                   _digest(f"external-start:{host}"))
    return result if "error" in result else {**result, "state": state}


def external_open(state: str, provider: str, host: str) -> dict:
    """回调先过这一步（限流、state 还有效、同一家）才去问提供方；什么都不用掉。"""
    return _call("gov_login_external_open", _digest(state), provider, _digest(f"external-callback:{host}"))


def external_login(state: str, provider: str, failure: str | None, issuer: str | None, subject: str | None) -> dict:
    """回调：用掉 state，交回待办与来意，加上票据，或出错的原因。没连过账号答 EXTERNAL_NOT_LINKED，另交回 hold。"""
    ticket, hold = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    result = _call("gov_login_external", _digest(state), provider, failure, issuer, subject, _digest(ticket),
                   _digest(hold))
    if result.get("error") == "EXTERNAL_NOT_LINKED":
        return {**result, "hold": hold}
    return result if "error" in result else {**result, "ticket": ticket}


def external_link(hold: str, provider: str, ticket: str) -> dict:
    """密码或飞书登录对了以后，把 hold 里的外部身份连到这个账号；票据不用掉，hold 用掉。"""
    return _call("gov_login_external_link", _digest(hold), provider, _digest(ticket))


def authorize(ticket: str, scope_id: str, client_id: str, redirect_uri: str, explicit: bool, challenge: str,
              resource: str | None) -> dict:
    """密码票据换授权码；库只对本机的跳转地址（回环 IP 字面量或 localhost）这样落码，别的答 CONSENT_REQUIRED（迁移 0057）。"""
    code = secrets.token_urlsafe(32)
    result = _call("gov_oauth_authorize", _digest(ticket), scope_id, client_id, redirect_uri, explicit, challenge,
                   resource, _digest(code))
    return result if "error" in result else {**result, "code": code}


def consent_prepare(ticket: str, scope_id: str, client_id: str, redirect_uri: str, explicit: bool, challenge: str,
                    resource: str | None, state: str) -> dict:
    """密码票据换一张绑定这次待办请求的一次性确认票据（5 分钟），连同确认页要显示的客户端自报名与访问级别。"""
    consent = secrets.token_urlsafe(32)
    result = _call("gov_oauth_consent_prepare", _digest(ticket), scope_id, client_id, redirect_uri, explicit, challenge,
                   resource, state, _digest(consent))
    return result if "error" in result else {**result, "consent": consent}


def consent_allow(consent: str, scope_id: str, client_id: str, redirect_uri: str, explicit: bool, challenge: str,
                  resource: str | None, state: str) -> dict:
    """本人点了“允许”：确认票据用掉，待办参数与绑定的逐项一致才落授权码。"""
    code = secrets.token_urlsafe(32)
    result = _call("gov_oauth_consent_allow", _digest(consent), scope_id, client_id, redirect_uri, explicit, challenge,
                   resource, state, _digest(code))
    return result if "error" in result else {**result, "code": code}


def consent_deny(consent: str) -> dict:
    return _call("gov_oauth_consent_deny", _digest(consent))


def authorization_code(code: str) -> dict | None:
    return _call("gov_oauth_code", _digest(code))


def exchange(code: str, client_id: str, issued_to: str | None) -> dict:
    token = secrets.token_urlsafe(48)
    result = _call("gov_oauth_exchange", _digest(code), client_id, _digest(token), issued_to)
    return result if "error" in result else {**result, "token": token}


def revoke(token: str, client_id: str) -> dict:
    """RFC 7009：只吊销这枚令牌，且它须是这个 client 领的（迁移 0056）。"""
    return _call("gov_oauth_revoke", _digest(token), client_id)


def client(client_id: str) -> dict | None:
    return _call("gov_oauth_client", client_id)


def register(client_id: str, info: dict) -> dict:
    return _call("gov_oauth_register", client_id, Jsonb(json.loads(json.dumps(info))), _digest("oauth-register"))


def cimd_client(client_id: str) -> dict | None:
    """CIMD 客户端库里的那一行（迁移 0071）：client_info、cache_until 与 fresh（按库的时钟还没到期）；不是 CIMD 的答 None。"""
    return _call("gov_oauth_cimd_client", client_id)


def cimd_upsert(client_id: str, info: dict, cache_seconds: int) -> dict:
    """写或刷新抓来、核过的 CIMD 文档；库把缓存时长夹到 5 分钟到 24 小时，盖不了 DCR 的行。"""
    return _call("gov_oauth_cimd_upsert", client_id, Jsonb(info), cache_seconds)
