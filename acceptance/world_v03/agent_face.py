"""MCP 与命令行的 0.3 Agent 面（票 #176，#175 合入后补）：tkos-world-mcp 与 tkos-world 都经安装后的命令入口启动，源码与 API
进程同一份，以执行 Agent 的凭证打本次起的真 API，凭证只在子进程的环境变量里。

契约版本设 auto 的客户端跟着 scope：演练 scope 升级前（播种的最后一步）起一个 MCP，写入声明 0.2；升级后再起一个，工具清单是
0.3 的五读八写（与 0.2 同名同参，两版登记的 agent_face 逐字相等；另有契约之外的读 BEYOND：事件检索 #201、等我记的门
#204、连接状态 #277、记录准备/回执读取 #278、公司全局取材 #321、名册 #352），取对象读到升级前的状态，写入声明 0.3，交付即关闭。命令行设 auto 同样声明 0.3；写死 0.2 的命令行与 MCP 在升级后
写入被服务端按路径拒绝（外部事件 PROTOCOL_WRITE_DISABLED、开始 PROTOCOL_BINDING_CONFLICT），scope 的库快照不变。对象
都是演练播种的，不动别的场景用的对象。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

from .fixture import ROOT, V02, V03, utc
from .matrix import REGISTRY as R03, REGISTRY_02 as R02

AUTO = 'auto'
# 锁版契约之外的读（ADR-0012）：不在登记的 agent_face 里，只在 0.3 的面上。验收不导入被测实现，照写。
BEYOND = ['world_find_events', 'world_pending_gates', 'world_get_connection', 'world_prepare_record', 'world_get_action_receipt',
          'world_get_roster', 'world_get_company_context']


def tools(registry):
    """登记 agent_face 推出的 MCP 工具名：五读加 world_ 前缀，八写就是动作名。"""
    return sorted([f"world_{name}" for name in registry['agent_face']['reads']] + registry['agent_face']['writes'])


def mcp_session(w, actor, version, steps, label):
    """起一个 tkos-world-mcp 子进程（契约版本 version、actor 的凭证），跑 steps(call, names)，返回它的结果。"""
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    log_dir = w.h.output / f'world-mcp-v03-{label}'
    params = StdioServerParameters(command=str(Path(sys.executable).with_name('tkos-world-mcp')), cwd=str(ROOT), env={
        'PYTHONPATH': str(w.source), 'TKOS_WORLD_API_URL': w.url, 'TKOS_WORLD_AGENT_TOKEN': w.f['actors'][actor]['token'],
        'TKOS_WORLD_MCP_LOG_DIR': str(log_dir), 'TKOS_WORLD_CONTRACT_VERSION': version})

    async def run():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            names = sorted(tool.name for tool in (await session.list_tools()).tools)

            async def call(name, arguments):
                result = await session.call_tool(name, arguments)
                return {'is_error': result.is_error, 'body': json.loads(result.content[0].text)}

            return await steps(call, names)

    return anyio.run(run)


def cli(w, actor, version, *arguments):
    """经安装后的命令入口跑 tkos-world（凭证在环境变量里），返回 (退出码, 标准输出的 JSON)。"""
    env = {key: os.environ[key] for key in ('PATH', 'LANG', 'LC_ALL', 'HOME') if key in os.environ}
    env.update({'PYTHONPATH': str(w.source), 'TKOS_WORLD_API_URL': w.url, 'TKOS_WORLD_TOKEN': w.f['actors'][actor]['token'],
                'TKOS_WORLD_CONTRACT_VERSION': version})
    done = subprocess.run([str(Path(sys.executable).with_name('tkos-world')), *arguments], cwd=ROOT, env=env, text=True,
                          capture_output=True, timeout=60)
    return done.returncode, json.loads(done.stdout)


def record_event(call, oid, ref, text):
    declared = {'scene': ref, 'trigger': 'Agent 面（#176）', 'human_acceptance': {'required': False}}
    return call('world_record_event', {
        'category': 'other', 'subject_refs': [ref], 'occurred_at': utc(datetime.now(timezone.utc) - timedelta(minutes=1)),
        'content': {'text': text}, 'declaration': declared})


def before_upgrade(w):
    """播种的最后一步（升级之前）：契约版本 auto 的 MCP 认出 0.2，记一条外部事件声明 0.2。结果留给 agent_face 场景核对。"""
    task = w.rehearsal.made['T_prog']

    async def steps(call, names):
        view = (await call('world_get_object', {'object_id': task}))['body']
        ref = f"{task}@{view['business']['version']}"
        recorded = await record_event(call, task, ref, '合成：升级前经 MCP（auto）记的事实')
        return {'names': names, 'view': view, 'recorded': recorded}

    w.mcp_before = mcp_session(w, 'exec-agent', AUTO, steps, 'before-upgrade')


def agent_face(book, w):
    check = book.check
    r, flow = w.rehearsal, w.flow
    activity = r.made['A_adj']  # 升级前被退回在改（调整中），执行者是 exec-agent；升级后按对照表是进行中

    async def steps(call, names):
        first = (await call('world_get_object', {'object_id': activity}))['body']
        ref = f"{activity}@{first['business']['version']}"
        recorded = await record_event(call, activity, ref, '合成：升级后经 MCP（auto）记的事实')
        business = (await call('world_get_object', {'object_id': activity}))['body']['business']
        declared = {'scene': ref, 'trigger': 'Agent 面（#176）', 'human_acceptance': {'required': False}}
        delivered = await call('world_deliver', {
            'target': {'object_id': activity, 'revision_id': business['revision_id'],
                       'expected_version': business['object_version']},
            'content': {'text': '合成：经 MCP 交付'}, 'declaration': declared})
        last = (await call('world_get_object', {'object_id': activity}))['body']
        return {'names': names, 'first': first, 'recorded': recorded, 'delivered': delivered, 'last': last}

    after = mcp_session(w, 'exec-agent', AUTO, steps, 'after-upgrade')
    # 0.3 的面另有锁版契约之外的事件检索（#201，ADR-0012），登记的 agent_face 不变；0.2 的面没有它。
    check('the_mcp_tools_are_the_0_3_agent_face_of_the_registry',
          after['names'] == sorted(tools(R03) + BEYOND) and w.mcp_before['names'] == tools(R03)
          and R03['agent_face'] == R02['agent_face'])
    before = w.mcp_before['recorded']
    check('an_auto_client_declared_0_2_before_the_upgrade_and_0_3_after_it',
          not before['is_error'] and before['body']['result']['contract_version'] == V02
          and w.mcp_before['view']['protocol']['contract_version'] == V02
          and not after['recorded']['is_error'] and after['recorded']['body']['result']['contract_version'] == V03)
    lifecycle = after['first']['records']['lifecycle']
    check('the_mcp_reads_an_upgraded_object_with_its_pre_upgrade_state',
          after['first']['protocol']['contract_version'] == V03
          and (lifecycle['status'], lifecycle['event_id']) == ('in_progress', r.at['A_adj.reject'])
          and lifecycle['upgraded_from'] == {'contract_version': V02, 'status': 'adjusting', 'display_name': '调整中',
                                             'event_id': r.at['A_adj.reject']})
    delivered = after['delivered']['body']
    event = {item['event_id']: item for item in flow.events(flow.reader, activity)['events']}.get(
        delivered.get('result', {}).get('event_id'))
    check('the_mcp_writes_under_0_3_and_a_delivered_activity_closes',
          not after['delivered']['is_error'] and delivered['result']['contract_version'] == V03
          and after['last']['records']['lifecycle'] == {'status': 'closed', 'display_name': '已关闭',
                                                        'event_id': delivered['result']['event_id'], 'upgraded_from': None}
          and event is not None and (event['kind'], event['principal']['principal_id']) == (
              'deliver', r.pid['exec-agent']))

    task = r.made['T_prog']
    code, view = cli(w, 'exec-agent', AUTO, 'get', task)
    ref = f"{task}@{view['business']['version']}"
    params = {'category': 'meeting', 'subject_refs': [ref], 'occurred_at': utc(datetime.now(timezone.utc) - timedelta(minutes=2)),
              'content': {'text': '合成：经命令行（auto）记的周会'},
              'declaration': {'scene': ref, 'trigger': 'Agent 面（#176）', 'human_acceptance': {'required': False}}}
    acted, receipt = cli(w, 'exec-agent', AUTO, 'act', 'world_record_event', '--reason', '#176 合成',
                         '--params', json.dumps(params, ensure_ascii=False))
    check('the_cli_with_auto_reads_and_writes_under_0_3',
          (code, acted) == (0, 0) and view['protocol']['contract_version'] == V03
          and receipt['status'] == 'committed' and receipt['result']['contract_version'] == V03)

    snapshot = w.h.snapshot(w.f)
    stale = {**params, 'content': {'text': '合成：还按 0.2 写'}}
    refused, error = cli(w, 'exec-agent', V02, 'act', 'world_record_event', '--reason', '#176 合成',
                         '--params', json.dumps(stale, ensure_ascii=False))
    start = r.made['A_assigned']  # 已指派给 exec-agent、还没开始

    async def pinned(call, names):
        business = (await call('world_get_object', {'object_id': start}))['body']['business']
        ref = f"{start}@{business['version']}"
        return await call('world_start', {
            'target': {'object_id': start, 'revision_id': business['revision_id'],
                       'expected_version': business['object_version']},
            'declaration': {'scene': ref, 'trigger': 'Agent 面（#176）', 'human_acceptance': {'required': False}}})

    started = mcp_session(w, 'exec-agent', V02, pinned, 'pinned-0-2')
    check('a_client_pinned_to_0_2_is_refused_after_the_upgrade_and_writes_nothing',
          (refused, error['error']['code']) == (1, 'PROTOCOL_WRITE_DISABLED')
          and started['is_error'] and started['body']['error']['code'] == 'PROTOCOL_BINDING_CONFLICT'
          and w.h.snapshot(w.f) == snapshot)
