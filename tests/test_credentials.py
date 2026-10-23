"""凭证生命周期（#32 批次 E）：有效期、签发、轮换、吊销与列表，都经控制面（迁移所有者）完成。

新凭证只写进 0600 的私有文件，不出现在命令输出与审计事件里；列表不显示摘要。吊销与零宽限轮换先推进
auth_epoch，与在途的已授权事务串行。需要 owner 身份，标 owner；应用角色那条另要 APP_DATABASE_URL。
"""
from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
import pytest
from fastapi.testclient import TestClient

from memory_service_runtime.governed import bootstrap, control, db
from memory_service_runtime.governed.errors import GovernedError

pytestmark = [pytest.mark.db, pytest.mark.owner]


@pytest.fixture
def seeded(monkeypatch):
    monkeypatch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    label = uuid4().hex[:12]
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        fixture = bootstrap.seed_scope(conn, f"runtime-acceptance-credentials-{label}",
                                       f"runtime-acceptance-credentials-company-{label}")
    yield fixture
    db._close_pool()


def _run(handler, **kwargs) -> dict:
    with control._connect() as conn:
        return handler(conn, SimpleNamespace(actor="test", reason="credential lifecycle test", **kwargs))


def _authenticates(token: str) -> bool:
    try:
        with db.transaction(token):
            return True
    except GovernedError as exc:
        assert exc.code == "UNAUTHENTICATED"
        return False


def _issue(seeded, path, **kwargs) -> dict:
    return _run(control.issue_credential, scope_id=seeded["scope_id"],
                principal_id=seeded["actors"]["agent"]["principal_id"], label="agent pilot",
                token_file=str(path), **{"expires_in_days": None, **kwargs})


def test_an_issued_credential_goes_only_to_its_private_file_and_authenticates(seeded, tmp_path):
    report = _issue(seeded, tmp_path / "agent.token", expires_in_days=30)
    token = (tmp_path / "agent.token").read_text().strip()
    assert oct((tmp_path / "agent.token").stat().st_mode & 0o777) == "0o600"
    assert token not in json.dumps(report, default=str) and len(token) >= 32
    assert report["principal_id"] == seeded["actors"]["agent"]["principal_id"] and report["expires_at"]
    assert _authenticates(token)


def test_the_token_file_is_never_overwritten(seeded, tmp_path):
    path = tmp_path / "exists.token"
    path.write_text("keep me")
    with pytest.raises(control.ControlError):
        _issue(seeded, path)
    assert path.read_text() == "keep me"


def test_an_expired_credential_is_refused(seeded, tmp_path):
    report = _issue(seeded, tmp_path / "expiring.token", expires_in_days=1)
    token = (tmp_path / "expiring.token").read_text().strip()
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        conn.execute("UPDATE gov_credentials SET expires_at = clock_timestamp() - interval '1 second' "
                     "WHERE credential_id=%s", (report["credential_id"],))
    assert not _authenticates(token)


def test_rotation_without_grace_revokes_the_old_credential_at_once(seeded, tmp_path):
    old = _issue(seeded, tmp_path / "old.token")
    rotated = _run(control.rotate_credential, scope_id=seeded["scope_id"], credential_id=old["credential_id"],
                   grace_minutes=0, expires_in_days=None, token_file=str(tmp_path / "new.token"))
    assert rotated["replaced_credential_id"] == old["credential_id"]
    assert not _authenticates((tmp_path / "old.token").read_text().strip())
    assert _authenticates((tmp_path / "new.token").read_text().strip())


def test_rotation_with_grace_keeps_the_old_credential_until_the_grace_ends(seeded, tmp_path):
    old = _issue(seeded, tmp_path / "old.token")
    _run(control.rotate_credential, scope_id=seeded["scope_id"], credential_id=old["credential_id"],
         grace_minutes=60, expires_in_days=None, token_file=str(tmp_path / "new.token"))
    assert _authenticates((tmp_path / "old.token").read_text().strip())
    listed = _run(control.list_credentials, scope_id=seeded["scope_id"], principal_id=None)
    [entry] = [item for item in listed["credentials"] if item["credential_id"] == old["credential_id"]]
    assert entry["expires_at"] is not None and entry["revoked_at"] is None


