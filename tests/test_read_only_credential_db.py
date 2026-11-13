"""只读凭证与 whoami（#161），真实库：控制面签发、轮换、列出，HTTP 写入口拒绝，读与取上下文照常。

重放那条是关键：同一主体先用完整凭证提交，再拿只读凭证带同一个幂等键重放，也是 403，业务表一行不多。
签凭证要走控制面（迁移所有者），标 owner。对象存储不碰：证据上传在第一段就被拒，存储函数换成一碰就失败的桩。
"""
from __future__ import annotations

import base64
import hashlib
from importlib.metadata import version
import json
import os
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
import pytest

from memory_service_runtime.governed import bootstrap, control, db, evidence

pytestmark = [pytest.mark.db, pytest.mark.owner]
NOW = "2026-10-14T12:00:00+08:00"


@pytest.fixture
def seeded(monkeypatch):
    monkeypatch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    label = uuid4().hex[:12]
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        fixture = bootstrap.seed_scope(conn, f"runtime-acceptance-read-only-{label}",
                                       f"runtime-acceptance-read-only-company-{label}")
    yield fixture
    db._close_pool()


def _run(handler, **kwargs) -> dict:
    with control._connect() as conn:
        return handler(conn, SimpleNamespace(actor="test", reason="read-only credential test", **kwargs))


def _issue(seeded, path, actor="ceo", **kwargs) -> dict:
    return _run(control.issue_credential, scope_id=seeded["scope_id"],
                principal_id=seeded["actors"][actor]["principal_id"], label=f"{actor} read",
                token_file=str(path), **{"expires_in_days": 30, "read_only": True, **kwargs})


def _client(token: str) -> TestClient:
    from memory_service_app.main import app
    return TestClient(app, headers={"Authorization": f"Bearer {token}"})


def _counts(seeded) -> dict:
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        db.set_write_capability(conn)
        conn.execute("SELECT set_config('app.gov_control_plane', 'on', true)")
        conn.execute("SELECT set_config('app.governed_scope_id', %s, true)", (seeded["scope_id"],))
        return {table: conn.execute(f"SELECT count(*) AS n FROM {table} WHERE scope_id=%s",  # noqa: S608
                                    (seeded["scope_id"],)).fetchone()["n"]
                for table in ("gov_objects", "gov_object_revisions", "gov_action_receipts")}


def _create(seeded, key: str) -> dict:
    return {"action_type": "create_object", "target": None, "expected_versions": [], "idempotency_key": key,
            "reason": "Synthetic read-only credential check",
            "params": {"object_type": "FeedbackThread", "domain_id": seeded["domain_id"],
                       "payload": {"title": "Synthetic feedback", "description": "Synthetic read-only check."}}}


def test_control_plane_issues_lists_and_rotates_a_read_only_credential(seeded, tmp_path):
    issued = _issue(seeded, tmp_path / "read.token")
    assert issued["access_level"] == "read"
    rotated = _run(control.rotate_credential, scope_id=seeded["scope_id"], credential_id=issued["credential_id"],
                   grace_minutes=0, expires_in_days=30, token_file=str(tmp_path / "rotated.token"))
    assert rotated["access_level"] == "read"  # 轮换沿用旧凭证的级别，没有放大
    listed = {row["credential_id"]: row["access_level"] for row in
              _run(control.list_credentials, scope_id=seeded["scope_id"], principal_id=None)["credentials"]}
    assert listed[issued["credential_id"]] == listed[rotated["credential_id"]] == "read"
    assert set(listed.values()) == {"full", "read"}  # 种子里的凭证不传级别，就是完整权限
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        db.set_write_capability(conn)
        conn.execute("SELECT set_config('app.gov_control_plane', 'on', true)")
        conn.execute("SELECT set_config('app.governed_scope_id', %s, true)", (seeded["scope_id"],))
        events = conn.execute("""SELECT event_type, detail FROM gov_protocol_control_events
                                 WHERE scope_id=%s ORDER BY recorded_at""", (seeded["scope_id"],)).fetchall()
    assert [(e["event_type"], e["detail"]["access_level"]) for e in events[-2:]] == [
        ("credential_issued", "read"), ("credential_rotated", "read")]


def test_authentication_carries_the_level_and_expiry_into_the_auth_context(seeded, tmp_path):
    _issue(seeded, tmp_path / "read.token")
    with db.transaction((tmp_path / "read.token").read_text().strip()) as (_conn, ctx):
        level, expires = ctx.access_level, ctx.credential_expires_at
    with db.transaction(seeded["actors"]["ceo"]["token"]) as (_conn, ctx):
        full = (ctx.access_level, ctx.credential_expires_at)
    assert level == "read" and expires is not None and full == ("full", None)


