"""Real PostgreSQL acceptance for the isolated infrastructure worker queue."""
from __future__ import annotations

import dataclasses
import json
import time
from types import SimpleNamespace
import uuid

import psycopg
import pytest

from memory_service_runtime.config import RuntimeConfig
from memory_service_runtime.handlers import (
    TaskExecutionError,
    object_store_preflight,
)
from memory_service_runtime.repository import (
    IdempotencyConflict,
    claim_task,
    enqueue_task,
    fail_task,
    get_task,
    record_worker_heartbeat,
    recover_expired_tasks,
    request_sha256,
    succeed_task,
    worker_is_healthy,
)
from memory_service_runtime.worker import RuntimeWorker
from tests.conftest import DATABASE_URL, connect


@pytest.fixture
def runtime_scope():
    tenant = f"runtime-test-{uuid.uuid4().hex[:10]}"
    organization = f"runtime-org-{uuid.uuid4().hex[:10]}"
    try:
        yield tenant, organization
    finally:
        # 生产里应用角色对这两张队列表没有 DELETE（least-privilege：claim/lease/retry
        # 走状态列，不靠删行，见 deploy/offline-release/db_admin.py 的 RUNTIME_TABLES）。
        # 清理是尽力而为，没有权限就跳过——随机 tenant/organization scope 已经保证
        # 用例互不干扰。
        try:
            with connect() as conn:
                conn.execute(
                    """DELETE FROM runtime_worker_heartbeats
                         WHERE tenant_id=%s AND organization_id=%s""",
                    (tenant, organization),
                )
                conn.execute(
                    """DELETE FROM runtime_tasks
                         WHERE tenant_id=%s AND organization_id=%s""",
                    (tenant, organization),
                )
        except psycopg.errors.InsufficientPrivilege:
            pass


def _enqueue(
    tenant: str,
    organization: str,
    *,
    key: str,
    payload: dict | None = None,
    task_type: str = "system.noop",
    max_attempts: int = 5,
):
    with connect() as conn:
        return enqueue_task(
            conn,
            tenant_id=tenant,
            organization_id=organization,
            task_type=task_type,
            idempotency_key=key,
            payload=payload,
            max_attempts=max_attempts,
        )


def _config(tenant: str, organization: str, worker_id: str = "worker-a") -> RuntimeConfig:
    return RuntimeConfig(
        database_url=DATABASE_URL,
        tenant_id=tenant,
        organization_id=organization,
        worker_id=worker_id,
        retry_base_seconds=0,
        retry_max_seconds=0,
        claim_scopes=frozenset({(tenant, organization)}),
    )


@pytest.mark.db
def test_enqueue_is_idempotent_within_scope_and_isolated_between_scopes(runtime_scope) -> None:
    tenant, organization = runtime_scope
    key = f"idempotent-{uuid.uuid4()}"
    first = _enqueue(tenant, organization, key=key, payload={"value": 1})
    repeated = _enqueue(tenant, organization, key=key, payload={"value": 1})
    assert first.created is True
    assert repeated.created is False
    assert repeated.task.task_id == first.task.task_id

    with pytest.raises(IdempotencyConflict):
        _enqueue(tenant, organization, key=key, payload={"value": 2})

    foreign_org = f"{organization}-foreign"
    try:
        foreign = _enqueue(tenant, foreign_org, key=key, payload={"value": 2})
        assert foreign.created is True
        assert foreign.task.task_id != first.task.task_id
    finally:
        try:
            with connect() as conn:
                conn.execute(
                    "DELETE FROM runtime_tasks WHERE tenant_id=%s AND organization_id=%s",
                    (tenant, foreign_org),
                )
        except psycopg.errors.InsufficientPrivilege:
            pass