def test_every_step_is_audited_without_the_credential_or_its_digest(seeded, tmp_path):
    first = _issue(seeded, tmp_path / "first.token")
    rotated = _run(control.rotate_credential, scope_id=seeded["scope_id"], credential_id=first["credential_id"],
                   grace_minutes=0, expires_in_days=30, token_file=str(tmp_path / "second.token"))
    _run(control.revoke_credential, scope_id=seeded["scope_id"], credential_id=rotated["credential_id"])
    tokens = [(tmp_path / name).read_text().strip() for name in ("first.token", "second.token")]
    assert not any(_authenticates(token) for token in tokens)
    with pytest.raises(control.ControlError):  # 已吊销的再吊销是错误
        _run(control.revoke_credential, scope_id=seeded["scope_id"], credential_id=rotated["credential_id"])
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        events = conn.execute("SELECT event_type, detail FROM gov_protocol_control_events WHERE scope_id=%s"
                              " ORDER BY recorded_at, event_id", (seeded["scope_id"],)).fetchall()
    assert [event["event_type"] for event in events][-3:] == ["credential_issued", "credential_rotated",
                                                              "credential_revoked"]
    assert events[-2]["detail"]["auth_epoch"] < events[-1]["detail"]["auth_epoch"]
    written = json.dumps([event["detail"] for event in events])
    assert not any(value in written for token in tokens
                   for value in (token, hashlib.sha256(token.encode("utf-8")).hexdigest()))


@pytest.mark.parametrize("how", ["revoke", "rotate_without_grace"])
def test_revocation_waits_for_an_in_flight_transaction_that_already_passed_the_fence(seeded, tmp_path, how):
    issued = _issue(seeded, tmp_path / "held.token")
    token = (tmp_path / "held.token").read_text().strip()
    finished, failures = threading.Event(), []

    def revoke():
        try:
            if how == "revoke":
                _run(control.revoke_credential, scope_id=seeded["scope_id"], credential_id=issued["credential_id"])
            else:
                _run(control.rotate_credential, scope_id=seeded["scope_id"], credential_id=issued["credential_id"],
                     grace_minutes=0, expires_in_days=None, token_file=str(tmp_path / "next.token"))
            finished.set()
        except Exception as exc:  # noqa: BLE001 - 交给主线程断言
            failures.append(exc)

    with db.transaction(token):  # 已过栅栏、还没提交
        worker = threading.Thread(target=revoke)
        worker.start()
        assert _waits_for_a_lock("UPDATE gov_scopes SET auth_epoch" if how == "revoke" else "SELECT scope_id FROM gov_scopes")
        assert not finished.is_set()
    worker.join(30)
    assert not failures and finished.is_set()
    assert not _authenticates(token)


def _waits_for_a_lock(statement: str, seconds: float = 10.0) -> bool:
    """在 seconds 内看到另一个会话执行这条语句、正等着锁。autocommit：事务里的 pg_stat_activity 是一次快照。"""
    deadline = time.monotonic() + seconds
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as watcher:
        while time.monotonic() < deadline:
            if watcher.execute("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type='Lock' AND query LIKE %s",
                               (statement + "%",)).fetchone()[0]:
                return True
            time.sleep(0.05)
    return False


def test_a_failed_issue_leaves_no_token_file_and_the_path_can_be_reused(seeded, tmp_path):
    path = tmp_path / "retry.token"
    with pytest.raises(control.ControlError) as failed:
        _run(control.issue_credential, scope_id=seeded["scope_id"], principal_id=str(uuid4()), label="missing",
             token_file=str(path), expires_in_days=None)
    assert failed.value.code == "PRINCIPAL_NOT_FOUND" and not path.exists()
    _issue(seeded, path)
    assert _authenticates(path.read_text().strip())


def test_the_application_role_sees_only_its_own_credential_even_with_the_control_plane_setting(seeded):
    app_url = os.environ.get("APP_DATABASE_URL", "").strip()
    if not app_url:
        pytest.fail("需要 APP_DATABASE_URL（应用角色）：用 infra.py run --migration 跑会注入它", pytrace=False)
    agent = seeded["actors"]["agent"]
    with psycopg.connect(app_url, row_factory=dict_row) as conn:
        db.set_write_capability(conn)
        conn.execute("SELECT set_config('app.gov_control_plane', 'on', true)")
        conn.execute("SELECT set_config('app.governed_scope_id', %s, true)", (seeded["scope_id"],))
        conn.execute("SELECT set_config('app.governed_credential_digest', %s, true)",
                     (hashlib.sha256(agent["token"].encode("utf-8")).hexdigest(),))
        assert conn.execute("SELECT gov_control_plane_on() AS on").fetchone()["on"] is False
        rows = conn.execute("SELECT principal_id FROM gov_credentials").fetchall()
    assert [str(row["principal_id"]) for row in rows] == [agent["principal_id"]]


