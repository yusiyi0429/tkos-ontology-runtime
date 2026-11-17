"""A27 第二层：控制面 rename-tenant 原地改 scope 的内部标识 tenant_id。

scope 仍按 scope_id 认，改名后凭证照常用、whoami 读到新名；审计记下旧名；重跑同一条不再写；
当前名不是 --expect-tenant-id、冒烟后缀对不上、名字已被占、名字不合格式、这家公司还有没结束的运行任务时一律拒绝，什么都不改。
"""
from __future__ import annotations

import os
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
import pytest

from memory_service_runtime import repository
from memory_service_runtime.governed import bootstrap, control, db

pytestmark = [pytest.mark.db, pytest.mark.owner]


@pytest.fixture
def owner(monkeypatch):
    # 迁移所有者这一轮里 DATABASE_URL 就是 owner；控制面按自己的变量名取同一个地址。
    monkeypatch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    return os.environ["DATABASE_URL"]


def _seed(owner, suffix=""):
    label = uuid4().hex[:12]
    with psycopg.connect(owner, row_factory=dict_row) as conn:
        return bootstrap.seed_scope(conn, f"runtime-acceptance-rename-{label}{suffix}",
                                    f"runtime-acceptance-rename-company-{label}")


def _rename(scope_id, expect, new, dry_run=False):
    with control._connect() as conn:
        return control.rename_tenant(conn, SimpleNamespace(scope_id=scope_id, expect_tenant_id=expect, tenant_id=new,
                                                           dry_run=dry_run, reason="Synthetic rename test",
                                                           actor="synthetic-operator"))


def _scope(scope_id):
    with control._connect() as conn:
        control._begin(conn, scope_id)
        row = conn.execute("SELECT tenant_id, company_id FROM gov_scopes WHERE scope_id=%s", (scope_id,)).fetchone()
        events = conn.execute("SELECT detail FROM gov_protocol_control_events WHERE scope_id=%s"
                              " AND event_type='scope_tenant_renamed' ORDER BY recorded_at", (scope_id,)).fetchall()
    return row, [event["detail"] for event in events]


def _refused(scope_id, expect, new, code, because=""):
    before = _scope(scope_id)
    with pytest.raises(control.ControlError) as refused:
        _rename(scope_id, expect, new)
    assert refused.value.code == code and because in refused.value.message
    assert _scope(scope_id) == before


def test_a_rename_keeps_the_scope_its_credentials_and_records_the_old_name(owner, monkeypatch):
    seeded = _seed(owner)
    old, new = seeded["tenant_id"], f"runtime-acceptance-renamed-{uuid4().hex[:12]}"
    assert _rename(seeded["scope_id"], old, new, dry_run=True) == {
        "scope_id": seeded["scope_id"], "previous": old, "tenant_id": new, "status": "dry_run"}
    assert _scope(seeded["scope_id"]) == ({"tenant_id": old, "company_id": seeded["company_id"]}, [])

    assert _rename(seeded["scope_id"], old, new)["status"] == "renamed"
    assert _rename(seeded["scope_id"], old, new)["status"] == "unchanged"  # 重跑：已是新名，不再写
    row, events = _scope(seeded["scope_id"])
    assert row == {"tenant_id": new, "company_id": seeded["company_id"]}
    assert events == [{"previous": old, "tenant_id": new, "reason": "Synthetic rename test"}]

    # 凭证按 scope_id 认：改名前签的凭证照常用，读到的是新名。
    monkeypatch.setenv("DATABASE_URL", os.environ["APP_DATABASE_URL"])
    db._close_pool()
    from memory_service_app.main import app
    who = TestClient(app).get("/v1/whoami", headers={"Authorization": f"Bearer {seeded['actors']['ceo']['token']}"})
    db._close_pool()
    assert who.status_code == 200
    assert who.json()["scope"] | {"company_name": None} == {"scope_id": seeded["scope_id"], "tenant_id": new,
                                                            "company_id": seeded["company_id"], "company_name": None}

    # 回退就是反着改一次，审计留两条。
    assert _rename(seeded["scope_id"], new, old)["status"] == "renamed"
    assert [(e["previous"], e["tenant_id"]) for e in _scope(seeded["scope_id"])[1]] == [(old, new), (new, old)]


