"""回执重放（票 #176 场景 6）与同库回归（场景 8）。

重放：0.3 的命令同键重放返回原回执、不写第二条；同键不同请求 IDEMPOTENCY_CONFLICT；记录者失去权限后重放被拒。升级前提交的
0.2 命令（播种时留下请求体与回执，含 0.3 去掉的验收通过、退回）升级后同键重放返回原回执；代记的那一条在委托被 0.3 撤销以后
被拒（#174）。

同库回归：本分支上，一直留在 0.2 的对照 scope 照常接受 0.2 的写入（含 0.3 去掉的验收通过、退回）、照旧按 0.2 读、拒绝 0.3 的
请求；0.1 的 scope 同样。开跑前库里已有的 scope（同库回归时是 0.1、0.2 验收留下的）的行在跑完后逐个对得上（新建库上为空真，
报告的「未验证」里写明）。
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json

from acceptance.world_common.fixture import revoke_assignment

from .fixture import V01, V02, V03, owner
from .regress import read_scopes

FINGERPRINT = """
SELECT s.scope_id::text AS scope_id,
       (SELECT count(*) FROM gov_world_events e WHERE e.scope_id=s.scope_id) AS events,
       (SELECT md5(string_agg(e.event_id::text || ':' || e.contract_version || ':' || e.kind, ',' ORDER BY e.event_id))
          FROM gov_world_events e WHERE e.scope_id=s.scope_id) AS event_rows,
       (SELECT md5(string_agg(o.object_id::text || ':' || coalesce(o.latest_revision_id::text, '') || ':'
                              || o.lifecycle_status, ',' ORDER BY o.object_id))
          FROM gov_objects o WHERE o.scope_id=s.scope_id) AS object_rows,
       (SELECT md5(string_agg(r.revision_id::text, ',' ORDER BY r.revision_id))
          FROM gov_object_revisions r WHERE r.scope_id=s.scope_id) AS revision_rows,
       (SELECT md5(string_agg(a.receipt_id::text, ',' ORDER BY a.receipt_id))
          FROM gov_action_receipts a WHERE a.scope_id=s.scope_id) AS receipt_rows,
       (SELECT md5(string_agg(b.binding_id::text || ':' || b.contract_version, ',' ORDER BY b.binding_id))
          FROM gov_object_protocol_bindings b WHERE b.scope_id=s.scope_id) AS binding_rows
  FROM gov_scopes s ORDER BY s.scope_id"""


def fingerprint(env):
    """库里每个 scope 的 world 行指纹（owner 只读，跨 scope）：事件、对象、修订、回执与绑定。"""
    with owner(env) as conn:
        return {row['scope_id']: {key: value for key, value in row.items() if key != 'scope_id'}
                for row in conn.execute(FINGERPRINT).fetchall()}


def replay(book, w):
    check = book.check
    r, flow = w.rehearsal, w.flow
    made = r.made
    body = flow.prepare('eo-dri', flow.targeted('world_reconfirm_mission', made['M_est'], {'content': {'text': '合成：新基线'}}))
    first = flow.commit('eo-dri', body)
    count = len(flow.events(flow.reader, made['M_est'])['events'])
    again = flow.commit('eo-dri', deepcopy(body))
    check('a_0_3_command_replayed_with_its_key_returns_the_original_receipt',
          again['receipt_id'] == first['receipt_id'] and again['result'] == first['result']
          and len(flow.events(flow.reader, made['M_est'])['events']) == count)
    other = deepcopy(body)
    other['params']['content'] = {'text': '合成：同一个键，换了内容'}
    flow.deny('eo-dri', other, codes={'IDEMPOTENCY_CONFLICT'}, prepare=False)
    check('the_same_key_with_another_request_is_refused')

    # 在单元 eo 与运营单元各持 IC 的人：他是一个 Task 的 Task DRI，确认 Task 计划之后撤掉他在 eo 的指派（仍在 scope 里），重放被拒。
    mission = w.builder.mission('合成 Mission（重放）', commit=True, confirm=True)
    task = w.builder.task('合成 Task（重放）', mission, assign='eo-leaver')
    body = flow.prepare('eo-leaver', flow.targeted('world_confirm_task_plan', task, {}))
    flow.commit('eo-leaver', body)
    revoke_assignment(w.h.env, w.f, w.f['actors']['eo-leaver']['assignments']['eo:IC'])
    flow.deny('eo-leaver', deepcopy(body), codes={'FORBIDDEN'}, prepare=False)
    check('a_replay_after_the_recorder_lost_its_assignment_is_refused',
          r.view(task)['records']['lifecycle']['status'] == 'assigned')

    # 升级前提交的 0.2 命令（#174，契约 0.3 第 1.5 节）：同一个幂等键、同一个请求，升级后照样返回原来的 0.2 回执、不写第二条；
    # 验收通过、退回已不在 0.3 的激活策略里，重放按回执里的契约版本判权。
    def resent(key):
        sent = r.commands[key]
        before = counts()
        again = flow.clients[sent['actor']].json('POST', '/v1/actions', deepcopy(sent['body']), expected={200, 201})
        return again == sent['receipt'] and sent['receipt']['result']['contract_version'] == V02 and counts() == before

    def counts():
        return flow.rows('SELECT (SELECT count(*) FROM gov_world_events WHERE scope_id=%s) AS events, '
                         '(SELECT count(*) FROM gov_action_receipts WHERE scope_id=%s) AS receipts',
                         (w.f['scope_id'],) * 2)[0]

    check('a_0_2_command_sent_before_the_upgrade_replays_with_its_original_receipt', resent('M_prog.start'))
    check('a_0_2_acceptance_sent_before_the_upgrade_replays_with_its_original_receipt',
          all([resent(f'{key}.accept') for key in ('M_closed', 'T_closed', 'A_closed')]))
    check('a_0_2_rejection_sent_before_the_upgrade_replays_with_its_original_receipt',
          all([resent(f'{key}.reject') for key in ('M_adj', 'T_adj', 'A_adj')]))
    # 天枢按 Mission DRI 的委托代记的取消：委托还在时照样重放；Mission DRI 用 0.3 撤销这条委托以后，重放被拒。
    kept = resent('T_delegated.cancel')
    flow.act('eo-owner', 'world_revoke_delegation', {'delegation_event_id': r.at['grant.lifecycle_owner']})
    flow.deny('tianshu', deepcopy(r.commands['T_delegated.cancel']['body']), codes={'FORBIDDEN'}, prepare=False,
              says='no longer in force')
    check('a_0_2_command_recorded_on_behalf_replays_until_its_delegation_is_revoked_after_the_upgrade',
          kept and r.commands['T_delegated.cancel']['receipt']['result']['on_behalf_of']['delegation_event_id']
          == r.at['grant.lifecycle_owner'])


def regression(book, w):
    check = book.check
    cflow, lflow, made = w.cflow, w.lflow, w.control_made
    accepted = cflow.commit('eo-owner', cflow.prepare('eo-owner', cflow.targeted('world_accept', made['T_accept'], {})))
    rejected = cflow.commit('eo-owner', cflow.prepare('eo-owner', cflow.targeted('world_reject', made['T_reject'], {})))
    lives = {key: cflow.read('ceo', made[key])['records']['lifecycle'] for key in ('T_accept', 'T_reject')}
    check('the_un_upgraded_0_2_scope_still_accepts_0_2_writes_including_accept_and_reject',
          lives['T_accept'] == {'status': 'closed', 'display_name': '已关闭', 'event_id': accepted['result']['event_id']}
          and lives['T_reject'] == {'status': 'adjusting', 'display_name': '调整中', 'event_id': rejected['result']['event_id']}
          and accepted['result']['contract_version'] == V02)
    view = cflow.read('ceo', made['T_accept'])
    bindings = w.h.sql(w.control, 'SELECT DISTINCT contract_version FROM gov_object_protocol_bindings WHERE scope_id=%s',
                       (w.control['scope_id'],))
    check('the_un_upgraded_0_2_scope_reads_as_world_0_2',
          (view['protocol']['interpretation_status'], view['protocol']['contract_version']) == ('world_v0_2', V02)
          and 'upgraded_from' not in view['records']['lifecycle']
          and [row['contract_version'] for row in bindings] == [V02])
    codes = {'PROTOCOL_NOT_SUPPORTED', 'PROTOCOL_BINDING_CONFLICT'}
    observed = {}
    for label, body in (('create', cflow.command('world_create_object', cflow.create_params(
            'LongTermGoal', 'company', {'title': '0.3 请求', 'scope': 'company', 'horizon': '2031',
                                        'parent_ref': f"{made['company']}@1"}), contract=V03)),
                        ('targeted', cflow.targeted('world_reconfirm_period_goal', made['goal'], {}, contract=V03))):
        response = cflow.clients['ceo'].json('POST', '/v1/actions/prepare', body, expected={400, 403, 404, 409, 422})
        observed[label] = response['error']['code']
        cflow.deny('ceo', body, codes=codes)
    book.metadata['refusals_of_0_3_requests_to_the_0_2_scope'] = observed
    check('the_un_upgraded_0_2_scope_refuses_0_3_requests')

    company = w.legacy_made['object_id']
    revised = lflow.commit('ceo', lflow.prepare('ceo', lflow.targeted('world_revise_object', company, {
        'payload': {'title': '0.1 合成公司（改）'}})))
    legacy = lflow.read('ceo', company)
    events = w.h.sql(w.legacy, 'SELECT DISTINCT contract_version FROM gov_world_events WHERE scope_id=%s',
                     (w.legacy['scope_id'],))
    check('the_0_1_scope_still_reads_and_writes_as_0_1',
          'business' not in legacy and legacy['protocol']['interpretation_status'] == 'world_v0_1'
          and legacy['title'] == '0.1 合成公司（改）' and legacy['version'] == 2
          and 'contract_version' not in revised['result'] and [row['contract_version'] for row in events] == [V01])
    body = lflow.command('world_create_object', lflow.create_params('Company', 'company', {'title': '0.3 请求'}), contract=V03)
    lflow.deny('ceo', body, codes=codes)
    check('a_0_3_request_to_the_0_1_scope_is_refused')

    found = fingerprint(w.h.env)
    kept = {scope: found.get(scope) for scope in w.pre_existing}
    compared, differences = 0, []
    if w.regress is not None:  # 同库回归：锁版副本升级前读回的，用这份源码再读一遍逐个比（取对象与取事件，状态码与响应体）
        captured, identities = (json.loads(path.read_text()) for path in w.regress)
        again = read_scopes(w.h, w.url, identities)
        for scope_id, row in captured.items():
            for oid, before in row['objects'].items():
                compared += 1
                if again.get(scope_id, {}).get('objects', {}).get(oid) != before:
                    differences.append(oid)
    book.metadata['same_database'] = {
        'pre_existing_scopes': len(w.pre_existing),
        'pre_existing_events': sum(row['events'] for row in w.pre_existing.values()),
        'captured_reads': compared, 'read_differences': differences[:20],
        'fingerprint_sha256': hashlib.sha256(repr(sorted(w.pre_existing.items())).encode()).hexdigest()}
    check('rows_left_by_earlier_runs_are_unchanged', kept == w.pre_existing and not differences)
