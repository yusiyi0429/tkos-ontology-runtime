"""上下文包的保留期（迁移 0070，ADR-0030），经真 API 与控制面在隔离栈上测。

一个随机 tenant 的 scope：照 tests/test_world_v03_structured_db.py 供给、升级到 0.3、建主干到 Activity，再对 Mission、Task、
Activity 各取一次上下文。迁移 0070 之前落的包没有索引行：测试用库属主照一个真包的四列另插几行，created_at 往前拨，当作
存量的、过期的包。断言：

- 取一次上下文恰好写一行索引，它的 refs 是包里给 Agent 看过的引用排好序、去重（规则照 ADR-0030 在这里另写一遍）；
  索引里没有提问原文，也没有它的摘要；content_digest 按 ADR-0030 的定义算得出来。
- 补齐只补没有索引行的包，已有的不动；重跑什么都不加。
- 包表的闸门：没开控制面、本事务没记清理、清理记在别的事务、清理记在别的 scope、包不早于 older_than、没有索引行，DELETE
  都被拒（55000）；UPDATE 怎样都被拒。条件都满足时删得掉，索引行的 refs 不变，按引用照样查得到。清理行插入时给的 txid
  不算，预填以后的事务号放行不了以后的事务。
- 清理命令：天数短于 30 天、理由不足 5 字先拒；只出计划时什么都不改；还有没索引的过期包就拒绝 --apply；--apply 只删早于
  阈值的整包，记一行清理与一条控制面事件，索引行和它的 refs 留下；摘要对不上的包跳过不删，列在输出里，命令以 3 退出。
  最后一条留下一个摘要对不上的过期包，所以放在最后。
"""
from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
import pytest

from memory_service_runtime.governed import canon, control, db
from tests.test_world_v03_lifecycle_db import SPEC, _install, provision
from tests.test_world_v03_structured_db import _skeleton
from tests.world_v03_fixture import DOCS, World03, upgrade

pytestmark = [pytest.mark.db, pytest.mark.owner]
REASON = "上下文包保留期测试（合成数据）"


def _shown(pack: dict) -> set[str]:
    """包里给 Agent 看过的引用（ADR-0030 决定 2）：出发对象、每个 ref 的值、每个 event_id 写成 event:<id>。"""
    found = {pack["start"]}
    stack = [pack]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "ref" and isinstance(item, str):
                    found.add(item)
                elif key == "event_id" and isinstance(item, str):
                    found.add(f"event:{item}")
                else:
                    stack.append(item)
        elif isinstance(value, list):
            stack.extend(value)
    return found


def _owner(scope: str, *, plane: bool = True) -> psycopg.Connection:
    """库属主连接，scope 栅栏指向这个 scope；plane 开控制面。设置只在当前事务里有效。"""
    conn = psycopg.connect(os.environ["MIGRATION_DATABASE_URL"], row_factory=dict_row)
    conn.execute("SELECT set_config('app.governed_scope_id', %s, true)", (scope,))
    conn.execute("SELECT set_config('app.runtime_write_capability', 'tkos-runtime-a1', true)")
    if plane:
        conn.execute("SELECT set_config('app.gov_control_plane', 'on', true)")
    return conn


def _control(handler, **kwargs) -> dict:
    with control._connect() as conn:
        return handler(conn, SimpleNamespace(**{"actor": "test", "reason": REASON, **kwargs}))


def _refused(code: str, handler, **kwargs) -> str:
    with pytest.raises(control.ControlError) as caught:
        _control(handler, **kwargs)
    assert caught.value.code == code, caught.value.message
    return caught.value.message


def _copy(world, *, days: int) -> str:
    """照第一个真包另插一行，created_at 拨到 days 天前，没有索引行（迁移 0070 之前的包就是这样）。"""
    with _owner(world.scope) as conn:
        return str(conn.execute(
            """INSERT INTO gov_world_context_packs (scope_id, principal_id, object_id, question, pack, plan, coverage, budget,
                                                    created_at)
               SELECT scope_id, principal_id, object_id, question, pack, plan, coverage, budget,
                      clock_timestamp() - make_interval(days => %s)
                 FROM gov_world_context_packs WHERE scope_id=%s AND context_pack_id=%s RETURNING context_pack_id""",
            (days, world.scope, world.built[0]["context_pack_id"])).fetchone()["context_pack_id"])


