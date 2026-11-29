"""服务忙与不可用在 HTTP 面上是两个答案，真实库：

等 scope 栅栏超时与连接池借满答 503 SERVICE_BUSY 并带 Retry-After，业务表一行不多，写入用原幂等键重放得到同一张回执；
数据库连不上与证据存储坏了仍是 503 EVIDENCE_UNAVAILABLE，没有 Retry-After。
种子 scope 要迁移所有者身份，标 owner。
"""
from __future__ import annotations

import base64
import os
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
import pytest

from memory_service_runtime.governed import bootstrap, db, evidence
from memory_service_runtime.governed.errors import RETRY

pytestmark = [pytest.mark.db, pytest.mark.owner]


@pytest.fixture
def seeded():
    db._close_pool()
    label = uuid4().hex[:12]
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        fixture = bootstrap.seed_scope(conn, f"runtime-acceptance-busy-{label}", f"runtime-acceptance-busy-company-{label}")
    yield fixture
    db._close_pool()


def _client(seeded) -> TestClient:
    from memory_service_app.main import app
    return TestClient(app, headers={"Authorization": f"Bearer {seeded['actors']['ceo']['token']}"})


def _hold_fence(scope_id: str) -> psycopg.Connection:
    holder = psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row)
    db.set_write_capability(holder)
    holder.execute("SELECT set_config('app.governed_scope_id', %s, true)", (scope_id,))
    assert holder.execute("SELECT 1 FROM gov_scopes WHERE scope_id=%s FOR UPDATE", (scope_id,)).fetchone()
    return holder


def _counts(seeded) -> dict:
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        db.set_write_capability(conn)
        conn.execute("SELECT set_config('app.governed_scope_id', %s, true)", (seeded["scope_id"],))
        return {table: conn.execute(f"SELECT count(*) AS n FROM {table} WHERE scope_id=%s",  # noqa: S608
                                    (seeded["scope_id"],)).fetchone()["n"]
                for table in ("gov_objects", "gov_object_revisions", "gov_action_receipts")}


def _create(seeded, key: str) -> dict:
    return {"action_type": "create_object", "target": None, "expected_versions": [], "idempotency_key": key,
            "reason": "Synthetic busy replay check",
            "params": {"object_type": "FeedbackThread", "domain_id": seeded["domain_id"],
                       "payload": {"title": "Synthetic feedback", "description": "Synthetic busy replay check."}}}


def _assert_busy(response, seconds: int) -> None:
    assert response.status_code == 503
    assert response.headers["Retry-After"] == str(seconds)
    error = response.json()["error"]
    assert error["code"] == "SERVICE_BUSY" and error["retry_after_seconds"] == seconds and error["retryable"] is True
    assert error["retry"] == {"read": RETRY["SERVICE_BUSY"].read, "write": RETRY["SERVICE_BUSY"].write}


def test_a_held_fence_makes_reads_and_writes_busy_and_the_write_replays_once_it_clears(seeded, monkeypatch):
    monkeypatch.setenv("GOVERNED_LOCK_TIMEOUT_MS", "300")
    client, command = _client(seeded), _create(seeded, f"busy-replay-{uuid4().hex}")
    before = _counts(seeded)
    holder = _hold_fence(seeded["scope_id"])
    try:
        read, write = client.get("/v1/whoami"), client.post("/v1/actions", json=command)
    finally:
        holder.rollback()
        holder.close()
    _assert_busy(read, 1)
    _assert_busy(write, 1)
    assert _counts(seeded) == before
    assert client.get("/v1/whoami").status_code == 200

    committed = client.post("/v1/actions", json=command)
    replayed = client.post("/v1/actions", json=command)
    assert (committed.status_code, replayed.status_code) == (200, 200)
    assert replayed.json()["receipt_id"] == committed.json()["receipt_id"]
    after = _counts(seeded)
    assert {table: after[table] - before[table] for table in before} == {
        "gov_objects": 1, "gov_object_revisions": 1, "gov_action_receipts": 1}


def test_a_borrowed_out_pool_makes_a_request_busy_for_the_pool_wait(seeded, monkeypatch):
    monkeypatch.setenv("GOVERNED_POOL_MAX_SIZE", "1")
    monkeypatch.setenv("GOVERNED_POOL_TIMEOUT_SECONDS", "1")
    client = _client(seeded)
    with db._pool(os.environ["DATABASE_URL"], 1, 5).connection():
        response = client.get("/v1/whoami")
    _assert_busy(response, 1)
    assert client.get("/v1/whoami").status_code == 200


def test_an_unreachable_database_is_still_evidence_unavailable_without_a_retry_hint(seeded, monkeypatch):
    client = _client(seeded)
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/absent")
    monkeypatch.setenv("GOVERNED_POOL_MAX_SIZE", "1")
    monkeypatch.setenv("GOVERNED_POOL_TIMEOUT_SECONDS", "1")
    response = client.get("/v1/whoami")
    assert response.status_code == 503 and "Retry-After" not in response.headers
    assert response.json() == {"error": {"code": "EVIDENCE_UNAVAILABLE", "message": "The governed database is unavailable."}}


def test_a_broken_evidence_store_is_still_evidence_unavailable_without_a_retry_hint(seeded, monkeypatch):
    def broken(**settings):
        raise RuntimeError("synthetic object store failure")

    monkeypatch.setenv("WORLD_OBJECT_STORE_BUCKET", "synthetic-broken-evidence")  # CI 不配对象存储；桶名在客户端之前读
    monkeypatch.delenv("WORLD_OBJECT_STORE_BUCKET_FILE", raising=False)
    monkeypatch.setattr(evidence.object_store, "create_client", broken)
    response = _client(seeded).post("/v1/evidence-assets", json={
        "domain_id": seeded["domain_id"], "title": "Synthetic evidence", "media_type": "text/plain",
        "content_base64": base64.b64encode(b"synthetic").decode()})
    assert response.status_code == 503 and "Retry-After" not in response.headers
    assert response.json() == {"error": {"code": "EVIDENCE_UNAVAILABLE",
                                         "message": "Evidence storage configuration is unavailable"}}
