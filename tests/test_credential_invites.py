"""#232：控制面发码，真实应用角色匿名领取；一次性、原子替换、限流与审计。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
import pytest

from memory_service_runtime.governed import bootstrap, control, db

pytestmark = [pytest.mark.db, pytest.mark.owner]


@pytest.fixture
def seeded(monkeypatch):
    owner = os.environ["DATABASE_URL"]
    monkeypatch.setenv("MIGRATION_DATABASE_URL", owner)
    db._close_pool()
    label = uuid4().hex[:12]
    with psycopg.connect(owner, row_factory=dict_row) as conn:
        fixture = bootstrap.seed_scope(conn, f"runtime-acceptance-invite-{label}", f"runtime-acceptance-invite-company-{label}")
    monkeypatch.setenv("DATABASE_URL", os.environ["APP_DATABASE_URL"])
    yield fixture
    db._close_pool()


def _run(handler, **kwargs):
    with control._connect() as conn:
        return handler(conn, SimpleNamespace(actor="synthetic-operator", reason="Synthetic invitation test", **kwargs))


def _invite(seeded, path, actor="ceo", **kwargs):
    report = _run(control.issue_invite, scope_id=seeded["scope_id"],
        principal_id=seeded["actors"][actor]["principal_id"], label="Synthetic personal credential",
        expires_in_days=30, invite_file=str(path), **{"grace_minutes": 0, "read_only": False,
        "issued_to": "合成接入维护方", "purpose": "Synthetic invitation onboarding", **kwargs})
    return report, path.read_text().strip()


def _client():
    from memory_service_app.main import app
    return TestClient(app, client=("synthetic-client-" + uuid4().hex, 12345))


def _claim(client, code):
    return client.post("/v1/credentials/claim", json={"invite_code": code})


def _whoami(client, token):
    return client.get("/v1/whoami", headers={"Authorization": f"Bearer {token}"})


def _inventory(seeded):
    return _run(control.list_credentials, scope_id=seeded["scope_id"], principal_id=None)["credentials"]


def _events(seeded):
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        return conn.execute("SELECT event_type, detail FROM gov_protocol_control_events WHERE scope_id=%s"
                            " AND event_type IN ('credential_invite_issued','credential_claimed') ORDER BY recorded_at",
                            (seeded["scope_id"],)).fetchall()


def test_issue_invite_is_private_lasts_24_hours_and_changes_no_credentials(seeded, tmp_path):
    before = _inventory(seeded)
    started = datetime.now(timezone.utc)
    report, code = _invite(seeded, tmp_path / "person.invite")
    expiry = datetime.fromisoformat(report["expires_at"])
    assert started + timedelta(hours=23, minutes=59) < expiry <= datetime.now(timezone.utc) + timedelta(hours=24)
    assert len(code) == 43 and oct((tmp_path / "person.invite").stat().st_mode & 0o777) == "0o600"
    assert code not in json.dumps(report) and _inventory(seeded) == before
    [event] = _events(seeded)
    assert event["event_type"] == "credential_invite_issued" and event["detail"]["issued_to"] == "合成接入维护方"
    assert code not in json.dumps(event) and hashlib.sha256(code.encode()).hexdigest() not in json.dumps(event)


def test_claim_without_bearer_issues_the_persons_bound_credential_and_replaces_only_their_old_ones(seeded, tmp_path):
    report, code = _invite(seeded, tmp_path / "claim.invite")
    client = _client()
    before = _inventory(seeded)
    answer = _claim(client, code)
    assert answer.status_code == 200 and answer.headers["Cache-Control"] == "no-store"
    body = answer.json()
    assert body["scope_id"] == seeded["scope_id"] and body["principal_id"] == seeded["actors"]["ceo"]["principal_id"]
    assert body["access_level"] == "full" and body["invite_id"] == report["invite_id"]
    token = body["token"]
    identity = _whoami(client, token)
    assert identity.status_code == 200 and identity.json()["principal"]["principal_type"] == "human"
    assert identity.json()["principal"]["display_name"] == "Synthetic ceo"
    assert _whoami(client, seeded["actors"]["ceo"]["token"]).status_code == 401
    assert _whoami(client, seeded["actors"]["agent"]["token"]).status_code == 200
    assert _whoami(client, seeded["actors"]["domain_dri"]["token"]).status_code == 200
    assert len(_inventory(seeded)) == len(before) + 1
    events = _events(seeded)
    assert [e["event_type"] for e in events] == ["credential_invite_issued", "credential_claimed"]
    written = json.dumps(events, default=str)
    assert not any(secret in written for secret in (code, token, hashlib.sha256(token.encode()).hexdigest()))


def test_used_expired_and_unknown_codes_all_return_410_without_echoing_the_code(seeded, tmp_path):
    client = _client()
    _, used = _invite(seeded, tmp_path / "used.invite")
    assert _claim(client, used).status_code == 200
    expired_report, expired = _invite(seeded, tmp_path / "expired.invite")
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        conn.execute("UPDATE gov_credential_invites SET expires_at=clock_timestamp()-interval '1 second'"
                     " WHERE invite_id=%s", (expired_report["invite_id"],))
    answers = [_claim(client, code) for code in (used, expired, "x" * 43)]
    assert all(answer.status_code == 410 for answer in answers)
    assert len({answer.text for answer in answers}) == 1
    assert used not in answers[0].text and expired not in answers[1].text


def test_grace_period_shortens_old_expiry_and_new_read_level_is_fixed_by_the_invite(seeded, tmp_path):
    _, code = _invite(seeded, tmp_path / "grace.invite", grace_minutes=5, read_only=True)
    client = _client()
    answer = _claim(client, code)
    assert answer.status_code == 200 and answer.json()["access_level"] == "read"
    old = seeded["actors"]["ceo"]["token"]
    assert _whoami(client, old).status_code == 200
    identity = _whoami(client, answer.json()["token"])
    assert identity.json()["credential"]["access_level"] == "read"
    old_row = next(row for row in _inventory(seeded) if row["principal_id"] == seeded["actors"]["ceo"]["principal_id"]
                   and row["credential_id"] != answer.json()["credential_id"])
    assert old_row["revoked_at"] is None
    assert datetime.now(timezone.utc) < datetime.fromisoformat(old_row["expires_at"]) <= datetime.now(timezone.utc) + timedelta(minutes=5)
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        conn.execute("UPDATE gov_credentials SET expires_at=clock_timestamp()-interval '1 second' WHERE credential_id=%s",
                     (old_row["credential_id"],))
    assert _whoami(client, old).status_code == 401
    assert _whoami(client, answer.json()["token"]).status_code == 200


def test_concurrent_claims_mint_exactly_one_credential(seeded, tmp_path):
    _, code = _invite(seeded, tmp_path / "concurrent.invite")
    before = len(_inventory(seeded))
    clients = [_client() for _ in range(6)]
    with ThreadPoolExecutor(max_workers=6) as workers:
        answers = list(workers.map(lambda client: _claim(client, code), clients))
    assert sorted(answer.status_code for answer in answers) == [200, 410, 410, 410, 410, 410]
    assert len(_inventory(seeded)) == before + 1
    assert [e["event_type"] for e in _events(seeded)].count("credential_claimed") == 1


def test_claim_waits_for_work_already_authorized_with_the_old_credential(seeded, tmp_path):
    from tests.test_credentials import _waits_for_a_lock
    _, code = _invite(seeded, tmp_path / "fenced.invite")
    client, old = _client(), seeded["actors"]["ceo"]["token"]
    with ThreadPoolExecutor(max_workers=1) as workers:
        with db.transaction(old):
            answer = workers.submit(_claim, client, code)
            assert _waits_for_a_lock("SELECT public.gov_claim_credential")
            assert not answer.done()
        assert answer.result(timeout=10).status_code == 200
    assert _whoami(client, old).status_code == 401


def test_a_claim_failure_rolls_back_the_credential_old_revocations_and_invite_consumption(seeded, tmp_path):
    report, code = _invite(seeded, tmp_path / "atomic.invite")
    before = _inventory(seeded)
    constraint = "ck_synthetic_claim_" + uuid4().hex[:12]
    with control._connect() as conn:
        conn.execute(psycopg.sql.SQL("ALTER TABLE gov_protocol_control_events ADD CONSTRAINT {} CHECK"
            " (event_type <> 'credential_claimed' OR scope_id <> {})").format(
            psycopg.sql.Identifier(constraint), psycopg.sql.Literal(seeded["scope_id"])))
    try:
        answer = _claim(_client(), code)
        assert answer.status_code == 503 and code not in answer.text and "SQL" not in answer.text
        assert _inventory(seeded) == before
        with control._connect() as conn:
            control._begin(conn, seeded["scope_id"])
            assert conn.execute("SELECT claimed_at FROM gov_credential_invites WHERE invite_id=%s",
                                (report["invite_id"],)).fetchone()["claimed_at"] is None
    finally:
        with control._connect() as conn:
            conn.execute(psycopg.sql.SQL("ALTER TABLE gov_protocol_control_events DROP CONSTRAINT {}").format(
                psycopg.sql.Identifier(constraint)))
    assert _claim(_client(), code).status_code == 200


def test_rate_limit_is_per_requester_not_per_guessed_code_and_other_requesters_still_work(seeded, tmp_path):
    client = _client()
    codes = [hashlib.sha256(str(i).encode()).hexdigest()[:43] for i in range(11)]
    answers = [_claim(client, code) for code in codes]
    assert [answer.status_code for answer in answers] == [410] * 10 + [429]
    assert answers[-1].headers["Retry-After"] == "60"
    _, valid = _invite(seeded, tmp_path / "rate.invite")
    assert _claim(client, valid).status_code == 429
    assert _claim(_client(), valid).status_code == 200


@pytest.mark.parametrize("reason", ["inactive", "no_assignment", "expired_assignment", "future_assignment"])
def test_an_invited_person_must_still_be_active_and_have_current_roles(seeded, tmp_path, reason):
    report, code = _invite(seeded, tmp_path / "authority.invite")
    before = _inventory(seeded)
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        if reason in ("inactive", "no_assignment"):
            table = "gov_principals" if reason == "inactive" else "gov_role_assignments"
            conn.execute(f"UPDATE {table} SET active=false WHERE principal_id=%s",
                         (seeded["actors"]["ceo"]["principal_id"],))
        else:
            assignment = seeded["actors"]["ceo"]["assignment_id"]
            if reason == "expired_assignment":
                conn.execute("UPDATE gov_role_assignments SET valid_from=clock_timestamp()-interval '2 days',"
                             " valid_to=clock_timestamp()-interval '1 day' WHERE assignment_id=%s", (assignment,))
            else:
                conn.execute("UPDATE gov_role_assignments SET valid_from=clock_timestamp()+interval '1 day'"
                             " WHERE assignment_id=%s", (assignment,))
    assert _claim(_client(), code).status_code == 410
    assert _inventory(seeded) == before


def test_application_cannot_spoof_claim_mode_or_read_and_write_control_plane_tables(seeded, tmp_path):
    _invite(seeded, tmp_path / "guard.invite")
    with psycopg.connect(os.environ["APP_DATABASE_URL"], row_factory=dict_row) as conn:
        conn.execute("SELECT set_config('app.credential_claim','on',true),"
                     " set_config('app.gov_control_plane','on',true)")
        db.set_write_capability(conn)
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (seeded["scope_id"],))
        assert conn.execute("SELECT gov_credential_claim_on() AS ok").fetchone()["ok"] is False
        assert conn.execute("SELECT * FROM gov_credential_invites").fetchall() == []
        assert conn.execute("SELECT * FROM runtime_credential_claim_limits").fetchall() == []
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("INSERT INTO gov_protocol_control_events(scope_id,event_type,detail,actor)"
                         " VALUES (%s,'credential_claimed','{}','forged')", (seeded["scope_id"],))


def test_invites_are_for_existing_humans_and_never_overwrite_files(seeded, tmp_path):
    path = tmp_path / "agent.invite"
    with pytest.raises(control.ControlError):
        _invite(seeded, path, actor="agent")
    assert not path.exists()
    path.write_text("keep original")
    with pytest.raises(control.ControlError):
        _invite(seeded, path)
    assert path.read_text() == "keep original" and _events(seeded) == []


def test_reissue_supersedes_old_unclaimed_invites_without_replacing_credentials_yet(seeded, tmp_path):
    before = _inventory(seeded)
    first, old = _invite(seeded, tmp_path / "first.invite")
    second, fresh = _invite(seeded, tmp_path / "second.invite")
    assert _inventory(seeded) == before
    assert _claim(_client(), old).status_code == 410
    assert _events(seeded)[-1]["detail"]["superseded_invite_ids"] == [first["invite_id"]]
    assert _claim(_client(), fresh).json()["invite_id"] == second["invite_id"]


def test_rotate_invite_cli_inherits_metadata_and_defaults_to_five_minutes(seeded, tmp_path, monkeypatch, capsys):
    import sys
    existing = next(row for row in _inventory(seeded) if row["principal_id"] == seeded["actors"]["ceo"]["principal_id"])
    before = _inventory(seeded)
    path = tmp_path / "rotate.invite"
    monkeypatch.setattr(sys, "argv", ["tkos-governed-control", "rotate-credential", "--scope-id", seeded["scope_id"],
        "--credential-id", existing["credential_id"], "--expires-in-days", "7", "--invite", "--invite-file", str(path),
        "--reason", "Synthetic invite rotation"])
    control.main()
    report = json.loads(capsys.readouterr().out)
    assert report["grace_minutes"] == 5 and report["credential_expires_in_days"] == 7
    assert all(report[key] == existing[key] for key in ("principal_id", "label", "access_level", "issued_to", "purpose"))
    assert _inventory(seeded) == before
    answer = _claim(_client(), path.read_text().strip())
    assert answer.status_code == 200
    assert datetime.now(timezone.utc) + timedelta(days=6, hours=23) < datetime.fromisoformat(answer.json()["expires_at"])


def test_rate_limit_cannot_be_reset_by_new_connections_or_forwarded_header_and_recovers_next_window(seeded):
    from memory_service_app.main import app
    requester = "synthetic-rate-" + uuid4().hex
    for i in range(11):
        with TestClient(app, client=(requester, 12345)) as client:
            answer = client.post("/v1/credentials/claim", json={"invite_code": "x" * 43},
                                 headers={"X-Forwarded-For": f"192.0.2.{i}"})
        assert answer.status_code == (410 if i < 10 else 429)
    with control._connect() as conn:
        control._begin(conn)
        conn.execute("UPDATE runtime_credential_claim_limits SET window_started_at=clock_timestamp()-interval '61 seconds'"
                     " WHERE requester_digest=%s", (hashlib.sha256(requester.encode()).hexdigest(),))
    with TestClient(app, client=(requester, 12345)) as client:
        assert _claim(client, "x" * 43).status_code == 410


@pytest.mark.parametrize("body", [{"invite_code": "sensitive incomplete code"}, {"invite_code": "x" * 43, "access_level": "full"},
    {"invite_code": "x" * 43, "principal_id": "forged"}, {"invite_code": 123}, {}])
def test_claim_schema_never_echoes_secrets_or_allows_caller_selected_authority(seeded, body):
    answer = _client().post("/v1/credentials/claim", json=body)
    assert answer.status_code == 422 and answer.headers["Cache-Control"] == "no-store"
    assert "sensitive" not in answer.text and "x" * 43 not in answer.text


def test_claim_function_is_explicitly_granted_with_fixed_search_path_and_no_public_execution(seeded):
    with psycopg.connect(os.environ["APP_DATABASE_URL"], row_factory=dict_row) as conn:
        row = conn.execute("SELECT p.prosecdef,p.proconfig,pg_get_userbyid(p.proowner)=pg_get_userbyid(d.datdba) AS owner,"
            " has_function_privilege(current_user,p.oid,'EXECUTE') AS executable,"
            " EXISTS(SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) acl"
            " WHERE acl.grantee=0 AND acl.privilege_type='EXECUTE') AS public"
            " FROM pg_proc p CROSS JOIN pg_database d WHERE p.oid='public.gov_claim_credential(text,text,text)'::regprocedure"
            " AND d.datname=current_database()").fetchone()
    assert row == {"prosecdef": True, "proconfig": ["search_path=pg_catalog, public, pg_temp"],
                   "owner": True, "executable": True, "public": False}
