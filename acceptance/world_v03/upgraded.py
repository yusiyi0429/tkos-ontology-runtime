"""升级之后在演练 scope 上按 0.3 写（票 #176 场景 4 的后半与场景 7 的跨版本查询）：分界上的规则（契约 0.3 第 1.4 节）与
跨版本查询（#169：0.2 里只查 0.2 行的查询，0.3 两段都读）。

对象都是升级前按 0.2 播种、升级时整个 scope 切到 0.3 的那些（rehearsal.py），这里的写入一律声明 0.3。每条拒绝都在 prepare
与 commit 两个入口上核对 scope 的库快照不变。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .fixture import V02, V03, utc
from .rehearsal import EVIDENCE, content


def text_of(view, block):
    return next(item['text'] for item in view['business']['blocks'] if item['id'] == block)


def boundary(book, w):
    check = book.check
    r, flow = w.rehearsal, w.flow
    made, at, pid = r.made, r.at, r.pid
    now = datetime.now(timezone.utc)

    def life(key):
        return r.view(made[key])['records']['lifecycle']

    def deny(actor, kind, key, params, codes, says=None):
        flow.deny(actor, flow.targeted(kind, made[key], params), codes=codes, says=says)

    def on_behalf(person, tag):
        return {'principal_id': pid[person], 'external_record_id': f'synthetic:{tag}',
                'external_confirmed_at': utc(now - timedelta(minutes=1))}

    # ================================================================ 升级前记的门事件、生命周期事件不能撤回
    before = life('M_est')
    deny('eo-dri', 'world_confirm_mission', 'M_est', {'outcome': 'withdrawn', 'supersedes_event_id': at['M_est.confirm']},
         {'INVALID_STATE'})
    check('a_gate_event_recorded_before_the_upgrade_is_not_withdrawn', life('M_est') == before)
    before = life('T_cancelled')
    deny('eo-owner', 'world_cancel', 'T_cancelled',
         {'outcome': 'withdrawn', 'supersedes_event_id': at['T_cancelled.cancel']}, {'INVALID_STATE'})
    check('a_lifecycle_event_recorded_before_the_upgrade_is_not_withdrawn', life('T_cancelled') == before)

    # ================================================================ 0.2 开的一轮原样延续，0.3 的确认写回候选
    def written_back(key, actor, kind, block, text, params=None):
        old = r.view(made[key])
        result = r.act(actor, kind, made[key], params or {'outcome': 'accepted'})
        new = r.view(made[key])
        return (old['business']['round'] is not None and new['business']['round'] is None
                and result['version'] == old['business']['version'] + 1 == new['business']['version']
                and text_of(new, block) == text and new['records']['lifecycle'] == old['records']['lifecycle']
                and new['business']['formal']['effective_revision_id'] == new['business']['revision_id'])

    check('a_mission_round_opened_before_the_upgrade_is_written_back_by_the_0_3_confirmation',
          written_back('M_round', 'eo-dri', 'world_confirm_mission', 'mission_plan', '候选：换打法')
          and life('M_round')['status'] == 'established')
    check('a_mission_round_opened_while_delivered_continues_on_the_mapped_state_and_is_written_back',
          written_back('M_deliv_round', 'eo-dri', 'world_confirm_mission', 'mission_plan', '候选：换打法')
          and life('M_deliv_round')['status'] == 'in_progress'
          and life('M_deliv_round')['upgraded_from']['status'] == 'delivered')
    check('a_mission_round_opened_while_adjusting_continues_on_the_mapped_state_and_is_written_back',
          written_back('M_adj_round', 'eo-dri', 'world_confirm_mission', 'mission_plan', '候选：换打法')
          and life('M_adj_round')['status'] == 'in_progress'
          and life('M_adj_round')['upgraded_from']['status'] == 'adjusting')
    old = r.view(made['M_prog_round'])
    done = r.act('eo-owner', 'world_confirm_completion', made['M_prog_round'], {'content': EVIDENCE})
    new = r.view(made['M_prog_round'])
    check('a_mission_round_in_progress_is_voided_when_its_mission_dri_confirms_completion',
          old['business']['round'] is not None and new['business']['round'] is None
          and new['business']['version'] == old['business']['version']
          and text_of(new, 'mission_plan') == text_of(old, 'mission_plan') == 'Play：合成打法。'
          and new['records']['lifecycle'] == {'status': 'closed', 'display_name': '已关闭', 'event_id': done['event_id'],
                                              'upgraded_from': None})
    check('a_period_goal_round_opened_before_the_upgrade_is_written_back_by_the_0_3_confirmation',
          written_back('PG_round', 'ceo', 'world_confirm_period_goal', 'target', '候选：本期目标')
          and life('PG_round')['status'] == 'confirmed')
    assert r.view(made['S_main'])['business']['round']['opened_by_event_id'] == at['S_main.designate']
    agreed = r.act('eo-dri', 'world_agree_strategy', made['S_main'], {'content': {'text': '合成：同意'}})
    agreed_life = life('S_main')
    r.act('ceo', 'world_confirm_strategy', made['S_main'], {'outcome': 'accepted'})
    main = r.view(made['S_main'])
    check('a_strategy_round_designated_before_the_upgrade_completes_with_a_0_3_agreement',
          (agreed_life['status'], agreed_life['event_id']) == ('agreed', agreed['event_id'])
          and main['records']['lifecycle']['status'] == 'effective' and main['business']['round'] is None
          and main['business']['formal']['effective_revision_id'] == main['business']['revision_id'])
    r.act('eo-dri', 'world_agree_strategy', made['S_effective'])
    staged = r.view(made['S_effective'])
    check('a_strategy_round_opened_on_an_effective_strategy_is_written_back_after_the_upgrade',
          staged['business']['round']['stage'] == 'agreed' and staged['records']['lifecycle']['status'] == 'effective'
          and written_back('S_effective', 'ceo', 'world_confirm_strategy', 'strategy_core', '候选：调整战略选择'))

    # ================================================================ 形成期带候选的承诺：0.3 确认接受时写回，退回即作废
    def formed(key, actor, kind, block, text, status):
        old = r.view(made[key])
        result = r.act(actor, kind, made[key], {'outcome': 'accepted'})
        new = r.view(made[key])
        return (result['version'] == old['business']['version'] + 1 == new['business']['version']
                and text_of(new, block) == text
                and new['records']['lifecycle'] == {'status': status, 'display_name': new['records']['lifecycle']['display_name'],
                                                    'event_id': result['event_id'], 'upgraded_from': None}
                and new['business']['formal']['effective_revision_id'] == new['business']['revision_id'])

    check('a_mission_committed_with_a_candidate_before_the_upgrade_writes_it_back_on_the_0_3_acceptance',
          formed('M_cand', 'eo-dri', 'world_confirm_mission', 'mission_plan', '候选：换打法', 'established'))
    check('a_period_goal_committed_with_a_candidate_before_the_upgrade_writes_it_back_on_the_0_3_acceptance',
          formed('PG_cand', 'ceo', 'world_confirm_period_goal', 'target', '候选：本期目标', 'confirmed'))
    old = r.view(made['M_cand_wret'])
    returned = r.act('eo-dri', 'world_confirm_mission', made['M_cand_wret'],
                     {'outcome': 'returned', 'content': {'text': '合成：打法不成立'}})
    new = r.view(made['M_cand_wret'])
    check('a_carried_candidate_returned_after_the_upgrade_is_void',
          new['business']['version'] == old['business']['version'] and text_of(new, 'mission_plan') == 'Play：合成打法。'
          and (new['records']['lifecycle']['status'], new['records']['lifecycle']['event_id']) == ('draft', returned['event_id']))

    # ================================================================ Task 计划确认的分界
    deny('eo-ic', 'world_start', 'T_assigned', {}, {'INVALID_STATE'}, says='task_plan_confirmed')
    r.act('eo-ic', 'world_confirm_task_plan', made['T_assigned'], {'content': {'text': '合成：计划已核对'}})
    started = r.act('eo-ic', 'world_start', made['T_assigned'])
    check('an_assigned_task_from_0_2_starts_only_after_its_plan_is_confirmed',
          life('T_assigned') == {'status': 'in_progress', 'display_name': '进行中', 'event_id': started['event_id'],
                                 'upgraded_from': None})
    done = r.act('eo-ic', 'world_confirm_completion', made['T_deliv'], {'content': EVIDENCE})
    kinds = [event['kind'] for event in flow.events(flow.reader, made['T_deliv'])['events']]
    check('a_task_started_in_0_2_confirms_completion_without_a_plan_confirmation',
          life('T_deliv') == {'status': 'closed', 'display_name': '已关闭', 'event_id': done['event_id'], 'upgraded_from': None}
          and 'plan.confirmed' not in kinds and done['contract_version'] == V03)

    # ================================================================ 0.2 登记的委托（四个族）升级后照常代记
    result = r.act('tianshu', 'world_reconfirm_period_goal', made['PG_anchor'], {'on_behalf_of': on_behalf('ceo', 'gate')})
    check('a_0_2_gate_delegation_still_records_on_behalf_after_the_upgrade',
          result['on_behalf_of']['delegation_event_id'] == at['grant.gate'] and result['contract_version'] == V03)
    result = r.act('tianshu', 'world_assign', made['T_unassigned'],
                   {'principal_id': pid['eo-ic'], 'on_behalf_of': on_behalf('eo-owner', 'assign')})
    check('a_0_2_assign_delegation_still_records_on_behalf_after_the_upgrade',
          result['on_behalf_of']['delegation_event_id'] == at['grant.assign'] and life('T_unassigned')['status'] == 'assigned')
    result = r.act('tianshu', 'world_confirm_completion', made['T_adj'],
                   {'content': EVIDENCE, 'on_behalf_of': on_behalf('eo-ic', 'lifecycle')})
    check('a_0_2_lifecycle_delegation_still_records_on_behalf_after_the_upgrade',
          result['on_behalf_of']['delegation_event_id'] == at['grant.lifecycle'] and life('T_adj')['status'] == 'closed')
    body = flow.prepare('tianshu', flow.command('world_own_issue', {
        'issue_ref': r.issues['iss-delegated'], 'on_behalf_of': on_behalf('eo-owner', 'issue')}))
    result = flow.commit('tianshu', body)['result']
    owned = {item['component_id']: item for item in r.view(made['M_prog'])['records']['open_issues']}['iss-delegated']
    check('a_0_2_issue_delegation_still_records_on_behalf_after_the_upgrade',
          result['on_behalf_of']['delegation_event_id'] == at['grant.issue'] and owned['lifecycle']['status'] == 'owned'
          and owned['owner']['principal_id'] == pid['eo-owner'])
    flow.deny('tianshu', flow.command('world_create_object', {
        'domain_id': w.f['domains']['eo'], 'object_type': 'Activity', 'on_behalf_of': on_behalf('eo-ic', 'create'),
        'payload': {'blocks': {}, 'title': '合成：拿 0.2 的委托代建', 'parent_ref': r.ref(made['T_prog'])}}),
        codes={'FORBIDDEN'}, says='No delegation in force')
    check('a_0_2_delegation_does_not_cover_the_new_families')

    # ================================================================ 内容是超集；0.3 的写入引用升级前的版本与 0.2 事件
    old_version = w.after_upgrade['objects']['M_est']['business']['version']
    revised = r.act('eo-owner', 'world_revise_object', made['M_est'], {'payload': {'blocks': {'execution_plan': {
        'components': [{'id': 'task-x', 'type': 'plan_item', 'text': 'Task X：合成',
                        'attributes': {'responsible': pid['eo-ic']}}]}}}})
    new = r.view(made['M_est'])
    plan = next(item for item in new['business']['blocks'] if item['id'] == 'execution_plan')
    pinned = r.view(made['M_est'], version=old_version)
    check('a_0_2_revision_reads_back_unchanged_and_a_0_3_revision_merges_onto_it',
          content(w.before['objects']['M_est']['business']['blocks'])
          == content(w.after_upgrade['objects']['M_est']['business']['blocks'])
          == content(pinned['business']['blocks'])
          and revised['version'] == old_version + 1 and text_of(new, 'mission_plan') == 'Play：合成打法。'
          and [item['id'] for item in plan['components']] == ['task-x'])
    cited = flow.record('ceo', {'category': 'other', 'subject_refs': [r.ref(made['T_prog'])],
                                'occurred_at': utc(now - timedelta(minutes=3)),
                                'content': {'text': '合成：引用升级前的验收与版本',
                                            'refs': [f"event:{at['M_closed.accept']}", f"{made['M_est']}@{old_version}"]}})
    event = {item['event_id']: item for item in flow.events(flow.reader, made['T_prog'])['events']}[cited['result']['event_id']]
    refs = event['content']['refs']
    check('a_0_3_write_cites_a_pre_upgrade_version_and_a_0_2_event',
          cited['result']['contract_version'] == V03 and refs[0]['event_id'] == at['M_closed.accept']
          and (refs[1]['object_id'], refs[1]['object_version']) == (made['M_est'], old_version))


def cross_version(book, w):
    check = book.check
    r, flow = w.rehearsal, w.flow
    made, at, pid = r.made, r.at, r.pid
    now = datetime.now(timezone.utc)

    def life(key):
        return r.view(made[key])['records']['lifecycle']

    flow.deny('ceo', flow.targeted('world_mark_core_battle', made['M_prog'], {}), codes={'INVALID_STATE'}, says='once')
    check('a_core_battle_marked_before_the_upgrade_is_not_marked_again')

    scene = r.ref(made['M_prog'])
    declared = {'declaration': {'scene': scene, 'trigger': '跨版本（#176）', 'human_acceptance': {'required': False}}}

    def issue(actor, kind, params):
        body = flow.prepare(actor, flow.command(kind, {'issue_ref': r.issues['iss-pending'], **params}))
        return flow.commit(actor, body)['result']

    routed = issue('eo-coagent', 'world_route_issue', {'to_principal_id': pid['eo-owner'], **declared})
    owned = issue('eo-owner', 'world_own_issue', {})
    open_after_own = {item['component_id']: item for item in r.view(made['M_prog'])['records']['open_issues']}
    disposed = issue('eo-owner', 'world_dispose_issue', {'disposition': 'current_layer_action',
                                                         'content': {'text': '合成：本层处理'}})
    events = {item['event_id']: item for item in flow.events(flow.reader, made['M_prog'])['events']}
    check('an_issue_raised_before_the_upgrade_is_routed_owned_and_disposed_after_it',
          (routed['contract_version'], routed['issue']['status'], owned['issue']['status']) == (V03, 'routed', 'owned')
          and open_after_own['iss-pending']['lifecycle']['event_id'] == owned['event_id']
          and 'iss-pending' not in {item['component_id'] for item in r.view(made['M_prog'])['records']['open_issues']}
          and {events[e]['kind'] for e in (routed['event_id'], owned['event_id'], disposed['event_id'])}
          == {'issue.routed', 'issue.owned', 'issue.disposed'}
          and events[at['iss-pending.raise_issue']]['kind'] == 'issue.raised')

    correction = flow.record('ceo', {'category': 'correction', 'subject_refs': [r.ref(made['company'])],
                                     'occurred_at': utc(now - timedelta(hours=3)), 'content': {'text': '合成：复盘会记错了'},
                                     'supersedes_event_id': at['meeting']})['result']
    company_events = {item['event_id']: item for item in flow.events(flow.reader, made['company'])['events']}
    check('a_0_3_correction_supersedes_a_0_2_external_event',
          company_events[at['meeting']]['corrected_by'] == [correction['event_id']] and correction['contract_version'] == V03)

    grant = at['grant.lifecycle']
    listed = [item['event_id'] for item in r.view(made['T_wd'])['identity']['delegations']]
    flow.act('eo-ic', 'world_revoke_delegation', {'delegation_event_id': grant})
    remaining = [item['event_id'] for item in r.view(made['T_wd'])['identity']['delegations']]
    flow.deny('eo-ic', flow.command('world_revoke_delegation', {'delegation_event_id': grant}), codes={'INVALID_STATE'})
    flow.deny('tianshu', flow.targeted('world_confirm_completion', made['T_wd'], {
        'content': EVIDENCE, 'on_behalf_of': {'principal_id': pid['eo-ic'], 'external_record_id': 'synthetic:after-revoke',
                                              'external_confirmed_at': utc(now - timedelta(minutes=1))}}),
        codes={'FORBIDDEN'}, says='No delegation in force')
    check('a_delegation_granted_before_the_upgrade_is_revoked_by_a_0_3_revocation',
          grant in listed and grant not in remaining)

    eo = w.f['domains']['eo']
    payload = {'title': '合成周期目标（0.3 形成）', 'period': '2041-01', 'goal_ref': r.ref(made['LTG_eo'])}
    unanchored = flow.create('eo-dri', 'PeriodGoal', 'eo', payload)['result']['object_id']
    flow.deny('eo-dri', flow.targeted('world_commit_period_goal', unanchored, {}), codes={'INVALID_STATE'},
              says='formation_anchors')
    anchored = flow.create('eo-dri', 'PeriodGoal', 'eo', {**payload, 'period': '2041-02',
                                                         'review_ref': r.review_ref})['result']['object_id']
    committed = r.act('eo-dri', 'world_commit_period_goal', anchored)
    confirmed_review = r.view(made['company'])['records']['confirmed_review']
    check('a_company_review_confirmed_before_the_upgrade_anchors_a_period_goal_formed_after_it',
          r.view(anchored)['records']['lifecycle']['event_id'] == committed['event_id']
          and confirmed_review['event_id'] == at['review.confirm'] and eo in w.f['domains'].values())

    mapped_life = life('T_deliv2')
    done = r.act('eo-ic', 'world_confirm_completion', made['T_deliv2'], {'content': EVIDENCE})
    closed = life('T_deliv2')
    back = r.act('eo-ic', 'world_confirm_completion', made['T_deliv2'],
                 {'outcome': 'withdrawn', 'supersedes_event_id': done['event_id']})
    restored = life('T_deliv2')
    check('the_mapped_state_reappears_when_the_0_3_event_that_replaced_it_is_withdrawn',
          mapped_life['upgraded_from'] == {'contract_version': V02, 'status': 'delivered', 'display_name': '已交付',
                                           'event_id': at['T_deliv2.deliver']}
          and (closed['status'], closed['event_id'], closed['upgraded_from']) == ('closed', done['event_id'], None)
          and (restored['status'], restored['event_id']) == ('in_progress', back['event_id'])
          and restored['upgraded_from'] == mapped_life['upgraded_from'])