def _state(scope: str) -> dict[str, set]:
    """这个 scope 的包、索引行与清理行（整行），对比前后有没有变。"""
    with _owner(scope) as conn:
        return {table: {json.dumps(row, default=str, sort_keys=True) for row in conn.execute(
                    f"SELECT * FROM {table} t WHERE scope_id=%s", (scope,)).fetchall()}
                for table in ("gov_world_context_packs", "gov_world_context_pack_index", "gov_world_context_pack_purges")}


def _packs(scope: str) -> set[str]:
    with _owner(scope) as conn:
        return {str(row["context_pack_id"]) for row in conn.execute(
            "SELECT context_pack_id FROM gov_world_context_packs WHERE scope_id=%s", (scope,)).fetchall()}


def _refs(scope: str, pack: str) -> list[str]:
    """索引行里存的引用清单，原样读回（顺序也是存的顺序）。"""
    with _owner(scope) as conn:
        return conn.execute("SELECT refs FROM gov_world_context_pack_index WHERE scope_id=%s AND context_pack_id=%s",
                            (scope, pack)).fetchone()["refs"]


def _citing(scope: str, ref: str) -> set[str]:
    """引用了 ref 的包：扫这个 scope 的索引行（refs 上没有索引，ADR-0030）。"""
    with _owner(scope) as conn:
        return {str(row["context_pack_id"]) for row in conn.execute(
            "SELECT context_pack_id FROM gov_world_context_pack_index WHERE scope_id=%s AND %s = ANY(refs)",
            (scope, ref)).fetchall()}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-context-pack-retention")
    spec = {**SPEC, "tenant_id": f"runtime-acceptance-context-retention-{uuid4().hex[:12]}"}
    (tmp / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    patch.setattr(provision, "DOCS", DOCS)
    patch.setattr(sys, "argv", ["provision.py", str(tmp / "spec.json"), str(tmp / "out")])
    try:
        provision.main()
        ids, tokens = _install(tmp / "out", tmp)
        assert upgrade(ids, tmp) == []
        w = World03(ids, tokens)
        made = _skeleton(w, {key: p["principal_id"] for key, p in ids["principals"].items()})
        built = []
        for key, question in (("activity", "这件事怎么做"), ("task", "Task A 进展如何"), ("mission", "里程碑到哪了")):
            response = w.clients["ceo"].post(f"/v1/world/objects/{made[key]}/context", json={"question": question})
            assert response.status_code == 200, response.text
            built.append(response.json())
        yield SimpleNamespace(w=w, made=made, built=built, scope=ids["scope_id"])
    finally:
        db._close_pool()
        patch.undo()


# ------------------------------------------------------------------ 取上下文写索引

def test_each_context_call_writes_one_index_row_with_the_citations_it_showed(world):
    activity = world.made["activity"]
    for result in world.built:
        pack_id = result["context_pack_id"]
        with _owner(world.scope) as conn:
            rows = conn.execute("SELECT * FROM gov_world_context_pack_index WHERE context_pack_id=%s",
                                (pack_id,)).fetchall()
        assert len(rows) == 1
        [row] = rows
        assert row["refs"] == sorted(_shown(result["context_pack"]))
        assert row["content_digest"] == canon.digest({"pack": result["context_pack"], "plan": result["plan"],
                                                      "coverage": result["coverage"], "budget": result["budget"]})
        assert row["coverage"] == {name: item["answered"] for name, item in result["coverage"].items()}
        assert row["used_chars"] == result["budget"]["used_chars"]
        assert str(row["object_id"]) == result["object_id"]
        stored = json.dumps(row, default=str, ensure_ascii=False)
        assert result["question"] not in stored and canon.digest(result["question"]) not in stored
    # 从 Activity 出发的包钉着 Activity 与它的组件；按引用找得到这个包
    first = world.built[0]["context_pack_id"]
    assert {world.w.ref(activity), f"{world.w.ref(activity)}#instruction/in-1"} <= set(_refs(world.scope, first))
    assert first in _citing(world.scope, f"{world.w.ref(activity)}#instruction/in-1")


# ------------------------------------------------------------------ 补齐

def test_backfill_indexes_only_packs_without_an_index_row_and_a_rerun_adds_nothing(world):
    legacy = {_copy(world, days=3), _copy(world, days=200)}
    before = _state(world.scope)
    report = _control(control.backfill_context_pack_index, scope_id=world.scope)
    after = _state(world.scope)
    assert report["indexed"] == 2 and report["index_rows"] == len(after["gov_world_context_pack_index"])
    assert before["gov_world_context_pack_index"] <= after["gov_world_context_pack_index"]
    assert after["gov_world_context_packs"] == before["gov_world_context_packs"]
    assert len(after["gov_world_context_pack_index"]) == len(after["gov_world_context_packs"])  # 每个包都有索引了
    shown = sorted(_shown(world.built[0]["context_pack"]))  # 照它插的，看过的引用相同
    assert all(_refs(world.scope, pack) == shown for pack in legacy)
    with _owner(world.scope) as conn:
        digests = {str(row["context_pack_id"]): row["content_digest"] for row in conn.execute(
            "SELECT context_pack_id, content_digest FROM gov_world_context_pack_index WHERE context_pack_id = ANY(%s)",
            ([world.built[0]["context_pack_id"], *legacy],)).fetchall()}
    assert len(set(digests.values())) == 1  # 四列相同，摘要相同；补齐与取上下文是同一个算法

    again = _control(control.backfill_context_pack_index, scope_id=world.scope)
    assert again == {"scope_id": world.scope, "indexed": 0, "index_rows": report["index_rows"]}
    assert _state(world.scope) == after


# ------------------------------------------------------------------ 包表的闸门

def _gate_refuses(conn: psycopg.Connection, statement: str, params: tuple) -> None:
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState,
                       match="append-only table gov_world_context_packs rejects"):
        conn.execute(statement, params)


