"""回执重放（票 #176 场景 6）与同库回归（场景 8）。

重放：0.3 的命令同键重放返回原回执、不写第二条；同键不同请求 IDEMPOTENCY_CONFLICT；记录者失去权限后重放被拒。升级前提交的
0.2 命令（播种时留下请求体与回执，含 0.3 去掉的验收通过、退回）升级后同键重放返回原回执；代记的那一条在委托被 0.3 撤销以后
被拒（#174）。

同库回归：本分支上，一直留在 0.2 的对照 scope 照常接受 0.2 的写入（含 0.3 去掉的验收通过、退回）、照旧按 0.2 读、拒绝 0.3 的
请求。0.1 的写入已退役（#245）：控制面不再装 0.1 的 world profile；声明 0.1 的写入在 prepare 与 commit 上都是 409
PROTOCOL_NOT_SUPPORTED，信息指向 0.3。0.1 的读历史在同库回归里核：0.2 验收留下的 0.1 scope 读回与锁版副本逐字相同，0.1、0.3
的写入都被拒，upgrade-world 仍拒它，什么都不写。开跑前库里已有的 scope（同库回归时是 0.1、0.2 验收留下的）的行在跑完后逐个
对得上。新建库上开跑前没有这些 scope，同库回归的几条为空真，报告的「未验证」里写明。
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json

from acceptance.protocol_a1_independent.control_adapter import ControlAdapter
from acceptance.world_common.fixture import revoke_assignment, uid

from .fixture import CLI, CONTRACTS, V01, V02, V03, control_rows, owner
from .regress import read_scopes
from .rehearsal import footprint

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


def answers(w, flow, actor, body):
    """prepare 与 commit 两个入口各打一次：(HTTP 状态, 错误码, 信息, scope 的库快照是否不变)。"""
    before, found = w.h.snapshot(flow.f), set()
    for path in ('/v1/actions/prepare', '/v1/actions'):
        response = flow.clients[actor].request('POST', path, body, expected={400, 401, 403, 404, 409, 422})
        error = response.json().get('error', {})
        found.add((response.status_code, error.get('code'), error.get('message'), w.h.snapshot(flow.f) == before))
    return found


def retired(found):
    """全部是同一个答复：409 PROTOCOL_NOT_SUPPORTED，信息说 0.1 不再接受、改用 0.3，什么都没写。"""
    return len(found) == 1 and all(status == 409 and code == 'PROTOCOL_NOT_SUPPORTED' and V01 in message and V03 in message
                                   and unchanged for status, code, message, unchanged in found)


def regression(book, w):
    check = book.check
    cflow, made = w.cflow, w.control_made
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

    adapter = ControlAdapter(w.h, w.source, CLI)
    rows, unchanged = footprint(w, w.control), w.h.snapshot(w.control)
    install = adapter.cli('world-v01-profile-after-retirement', [
        'install-profile', '--scope-id', w.control['scope_id'], '--reason', 'Synthetic world 0.1 install after its retirement',
        '--profile-json', str(CONTRACTS / 'world-profile-0.1.json'), '--contract-file', str(CONTRACTS / 'tkos-world-0.1.md'),
        '--world-registry-file', str(CONTRACTS / 'world-registry-0.1.json')],
        expected_exit=2, expected_error_code='PROTOCOL_NOT_SUPPORTED')
    book.metadata['refusal_of_the_0_1_profile'] = install['response']['error']
    check('installing_the_world_0_1_profile_is_refused_pointing_to_0_3_and_writes_nothing',
          'tkos.world/0.3' in install['response']['error']['message']
          and footprint(w, w.control) == rows and w.h.snapshot(w.control) == unchanged)

    # 声明 0.1 的写入只看声明的版本就拒：写到 0.2 的对照 scope 还是升级过的演练 scope、目标在不在，答复都一样。
    rehearsed, missing = w.rehearsal.made, uid()
    declared = [
        (cflow, cflow.command('world_create_object', cflow.create_params('Company', 'company', {'title': '0.1 请求'}),
                              contract=V01)),
        (cflow, cflow.targeted('world_revise_object', made['company'], {'payload': {'title': '0.1 请求'}}, contract=V01)),
        (w.flow, w.flow.targeted('world_revise_object', rehearsed['company'], {'payload': {'title': '0.1 请求'}},
                                 contract=V01)),
        (w.flow, w.flow.targeted('world_revise_object', missing, {'payload': {'title': '0.1 请求'}}, contract=V01,
                                 target={'object_id': missing, 'revision_id': uid(), 'expected_version': 1})),
    ]
    fresh = set().union(*(answers(w, flow, 'ceo', body) for flow, body in declared))
    book.metadata['refusals_of_0_1_writes'] = sorted(list(row) for row in fresh)
    check('a_write_declaring_0_1_gets_409_at_prepare_and_commit_pointing_to_0_3_and_writes_nothing',
          retired(fresh))
    before = w.h.snapshot(w.control)
    statuses = [cflow.clients['ceo'].request('POST', path, declared[0][1], headers=headers,
                                             expected={401, 403, 409}).status_code
                for headers in ({'Authorization': ''}, {'Authorization': 'Bearer not-a-credential'})
                for path in ('/v1/actions/prepare', '/v1/actions')]
    check('a_0_1_write_without_a_valid_credential_is_still_401', statuses == [401] * 4 and w.h.snapshot(w.control) == before)

    # 同库回归：0.2 验收留下的 0.1 scope（身份在 --regress-identities 里，读者是它的 CEO）。新建库上没有它，下面三条是空真。
    captured, identities = (json.loads(path.read_text()) for path in w.regress) if w.regress is not None else ({}, {})
    history = []
    if w.regress is not None:
        scope_id = identities['foreign_scope_id']
        scope, = control_rows(w.h.env, scope_id, 'SELECT tenant_id, company_id::text AS company_id FROM gov_scopes '
                                                 'WHERE scope_id=%s', (scope_id,))
        f01 = {'scope_id': scope_id, 'tenant_id': scope['tenant_id'], 'company_id': scope['company_id'],
               'domains': identities['foreign_domains'], 'actors': {'ceo': identities['actors']['foreign_ceo']}}
        history.append((f01, w.connect_scope(f01, V01, 'ceo')))
    left, created, upgrades = set(), set(), []
    for f01, lflow in history:
        company = control_rows(w.h.env, f01['scope_id'], "SELECT object_id::text AS object_id FROM gov_objects "
                               "WHERE scope_id=%s AND object_type='Company' ORDER BY object_id LIMIT 1", (f01['scope_id'],))[0]
        create = lflow.create_params('Company', 'company', {'title': '0.1 之后的请求'})
        left |= answers(w, lflow, 'ceo', lflow.command('world_create_object', create, contract=V01))
        for contract in (V01, V03):
            left |= answers(w, lflow, 'ceo', lflow.targeted('world_revise_object', company['object_id'], {
                'payload': {'title': '0.1 之后的请求'}}, contract=contract))
        created |= answers(w, lflow, 'ceo', lflow.command('world_create_object', create, contract=V03))
        rows, unchanged = footprint(w, f01), w.h.snapshot(f01)
        refused = adapter.cli('upgrade-world-0-1-scope', ['upgrade-world', '--scope', f01['scope_id'], '--to', V03],
                              expected_exit=2, expected_error_code='PROTOCOL_NOT_SUPPORTED')
        upgrades.append((refused['response']['error'], footprint(w, f01) == rows and w.h.snapshot(f01) == unchanged))
    book.metadata['refusals_in_the_0_1_scope_left_by_earlier_runs'] = {
        'writes': sorted(list(row) for row in left | created), 'upgrade_world': [error for error, _ in upgrades]}
    check('a_0_1_scope_left_by_earlier_runs_refuses_0_1_and_0_3_writes_and_writes_nothing',
          (not history or (left == fresh and retired(left)))
          and all(status == 409 and code == 'PROTOCOL_NOT_SUPPORTED' and unchanged
                  for status, code, _, unchanged in created))
    check('upgrade_world_still_refuses_a_0_1_scope_left_by_earlier_runs_and_writes_nothing',
          all(unchanged for _, unchanged in upgrades))

    again = read_scopes(w.h, w.url, identities) if w.regress is not None else {}
    differing = {scope_id: [oid for oid, before in row['objects'].items()
                            if again.get(scope_id, {}).get('objects', {}).get(oid) != before]
                 for scope_id, row in captured.items()}
    bound = {f01['scope_id']: [row['contract_version'] for row in w.h.sql(
        f01, 'SELECT DISTINCT contract_version FROM gov_object_protocol_bindings WHERE scope_id=%s', (f01['scope_id'],))]
        for f01, _ in history}
    check('a_0_1_scope_left_by_earlier_runs_reads_back_as_the_locked_copy_read_it',
          all(bound[f01['scope_id']] == [V01] and captured[f01['scope_id']]['objects'] and not differing[f01['scope_id']]
              for f01, _ in history))

    found = fingerprint(w.h.env)
    kept = {scope: found.get(scope) for scope in w.pre_existing}
    differences = [oid for oids in differing.values() for oid in oids]
    book.metadata['same_database'] = {
        'pre_existing_scopes': len(w.pre_existing),
        'pre_existing_events': sum(row['events'] for row in w.pre_existing.values()),
        'captured_reads': sum(len(row['objects']) for row in captured.values()), 'read_differences': differences[:20],
        'scopes_0_1': len(history), 'captured_reads_0_1': sum(len(captured[f01['scope_id']]['objects']) for f01, _ in history),
        'fingerprint_sha256': hashlib.sha256(repr(sorted(w.pre_existing.items())).encode()).hexdigest()}
    check('rows_left_by_earlier_runs_are_unchanged', kept == w.pre_existing and not differences)