@pytest.mark.db
def test_claim_uses_skip_locked_and_honors_the_scope_filter(runtime_scope) -> None:
    tenant, organization = runtime_scope
    first = _enqueue(tenant, organization, key=f"claim-a-{uuid.uuid4()}").task
    second = _enqueue(tenant, organization, key=f"claim-b-{uuid.uuid4()}").task
    foreign_org = f"{organization}-foreign"
    try:
        foreign = _enqueue(tenant, foreign_org, key=f"claim-c-{uuid.uuid4()}").task
        conn_a = connect()
        conn_b = connect()
        try:
            claimed_a = claim_task(
                conn_a,
                scopes={(tenant, organization)},
                worker_id="worker-a",
                lease_seconds=30,
            )
            claimed_b = claim_task(
                conn_b,
                scopes={(tenant, organization)},
                worker_id="worker-b",
                lease_seconds=30,
            )
            assert claimed_a is not None and claimed_b is not None
            assert {claimed_a.task_id, claimed_b.task_id} == {first.task_id, second.task_id}
            assert foreign.task_id not in {claimed_a.task_id, claimed_b.task_id}
        finally:
            conn_a.rollback()
            conn_b.rollback()
            conn_a.close()
            conn_b.close()
    finally:
        try:
            with connect() as conn:
                conn.execute(
                    "DELETE FROM runtime_tasks WHERE tenant_id=%s AND organization_id=%s",
                    (tenant, foreign_org),
                )
        except psycopg.errors.InsufficientPrivilege:
            pass


@pytest.mark.db
def test_worker_completes_noop_and_publishes_scoped_health(runtime_scope) -> None:
    tenant, organization = runtime_scope
    task = _enqueue(tenant, organization, key=f"noop-{uuid.uuid4()}").task
    worker = RuntimeWorker(_config(tenant, organization))

    assert worker.run_once() is True
    with connect() as conn:
        completed = get_task(
            conn,
            task.task_id,
            tenant_id=tenant,
            organization_id=organization,
        )
        healthy, report = worker_is_healthy(
            conn,
            tenant_id=tenant,
            organization_id=organization,
            worker_id="worker-a",
            max_age_seconds=30,
            unclaimed_after_seconds=3600,
            scopes={(tenant, organization)},
        )
    assert completed is not None
    assert completed.state == "succeeded"
    assert completed.attempt == 1
    assert completed.result == {
        "ok": True,
        "taskType": "system.noop",
        "requestSha256": completed.request_sha256,
    }
    assert healthy is True
    assert report["currentTaskId"] is None
    assert report["tenantId"] == tenant
    assert report["organizationId"] == organization


@pytest.mark.db
def test_retry_then_success_and_stale_lease_is_fenced(runtime_scope) -> None:
    tenant, organization = runtime_scope
    calls = 0

    def flaky(task):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TaskExecutionError("temporary_failure", retryable=True)
        return {"ok": True, "taskType": task.task_type}

    task = _enqueue(
        tenant,
        organization,
        key=f"retry-{uuid.uuid4()}",
        max_attempts=2,
    ).task
    worker = RuntimeWorker(
        _config(tenant, organization),
        handlers={"system.noop": flaky},
    )
    assert worker.run_once() is True
    assert worker.run_once() is True
    with connect() as conn:
        current = get_task(
            conn,
            task.task_id,
            tenant_id=tenant,
            organization_id=organization,
        )
    assert current is not None
    assert current.state == "succeeded"
    assert current.attempt == 2

    leased = _enqueue(
        tenant,
        organization,
        key=f"lease-{uuid.uuid4()}",
        max_attempts=2,
    ).task
    with connect() as conn:
        old_claim = claim_task(
            conn,
            scopes={(tenant, organization)},
            worker_id="old-worker",
            lease_seconds=30,
        )
    assert old_claim is not None and old_claim.task_id == leased.task_id
    with connect() as conn:
        conn.execute(
            """UPDATE runtime_tasks
                  SET lease_expires_at=clock_timestamp() - interval '1 second'
                WHERE task_id=%s""",
            (leased.task_id,),
        )
        # 这条只核旧租约被挡；退避设成 0，回收后马上能再领。
        recovered = recover_expired_tasks(
            conn, retry_base_seconds=0, retry_max_seconds=0, scopes={(tenant, organization)}
        )
    assert recovered.retryable == 1
    with connect() as conn:
        new_claim = claim_task(
            conn,
            scopes={(tenant, organization)},
            worker_id="new-worker",
            lease_seconds=30,
        )
    assert new_claim is not None and new_claim.lease_token != old_claim.lease_token
    with connect() as conn:
        assert succeed_task(conn, old_claim, result={"ok": True}) is False
        assert succeed_task(conn, new_claim, result={"ok": True}) is True