def _purge_row(conn: psycopg.Connection, scope: str, days: int = 90) -> None:
    conn.execute("""INSERT INTO gov_world_context_pack_purges (scope_id, older_than, row_count, actor_label, reason)
                    VALUES (%s, clock_timestamp() - make_interval(days => %s), 1, 'test', %s)""", (scope, days, REASON))


def test_the_gate_refuses_every_delete_that_is_not_an_expiry_purge_and_every_update(world):
    scope = world.scope
    old = _copy(world, days=200)
    _control(control.backfill_context_pack_index, scope_id=scope)
    unindexed = _copy(world, days=200)
    fresh = world.built[1]["context_pack_id"]
    delete = "DELETE FROM gov_world_context_packs WHERE scope_id=%s AND context_pack_id=%s"

    with _owner(scope, plane=False) as conn:  # 没开控制面
        _gate_refuses(conn, delete, (scope, old))
    with _owner(scope) as conn:  # 控制面，但本事务没记清理
        _gate_refuses(conn, delete, (scope, old))
    with _owner(scope) as conn:  # 清理记在别的事务里
        _purge_row(conn, scope)
    with _owner(scope) as conn:
        _gate_refuses(conn, delete, (scope, old))
    with _owner(scope) as conn:  # 清理记给别的 scope（同一事务里现建，随拒绝一起回滚）
        other, name = str(uuid4()), f"runtime-acceptance-other-{uuid4().hex[:12]}"
        conn.execute("INSERT INTO gov_scopes (scope_id, tenant_id, company_id) VALUES (%s,%s,%s)", (other, name, name))
        _purge_row(conn, other)
        _gate_refuses(conn, delete, (scope, old))
    with _owner(scope) as conn:  # 包不早于 older_than
        _purge_row(conn, scope)
        _gate_refuses(conn, delete, (scope, fresh))
    with _owner(scope) as conn:  # 没有索引行
        _purge_row(conn, scope)
        _gate_refuses(conn, delete, (scope, unindexed))
    for column in ("question", "created_at"):  # UPDATE：条件都满足也拒
        with _owner(scope) as conn:
            _purge_row(conn, scope)
            _gate_refuses(conn, f"UPDATE gov_world_context_packs SET {column}={column} "
                                 "WHERE scope_id=%s AND context_pack_id=%s", (scope, old))
    assert {old, unindexed, fresh} <= _packs(scope)

    with _owner(scope) as conn:  # 条件都满足：删得掉
        _purge_row(conn, scope)
        assert conn.execute(delete, (scope, old)).rowcount == 1
    assert old not in _packs(scope)
    assert _refs(scope, old) == sorted(_shown(world.built[0]["context_pack"]))
    assert old in _citing(scope, world.built[0]["context_pack"]["start"])