def test_a_rename_that_does_not_fit_is_refused_and_changes_nothing(owner):
    seeded, smoke, other = _seed(owner), _seed(owner, "-smoke"), _seed(owner)
    scope, old = seeded["scope_id"], seeded["tenant_id"]
    fresh = f"runtime-acceptance-renamed-{uuid4().hex[:12]}"
    _refused(scope, "runtime-acceptance-not-this-one", fresh, "INVALID_STATE")
    _refused(scope, old, fresh + "-smoke", "INVALID_REQUEST")                    # 别的 scope 不许叫 -smoke
    _refused(smoke["scope_id"], smoke["tenant_id"], fresh, "INVALID_REQUEST")    # 冒烟 scope 必须仍叫 -smoke
    _refused(scope, old, other["tenant_id"], "INVALID_REQUEST")                  # 名字已被别的 scope 占了
    for bad in ("", "Runtime-Acceptance", "runtime acceptance", "runtime--acceptance", "-runtime", "x" * 201):
        _refused(scope, old, bad, "INVALID_REQUEST")
    with pytest.raises(control.ControlError) as missing:
        _rename(str(uuid4()), old, fresh)
    assert missing.value.code == "SCOPE_NOT_FOUND"


def _task(seeded, *, claim=False, finish=False):
    with psycopg.connect(owner_url()) as conn:
        repository.enqueue_task(conn, tenant_id=seeded["tenant_id"], organization_id=seeded["company_id"],
                                task_type="synthetic.rename-test", idempotency_key=uuid4().hex)
        conn.commit()
        if claim:
            task = repository.claim_task(conn, tenant_id=seeded["tenant_id"], organization_id=seeded["company_id"],
                                         worker_id="synthetic-worker", lease_seconds=60)
            if finish:
                assert repository.succeed_task(conn, task, result={})


def owner_url():
    return os.environ["MIGRATION_DATABASE_URL"]


@pytest.mark.parametrize("claim", [False, True], ids=["queued", "in-progress"])
def test_a_scope_with_unfinished_runtime_tasks_is_not_renamed(owner, claim):
    # 运行任务存的是 (tenant_id, company_id) 副本：没结束的任务改名后会配不上，先清零再改。
    seeded = _seed(owner)
    _task(seeded, claim=claim)
    _refused(seeded["scope_id"], seeded["tenant_id"], f"runtime-acceptance-renamed-{uuid4().hex[:12]}", "INVALID_STATE",
             "unfinished runtime tasks")


def test_finished_runtime_tasks_do_not_hold_a_rename(owner):
    seeded = _seed(owner)
    _task(seeded, claim=True, finish=True)
    assert _rename(seeded["scope_id"], seeded["tenant_id"], f"runtime-acceptance-renamed-{uuid4().hex[:12]}")[
        "status"] == "renamed"


def test_a_scope_with_receipts_that_carry_effect_tasks_is_not_renamed(owner):
    # 回执的效果按 (tenant_id, company_id) 去任务副本里查（readers.action_receipt）：改名后会变空，不许改。
    seeded = _seed(owner)
    with control._connect() as conn:
        control._begin(conn, seeded["scope_id"])
        conn.execute("""INSERT INTO gov_action_receipts (receipt_id, scope_id, principal_id, idempotency_key, request_hash,
                            action_type, auth_epoch, result, object_versions, effect_task_ids)
                        VALUES (%s, %s, %s, %s, %s, 'synthetic.rename-test', 1, '{}', '[]', %s)""",
                     (str(uuid4()), seeded["scope_id"], seeded["actors"]["ceo"]["principal_id"], uuid4().hex, "0" * 64,
                      f'["{uuid4()}"]'))
    _refused(seeded["scope_id"], seeded["tenant_id"], f"runtime-acceptance-renamed-{uuid4().hex[:12]}", "INVALID_STATE",
             "receipts with effect tasks")
