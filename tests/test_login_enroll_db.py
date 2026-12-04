"""ADR-0022 决定六（迁移 0072）：第一次使用的库入口与开通登录的写库入口，在隔离库上测。

库入口本身：应用角色只经 gov_login_enroll 写申请，表里的行它读不到也写不了；限流、配对码摘要不重、全站 500 条上限、
过期申请的清理；gov_login_enrollment_link 不在本事务记下的结构变更里就答 STRUCTURE_CHANGE_REQUIRED，调用前后三个会话
变量不变。

后半是经结构核心开通登录的完整流程，在 provision.py 按 0.3 供给、装了默认结构策略的随机 scope 上（同
tests/test_world_structure_db.py）：在「第一次使用」页拿码、加人带登录后，本人用自己的密码登得进；给已有的人开通；申请不对、这人有过凭证或账号、
邮箱已有账号时整个变更回滚、已有账号不动；不在记下这一步的变更里调写库入口什么都不写；本人经结构接口开通要策略里有
open_login。这样建的账号邮箱是本人自报的：控制面 add-login-account 不复用它，飞书第一次登录不按企业邮箱绑它，控制面
link-feishu 照样能绑。

会动全站状态的（500 条上限、清理、限流）都在最后回滚的事务里做，不留行。盐与派生键用形状合法的假值：库只核形状；只有
真要登录的那个用例走页面、按真密码派生。
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import secrets
from types import SimpleNamespace
import time
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
import pytest

from memory_service_runtime.governed import control, db, login_accounts, world_roster
from memory_service_runtime.governed import world_structure as structure
from memory_service_runtime.governed.errors import GovernedError
from memory_service_runtime.governed.world_structure_models import PAIRING_ALPHABET, POLICY_SCHEMA, pairing_digest
from tests.test_world_structure_db import (
    EVERYTHING, SPEC_A, _app_transaction, _apply, _footprint, _intent, _policy_file, _provision, _scope, provision,
)
from tests.test_world_v03_lifecycle_db import DOCS, _run

pytestmark = [pytest.mark.db]
SALT, PARAMS, KEY = "0" * 32, "scrypt:17:8:1", "1" * 64


def _hex() -> str:
    return hashlib.sha256(uuid4().bytes).hexdigest()


def _enroll(conn, email: str, *, pairing: str | None = None, requester: str | None = None, salt: str = SALT,
            params: str = PARAMS, key: str = KEY) -> dict:
    return conn.execute("SELECT public.gov_login_enroll(%s,%s,%s,%s,%s,%s) AS result",
                        (email, salt, params, key, pairing or _hex(), requester or _hex())).fetchone()["result"]


def _link(conn, scope: str, principal: str, email: str, pairing: str, access_level: str = "full") -> dict:
    return conn.execute("SELECT public.gov_login_enrollment_link(%s,%s,%s,%s,%s) AS result",
                        (scope, principal, email, access_level, pairing)).fetchone()["result"]


def _settings(conn) -> tuple:
    """写库入口会改的三个会话变量。没设过的读作空串：入口还回去的是空串，库里各谓词对两者一视同仁。"""
    row = conn.execute("SELECT coalesce(current_setting('app.login_service',true),'') AS login,"
                       " coalesce(current_setting('app.runtime_write_capability',true),'') AS capability,"
                       " coalesce(current_setting('app.governed_scope_id',true),'') AS scope").fetchone()
    return row["login"], row["capability"], row["scope"]


def _app():
    return psycopg.connect(os.environ["APP_DATABASE_URL"], row_factory=dict_row)


# ------------------------------------------------------------------ 应用角色只经入口
def test_the_application_role_enrolls_through_the_entry_point_and_sees_no_row():
    with _app() as conn, conn.transaction(force_rollback=True):
        started = time.time()
        result = _enroll(conn, "  Synthetic.Newcomer@Example.TEST ")
        assert set(result) == {"expires_at"}
        assert abs(float(result["expires_at"]) - started - 7 * 86400) < 60
        assert conn.execute("SELECT count(*) AS n FROM gov_login_enrollments").fetchone()["n"] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute("INSERT INTO gov_login_enrollments(email, password_salt, password_params, password_key_digest,"
                         " pairing_digest, requester_digest, expires_at) VALUES (%s,%s,%s,%s,%s,%s,"
                         " clock_timestamp()+interval '1 day')",
                         ("synthetic@example.test", SALT, PARAMS, KEY, _hex(), _hex()))


def test_a_malformed_enrollment_is_refused():
    good = {"salt": SALT, "params": PARAMS, "key": KEY}
    with _app() as conn, conn.transaction(force_rollback=True):
        for email in ("no-at-sign.example.test", "@example.test", "synthetic@", "synthetic @example.test",
                      "a@" + "b" * 253, ""):
            assert _enroll(conn, email) == {"error": "ENROLL_UNAVAILABLE"}, email
        for field, value in (("salt", "0" * 31), ("salt", "A" * 32), ("params", "pbkdf2:1:1:1"), ("key", "z" * 64)):
            assert _enroll(conn, "synthetic@example.test", **{**good, field: value}) == {"error": "ENROLL_UNAVAILABLE"}
        assert _enroll(conn, "synthetic@example.test", pairing="0" * 63) == {"error": "ENROLL_UNAVAILABLE"}
        assert _enroll(conn, "synthetic@example.test", requester="x") == {"error": "ENROLL_UNAVAILABLE"}


def test_enrollment_is_rate_limited_per_requester_like_the_login_form():
    requester = _hex()
    with _app() as conn, conn.transaction(force_rollback=True):
        answers = [_enroll(conn, f"synthetic-{n}@example.test", requester=requester) for n in range(11)]
        assert all("expires_at" in answer for answer in answers[:10])
        assert answers[10] == {"error": "LOGIN_RATE_LIMITED"}
        assert "expires_at" in _enroll(conn, "synthetic-other@example.test")


def test_a_pairing_digest_already_taken_is_refused():
    pairing = _hex()
    with _app() as conn, conn.transaction(force_rollback=True):
        assert "expires_at" in _enroll(conn, "synthetic-a@example.test", pairing=pairing)
        assert _enroll(conn, "synthetic-b@example.test", pairing=pairing) == {"error": "PAIRING_TAKEN"}


def test_link_outside_a_recorded_structure_change_is_refused_and_keeps_the_session_settings():
    scope = str(uuid4())
    with _app() as conn, conn.transaction(force_rollback=True):
        conn.execute("SELECT set_config('app.login_service','off',true), set_config('app.governed_scope_id',%s,true),"
                     " set_config('app.runtime_write_capability','world-runtime-a1',true)", (scope,))
        before = _settings(conn)
        for declared in (None, "not-a-uuid", str(uuid4())):
            if declared is not None:
                conn.execute("SELECT set_config('app.structure_change_id',%s,true)", (declared,))
            assert _link(conn, scope, str(uuid4()), "synthetic@example.test", _hex()) == {
                "error": "STRUCTURE_CHANGE_REQUIRED"}, declared
            assert _settings(conn) == before


# ------------------------------------------------------------------ 全站状态：上限与清理（控制面，回滚）
def _pending(conn) -> int:
    return conn.execute("SELECT count(*) AS n FROM gov_login_enrollments"
                        " WHERE used_at IS NULL AND expires_at > clock_timestamp()").fetchone()["n"]


@pytest.mark.owner
def test_at_most_500_pending_enrollments_across_the_site():
    with control._connect() as conn, conn.transaction(force_rollback=True):
        control._begin(conn)
        for n in range(max(500 - _pending(conn), 0)):
            assert "expires_at" in _enroll(conn, f"synthetic-cap-{n}@example.test"), n
        assert _pending(conn) == 500
        assert _enroll(conn, "synthetic-one-more@example.test") == {"error": "ENROLL_UNAVAILABLE"}
        assert _pending(conn) == 500


@pytest.mark.owner
def test_an_enrollment_expired_over_a_day_ago_is_cleared_by_the_next_one():
    stale, recent = _hex(), _hex()
    with control._connect() as conn, conn.transaction(force_rollback=True):
        control._begin(conn)
        for pairing in (stale, recent):
            assert "expires_at" in _enroll(conn, "synthetic-old@example.test", pairing=pairing)
        conn.execute("UPDATE gov_login_enrollments SET created_at=clock_timestamp()-interval '9 days',"
                     " expires_at=clock_timestamp()-interval '25 hours' WHERE pairing_digest=%s", (stale,))
        conn.execute("UPDATE gov_login_enrollments SET created_at=clock_timestamp()-interval '8 days',"
                     " expires_at=clock_timestamp()-interval '23 hours' WHERE pairing_digest=%s", (recent,))
        assert "expires_at" in _enroll(conn, "synthetic-new@example.test")
        left = {row["pairing_digest"] for row in conn.execute(
            "SELECT pairing_digest FROM gov_login_enrollments WHERE pairing_digest = ANY(%s)", ([stale, recent],))}
        assert left == {recent}


# ------------------------------------------------------------------ 经结构核心开通登录
PASSWORD = "synthetic correct horse battery"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    patch.setattr(provision, "DOCS", DOCS)
    tmp = tmp_path_factory.mktemp("login-enroll")
    try:
        a = _provision(tmp, "enroll", SPEC_A)
        _run(control.install_structure_policy, scope_id=a["scope_id"], content_json=str(_policy_file(tmp, a)))
        yield SimpleNamespace(a=a, tmp=tmp, pid={key: p["principal_id"] for key, p in a["principals"].items()},
                              domain=a["domains"])
    finally:
        patch.undo()


def _code() -> str:
    return "".join(secrets.choice(PAIRING_ALPHABET) for _ in range(12))


def _email() -> str:
    return f"synthetic-{uuid4().hex[:12]}@example.test"


def _enrolled(email: str) -> str:
    """像「第一次使用」页那样留一条申请（应用角色，假键），交回配对码。"""
    code = _code()
    with _app() as conn:
        assert "expires_at" in _enroll(conn, email, pairing=pairing_digest(code))
    return f"{code[:4]}-{code[4:8]}-{code[8:]}".lower()  # 本人照页面抄的样子，大小写不论


def _newcomer(world, login: dict | None = None, *, name: str = "Synthetic newcomer") -> dict:
    return {"intent": "add_principal", "principal_type": "human", "display_name": name,
            "roles": [{"domain_id": world.domain["eo"], "role": "IC"}], **({"login": login} if login else {})}


def _owner(query: str, params: tuple = ()) -> list[dict]:
    with control._connect() as conn:
        control._begin(conn)
        return conn.execute(query, params).fetchall()


def _enrollment(code: str) -> dict:
    [row] = _owner("SELECT email, used_at, account_id, change_id FROM gov_login_enrollments WHERE pairing_digest=%s",
                   (pairing_digest(code.replace("-", "").upper()),))
    return row


def _account(email: str) -> dict | None:
    rows = _owner("SELECT account_id, password_salt, password_key_digest, password_set_at FROM gov_login_accounts"
                  " WHERE email=%s", (email,))
    return rows[0] if rows else None


def _links(scope: str, principal: str) -> list[dict]:
    return _owner("SELECT account_id, access_level FROM gov_login_account_principals WHERE scope_id=%s"
                  " AND principal_id=%s", (scope, principal))


def _refused(world, change: dict, reason: str) -> GovernedError:
    footprint = _footprint(world.a)
    with pytest.raises(GovernedError) as refused:
        _apply(world.a, change=_intent(change), reason=reason)
    assert _footprint(world.a) == footprint
    return refused.value


@pytest.mark.owner
def test_a_person_who_enrolled_on_the_page_logs_in_with_the_password_they_chose(world, monkeypatch, request):
    from fastapi.testclient import TestClient
    from starlette.applications import Starlette

    from memory_service_runtime.governed.oauth_routes import routes

    a, email, public = world.a, _email(), "http://127.0.0.1:8050"
    monkeypatch.setenv("DATABASE_URL", os.environ["APP_DATABASE_URL"])  # 页面与登录用应用角色；控制面另走迁移所有者
    db._close_pool()
    request.addfinalizer(db._close_pool)
    host = "synthetic-" + uuid4().hex
    client = TestClient(Starlette(routes=routes(public)), base_url=public, client=(host, 1), follow_redirects=False)
    form = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', client.get("/oauth/enroll").text))
    page = client.post("/oauth/enroll", data={**form, "email": email.upper(), "password": PASSWORD, "again": PASSWORD})
    assert page.status_code == 200, page.text
    code = html.unescape(re.search(r'<p class="pairing">([^<]+)</p>', page.text).group(1))
    before = _footprint(a)
    result = _apply(a, change=_intent(_newcomer(world, {"email": email.upper(), "pairing_code": code,
                                                        "read_only": True})), reason="新同事入职，开通只读登录")
    steps, change_id = result["request"]["steps"], result["change"]["change_id"]
    newcomer = steps[0]["principal_id"]
    assert [step["step"] for step in steps] == ["add_principal", "grant_role", "open_login"]
    assert code.replace("-", "").upper() not in str(result)  # 记录里只有配对码的摘要
    after = _footprint(a)
    assert after["gov_principals"] == before["gov_principals"] + 1
    assert after["gov_protocol_control_events"] == before["gov_protocol_control_events"] + 1
    account = _account(email)
    assert _links(a["scope_id"], newcomer) == [{"account_id": account["account_id"], "access_level": "read"}]
    assert {key: str(value) for key, value in _enrollment(code).items() if key != "used_at"} == {
        "email": email, "account_id": str(account["account_id"]), "change_id": change_id}
    [event] = _owner("SELECT detail, actor FROM gov_protocol_control_events WHERE scope_id=%s"
                     " AND event_type='login_account_set' AND detail->>'change_id'=%s", (a["scope_id"], change_id))
    assert event["actor"] == "structure-enroll"
    assert {key: event["detail"][key] for key in ("principal_id", "account_id", "access_level")} == {
        "principal_id": newcomer, "account_id": str(account["account_id"]), "access_level": "read"}

    checked = login_accounts.check(email, PASSWORD, host)
    assert [(item["scope_id"], item["display_name"], item["access_level"]) for item in checked["scopes"]] == [
        (a["scope_id"], "Synthetic newcomer", "read")]
    assert login_accounts.check(email, PASSWORD + " wrong", host) == {"error": "LOGIN_FAILED"}


@pytest.mark.owner
def test_a_login_is_opened_for_someone_added_earlier_and_the_session_settings_survive(world):
    a, email = world.a, _email()
    added = _apply(a, change=_intent(_newcomer(world, name="Synthetic earlier")), reason="先加人，登录以后再开")
    person = added["request"]["steps"][0]["principal_id"]
    code = _enrolled(email)
    with control._connect() as conn:
        control._begin(conn, a["scope_id"])
        before = _settings(conn)
        opened = structure.apply_as_control_plane(conn, a["scope_id"], label="test operator", reason="给他开通登录",
                                                  change=_intent({"intent": "open_login", "principal_id": person,
                                                                  "email": email, "pairing_code": code}))
        assert _settings(conn) == before
    assert [step["step"] for step in opened["request"]["steps"]] == ["open_login"]
    assert _links(a["scope_id"], person) == [{"account_id": _account(email)["account_id"], "access_level": "full"}]


@pytest.mark.owner
@pytest.mark.parametrize("wrong", ["code", "email", "used", "expired"])
def test_an_enrollment_that_does_not_match_rolls_the_whole_change_back(world, wrong):
    email = _email()
    code = _enrolled(email)
    login = {"email": email, "pairing_code": code}
    if wrong == "code":
        login["pairing_code"] = _code()
    elif wrong == "email":
        login["email"] = _email()
    elif wrong == "used":
        _apply(world.a, change=_intent(_newcomer(world, login, name="Synthetic first user")), reason="第一个人用掉它")
    else:
        with control._connect() as conn:
            control._begin(conn)
            conn.execute("UPDATE gov_login_enrollments SET created_at=clock_timestamp()-interval '8 days',"
                         " expires_at=clock_timestamp()-interval '1 second' WHERE pairing_digest=%s",
                         (pairing_digest(code.replace("-", "").upper()),))
    accounts = _owner("SELECT count(*) AS n FROM gov_login_accounts")
    refused = _refused(world, _newcomer(world, login), f"申请不对（{wrong}）就整个不办")
    assert (refused.code, refused.status) == ("INVALID_STATE", 409) and "/oauth/enroll" in refused.message
    assert _owner("SELECT count(*) AS n FROM gov_login_accounts") == accounts
    assert (_enrollment(code)["used_at"] is None) == (wrong != "used")


@pytest.mark.owner
def test_an_email_that_already_has_an_account_is_refused_and_the_account_is_untouched(world):
    email = _email()
    _apply(world.a, change=_intent(_newcomer(world, {"email": email, "pairing_code": _enrolled(email)},
                                             name="Synthetic owner of the email")), reason="这个邮箱先有了账号")
    account = _account(email)
    again = _enrolled(email)  # 页面照样给配对码，不当探测器
    refused = _refused(world, _newcomer(world, {"email": email, "pairing_code": again}), "同一个邮箱再开一次")
    assert refused.code == "INVALID_STATE" and "issue-invite" in refused.message
    assert _account(email) == account
    assert _enrollment(again)["used_at"] is None


@pytest.mark.owner
def test_a_wrong_code_for_an_email_that_has_an_account_is_refused_as_a_wrong_enrollment(world):
    email = _email()
    _apply(world.a, change=_intent(_newcomer(world, {"email": email, "pairing_code": _enrolled(email)},
                                             name="Synthetic holder of the email")), reason="这个邮箱先有了账号")
    account = _account(email)
    # 申请先判（ENROLLMENT_UNAVAILABLE）：手里没有这个邮箱配对码的人，借这一步探不出它有没有账号
    refused = _refused(world, _newcomer(world, {"email": email, "pairing_code": _code()}), "配对码不对、邮箱又已有账号")
    assert refused.code == "INVALID_STATE" and "/oauth/enroll" in refused.message
    assert "issue-invite" not in refused.message
    assert _account(email) == account


@pytest.mark.owner
def test_an_account_with_a_self_reported_email_is_neither_reused_nor_bound_to_feishu_by_email(world, monkeypatch,
                                                                                               request):
    a = world.a
    email, vouched = (f"synthetic-{uuid4().hex[:12]}@example.com" for _ in range(2))  # 飞书按企业邮箱自动绑只认这个域
    _apply(a, change=_intent(_newcomer(world, {"email": email, "pairing_code": _enrolled(email)},
                                       name="Synthetic self-registered")), reason="自报邮箱开通的人")
    other, owner_of_vouched = (_apply(a, change=_intent(_newcomer(world, name=name)), reason="再加两个人")
                               ["request"]["steps"][0]["principal_id"]
                               for name in ("Synthetic real owner", "Synthetic vouched"))
    account = _account(email)
    with pytest.raises(control.ControlError) as refused:
        _run(control.add_login_account, scope_id=a["scope_id"], principal_id=other, email=email, read_only=False)
    assert refused.value.code == "INVALID_STATE" and "issue-invite" in refused.value.message
    assert _links(a["scope_id"], other) == [] and _account(email) == account
    _run(control.add_login_account, scope_id=a["scope_id"], principal_id=owner_of_vouched, email=vouched,
         read_only=False)  # 对照：管理员给的邮箱照旧

    monkeypatch.setenv("DATABASE_URL", os.environ["APP_DATABASE_URL"])  # 飞书回调用应用角色；控制面另走迁移所有者
    db._close_pool()
    request.addfinalizer(db._close_pool)
    host, tenant = "synthetic-" + uuid4().hex, "synthetic-feishu-tenant"

    def feishu(union: str, enterprise_email: str) -> dict:
        state = login_accounts.feishu_start({"client_id": "synthetic"}, host)["state"]
        return login_accounts.feishu_login(state, None, tenant, union, enterprise_email)

    unions = {key: f"on_synthetic_{key}_{uuid4().hex[:8]}" for key in ("self", "vouched")}
    assert "ticket" in feishu(unions["vouched"], vouched.upper())
    assert feishu(unions["self"], email)["error"] == "FEISHU_NOT_LINKED"
    assert _owner("SELECT count(*) AS n FROM gov_login_feishu_links WHERE account_id=%s",
                  (account["account_id"],)) == [{"n": 0}]
    _run(control.link_feishu, scope_id=a["scope_id"], email=email, tenant_key=tenant, union_id=unions["self"])
    signed_in = feishu(unions["self"], email)
    assert [item["display_name"] for item in signed_in["scopes"]] == ["Synthetic self-registered"]


@pytest.mark.owner
def test_someone_who_had_a_credential_or_a_login_is_not_eligible(world, tmp_path):
    a = world.a
    person = _apply(a, change=_intent(_newcomer(world, name="Synthetic former holder")),
                    reason="加一个先签过凭证的人")["request"]["steps"][0]["principal_id"]
    issued = _run(control.issue_credential, scope_id=a["scope_id"], principal_id=person, label="synthetic",
                  token_file=str(tmp_path / "former.token"), expires_in_days=None)
    _run(control.revoke_credential, scope_id=a["scope_id"], credential_id=issued["credential_id"])
    email = _email()
    code = _enrolled(email)
    refused = _refused(world, {"intent": "open_login", "principal_id": person, "email": email, "pairing_code": code},
                       "吊销过凭证的人也不经这里开通")
    assert refused.code == "INVALID_STATE" and "credential or a login" in refused.message
    assert _account(email) is None and _enrollment(code)["used_at"] is None

    first = _email()
    linked = _apply(a, change=_intent(_newcomer(world, {"email": first, "pairing_code": _enrolled(first)},
                                                name="Synthetic already linked")), reason="已经连过账号的人")
    linked_person = linked["request"]["steps"][0]["principal_id"]
    email = _email()
    refused = _refused(world, {"intent": "open_login", "principal_id": linked_person, "email": email,
                               "pairing_code": _enrolled(email)}, "连过账号的人不再连第二个")
    assert refused.code == "INVALID_STATE" and _account(email) is None


@pytest.mark.owner
def test_the_link_entry_point_writes_nothing_outside_a_change_that_carries_its_step(world):
    a, email = world.a, _email()
    code = _enrolled(email)
    digest = pairing_digest(code.replace("-", "").upper())
    person = _apply(a, change=_intent(_newcomer(world, name="Synthetic not yet linked")),
                    reason="一个还没登录过的人")["request"]["steps"][0]["principal_id"]
    with control._connect() as conn, conn.transaction(force_rollback=True):
        control._begin(conn, a["scope_id"])
        other = structure.apply_as_control_plane(conn, a["scope_id"], label="test operator", reason="本事务里的别的变更",
                                                 change=_intent({"intent": "change_roles", "grant": [
                                                     {"principal_id": person, "domain_id": world.domain["ops"],
                                                      "role": "IC"}]}))
        conn.execute("SELECT set_config('app.structure_change_id',%s,true)", (other["change"]["change_id"],))
        before = _settings(conn)
        assert _link(conn, a["scope_id"], person, email, digest) == {"error": "STRUCTURE_CHANGE_REQUIRED"}
        assert _settings(conn) == before
    earlier = _apply(a, change=_intent({"intent": "open_login", "principal_id": person, "email": email,
                                        "pairing_code": code}), reason="正经开通一次")
    account = _account(email)
    with control._connect() as conn, conn.transaction(force_rollback=True):  # 别的事务记下的那一步，原样再调也不认
        control._begin(conn, a["scope_id"])
        conn.execute("SELECT set_config('app.structure_change_id',%s,true)", (earlier["change"]["change_id"],))
        assert _link(conn, a["scope_id"], person, email, digest) == {"error": "STRUCTURE_CHANGE_REQUIRED"}
    assert _account(email) == account and len(_links(a["scope_id"], person)) == 1


@pytest.mark.owner
def test_a_used_enrollment_is_cleared_after_30_days(world):
    email = _email()
    code = _enrolled(email)
    _apply(world.a, change=_intent(_newcomer(world, {"email": email, "pairing_code": code})), reason="用掉一条申请")
    digest = pairing_digest(code.replace("-", "").upper())
    with control._connect() as conn, conn.transaction(force_rollback=True):
        control._begin(conn)
        conn.execute("UPDATE gov_login_enrollments SET used_at=clock_timestamp()-interval '31 days'"
                     " WHERE pairing_digest=%s", (digest,))
        assert "expires_at" in _enroll(conn, _email())
        assert conn.execute("SELECT count(*) AS n FROM gov_login_enrollments WHERE pairing_digest=%s",
                            (digest,)).fetchone()["n"] == 0


@pytest.mark.owner
def test_a_person_opens_a_login_under_the_application_role_once_the_policy_allows_it(world, tmp_path):
    a, pid = world.a, world.pid
    ceo = structure.Person(pid["ceo"], {"mode": "current_dialogue", "decision": "confirm", "text": "确认，给他开通"})
    person = _apply(a, change=_intent(_newcomer(world, name="Synthetic via dialogue")),
                    reason="先加人，登录之后再开")["request"]["steps"][0]["principal_id"]
    email = _email()
    change = _intent({"intent": "open_login", "principal_id": person, "email": email, "pairing_code": _enrolled(email)})

    def submit():
        with _app_transaction(a) as conn:
            policy, roster = structure.current_policy(conn, a["scope_id"]), world_roster.load(conn, _scope(a))
            request = structure.prepare(policy, roster, ceo, change, "本人在对话里确认开通", change_id=str(uuid4()))
            before = _settings(conn)
            outcome = structure.commit(conn, a["scope_id"], request, ceo)
            assert _settings(conn) == before
            return outcome

    with pytest.raises(GovernedError) as refused:  # 已装的默认策略不含 open_login
        submit()
    assert refused.value.code == "FORBIDDEN"
    content = tmp_path / "with-open-login.json"
    content.write_text(json.dumps({"schema_version": POLICY_SCHEMA, "grants": [
        {"holder": {"domain_id": world.domain["company"], "role": "CEO"}, "operations": [*EVERYTHING, "open_login"]}]}),
        encoding="utf-8")
    _run(control.install_structure_policy, scope_id=a["scope_id"], content_json=str(content))
    try:
        outcome = submit()
        assert outcome.change["channel"] == "structure_interface"
        assert _links(a["scope_id"], person) == [{"account_id": _account(email)["account_id"], "access_level": "full"}]
    finally:
        _run(control.install_structure_policy, scope_id=a["scope_id"], content_json=str(_policy_file(world.tmp, a)))