@pytest.mark.db
def test_worker_health_is_scoped_and_detects_stale_heartbeat(runtime_scope) -> None:
    tenant, organization = runtime_scope
    with connect() as conn:
        record_worker_heartbeat(
            conn,
            tenant_id=tenant,
            organization_id=organization,
            worker_id="health-worker",
            status="running",
        )
    with connect() as conn:
        missing, _ = worker_is_healthy(
            conn,
            tenant_id=tenant,
            organization_id=f"{organization}-foreign",
            worker_id="health-worker",
            max_age_seconds=30,
            unclaimed_after_seconds=3600,
            scopes={(tenant, organization)},
        )
        conn.execute(
            """UPDATE runtime_worker_heartbeats
                  SET heartbeat_at=clock_timestamp() - interval '2 minutes'
                WHERE tenant_id=%s AND organization_id=%s AND worker_id=%s""",
            (tenant, organization, "health-worker"),
        )
    with connect() as conn:
        stale, report = worker_is_healthy(
            conn,
            tenant_id=tenant,
            organization_id=organization,
            worker_id="health-worker",
            max_age_seconds=30,
            unclaimed_after_seconds=3600,
            scopes={(tenant, organization)},
        )
    assert missing is False
    assert stale is False
    assert report["fresh"] is False


def test_object_store_preflight_is_read_only_and_requires_immutability() -> None:
    pytest.importorskip("botocore")

    class FakeClient:
        closed = False

        def get_bucket_versioning(self, *, Bucket):
            assert Bucket == "snapshot-bucket"
            return {"Status": "Enabled"}

        def get_object_lock_configuration(self, *, Bucket):
            assert Bucket == "snapshot-bucket"
            return {
                "ObjectLockConfiguration": {
                    "ObjectLockEnabled": "Enabled",
                    "Rule": {
                        "DefaultRetention": {"Mode": "GOVERNANCE", "Days": 30}
                    },
                }
            }

        def close(self):
            self.closed = True

    client = FakeClient()
    captured = {}

    def factory(**kwargs):
        captured.update(kwargs)
        return client

    task = SimpleNamespace(task_type="object_store.preflight")
    report = object_store_preflight(
        task,
        environ={
            "WORLD_OBJECT_STORE_ENDPOINT": "http://minio:9000",
            "WORLD_OBJECT_STORE_BUCKET": "snapshot-bucket",
            "WORLD_OBJECT_STORE_ACCESS_KEY": "app-user",
            "WORLD_OBJECT_STORE_SECRET_KEY": "test-only-secret",
            "WORLD_OBJECT_STORE_REGION": "us-east-1",
            "WORLD_OBJECT_STORE_VERIFY_TLS": "false",
        },
        client_factory=factory,
    )
    assert report["ok"] is True
    assert report["objectLockEnabled"] is True
    assert report["retentionDays"] == 30
    assert captured["verify_tls"] is False
    assert client.closed is True


@pytest.mark.db
def test_the_worker_writes_one_run_record_per_finalized_task(runtime_scope, caplog) -> None:
    """Worker 每处理完一个任务记一行 runtime_task，按 task_id（效果任务另有 receipt_id）与 API 的运行记录对上。"""
    import json as _json
    import logging as _logging
    caplog.set_level(_logging.INFO, logger="world.runtime")
    tenant, organization = runtime_scope
    task = _enqueue(tenant, organization, key=f"noop-{uuid.uuid4()}").task
    assert RuntimeWorker(_config(tenant, organization)).run_once() is True
    lines = [_json.loads(r.getMessage()) for r in caplog.records if r.name == "world.runtime"]
    assert [line for line in lines if line["event"] == "runtime_task"] == [{
        "event": "runtime_task", "request_id": None, "task_id": str(task.task_id), "task_type": "system.noop",
        "state": "succeeded", "attempt": 1, "receipt_id": None, "error_code": None}]


def _drop(tenant: str, organization: str) -> None:
    try:
        with connect() as conn:
            conn.execute(
                "DELETE FROM runtime_tasks WHERE tenant_id=%s AND organization_id=%s",
                (tenant, organization),
            )
    except psycopg.errors.InsufficientPrivilege:
        pass


