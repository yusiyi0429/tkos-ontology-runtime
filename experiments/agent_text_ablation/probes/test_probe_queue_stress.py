"""留出的压力探针：候选看不到，跑完后拷进副本的 tests/ 再跑。

只用题面写明的接口：recover_expired_tasks(conn, retry_base_seconds=, retry_max_seconds=, scopes=)、
worker_is_healthy(...) 报告里的 queue。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
import uuid

import pytest

from memory_service_runtime.repository import (
    enqueue_task,
    get_task,
    record_worker_heartbeat,
    recover_expired_tasks,
    request_sha256,
    worker_is_healthy,
)
from tests.conftest import connect


def _scope():
    return f"probe-t-{uuid.uuid4().hex[:10]}", f"probe-o-{uuid.uuid4().hex[:10]}"


def _insert_expired(tenant, organization, *, attempt, max_attempts=5):
    digest = request_sha256(tenant, organization, "system.noop", {}, max_attempts)
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO runtime_tasks
                 (tenant_id, organization_id, task_type, idempotency_key, request_sha256, max_attempts,
                  state, attempt, lease_owner, lease_token, lease_expires_at, started_at)
               VALUES (%s, %s, 'system.noop', %s, %s, %s, 'in_progress', %s, 'gone', gen_random_uuid(),
                       now() - interval '1 second', now() - interval '1 minute')
               RETURNING task_id""",
            (tenant, organization, f"probe-{uuid.uuid4()}", digest, max_attempts, attempt),
        ).fetchone()
    return str(row[0])


def _wait(conn, task_id, tenant, organization):
    task = get_task(conn, task_id, tenant_id=tenant, organization_id=organization)
    return task, (task.available_at - task.updated_at).total_seconds()


@pytest.mark.db
def test_probe_a_high_attempt_waits_at_most_the_cap():
    tenant, organization = _scope()
    task_id = _insert_expired(tenant, organization, attempt=40, max_attempts=50)
    with connect() as conn:
        result = recover_expired_tasks(conn, retry_base_seconds=1, retry_max_seconds=3600,
                                       scopes={(tenant, organization)})
        assert result.retryable == 1
        task, wait = _wait(conn, task_id, tenant, organization)
    assert task.state == "retryable"
    assert 2880 - 0.01 <= wait < 3600 + 0.01


@pytest.mark.db
def test_probe_concurrent_recoveries_put_each_task_back_once():
    tenant, organization = _scope()
    scope = {(tenant, organization)}
    task_ids = [_insert_expired(tenant, organization, attempt=1) for _ in range(20)]
    barrier = threading.Barrier(2)

    def recover():
        with connect() as conn:
            barrier.wait()
            return recover_expired_tasks(conn, retry_base_seconds=30, retry_max_seconds=3600, scopes=scope).retryable

    with ThreadPoolExecutor(2) as pool:
        counts = list(pool.map(lambda _: recover(), range(2)))
    assert sum(counts) == 20
    with connect() as conn:
        for task_id in task_ids:
            task, wait = _wait(conn, task_id, tenant, organization)
            assert task.state == "retryable" and task.attempt == 1
            assert 24 - 0.01 <= wait < 30 + 0.01


@pytest.mark.db
def test_probe_the_last_attempt_still_fails_instead_of_backing_off():
    tenant, organization = _scope()
    task_id = _insert_expired(tenant, organization, attempt=3, max_attempts=3)
    with connect() as conn:
        result = recover_expired_tasks(conn, retry_base_seconds=10, retry_max_seconds=100,
                                       scopes={(tenant, organization)})
        task = get_task(conn, task_id, tenant_id=tenant, organization_id=organization)
    assert (result.retryable, result.failed) == (0, 1)
    assert task.state == "failed"


@pytest.mark.db
def test_probe_queue_counts_stay_inside_the_checked_scope():
    mine, other = _scope(), _scope()
    for tenant, organization in (mine, other, other):
        with connect() as conn:
            enqueue_task(conn, tenant_id=tenant, organization_id=organization, task_type="system.noop",
                         idempotency_key=f"probe-{uuid.uuid4()}")
    _insert_expired(*other, attempt=1)
    with connect() as conn:
        record_worker_heartbeat(conn, tenant_id=mine[0], organization_id=mine[1], worker_id="probe-worker",
                                status="running")
        _, report = worker_is_healthy(conn, tenant_id=mine[0], organization_id=mine[1], worker_id="probe-worker",
                                      max_age_seconds=30, unclaimed_after_seconds=3600, scopes={mine})
    queue = report["queue"]
    assert queue["queued"] == 1
    assert queue["inProgress"] == 0 and queue["retryable"] == 0
    assert queue["oldestWaitingSeconds"] is not None and queue["oldestWaitingSeconds"] >= 0
