"""#174：重放回执按回执里的契约版本判权（world 0.3 契约第 1.5 节，ADR-0011 决定 4），内核共享代码，不连数据库。

service._replay 把回执里的契约版本放进判权上下文（replay_contract_version），交给回执那个版本的读侧复核当前权限；
读侧里的 db.authorize_domain 据此取写给这个版本、或没写版本的激活策略（取法在真实库上测，见
tests/test_replay_by_contract_version_db.py）。冻结的 0.2 读侧一行不改，它调用 db.authorize_domain 时传的就是这份上下文。
"""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from memory_service_runtime.governed import (db, method_readers, service, world_v01_readers, world_v02_readers,
                                             world_v03_readers)


class Reached(Exception):
    pass


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


CTX = db.AuthContext(uid(0), "tenant", "company", uid(9), "human", 7, [{"assignment_id": uid(3)}])


@pytest.mark.parametrize("reader, action, result, version", [
    (world_v03_readers, "world_confirm_completion", {"contract_version": "tkos.world/0.3"}, "tkos.world/0.3"),
    (world_v02_readers, "world_accept", {"contract_version": "tkos.world/0.2"}, "tkos.world/0.2"),
    (world_v01_readers, "world_record_event", {}, None),  # 0.1 的回执不写版本：照旧取最新一版
    (method_readers, "m1a_create_issue", {"contract_version": "tkos.method/0.5"}, "tkos.method/0.5"),
])
def test_replay_hands_the_reader_a_context_carrying_the_receipt_contract_version(monkeypatch, reader, action, result,
                                                                                 version):
    def authorize_receipt(conn, ctx, row, *, replay=False):
        raise Reached(ctx, replay)

    for module in (world_v03_readers, world_v02_readers, world_v01_readers, method_readers):
        monkeypatch.setattr(module, "authorize_receipt", authorize_receipt if module is reader else None)
    row = {"receipt_id": uid(5), "action_type": action, "result": result, "object_versions": [],
           "target_object_id": None, "request_hash": "b" * 64, "principal_id": CTX.principal_id}
    conn = SimpleNamespace(execute=lambda sql, args: SimpleNamespace(fetchone=lambda: row))
    request = SimpleNamespace(idempotency_key="replay-by-version-0001", action_type=action)
    with pytest.raises(Reached) as caught:
        service._replay(conn, CTX, request, row["request_hash"])
    judged, replay = caught.value.args
    assert replay is True and judged == replace(CTX, replay_contract_version=version)
    assert CTX.replay_contract_version is None  # 本事务其余的判权仍用原来的上下文


def test_a_context_names_no_replayed_version_unless_the_replay_sets_it():
    assert db.AuthContext(uid(0), "t", "c", uid(9), "human", 1, []).replay_contract_version is None