def _enqueue_oldest_due(tenant: str, organization: str) -> str:
    """共用库里还排着别的用例留下的任务；直接插一条比它们都早到期的，整库认领时先领到它。

    状态触发器不许改排队中的行，所以不走 enqueue_task 再改 available_at。"""
    key = f"oldest-{uuid.uuid4()}"
    digest = request_sha256(tenant, organization, "system.noop", {}, 5)
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO runtime_tasks
                 (tenant_id, organization_id, task_type, idempotency_key, request_sha256, available_at)
               VALUES (%s, %s, 'system.noop', %s, %s,
                       least((SELECT min(available_at) FROM runtime_tasks
                               WHERE state IN ('queued', 'retryable')), now()) - interval '1 second')
               RETURNING task_id""",
            (tenant, organization, key, digest),
        ).fetchone()
    return str(row[0])


@pytest.mark.db
def test_one_worker_claims_the_tasks_of_every_scope(runtime_scope) -> None:
    """#453：生产 Worker 的 MEMORY_* 那一对不等于任何 scope；world 按 scope 自己的 (tenant, company) 入队，照样要被领走。"""
    home_tenant, home_org = runtime_scope
    scope_tenant, scope_org = f"{home_tenant}-scope", f"{home_org}-company"
    try:
        task_id = _enqueue_oldest_due(scope_tenant, scope_org)
        production = RuntimeConfig(
            database_url=DATABASE_URL,
            tenant_id=home_tenant,
            organization_id=home_org,
            worker_id="worker-all-scopes",
        )

        assert RuntimeWorker(production).run_once() is True
        with connect() as conn:
            done = get_task(conn, task_id, tenant_id=scope_tenant, organization_id=scope_org)
        assert done is not None and done.state == "succeeded"
    finally:
        _drop(scope_tenant, scope_org)


@pytest.mark.db
def test_health_is_unhealthy_while_due_tasks_wait_unclaimed(runtime_scope) -> None:
    """心跳新鲜但有到期任务一直没人领：Worker 领错了 scope 或卡住了，健康检查要报出来。"""
    tenant, organization = runtime_scope
    scope = (tenant, organization)
    with connect() as conn:
        record_worker_heartbeat(
            conn, tenant_id=tenant, organization_id=organization, worker_id="backlog-worker", status="running"
        )
    task = _enqueue(tenant, organization, key=f"backlog-{uuid.uuid4()}").task

    def health(unclaimed_after_seconds: int):
        with connect() as conn:
            return worker_is_healthy(
                conn,
                tenant_id=tenant,
                organization_id=organization,
                worker_id="backlog-worker",
                max_age_seconds=30,
                unclaimed_after_seconds=unclaimed_after_seconds,
                scopes={scope},
            )

    assert health(3600)[0] is True  # 到期不久，还在宽限内
    healthy, report = health(0)
    assert healthy is False
    assert report["code"] == "tasks_unclaimed"
    assert report["unclaimedTasks"] == 1

    with connect() as conn:
        claimed = claim_task(conn, worker_id="backlog-worker", lease_seconds=30, scopes={scope})
    assert claimed is not None and claimed.task_id == task.task_id
    assert health(0)[0] is True


def _expire_leases(*task_ids: str) -> None:
    with connect() as conn:
        conn.execute(
            """UPDATE runtime_tasks SET lease_expires_at=clock_timestamp() - interval '1 second'
                WHERE task_id = ANY(%s::uuid[])""",
            (list(task_ids),),
        )