def test_the_listing_shows_identities_and_dates_but_never_digests(seeded, tmp_path):
    _issue(seeded, tmp_path / "listed.token")
    listed = _run(control.list_credentials, scope_id=seeded["scope_id"], principal_id=None)
    assert listed["credentials"] and all(
        set(item) == {"credential_id", "principal_id", "label", "access_level", "created_at", "expires_at",
                      "revoked_at", "last_used_at", "last_used_client", "issued_to", "purpose"}
        for item in listed["credentials"])
    assert "digest" not in json.dumps(listed, default=str)


def _listed(seeded, credential_id, **filters):
    return next(row for row in _run(control.list_credentials, scope_id=seeded["scope_id"],
                                    principal_id=None, **filters)["credentials"]
                if row["credential_id"] == credential_id)


def _app_client(monkeypatch, token, user_agent="credential-test/1"):
    # API 必须用受限应用角色；种子与控制面仍由 owner 完成。
    monkeypatch.setenv("DATABASE_URL", os.environ["APP_DATABASE_URL"])
    from memory_service_app.main import app
    return TestClient(app, headers={"Authorization": f"Bearer {token}", "user-agent": user_agent})


@pytest.mark.parametrize("pool_size", ["0", "1"])
def test_successful_authentication_records_usage_and_whoami_reads_the_previous_sample(seeded, tmp_path, monkeypatch, pool_size):
    monkeypatch.setenv("GOVERNED_POOL_MAX_SIZE", pool_size)
    issued = _issue(seeded, tmp_path / "used.token")
    client = _app_client(monkeypatch, (tmp_path / "used.token").read_text().strip())
    first = client.get("/v1/whoami")
    assert first.status_code == 200
    assert first.json()["credential"]["last_used_at"] is None
    row = _listed(seeded, issued["credential_id"])
    assert row["last_used_at"] and row["last_used_client"] == "credential-test/1"
    again = client.get("/v1/whoami", headers={"User-Agent": "another-client/2"})
    assert again.json()["credential"]["last_used_at"] == row["last_used_at"]
    assert again.json()["credential"]["last_used_client"] == "credential-test/1"
    assert _listed(seeded, issued["credential_id"])["last_used_at"] == row["last_used_at"]


def test_usage_refreshes_after_a_minute_and_stays_within_the_client_length_limit(seeded, tmp_path, monkeypatch):
    issued = _issue(seeded, tmp_path / "refresh.token")
    client = _app_client(monkeypatch, (tmp_path / "refresh.token").read_text().strip())
    assert client.get("/v1/whoami").status_code == 200
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        conn.execute("UPDATE gov_credentials SET last_used_at=clock_timestamp()-interval '2 minutes'"
                     " WHERE credential_id=%s", (issued["credential_id"],))
    before = _listed(seeded, issued["credential_id"])
    assert client.get("/v1/whoami", headers={"User-Agent": "x" * 1000}).status_code == 200
    after = _listed(seeded, issued["credential_id"])
    assert after["last_used_at"] > before["last_used_at"] and after["last_used_client"] == "x" * 256


def test_a_business_rollback_keeps_usage_but_does_not_commit_business_changes(seeded, tmp_path, monkeypatch):
    issued = _issue(seeded, tmp_path / "rollback.token")
    client = _app_client(monkeypatch, (tmp_path / "rollback.token").read_text().strip())
    token = (tmp_path / "rollback.token").read_text().strip()
    with pytest.raises(GovernedError):
        with db.transaction(token) as (conn, ctx):
            conn.execute("UPDATE gov_principals SET display_name='must roll back' WHERE principal_id=%s",
                         (ctx.principal_id,))
            raise GovernedError("INVALID_REQUEST")
    assert _listed(seeded, issued["credential_id"])["last_used_at"]
    assert client.get("/v1/whoami").json()["principal"]["display_name"] == "Synthetic agent"


