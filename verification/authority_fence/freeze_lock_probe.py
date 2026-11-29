"""在真库上核模型的 FreezeWaitsForFence：控制面改登记、改策略的 INSERT 会不会等在途的栅栏持有者提交。

模型把它当一道防线：登记表 gov_protocol_support_registry、策略表 gov_protocol_policies 的 scope_id
有外键指向 gov_scopes，INSERT 时外键检查对那一行取 FOR KEY SHARE；db.authenticate 的栅栏是
SELECT ... FOR UPDATE，两者冲突。代码里没有一处写明这件事，所以拿真库测：

- code：栅栏照代码用 FOR UPDATE。期望三个命令都被在途动作挡住，动作先提交，之后的新动作被拒。
- nokey：栅栏换成 FOR NO KEY UPDATE（与 FOR KEY SHARE 不冲突）。期望命令不等，动作在它之后提交，
  也就是模型的 mutations/FreezeWaitsForFence.cfg 那条反例。这一组证明探针分得出两种情况。

每一组都走真代码：动作是 legacy create_object，经 db.transaction(token) -> service.execute_action，
在 execute_action 返回之后、提交之前停 HOLD 秒（协议门与 recheck_final_barrier 都已过）；控制面命令
在另一线程用 control._connect() 的 owner 连接跑 freeze_writes / set_registry / install_policy 并提交。
每组新建一个 runtime-acceptance- 前缀的 scope，不碰别的数据。

只接受 acceptance/isolated_db/database.py 建出来的隔离验收库（create 再 upgrade 到当前源码）：

    .venv/bin/python -m acceptance.isolated_db.database create --env-file .runtime-acceptance/env.json \\
        --private <新目录>/private --output <新目录>/out
    .venv/bin/python -m acceptance.isolated_db.database upgrade --env-file <新目录>/private/env.json \\
        --output <新目录>/up
    .venv/bin/python verification/authority_fence/freeze_lock_probe.py <新目录>/private/env.json

六组都符合期望时退出码 0，最后一行「全部符合预期」。不打印凭据与 DSN。约 20 秒。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

if len(sys.argv) != 2:
    sys.exit(__doc__)
with open(sys.argv[1], encoding="utf-8") as env_file:
    ENV = json.load(env_file)
if not str(conninfo_to_dict(ENV["MIGRATION_DATABASE_URL"]).get("dbname", "")).startswith("world_a1_method_"):
    sys.exit("只在 acceptance/isolated_db/database.py 建的隔离验收库上跑")
os.environ["DATABASE_URL"] = ENV["APP_DATABASE_URL"]
os.environ["MIGRATION_DATABASE_URL"] = ENV["MIGRATION_DATABASE_URL"]
os.environ["GOVERNED_POOL_MAX_SIZE"] = "0"

from memory_service_runtime.governed import (
    bootstrap,
    control,
    db,
    profile,
    service,
)
from memory_service_runtime.governed.errors import GovernedError
from memory_service_runtime.governed.models import ActionRequest

HOLD = 2.0
COMMANDS = ("freeze_writes", "set_registry", "install_policy")
real_fence, real_usage = db.acquire_fence, db._record_credential_usage


def control_command(conn, name: str, scope_id: str) -> None:
    common = {"scope_id": scope_id, "reason": "freeze lock probe", "actor": "freeze-lock-probe"}
    if name == "freeze_writes":
        control.freeze_writes(conn, SimpleNamespace(protocol_id=profile.LEGACY_PROTOCOL_ID,
                                                    contract_version=None, **common))
        return
    if name == "set_registry":
        content = {**profile.LEGACY_REGISTRY_CONTENT, "can_create": False, "can_write": False,
                   "notes": "freeze lock probe"}
    else:
        content = {**profile.LEGACY_SCOPE_POLICY_CONTENT, "allow_legacy_create": False}
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump(content, fh)
    try:
        if name == "set_registry":
            control.set_registry(conn, SimpleNamespace(protocol_id=profile.LEGACY_PROTOCOL_ID,
                                                       contract_version=profile.LEGACY_CONTRACT_VERSION,
                                                       content_json=fh.name, **common))
        else:
            control.install_policy(conn, SimpleNamespace(domain_id=None, content_json=fh.name, **common))
    finally:
        os.unlink(fh.name)


def probe(mode: str, name: str) -> dict:
    db.acquire_fence = real_fence if mode == "code" else (
        lambda conn, query, params: real_fence(conn, query.replace("FOR UPDATE", "FOR NO KEY UPDATE"), params))
    t0, out = time.monotonic(), {}
    clock = lambda: time.monotonic() - t0
    # db._governed 在事务提交之后的 finally 里调它：这里记的才是动作刚提交完的时刻。
    db._record_credential_usage = lambda conn, tok: (out.setdefault("action_committed", clock()),
                                                     real_usage(conn, tok))[1]
    label = uuid4().hex[:12]
    with psycopg.connect(ENV["MIGRATION_DATABASE_URL"], row_factory=dict_row) as owner:
        seeded = bootstrap.seed_scope(owner, f"runtime-acceptance-freeze-lock-{label}",
                                      f"runtime-acceptance-freeze-lock-co-{label}")
    token = seeded["actors"]["domain_dri"]["token"]

    def request(key: str) -> ActionRequest:
        return ActionRequest.model_validate({
            "action_type": "create_object", "target": None, "expected_versions": [],
            "idempotency_key": f"freeze-lock-{key}-{label}", "reason": "停写与在途写入谁先提交",
            "params": {"object_type": "CompanyOutcome", "domain_id": seeded["domain_id"],
                       "payload": {"title": "停写探针"}}})

    passed, go = threading.Event(), threading.Event()

    def action() -> None:
        with db.transaction(token) as (conn, ctx):
            service.execute_action(conn, ctx, request("inflight"))
            out["action_pid"] = conn.info.backend_pid
            passed.set()
            go.wait(30)

    def command() -> None:
        conn = control._connect()
        out["control_pid"] = conn.info.backend_pid
        try:
            control_command(conn, name, seeded["scope_id"])
            conn.commit()
            out["control_committed"] = clock()
        finally:
            conn.close()

    a = threading.Thread(target=action)
    a.start()
    if not passed.wait(30):
        raise SystemExit("动作 30 秒内没过协议门")
    b = threading.Thread(target=command)
    b.start()
    time.sleep(HOLD)
    with psycopg.connect(ENV["MIGRATION_DATABASE_URL"], row_factory=dict_row) as watch:
        row = watch.execute("SELECT wait_event_type, wait_event, pg_blocking_pids(pid) AS blockers,"
                            " left(query, 60) AS q FROM pg_stat_activity WHERE pid=%s",
                            (out["control_pid"],)).fetchone()
    out["blocked"] = bool(row and out["action_pid"] in row["blockers"])
    out["waiting_on"] = f"{row['wait_event_type']}/{row['wait_event']} {row['q'].split('(')[0].strip()}" if out["blocked"] else "-"
    go.set()
    a.join(30)
    b.join(30)
    try:
        with db.transaction(token) as (conn, ctx):
            service.execute_action(conn, ctx, request("after"))
        out["next_action"] = "committed"
    except GovernedError as exc:
        out["next_action"] = exc.code
    out["action_first"] = out["action_committed"] < out["control_committed"]
    return out


failed = 0
for mode in ("code", "nokey"):
    for name in COMMANDS:
        got = probe(mode, name)
        want_first = mode == "code"
        ok = got["blocked"] == want_first and got["action_first"] == want_first \
            and got["next_action"] == "PROTOCOL_WRITE_DISABLED"
        failed += not ok
        order = "在途动作先提交" if got["action_first"] else "控制面先提交，在途动作后提交"
        print(f"{'OK  ' if ok else 'FAIL'} {mode:5} {name:15} 被在途动作挡住={got['blocked']!s:5} "
              f"{order:16} 之后的新动作={got['next_action']:24} 等在 {got['waiting_on']}")
db.acquire_fence, db._record_credential_usage = real_fence, real_usage
print("全部符合预期" if not failed else f"{failed} 组与预期不符")
sys.exit(1 if failed else 0)