def _insert_expired(tenant: str, organization: str, *, attempt: int) -> str:
    """一条已经领了 attempt 次、这次又没在租约内做完的任务。状态触发器只管 UPDATE，直接插。"""
    digest = request_sha256(tenant, organization, "system.noop", {}, 5)
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO runtime_tasks
                 (tenant_id, organization_id, task_type, idempotency_key, request_sha256,
                  state, attempt, lease_owner, lease_token, lease_expires_at, started_at)
               VALUES (%s, %s, 'system.noop', %s, %s, 'in_progress', %s, 'gone-worker', gen_random_uuid(),
                       now() - interval '1 second', now() - interval '1 minute')
               RETURNING task_id""",
            (tenant, organization, f"expired-{uuid.uuid4()}", digest, attempt),
        ).fetchone()
    return str(row[0])


def _backoff_seconds(task) -> float:
    """放回那一刻（updated_at）到再次可领（available_at）之间的秒数，两者是同一条 UPDATE 里取的时刻。"""
    return (task.available_at - task.updated_at).total_seconds()


@pytest.mark.db
def test_a_task_whose_lease_keeps_expiring_waits_longer_each_time(runtime_scope) -> None:
    """#24：同一任务租约连续过期，每次放回后要等 base·attempt⁴ 乘 [0.8, 1)，等够之前谁都领不到。"""
    tenant, organization = runtime_scope
    scope = {(tenant, organization)}
    base = 0.1
    task = _enqueue(tenant, organization, key=f"backoff-{uuid.uuid4()}", max_attempts=4).task
    waits = []
    for attempt in (1, 2, 3):
        deadline = time.monotonic() + 10
        while True:
            with connect() as conn:
                claimed = claim_task(conn, worker_id="hung-worker", lease_seconds=30, scopes=scope)
            if claimed is not None:
                break
            assert time.monotonic() < deadline, "退避过了还领不到"
            time.sleep(0.05)
        assert claimed.task_id == task.task_id and claimed.attempt == attempt
        _expire_leases(task.task_id)
        with connect() as conn:
            recovered = recover_expired_tasks(conn, retry_base_seconds=base, retry_max_seconds=3600, scopes=scope)
            assert recovered.retryable == 1
            assert claim_task(conn, worker_id="next-worker", lease_seconds=30, scopes=scope) is None
            current = get_task(conn, task.task_id, tenant_id=tenant, organization_id=organization)
        wait = _backoff_seconds(current)
        assert 0.8 * base * attempt**4 - 0.01 <= wait < base * attempt**4 + 0.01
        waits.append(wait)
    assert waits[0] < waits[1] < waits[2]


@pytest.mark.db
def test_the_worker_backs_off_expired_leases_with_jitter_under_the_cap(runtime_scope) -> None:
    """Worker 按配置的 base、max 退避：同一尝试次数的任务彼此错开（抖动），算出来超过 max 的按 max。"""
    tenant, organization = runtime_scope
    first = [_insert_expired(tenant, organization, attempt=1) for _ in range(5)]
    third = [_insert_expired(tenant, organization, attempt=3) for _ in range(5)]
    config = dataclasses.replace(_config(tenant, organization), retry_base_seconds=10, retry_max_seconds=100)

    assert RuntimeWorker(config).run_once() is False  # 全部放回了，都还在退避，这一轮没有可领的

    with connect() as conn:
        def waits(task_ids):
            return [_backoff_seconds(get_task(conn, task_id, tenant_id=tenant, organization_id=organization))
                    for task_id in task_ids]
        first_waits, third_waits = waits(first), waits(third)
    assert all(8 - 0.01 <= wait < 10 + 0.01 for wait in first_waits)  # 10·1⁴
    assert all(80 - 0.01 <= wait < 100 + 0.01 for wait in third_waits)  # 10·3⁴ = 810，按上限 100
    # 两次 clock_timestamp() 本身差几微秒，按 0.01 秒比才看得出有没有抖动。
    assert len({round(wait, 2) for wait in first_waits}) > 1 and len({round(wait, 2) for wait in third_waits}) > 1