def test_a_read_only_write_refusal_still_records_successful_authentication(seeded, tmp_path, monkeypatch):
    issued = _issue(seeded, tmp_path / "read.token", read_only=True)
    client = _app_client(monkeypatch, (tmp_path / "read.token").read_text().strip())
    response = client.post("/v1/actions", json={"action_type": "create_object", "target": None,
        "expected_versions": [], "idempotency_key": "read-only-usage-test", "reason": "Synthetic usage test",
        "params": {"object_type": "FeedbackThread", "domain_id": seeded["domain_id"],
                   "payload": {"title": "Synthetic feedback", "description": "Must not be created"}}})
    assert (response.status_code, response.json()["error"]["code"]) == (403, "READ_ONLY_CREDENTIAL")
    assert _listed(seeded, issued["credential_id"])["last_used_client"] == "credential-test/1"


@pytest.mark.parametrize("refusal", ["expired", "revoked", "inactive", "no_assignment"])
def test_unsuccessful_authentication_does_not_create_usage(seeded, tmp_path, monkeypatch, refusal):
    issued = _issue(seeded, tmp_path / "refused.token")
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        if refusal in ("expired", "revoked"):
            column = "expires_at" if refusal == "expired" else "revoked_at"
            conn.execute(f"UPDATE gov_credentials SET {column}=clock_timestamp()-interval '1 second'"
                         " WHERE credential_id=%s", (issued["credential_id"],))
        elif refusal == "inactive":
            conn.execute("UPDATE gov_principals SET active=false WHERE principal_id=%s",
                         (issued["principal_id"],))
        else:
            conn.execute("UPDATE gov_role_assignments SET active=false WHERE principal_id=%s",
                         (issued["principal_id"],))
    client = _app_client(monkeypatch, (tmp_path / "refused.token").read_text().strip())
    assert client.get("/v1/whoami").status_code == (401 if refusal in ("expired", "revoked") else 403)
    assert _listed(seeded, issued["credential_id"])["last_used_at"] is None


def test_unused_filter_includes_unobserved_and_old_credentials_but_excludes_recent_usage(seeded, tmp_path, monkeypatch):
    unused = _issue(seeded, tmp_path / "unused.token")
    recent = _issue(seeded, tmp_path / "recent.token")
    client = _app_client(monkeypatch, (tmp_path / "recent.token").read_text().strip())
    assert client.get("/v1/whoami").status_code == 200
    listed = _run(control.list_credentials, scope_id=seeded["scope_id"], principal_id=None, unused_for_days=7)
    ids = {row["credential_id"] for row in listed["credentials"]}
    assert unused["credential_id"] in ids and recent["credential_id"] not in ids
    assert _listed(seeded, unused["credential_id"])["access_level"] == "full"
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        conn.execute("UPDATE gov_credentials SET last_used_at=clock_timestamp()-interval '8 days'"
                     " WHERE credential_id=%s", (recent["credential_id"],))
    assert _listed(seeded, recent["credential_id"], unused_for_days=7)
    with pytest.raises(control.ControlError) as invalid:
        _run(control.list_credentials, scope_id=seeded["scope_id"], principal_id=None, unused_for_days=0)
    assert invalid.value.code == "INVALID_REQUEST"


def test_issuance_metadata_is_listed_audited_and_preserved_by_rotation(seeded, tmp_path):
    metadata = {"issued_to": "E&O 读取接入维护方", "purpose": "Synthetic read integration"}
    issued = _issue(seeded, tmp_path / "metadata.token", **metadata)
    rotated = _run(control.rotate_credential, scope_id=seeded["scope_id"], credential_id=issued["credential_id"],
                   grace_minutes=0, expires_in_days=30, token_file=str(tmp_path / "metadata-next.token"))
    for report in (issued, rotated, _listed(seeded, rotated["credential_id"])):
        assert {key: report[key] for key in metadata} == metadata
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        details = conn.execute("SELECT detail FROM gov_protocol_control_events WHERE scope_id=%s"
                               " AND event_type IN ('credential_issued','credential_rotated')",
                               (seeded["scope_id"],)).fetchall()
    assert len(details) == 2 and all({key: row["detail"][key] for key in metadata} == metadata for row in details)