# ------------------------------------------------------------------ 清理命令

def test_purge_plans_without_writing_refuses_unindexed_packs_and_deletes_whole_expired_packs(world):
    scope = world.scope
    _control(control.backfill_context_pack_index, scope_id=scope)
    expired = {_copy(world, days=120), _copy(world, days=95)}
    kept = _copy(world, days=30)
    _control(control.backfill_context_pack_index, scope_id=scope)
    blocking = _copy(world, days=100)  # 过期却没有索引行

    before = _state(scope)
    plan = _control(control.purge_context_packs, scope_id=scope, older_than="90d", apply=False)
    assert _state(scope) == before
    assert plan["status"] == "plan" and plan["days"] == 90
    assert plan["packs"]["rows"] >= len(expired) and plan["packs"]["bytes"] > 0 and plan["unindexed"] == 1
    assert plan["digest_mismatch"] == {"count": 0, "context_pack_ids": []}
    assert "backfill-context-pack-index" in _refused("INVALID_STATE", control.purge_context_packs, scope_id=scope,
                                                     older_than="90d", apply=True)
    assert _state(scope) == before
    for text in ("90", "0d", "90days", "-1d"):
        _refused("INVALID_REQUEST", control.purge_context_packs, scope_id=scope, older_than=text, apply=False)
    for text in ("1d", "29d"):  # 规则分的 later_read 读 30 天内的包
        assert "30d" in _refused("RETENTION_BELOW_MINIMUM", control.purge_context_packs, scope_id=scope,
                                 older_than=text, apply=True)
    assert _control(control.purge_context_packs, scope_id=scope, older_than="30d", apply=False)["days"] == 30
    for reason in ("短", "  四个字  "):  # 先于表上的 CHECK 拒，两条命令都是
        assert "--reason" in _refused("INVALID_REQUEST", control.purge_context_packs, scope_id=scope,
                                      older_than="90d", apply=True, reason=reason)
        assert "--reason" in _refused("INVALID_REQUEST", control.backfill_context_pack_index, scope_id=scope,
                                      reason=reason)
    assert _state(scope) == before

    _control(control.backfill_context_pack_index, scope_id=scope)
    plan = _control(control.purge_context_packs, scope_id=scope, older_than="90d", apply=False)
    done = _control(control.purge_context_packs, scope_id=scope, older_than="90d", apply=True)
    assert done["status"] == "purged" and done["packs"] == plan["packs"] and done["unindexed"] == 0
    left = _packs(scope)
    assert not (expired | {blocking}) & left
    assert {kept} | {result["context_pack_id"] for result in world.built} <= left
    for pack in expired | {blocking}:
        assert _refs(scope, pack) == sorted(_shown(world.built[0]["context_pack"]))
        assert pack in _citing(scope, world.built[0]["context_pack"]["start"])
    with _owner(scope) as conn:
        purge = conn.execute("SELECT * FROM gov_world_context_pack_purges WHERE purge_id=%s",
                             (done["purge_id"],)).fetchone()
        event = conn.execute("""SELECT detail FROM gov_protocol_control_events
                                 WHERE scope_id=%s AND event_type='context_packs_purged' AND detail->>'purge_id'=%s""",
                             (scope, done["purge_id"])).fetchone()
    assert purge["row_count"] == plan["packs"]["rows"] and purge["reason"] == REASON and purge["actor_label"] == "test"
    assert event["detail"]["rows"] == plan["packs"]["rows"]
    again = _control(control.purge_context_packs, scope_id=scope, older_than="90d", apply=True)
    assert again["status"] == "nothing_to_purge" and again["packs"]["rows"] == 0