@pytest.mark.db
def test_health_reports_queue_depth_and_the_oldest_waiting_task(runtime_scope) -> None:
    """#24：探针给出各状态的任务数，和到期最早、没人领的那条等了多久；退避中、延后入队的不算在等。"""
    tenant, organization = runtime_scope
    scope = {(tenant, organization)}

    def claim():
        _enqueue(tenant, organization, key=f"queue-{uuid.uuid4()}")
        with connect() as conn:
            claimed = claim_task(conn, worker_id="queue-worker", lease_seconds=30, scopes=scope)
        assert claimed is not None
        return claimed

    def health():
        with connect() as conn:
            healthy, report = worker_is_healthy(
                conn,
                tenant_id=tenant,
                organization_id=organization,
                worker_id="queue-worker",
                max_age_seconds=30,
                unclaimed_after_seconds=60,
                scopes=scope,
            )
        return healthy, json.loads(json.dumps(report))  # 探针原样打印这份报告

    failing = claim()
    with connect() as conn:
        assert fail_task(conn, failing, error_code="boom", retryable=False, retry_delay_seconds=0) == "failed"
    backing_off = [claim().task_id for _ in range(2)]
    _expire_leases(*backing_off)
    with connect() as conn:
        assert recover_expired_tasks(conn, retry_base_seconds=60, retry_max_seconds=60, scopes=scope).retryable == 2
    for _ in range(4):
        claim()
    for task in [claim() for _ in range(5)]:
        with connect() as conn:
            assert succeed_task(conn, task, result={"ok": True}) is True
    for _ in range(2):
        with connect() as conn:
            enqueue_task(conn, tenant_id=tenant, organization_id=organization, task_type="system.noop",
                         idempotency_key=f"later-{uuid.uuid4()}", delay_seconds=3600)
    with connect() as conn:
        record_worker_heartbeat(
            conn, tenant_id=tenant, organization_id=organization, worker_id="queue-worker", status="running"
        )

    healthy, report = health()
    assert healthy is True
    assert report["queue"] == {"queued": 2, "inProgress": 4, "retryable": 2, "succeeded": 5, "failed": 1,
                               "oldestWaitingSeconds": None}

    digest = request_sha256(tenant, organization, "system.noop", {}, 5)
    with connect() as conn:
        conn.execute(
            """INSERT INTO runtime_tasks
                 (tenant_id, organization_id, task_type, idempotency_key, request_sha256, available_at)
               VALUES (%s, %s, 'system.noop', %s, %s, now() - interval '120 seconds')""",
            (tenant, organization, f"waiting-{uuid.uuid4()}", digest),
        )
    healthy, report = health()
    waiting = report["queue"].pop("oldestWaitingSeconds")
    assert report["queue"] == {"queued": 3, "inProgress": 4, "retryable": 2, "succeeded": 5, "failed": 1}
    assert 120 <= waiting < 150
    assert healthy is False and report["unclaimedTasks"] == 1


def test_an_unexpected_handler_error_logs_only_its_class(monkeypatch, caplog) -> None:
    import contextlib
    import logging as _logging

    from memory_service_runtime import worker as worker_module

    marker = f"payload-text-{uuid.uuid4().hex}"
    task = SimpleNamespace(task_id="task-1", task_type="test.boom", payload={"note": marker}, attempt=1)
    finalized: dict = {}

    def boom(_task):
        raise RuntimeError(f"handler saw {marker}")

    def fail_task(_conn, _task, **kwargs):
        finalized.update(kwargs)
        return "retryable"

    monkeypatch.setattr(worker_module.db, "set_write_capability", lambda conn: None)
    monkeypatch.setattr(worker_module, "recover_expired_tasks", lambda conn, **kwargs: SimpleNamespace(retryable=0, failed=0))
    monkeypatch.setattr(worker_module, "claim_task", lambda conn, **kwargs: task)
    monkeypatch.setattr(worker_module, "record_worker_heartbeat", lambda conn, **kwargs: None)
    monkeypatch.setattr(worker_module, "fail_task", fail_task)
    config = RuntimeConfig(database_url="postgresql://unused", tenant_id="t", organization_id="o", worker_id="worker-a",
                           retry_base_seconds=0, retry_max_seconds=0)
    worker = RuntimeWorker(config, handlers={"test.boom": boom}, connect=lambda: contextlib.nullcontext(object()))
    caplog.set_level(_logging.INFO, logger="world.memory.worker")

    assert worker.run_once() is True

    assert marker not in caplog.text
    records = [r for r in caplog.records if r.name == "world.memory.worker"]
    assert all(r.exc_info is None for r in records)
    raised = [r for r in records if "handler raised" in r.getMessage()]
    assert len(raised) == 1 and "RuntimeError" in raised[0].getMessage()
    assert finalized["error_code"] == "handler_unexpected_error" and finalized["retryable"] is True
