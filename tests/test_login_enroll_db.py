"""ADR-0022 决定六（迁移 0072）：第一次使用的库入口与开通登录的写库入口，在隔离库上测。

库入口本身：应用角色只经 gov_login_enroll 写申请，表里的行它读不到也写不了；限流、配对码摘要不重、全站 500 条上限、
过期申请的清理；gov_login_enrollment_link 不在本事务记下的结构变更里就答 STRUCTURE_CHANGE_REQUIRED，调用前后三个会话
变量不变。

会动全站状态的（500 条上限、清理、限流）都在最后回滚的事务里做，不留行。盐与派生键用形状合法的假值：库只核形状。
"""
from __future__ import annotations

import hashlib
import os
import time
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
import pytest

from memory_service_runtime.governed import control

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
    row = conn.execute("SELECT current_setting('app.login_service',true) AS login,"
                       " current_setting('app.runtime_write_capability',true) AS capability,"
                       " current_setting('app.governed_scope_id',true) AS scope").fetchone()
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
        assert _enroll(conn, "synthetic-b@example.test", pairing=pairing) == {"error": "ENROLL_UNAVAILABLE"}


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