def test_application_usage_cannot_read_or_modify_another_credential_of_the_same_principal(seeded, tmp_path, monkeypatch):
    first = _issue(seeded, tmp_path / "first-use.token")
    second = _issue(seeded, tmp_path / "second-use.token")
    _app_client(monkeypatch, (tmp_path / "first-use.token").read_text().strip())
    with db.transaction((tmp_path / "first-use.token").read_text().strip()) as (conn, _ctx):
        assert conn.execute("SELECT last_used_at FROM gov_credentials WHERE credential_id=%s",
                            (second["credential_id"],)).fetchone() is None
        assert conn.execute("UPDATE gov_credentials SET last_used_client='forged' WHERE credential_id=%s",
                            (second["credential_id"],)).rowcount == 0
    assert _listed(seeded, first["credential_id"])["last_used_at"]
    assert _listed(seeded, second["credential_id"])["last_used_at"] is None


def test_usage_lock_timeout_does_not_turn_a_successful_request_into_an_error(seeded, tmp_path, monkeypatch):
    issued = _issue(seeded, tmp_path / "locked.token")
    client = _app_client(monkeypatch, (tmp_path / "locked.token").read_text().strip())
    with control._connect() as blocker:
        control._begin(blocker, seeded["scope_id"])
        blocker.execute("SELECT 1 FROM gov_credentials WHERE credential_id=%s FOR UPDATE",
                        (issued["credential_id"],))
        assert client.get("/v1/whoami").status_code == 200
    assert _listed(seeded, issued["credential_id"])["last_used_at"] is None
    assert client.get("/v1/whoami").status_code == 200
    assert _listed(seeded, issued["credential_id"])["last_used_at"]


def test_concurrent_requests_do_not_rewrite_a_sample_within_the_minute(seeded, tmp_path, monkeypatch):
    issued = _issue(seeded, tmp_path / "concurrent.token")
    token = (tmp_path / "concurrent.token").read_text().strip()
    _app_client(monkeypatch, token)

    def use_credential(_):
        with db.transaction(token):
            pass

    def sample():
        with control._connect() as conn:
            control._begin(conn, seeded["scope_id"])
            return conn.execute("SELECT last_used_at, xmin::text FROM gov_credentials WHERE credential_id=%s",
                                (issued["credential_id"],)).fetchone()

    use_credential(None)
    before = sample()
    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(use_credential, range(8)))
    assert before["last_used_at"] and sample() == before


@pytest.mark.parametrize(("key", "value"), [("issued_to", ""), ("issued_to", "x" * 201),
    ("purpose", "x" * 501), ("purpose", " not trimmed")])
def test_invalid_issuance_metadata_leaves_no_file_or_credential(seeded, tmp_path, key, value):
    before = _run(control.list_credentials, scope_id=seeded["scope_id"], principal_id=None)
    path = tmp_path / "invalid-metadata.token"
    with pytest.raises(control.ControlError) as failed:
        _issue(seeded, path, **{key: value})
    assert failed.value.code == "INVALID_REQUEST" and not path.exists()
    assert _run(control.list_credentials, scope_id=seeded["scope_id"], principal_id=None) == before


def test_control_cli_accepts_issuance_metadata_and_the_unused_filter(seeded, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["tkos-governed-control", "issue-credential", "--scope-id", seeded["scope_id"],
        "--principal-id", seeded["actors"]["agent"]["principal_id"], "--issued-to", "E&O 接入维护方",
        "--purpose", "Synthetic read integration", "--read-only", "--no-expiry", "--reason", "Synthetic CLI check",
        "--token-file", str(tmp_path / "cli-issued.token")])
    control.main()
    issued = json.loads(capsys.readouterr().out)
    assert issued["ok"] and issued["issued_to"] == "E&O 接入维护方" and issued["access_level"] == "read"
    monkeypatch.setattr("sys.argv", ["tkos-governed-control", "list-credentials", "--scope-id", seeded["scope_id"],
        "--principal-id", seeded["actors"]["agent"]["principal_id"], "--unused-for-days", "7"])
    control.main()
    listed = json.loads(capsys.readouterr().out)
    assert issued["credential_id"] in {row["credential_id"] for row in listed["credentials"]}