def test_a_purge_row_only_authorizes_the_transaction_that_wrote_it_whatever_txid_it_was_given(world):
    scope = world.scope
    old = _copy(world, days=200)
    _control(control.backfill_context_pack_index, scope_id=scope)
    ahead = 50
    with _owner(scope) as conn:  # 属主预填以后 50 个事务号的清理行
        own = conn.execute("SELECT txid_current() AS t").fetchone()["t"]
        stored = {conn.execute(
            """INSERT INTO gov_world_context_pack_purges (scope_id, older_than, row_count, txid, actor_label, reason)
               VALUES (%s, clock_timestamp(), 1, %s, 'test', %s) RETURNING txid""",
            (scope, own + n, REASON)).fetchone()["txid"] for n in range(1, ahead + 1)}
    assert stored == {own}
    with _owner(scope) as conn:  # 下一个事务的号落在预填的范围里，也放行不了
        later = conn.execute("SELECT txid_current() AS t").fetchone()["t"]
        _gate_refuses(conn, "DELETE FROM gov_world_context_packs WHERE scope_id=%s AND context_pack_id=%s", (scope, old))
    assert own < later <= own + ahead
    assert old in _packs(scope)


def test_purge_skips_packs_that_no_longer_match_their_index_row_and_exits_non_zero(world, capsys, monkeypatch):
    scope = world.scope
    good = _copy(world, days=150)
    _control(control.backfill_context_pack_index, scope_id=scope)
    bad = _copy(world, days=160)
    with _owner(scope) as conn:  # 索引行的摘要与包对不上
        conn.execute(
            """INSERT INTO gov_world_context_pack_index (context_pack_id, scope_id, principal_id, object_id, created_at,
                                                         coverage, used_chars, content_digest, refs)
               SELECT context_pack_id, scope_id, principal_id, object_id, created_at, '{}'::jsonb, 0, %s,
                      ARRAY[pack->>'start']
                 FROM gov_world_context_packs WHERE context_pack_id=%s""", ("0" * 64, bad))
    skipped = {"count": 1, "context_pack_ids": [bad]}
    before = _state(scope)
    plan = _control(control.purge_context_packs, scope_id=scope, older_than="90d", apply=False)
    assert _state(scope) == before
    assert plan["status"] == "plan" and plan["digest_mismatch"] == skipped and plan["packs"]["rows"] >= 1

    monkeypatch.setattr(sys, "argv", ["tkos-governed-control", "purge-context-packs", "--scope", scope,
                                      "--older-than", "90d", "--reason", REASON, "--apply"])
    with pytest.raises(SystemExit) as exited:
        control.main()
    assert exited.value.code == 3
    done = json.loads(capsys.readouterr().out)
    assert done["ok"] and done["status"] == "partial" and done["digest_mismatch"] == skipped
    assert done["packs"]["rows"] == plan["packs"]["rows"]
    left = _packs(scope)
    assert bad in left and good not in left
    with _owner(scope) as conn:
        purge = conn.execute("SELECT * FROM gov_world_context_pack_purges WHERE purge_id=%s",
                             (done["purge_id"],)).fetchone()
        event = conn.execute("""SELECT detail FROM gov_protocol_control_events
                                 WHERE scope_id=%s AND event_type='context_packs_purged' AND detail->>'purge_id'=%s""",
                             (scope, done["purge_id"])).fetchone()
    assert purge["row_count"] == done["packs"]["rows"] and event["detail"]["digest_mismatch"] == skipped

    # 只剩对不上的：什么都不删、不记清理行，状态仍是 partial
    after = _state(scope)
    again = _control(control.purge_context_packs, scope_id=scope, older_than="90d", apply=True)
    assert again["status"] == "partial" and again["packs"]["rows"] == 0 and again["digest_mismatch"] == skipped
    assert "purge_id" not in again and _state(scope) == after