def test_every_write_entry_refuses_the_read_only_credential_and_nothing_is_written(seeded, tmp_path, monkeypatch):
    _issue(seeded, tmp_path / "read.token")
    reader, writer = _client((tmp_path / "read.token").read_text().strip()), _client(seeded["actors"]["ceo"]["token"])
    stored: list = []
    monkeypatch.setattr(evidence, "store_bytes", lambda *args, **kwargs: stored.append(args))
    before = _counts(seeded)
    attempts = {
        "/v1/actions": _create(seeded, "read-only-commit-attempt"),
        "/v1/actions/prepare": _create(seeded, "read-only-prepare-attempt"),
        "/v1/evidence-assets": {"domain_id": seeded["domain_id"], "title": "Synthetic evidence",
                                "content_base64": base64.b64encode(b"synthetic").decode(), "media_type": "text/plain"},
    }
    answers = {path: reader.post(path, json=body) for path, body in attempts.items()}
    assert {path: (r.status_code, r.json()["error"]["code"]) for path, r in answers.items()} == {
        path: (403, "READ_ONLY_CREDENTIAL") for path in attempts}
    assert stored == [] and _counts(seeded) == before
    # 同一主体的完整凭证照常能写：拒绝来自凭证，不来自角色。
    assert writer.post("/v1/actions", json=_create(seeded, "full-credential-still-writes")).status_code == 200


def test_a_read_only_credential_cannot_replay_a_receipt_committed_by_a_full_credential(seeded, tmp_path):
    _issue(seeded, tmp_path / "read.token")
    reader, writer = _client((tmp_path / "read.token").read_text().strip()), _client(seeded["actors"]["ceo"]["token"])
    command = _create(seeded, "replayed-by-a-read-only-credential")
    committed = writer.post("/v1/actions", json=command)
    assert committed.status_code == 200
    before = _counts(seeded)
    replay = reader.post("/v1/actions", json=command)
    assert (replay.status_code, replay.json()["error"]["code"]) == (403, "READ_ONLY_CREDENTIAL")
    assert "receipt_id" not in replay.text and _counts(seeded) == before
    again = writer.post("/v1/actions", json=command)  # 完整凭证重放照旧拿回原回执
    assert again.status_code == 200 and again.json()["receipt_id"] == committed.json()["receipt_id"]


def test_reads_and_context_still_work_with_a_read_only_credential(seeded, tmp_path):
    _issue(seeded, tmp_path / "read.token")
    created = _client(seeded["actors"]["ceo"]["token"]).post("/v1/actions", json=_create(seeded, "object-for-read-only-reads"))
    object_id = created.json()["result"]["object_id"]
    reader = _client((tmp_path / "read.token").read_text().strip())
    assert reader.get(f"/v1/objects/{object_id}").status_code == 200
    pack = reader.post("/v1/context-packs", json={"object_ids": [object_id], "valid_at": NOW, "known_at": NOW})
    assert pack.status_code == 200, pack.text


def test_whoami_tells_whose_credential_this_is_and_never_returns_the_credential(seeded, tmp_path, monkeypatch):
    monkeypatch.delenv("TKOS_WORLD_BUILD", raising=False)
    _issue(seeded, tmp_path / "read.token")
    token = (tmp_path / "read.token").read_text().strip()
    answer = _client(token).get("/v1/whoami")
    secret_shown = token in answer.text or hashlib.sha256(token.encode()).hexdigest() in answer.text
    assert answer.status_code == 200 and not secret_shown and answer.headers["Cache-Control"] == "no-store"
    body = answer.json()
    assert body["principal"] == {"principal_id": seeded["actors"]["ceo"]["principal_id"],
                                 "display_name": "Synthetic ceo", "principal_type": "human"}
    assert body["credential"]["access_level"] == "read" and body["credential"]["expires_at"]
    assert body["scope"]["scope_id"] == seeded["scope_id"]
    assert body["assignments"] == [{"domain_id": seeded["domain_id"], "domain_name": "Synthetic acceptance domain",
                                    "role": "CEO", "valid_to": None}]
    # 服务的版本与内部构建号（A18）：版本取包元数据；不在 world 镜像里（没有 TKOS_WORLD_BUILD）构建号是 null
    assert body["service"] == {"version": version("tkos-memory-service"), "build": None}
    monkeypatch.setenv("TKOS_WORLD_BUILD", "20261113.1")
    assert _client(token).get("/v1/whoami").json()["service"] == {"version": version("tkos-memory-service"),
                                                                    "build": "20261113.1"}
    agent_token = seeded["actors"]["agent"]["token"]
    agent = _client(agent_token).get("/v1/whoami")
    agent_secret_shown = agent_token in agent.text
    assert agent.status_code == 200 and not agent_secret_shown
    assert (agent.json()["principal"]["principal_type"], agent.json()["credential"]) == (
        "agent", {"access_level": "full", "expires_at": None, "last_used_at": None, "last_used_client": None})
    assert json.loads(agent.text)["assignments"][0]["role"] == "AGENT"
