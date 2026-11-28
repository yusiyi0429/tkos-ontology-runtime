"""#175：0.3 的 Agent 面经真 API 在隔离栈上测（契约 0.3 第 1.6、9.3 节）。

一个随机 tenant 的 0.2 scope 照 tests/test_world_v03_lifecycle_db.py 经 HTTP 播种，再照原地升级整个切到 0.3
（tests/world_v03_fixture.py）。API 在本进程的一个线程里由 uvicorn 起在随机端口上，命令行与 MCP 子进程都只经 HTTP
打它，地址与凭证从环境变量取：

- auto 的探测（tkos_world_cli.cli.scope_contract）在升级前认出 0.2、升级后认出 0.3，看的是真实的绑定行；
- MCP 设 auto、拿 Agent 凭证启动：工具清单是 0.3 的五读八写；取对象读到升级前的状态（upgraded_from 为调整中）；
  记外部事件、交付自己负责的 Activity 都声明 0.3，交付后 Activity 即关闭、upgraded_from 去掉；
- 命令行设 auto 记外部事件声明 0.3；写死 0.2 的写入被服务端按版本拒绝（PROTOCOL_WRITE_DISABLED），什么都没写进去。

装策略、签凭证、追加绑定走控制面（迁移所有者），标 owner。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import anyio
import pytest

from memory_service_runtime.governed import db
from tests.test_world_v03_lifecycle_db import SPEC, World, _install, _seed, provision
from tests.world_v03_fixture import DOCS, V02, V03, upgrade
from tkos_world_cli.cli import main, scope_contract

pytestmark = [pytest.mark.db, pytest.mark.owner]
ROOT = Path(__file__).resolve().parents[1]
AUTO = "auto"


def _moment(**delta) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat(timespec="seconds")


def _serve(app) -> tuple:
    """在线程里起 uvicorn（随机端口），等它开始监听；返回 server、线程与地址。"""
    import uvicorn
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "uvicorn did not start"
        time.sleep(0.05)
    return server, thread, f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from memory_service_app.main import app
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-03-agent-face")
    spec = {**SPEC, "tenant_id": f"runtime-acceptance-world-03-face-{uuid4().hex[:12]}"}
    (tmp / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    patch.setattr(provision, "DOCS", DOCS)
    patch.setattr(sys, "argv", ["provision.py", str(tmp / "spec.json"), str(tmp / "out")])
    server = thread = None
    try:
        provision.main()
        ids, tokens = _install(tmp / "out", tmp)
        w = World(ids, tokens)
        made, _ = _seed(w)
        before = scope_contract(w.clients["agent"])[0]
        upgrade(ids, tmp)
        after = scope_contract(w.clients["agent"])[0]
        server, thread, url = _serve(app)
        yield SimpleNamespace(tokens=tokens, made=made, w=w, url=url, before=before, after=after)
    finally:
        if server is not None:  # 先收掉 API，再关连接池
            server.should_exit = True
            thread.join(30)
        db._close_pool()
        patch.undo()


def _events(world, oid: str) -> list[dict]:
    response = world.w.clients["ceo"].get(f"/v1/world/objects/{oid}/events")
    assert response.status_code == 200, response.text
    return response.json()["events"]


def test_auto_tells_0_2_before_the_upgrade_and_0_3_after_it(world):
    assert (world.before, world.after) == (V02, V03)


def test_the_mcp_with_auto_reads_and_writes_the_upgraded_scope_under_0_3(world, tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from tkos_world_mcp import tools_v03

    activity = world.made["A_adj"]  # 升级前被退回在改（调整中），责任人是 Agent；升级后按对照表是进行中
    params = StdioServerParameters(command=sys.executable, args=["-m", "tkos_world_mcp.cli"], cwd=str(ROOT), env={
        "PYTHONPATH": str(ROOT / "src"), "TKOS_WORLD_API_URL": world.url, "TKOS_WORLD_AGENT_TOKEN": world.tokens["agent"],
        "TKOS_WORLD_MCP_LOG_DIR": str(tmp_path), "TKOS_WORLD_CONTRACT_VERSION": AUTO})

    async def session_run():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            names = sorted(tool.name for tool in (await session.list_tools()).tools)

            async def call(name, arguments):
                result = await session.call_tool(name, arguments)
                assert not result.is_error, (name, result.content[0].text)
                return json.loads(result.content[0].text)

            first = await call("world_get_object", {"object_id": activity})
            ref = f"{activity}@{first['business']['version']}"
            declared = {"scene": ref, "trigger": "#175 MCP 0.3（合成）", "human_acceptance": {"required": False}}
            recorded = await call("world_record_event", {
                "category": "other", "subject_refs": [ref], "occurred_at": _moment(minutes=-1),
                "content": {"text": "合成：经 MCP（auto）记的事实"}, "declaration": declared})
            business = (await call("world_get_object", {"object_id": activity}))["business"]
            delivered = await call("world_deliver", {
                "target": {"object_id": activity, "revision_id": business["revision_id"],
                           "expected_version": business["object_version"]},
                "content": {"text": "合成：经 MCP 交付"}, "declaration": declared})
            last = await call("world_get_object", {"object_id": activity})
            return names, first, recorded, delivered, last

    names, first, recorded, delivered, last = anyio.run(session_run)
    assert names == sorted(tools_v03.TOOLS)
    assert first["protocol"]["contract_version"] == V03
    lifecycle = first["records"]["lifecycle"]
    assert (lifecycle["status"], lifecycle["upgraded_from"]["contract_version"], lifecycle["upgraded_from"]["status"]) == (
        "in_progress", V02, "adjusting")
    assert recorded["status"] == "committed" and recorded["result"]["contract_version"] == V03
    assert delivered["status"] == "committed" and delivered["result"]["contract_version"] == V03
    # 交付即关闭（契约 0.3 第 10.6 节），不再停在待验收；推出新状态之后 upgraded_from 去掉。
    assert last["records"]["lifecycle"] == {"status": "closed", "display_name": "已关闭",
                                            "event_id": delivered["result"]["event_id"], "upgraded_from": None}
    event = next(item for item in _events(world, activity) if item["event_id"] == delivered["result"]["event_id"])
    assert (event["kind"], event["principal"]["principal_id"]) == (
        "deliver", world.w.ids["principals"]["agent"]["principal_id"])
    # 运行日志按 UTC 日分文件，跨零点会拆成两个，按文件名顺序拼起来读
    text = "".join(path.read_text() for path in sorted(tmp_path.iterdir()))
    assert [json.loads(line)["tool"] for line in text.splitlines()] == [
        "world_get_object", "world_record_event", "world_get_object", "world_deliver", "world_get_object"]
    assert world.tokens["agent"] not in text


def test_the_cli_with_auto_declares_0_3_and_a_write_pinned_to_0_2_is_refused(world, monkeypatch, capsys):
    task = world.made["T_prog"]
    ref = world.w.ref(task)
    params = {"category": "meeting", "subject_refs": [ref], "occurred_at": _moment(minutes=-2),
              "content": {"text": "合成：经命令行（auto）记的周会"},
              "declaration": {"scene": ref, "trigger": "#175 CLI 0.3（合成）", "human_acceptance": {"required": False}}}
    monkeypatch.setenv("TKOS_WORLD_API_URL", world.url)
    monkeypatch.setenv("TKOS_WORLD_TOKEN", world.tokens["agent"])
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", AUTO)
    assert main(["get", task]) == 0
    assert json.loads(capsys.readouterr().out)["protocol"]["contract_version"] == V03
    argv = ["act", "world_record_event", "--reason", "#175 合成"]
    assert main(argv + ["--params", json.dumps(params, ensure_ascii=False)]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "committed" and receipt["result"]["contract_version"] == V03
    recorded = len(_events(world, task))
    # 切换后还写死 0.2 的客户端：0.2 的写开关已关，记外部事件在 prepare 就被拒（契约 0.3 第 1.2 节），什么都没写进去。
    monkeypatch.setenv("TKOS_WORLD_CONTRACT_VERSION", V02)
    stale = {**params, "content": {"text": "合成：还按 0.2 写"}}
    assert main(argv + ["--params", json.dumps(stale, ensure_ascii=False)]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "PROTOCOL_WRITE_DISABLED"
    assert len(_events(world, task)) == recorded
