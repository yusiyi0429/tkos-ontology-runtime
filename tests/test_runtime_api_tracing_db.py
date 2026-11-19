"""runtime-api 追踪的表汇总（memory_service_runtime.tracing.tables_since，11/18 定）对着真库核：

1. 应用角色（RLS 生效）读得到 pg_stat_xact_user_tables；同一连接上连着几个事务，视图里的数是累积的（没刷出去之前前几个
   事务的还在），汇总取开头、末尾两份相减，只有这个事务的；事务体里有语句失败的末尾不查、汇总为 None，错误原样抛出，
   连接回滚后照常能用。
2. 经真 API 记两条外部事件（一个连接，前一个事务的数还在视图里）：提交那个事务的节点上，插入的表与行数和库里对得上，
   含 gov_world_events 上的触发器带出来的 gov_world_event_subjects（迁移 0061）；prepare 的事务不写。供给走控制面
   （迁移所有者），标 owner。

无库的形状、截断、抹凭证、追踪关着不多查在 tests/test_runtime_api_tracing.py。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
import pytest

from memory_service_runtime import tracing
from memory_service_runtime.governed import control, db
from memory_service_runtime.governed.world_common import utc_text
from tests.test_world_event_search_db import _provision
from tests.test_world_v03_lifecycle_db import provision
from tests.world_v03_fixture import DOCS, World03

SPEC = {"domains": {"company": "合成公司域"},
        "principals": {"ceo": {"type": "human", "display_name": "Synthetic CEO", "roles": {"company": ["CEO"]}}},
        "notes": "追踪表汇总测试（合成数据）"}


class Sender:
    """记下要发的树，不连 Langfuse。"""

    def __init__(self) -> None:
        self.sent: list[tracing.Trace] = []

    def send(self, trace: tracing.Trace) -> None:
        self.sent.append(trace)

    def shutdown(self) -> None:
        pass


@pytest.mark.db
def test_the_summary_is_only_this_transactions_although_the_view_still_holds_the_earlier_ones(monkeypatch):
    ctx = db.AuthContext(scope_id=str(uuid4()), tenant_id="t", company_id="c", principal_id=str(uuid4()),
                         principal_type="agent", auth_epoch=1, assignments=[])
    monkeypatch.setattr(db, "authenticate", lambda conn, token: ctx)  # 只核表汇总：认证不碰表
    monkeypatch.setattr(db, "_record_credential_usage", lambda conn, token: None)
    noted: list[dict] = []
    marker = tracing.NOTED.set(noted)
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
            for _ in range(3):
                with db._governed(conn, "unused", 0.0) as (inner, _):
                    inner.execute("SELECT count(*) FROM schema_migrations")
                    inner.execute("SELECT count(*) FROM schema_migrations")
            with conn.transaction():  # 视图此刻的数：不止一个事务的（后端空闲约 10 秒才刷）
                held = conn.execute("SELECT seq_scan + COALESCE(idx_scan, 0) AS n FROM pg_stat_xact_user_tables"
                                    " WHERE relname = 'schema_migrations'").fetchone()["n"]
            with pytest.raises(psycopg.errors.DivisionByZero):
                with db._governed(conn, "unused", 0.0) as (inner, _):
                    inner.execute("SELECT count(*) FROM schema_migrations")
                    inner.execute("SELECT 1/0")
            assert conn.execute("SELECT 1 AS one").fetchone()["one"] == 1  # 回滚后连接照常
            conn.rollback()
    finally:
        tracing.NOTED.reset(marker)
    assert [item["tables"] for item in noted[:3]] == [{"read": {"schema_migrations": 2}}] * 3
    assert held > 2
    assert (noted[3]["line"]["outcome"], noted[3]["tables"]) == ("error", None)


@pytest.fixture
def company(tmp_path, monkeypatch):
    """按 0.3 供给一个随机 tenant 的 scope，经（不追踪的）真 API 建公司与战略两个对象。"""
    monkeypatch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    monkeypatch.setattr(provision, "DOCS", DOCS)
    db._close_pool()
    try:
        ids, tokens = _provision(tmp_path, "t", SPEC)
        w = World03(ids, tokens)
        made = w.create("ceo", "Company", "company", {"title": "合成公司"})["object_id"]
        strategy = w.create("ceo", "Strategy", "company", {"title": "合成战略", "parent_ref": w.ref(made)})["object_id"]
        yield SimpleNamespace(w=w, token=tokens["ceo"], scope=ids["scope_id"], refs=[w.ref(made), w.ref(strategy)])
    finally:
        db._close_pool()


def _owner_rows(scope: str, statement: str, params: tuple) -> list:
    with control._connect() as conn:
        control._begin(conn, scope)
        return conn.execute(statement, params).fetchall()


@pytest.mark.db
@pytest.mark.owner
def test_a_recorded_event_sums_the_tables_its_transaction_wrote_including_the_trigger_rows(company, monkeypatch):
    from memory_service_app.main import app

    monkeypatch.setenv("GOVERNED_POOL_MAX_SIZE", "1")  # 一个连接：前一个事务的数还在视图里
    db._close_pool()
    sender = Sender()
    tracer = tracing.LangfuseTracer(sender, lambda seed=None: uuid4().hex, None, 1.0)
    client = TestClient(tracing.TraceMiddleware(app, tracer), headers={"Authorization": f"Bearer {company.token}"})
    events = []
    for n in range(2):
        body = company.w.body("world_record_event", params={
            "category": "meeting", "subject_refs": company.refs, "content": {"text": f"合成：第 {n + 1} 次周会"},
            "occurred_at": utc_text((datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat())})
        prepared = client.post("/v1/actions/prepare", json=body)
        assert prepared.status_code == 200, prepared.text
        committed = client.post("/v1/actions", json={**body, "expected_versions": prepared.json()["expected_versions"]})
        assert committed.status_code in (200, 201) and committed.json()["status"] == "committed", committed.text
        events.append((committed.json()["receipt_id"], committed.json()["result"]["event_id"]))
    db._close_pool()
    roots = [trace.root for trace in sender.sent]
    assert [root.name for root in roots] == ["POST /v1/actions/prepare", "POST /v1/actions"] * 2
    for prepare, commit, (receipt_id, event_id) in zip(roots[::2], roots[1::2], events):
        # 直调的根请求节点记主体的显示名：真的 db.authenticate 在读主体那一步带出来（11/19 定）
        assert prepare.metadata["principal_name"] == commit.metadata["principal_name"] == "Synthetic CEO"
        [read] = prepare.children
        assert read.input["action_type"] == "world_record_event"
        assert read.output["tables"]["read"] and "inserted" not in read.output["tables"]  # prepare 不写
        [node] = [child for child in commit.children if child.name.endswith("回执")]
        assert node.input == {"action_type": "world_record_event"}  # 外部事件没有目标、没有可变依赖
        assert (node.output["outcome"], node.output["receipt_id"]) == ("committed", receipt_id)
        inserted = node.output["tables"]["inserted"]
        subjects = _owner_rows(company.scope, "SELECT count(*) AS n FROM gov_world_event_subjects"
                                              " WHERE scope_id=%s AND event_id=%s", (company.scope, event_id))
        assert inserted["gov_world_event_subjects"] == subjects[0]["n"] == len(company.refs)  # 触发器写的
        assert inserted["gov_world_events"] == 1 and inserted["gov_action_receipts"] == 1
        assert {"gov_world_events", "gov_world_event_subjects", "gov_action_receipts"} <= set(node.metadata["tables_written"])
        assert "gov_credentials" in node.output["tables"]["read"]  # 认证读的表照记（SDK 的 mask 不动表汇总）
