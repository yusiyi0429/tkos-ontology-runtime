"""控制面 freeze-writes 按契约版本冻结（票 #102）：只冻一版时另一版照写，不带版本时各版都冻；读不受影响。

写门用真实的 protocol.gate_world_action（按版本取当前支持登记），控制面命令直接调函数；整段在一个 owner 事务里做完后回滚。
"""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
import pytest

from memory_service_runtime.governed import bootstrap, control, protocol
from memory_service_runtime.governed.errors import GovernedError

pytestmark = [pytest.mark.db, pytest.mark.owner]

ROOT = Path(__file__).resolve().parents[1]
V02, V03 = "tkos.world/0.2", "tkos.world/0.3"
SUPPORT = {V02: ROOT / "docs/runtime-world-support-0.2.json", V03: ROOT / "docs/runtime-world-support-0.3.json"}
ACTION = "world_record_event"  # 两版的支持登记都列出、且不落在对象上的写动作


def _writable(conn, scope_id: str, version: str) -> bool:
    try:
        protocol.gate_world_action(conn, scope_id, ACTION, version)
    except GovernedError as exc:
        assert exc.code == "PROTOCOL_WRITE_DISABLED"
        return False
    return True


def _readable(conn, scope_id: str, version: str) -> bool:
    return protocol.current_registry(conn, scope_id, "tkos.world", version)["content"]["can_read"] is True


@pytest.mark.parametrize("frozen_version, expected", [
    (V02, {V03: True, V02: False}),
    (V03, {V03: False, V02: True}),
    (None, {V03: False, V02: False}),
])
def test_freeze_writes_freezes_only_the_named_world_version(monkeypatch, frozen_version, expected):
    monkeypatch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    label = uuid4().hex[:12]
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        scope_id = bootstrap.seed_scope(conn, f"runtime-acceptance-freeze-{label}",
                                        f"runtime-acceptance-freeze-company-{label}")["scope_id"]
    conn = control._connect()
    try:
        for version in (V03, V02):
            control.set_registry(conn, SimpleNamespace(
                scope_id=scope_id, protocol_id="tkos.world", contract_version=version,
                content_json=str(SUPPORT[version]), reason="t102", actor="test"))
        assert {v: _writable(conn, scope_id, v) for v in (V03, V02)} == {V03: True, V02: True}

        report = control.freeze_writes(conn, SimpleNamespace(
            scope_id=scope_id, protocol_id="tkos.world", contract_version=frozen_version,
            reason="t102 freeze", actor="test"))
        frozen = sorted(v for v, ok in expected.items() if not ok)
        assert report["frozen"] is True and sorted(report["versions"]) == frozen

        assert {v: _writable(conn, scope_id, v) for v in (V03, V02)} == expected
        assert all(_readable(conn, scope_id, v) for v in (V03, V02))

        events = conn.execute(
            "SELECT detail FROM gov_protocol_control_events WHERE scope_id=%s AND event_type='freeze_writes'",
            (scope_id,)).fetchall()
        assert sorted(e["detail"]["contract_version"] for e in events) == frozen
        assert all(e["detail"].get("requested_contract_version") == frozen_version for e in events)

        switches = {(s["protocol_id"], s["contract_version"]): s["can_write"]
                    for s in control.status(conn, SimpleNamespace(scope_id=scope_id, actor="test"))["write_switches"]}
        assert {v: switches[("tkos.world", v)] for v in (V03, V02)} == expected
    finally:
        conn.rollback()
        conn.close()


def test_freeze_writes_rejects_a_version_without_registry(monkeypatch):
    monkeypatch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    label = uuid4().hex[:12]
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        scope_id = bootstrap.seed_scope(conn, f"runtime-acceptance-freeze-{label}",
                                        f"runtime-acceptance-freeze-company-{label}")["scope_id"]
    conn = control._connect()
    try:
        control.set_registry(conn, SimpleNamespace(
            scope_id=scope_id, protocol_id="tkos.world", contract_version=V03,
            content_json=str(SUPPORT[V03]), reason="t102", actor="test"))
        with pytest.raises(control.ControlError) as caught:
            control.freeze_writes(conn, SimpleNamespace(
                scope_id=scope_id, protocol_id="tkos.world", contract_version=V02,
                reason="t102 freeze", actor="test"))
        assert caught.value.code == "PROTOCOL_NOT_SUPPORTED"
    finally:
        conn.rollback()
        conn.close()
