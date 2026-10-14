"""0.3 的记录动作、守卫、结构化字段与代记（票 #176 场景 7：把 #169、#172、#173 的要点收进矩阵）。

都在升级后的演练 scope 里按 0.3 新建对象（新对象直接绑在 0.3），不动演练播种的对象；写入一律声明 0.3。期望取自契约 0.3
（第 4、9、10、14 节）与本场景自己的回执，不从被测实现推。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .fixture import V03, utc
from .rehearsal import EVIDENCE

NOWHERE = '00000000-0000-4000-8000-000000000999'


class Builder:
    """在演练 scope 里按 0.3 新建对象的小工具：Mission 挂在已确认的 PG_anchor 下、带 Task 全景，Mission DRI 是 eo-owner；
    Task 的 Task DRI 是 eo-ic；Activity 的执行者是 exec-agent。"""

    def __init__(self, w):
        self.w, self.r, self.flow = w, w.rehearsal, w.flow
        self.pid = self.r.pid
        self.n = 0

    def mission(self, title, *, goal=None, blocks=None, panorama=True, commit=False, confirm=False, start=False):
        self.n += 1
        plan = {'mission_plan': {'text': 'Play：0.3 合成打法。'}}
        if panorama:
            plan['execution_plan'] = {'components': [{'id': f'task-{self.n}', 'type': 'plan_item', 'text': f'Task {self.n}',
                                                      'attributes': {'responsible': self.pid['eo-ic']}}]}
        oid = self.flow.create('eo-dri', 'Mission', 'eo', {'title': title, 'goal_ref': self.r.ref(goal or self.r.made['PG_anchor']),
                                                          'blocks': {**plan, **(blocks or {})}})['result']['object_id']
        self.r.act('eo-dri', 'world_assign', oid, {'principal_id': self.pid['eo-owner']})
        if commit:
            self.r.act('eo-owner', 'world_commit_mission', oid)
        if confirm:
            self.r.act('eo-dri', 'world_confirm_mission', oid, {'outcome': 'accepted'})
        if start:
            self.r.act('eo-owner', 'world_start', oid)
        return oid

    def task(self, title, mission, *, assign='eo-ic', plan=False, start=False, blocks=None):
        oid = self.flow.create('eo-owner', 'Task', 'eo', {'title': title, 'parent_ref': self.r.ref(mission),
                                                          'blocks': blocks or {}})['result']['object_id']
        if assign:
            self.r.act('eo-owner', 'world_assign', oid, {'principal_id': self.pid[assign]})
        if plan:
            self.r.act(assign, 'world_confirm_task_plan', oid)
        if start:
            self.r.act(assign, 'world_start', oid)
        return oid


def records(book, w):
    """0.3 的记录动作（不在状态表里的那几个）：建对象、修订、建关系、写快照、记外部事件，各一条通过、一条拒绝。"""
    check = book.check
    r, flow, f = w.rehearsal, w.flow, w.f
    made = r.made
    now = datetime.now(timezone.utc)
    w.builder = b = Builder(w)
    created = flow.create('eo-dri', 'PeriodGoal', 'eo', {'title': '合成周期目标（0.3 新建）', 'period': '2041-03',
                                                        'goal_ref': r.ref(made['LTG_eo']), 'review_ref': r.review_ref})
    goal = created['result']['object_id']
    bindings = w.h.sql(f, 'SELECT binding_version, contract_version FROM gov_object_protocol_bindings '
                          'WHERE scope_id=%s AND object_id=%s', (f['scope_id'], goal))
    check('world_create_object_passes_under_0_3_and_binds_the_new_object_to_0_3',
          created['result']['contract_version'] == V03 and [(row['binding_version'], row['contract_version'])
                                                            for row in bindings] == [(1, V03)]
          and r.view(goal)['protocol']['contract_version'] == V03)
    declared = {'scene': r.ref(made['T_prog']), 'trigger': '0.3 记录动作（#176）', 'human_acceptance': {'required': False}}
    flow.deny_create('exec-agent', 'Activity', 'eo', {'title': '合成：Agent 自建', 'parent_ref': r.ref(made['T_prog'])},
                     declared, codes={'FORBIDDEN'})
    check('an_agent_creating_an_object_without_a_delegation_is_refused')

    mission = b.mission('合成 Mission（记录动作）')
    task = b.task('合成 Task（记录动作）', mission)
    before = r.view(task)['business']['version']
    revised = r.act('eo-ic', 'world_revise_object', task, {'payload': {'blocks': {'plan': {'text': '合成：Activity 全景'}}}})
    check('world_revise_object_passes_for_the_responsible',
          revised['version'] == before + 1 and revised['contract_version'] == V03)
    flow.deny('agents-ic', flow.targeted('world_revise_object', task, {'payload': {'blocks': {'plan': {'text': '越权'}}}}),
              codes={'FORBIDDEN'})
    check('a_revision_by_someone_not_responsible_is_refused')

    related = r.act('eo-dri', 'world_relate', goal, {'field': 'depends_on', 'refs': [r.ref(made['PG_anchor'])]})
    check('world_relate_passes_for_the_responsible',
          related['contract_version'] == V03
          and [ref['object_id'] for item in r.view(goal)['business']['relations'] if item['field'] == 'depends_on'
               for ref in item['value']] == [made['PG_anchor']])
    flow.deny('eo-coagent', flow.targeted('world_relate', goal, {
        'field': 'depends_on', 'refs': [r.ref(made['PG_anchor'])],
        'declaration': {'scene': r.ref(goal), 'trigger': '合成', 'human_acceptance': {'required': False}}}),
        codes={'FORBIDDEN'})
    check('a_relation_by_an_agent_is_refused')

    scene = r.ref(mission)
    source = flow.record('ceo', {'category': 'meeting', 'subject_refs': [scene],
                                 'occurred_at': utc(now - timedelta(minutes=20)), 'content': {'text': '合成：Mission 周会'}})
    written = flow.refresh('eo-coagent', {
        'title': '合成：0.3 执行状态', 'subject_ref': scene, 'as_of': utc(now - timedelta(minutes=15)),
        'payload_type': 'execution_state', 'source_event_refs': [f"event:{source['result']['event_id']}"],
        'blocks': {'progress': {'text': '合成：进展'}}},
        {'scene': scene, 'trigger': '合成：周检', 'human_acceptance': {'required': False}})
    state = flow.state(flow.reader, mission)
    check('world_refresh_state_passes_with_its_source_event',
          written['result']['contract_version'] == V03 and state['snapshot']['object_id'] == written['result']['object_id'])
    flow.deny('eo-coagent', flow.command('world_refresh_state', {'payload': {
        'title': '合成：不带声明', 'subject_ref': scene, 'as_of': utc(now - timedelta(minutes=10)),
        'payload_type': 'execution_state', 'source_event_refs': [f"event:{source['result']['event_id']}"],
        'blocks': {'progress': {'text': '合成'}}}}), codes={'INVALID_REQUEST'})
    check('a_snapshot_by_an_agent_without_a_declaration_is_refused')
    check('world_record_event_passes_in_the_scope',
          source['result']['contract_version'] == V03
          and source['result']['event_id'] in {item['event_id'] for item in flow.events(flow.reader, mission)['events']})
    flow.deny('ceo', flow.command('world_record_event', {
        'category': 'meeting', 'subject_refs': [scene], 'occurred_at': utc(now + timedelta(hours=1)),
        'content': {'text': '合成：将来的会'}}), codes={'INVALID_REQUEST'})
    check('an_external_event_in_the_future_is_refused')
    w.records_made = {'goal': goal, 'mission': mission, 'task': task}


def guards(book, w):
    """守卫成立时放行、不成立时 INVALID_STATE（契约 0.3 第 10 节），拒绝说明写出守卫的名字，库快照不变。"""
    check = book.check
    r, flow, b = w.rehearsal, w.flow, w.builder
    made, pid = r.made, r.pid

    def deny(actor, kind, oid, params, guard, codes=('INVALID_STATE',)):
        flow.deny(actor, flow.targeted(kind, oid, params), codes=set(codes), says=guard)

    draft_goal = flow.create('eo-dri', 'PeriodGoal', 'eo', {'title': '合成周期目标（还没确认）', 'period': '2041-04',
                                                           'goal_ref': r.ref(made['LTG_eo']), 'review_ref': r.review_ref})
    under_draft = b.mission('合成 Mission（父目标没确认）', goal=draft_goal['result']['object_id'])
    deny('eo-owner', 'world_commit_mission', under_draft, {}, 'parent_goal_confirmed')
    held = b.mission('合成 Mission（父目标已确认）')
    committed = r.act('eo-owner', 'world_commit_mission', held)
    check('a_mission_is_committed_only_under_a_confirmed_period_goal',
          r.view(held)['records']['lifecycle']['event_id'] == committed['event_id'])

    bare = b.mission('合成 Mission（没有 Task 全景）', panorama=False)
    deny('eo-owner', 'world_commit_mission', bare, {}, 'task_panorama_present')
    r.act('eo-owner', 'world_revise_object', bare, {'payload': {'blocks': {'execution_plan': {'components': [
        {'id': 'task-bare', 'type': 'plan_item', 'text': 'Task：没写 Task DRI', 'attributes': {}}]}}}})
    deny('eo-owner', 'world_commit_mission', bare, {}, 'task_panorama_present')
    r.act('eo-owner', 'world_revise_object', bare, {'payload': {'blocks': {'execution_plan': {'components': [
        {'id': 'task-bare', 'type': 'plan_item', 'text': 'Task：写了 Task DRI', 'attributes': {'responsible': pid['eo-ic']}}]}}}})
    committed = r.act('eo-owner', 'world_commit_mission', bare)
    check('a_mission_is_committed_only_with_a_task_panorama',
          r.view(bare)['records']['lifecycle']['event_id'] == committed['event_id'])

    mission = b.mission('合成 Mission（守卫）', commit=True, confirm=True, start=True)
    task = b.task('合成 Task（证据）', mission, plan=True, start=True)
    flow.deny('eo-ic', flow.targeted('world_confirm_completion', task, {}), codes={'INVALID_REQUEST'})
    deny('eo-ic', 'world_confirm_completion', task, {'content': {'text': '做完了'}}, 'evidence_cited')
    done = r.act('eo-ic', 'world_confirm_completion', task, {'content': EVIDENCE})
    check('completion_is_confirmed_only_with_evidence',
          r.view(task)['records']['lifecycle'] == {'status': 'closed', 'display_name': '已关闭', 'event_id': done['event_id'],
                                                   'upgraded_from': None})

    activity = flow.create('eo-ic', 'Activity', 'eo', {'title': '合成 Activity（重开）', 'parent_ref': r.ref(task)})
    activity = activity['result']['object_id']
    declared = {'scene': r.ref(activity), 'trigger': '合成：执行', 'human_acceptance': {'required': False}}
    r.act('eo-ic', 'world_assign', activity, {'principal_id': pid['exec-agent']})
    r.act('exec-agent', 'world_start', activity, {'declaration': declared})
    delivered = r.act('exec-agent', 'world_deliver', activity, {'content': {'text': '合成：交付'}, 'declaration': declared})
    deny('eo-ic', 'world_reopen', activity, {'content': {'text': '要返工'}}, 'evidence_or_issue_cited')
    reopened = r.act('eo-ic', 'world_reopen', activity, {'content': {'text': '合成：见问题',
                                                                     'refs': [r.issues['iss-forming']]}})
    check('a_reopening_cites_evidence_or_an_issue',
          r.view(activity)['records']['lifecycle']['event_id'] == reopened['event_id']
          and delivered['event_id'] != reopened['event_id'])

    changed = b.task('合成 Task（改了工作结果）', mission, plan=True, start=True)
    r.act('eo-ic', 'world_revise_object', changed, {'payload': {'blocks': {'definition': {'components': [
        {'id': 'out-1', 'type': 'outcome', 'text': '合成：改后的工作结果'}]}}}})
    deny('eo-ic', 'world_confirm_completion', changed, {'content': EVIDENCE}, 'task_change_confirmed')
    check('a_changed_outcome_after_the_plan_is_confirmed_holds_completion',
          r.view(changed)['records']['lifecycle']['status'] == 'in_progress')
    unchanged = b.task('合成 Task（只改了 Task 计划）', mission, plan=True, start=True)
    r.act('eo-ic', 'world_revise_object', unchanged, {'payload': {'blocks': {'task_plan': {'text': '合成：调整执行上下文'}}}})
    done = r.act('eo-ic', 'world_confirm_completion', unchanged, {'content': EVIDENCE})
    check('an_unchanged_task_confirms_completion_after_its_plan_is_confirmed',
          r.view(unchanged)['records']['lifecycle']['event_id'] == done['event_id'])

    header = w.after_upgrade['headers'][made['unit_state']]
    flow.deny('ceo', flow.targeted('world_confirm_review', made['unit_state'], {}, {
        'object_id': made['unit_state'], 'revision_id': header['revision_id'], 'expected_version': header['object_version']}),
        codes={'INVALID_STATE'})
    check('a_review_is_confirmed_only_on_a_snapshot_of_its_period_goal')


def _components(view, block):
    return {item['id']: item for item in next(b for b in view['business']['blocks'] if b['id'] == block)['components']}


def _written(item):
    """组件写下的属性：0.3 的存储模型把这个组件类型的每个属性都存下来，没写的读成 null，不算。"""
    return {key: value for key, value in item['attributes'].items() if value is not None}


def structured_fields(book, w):
    """结构化字段（#172，契约 0.3 第 4 节）：0.3 新增的组件类型、属性与快照块写入、读回，取值不成立被拒，取上下文写成文字。"""
    check = book.check
    r, flow, b = w.rehearsal, w.flow, w.builder
    pid = r.pid
    now = datetime.now(timezone.utc)
    mission = b.mission('合成 Mission（结构化字段）', blocks={
        'mission_plan': {'components': [
            {'id': 'ms-1', 'type': 'milestone', 'text': '第一阶段：样机',
             'attributes': {'window_start': '2041-01-10', 'target_date': '2041-01-20'}},
            {'id': 'res-1', 'type': 'constraint_dependency', 'text': '试点预算',
             'attributes': {'committed_by': pid['eo-dri'], 'commitment': '试点预算十万元', 'commitment_scope': 'E&O 试点',
                            'commitment_due': '1 月 15 日前到位'}}]},
        'execution_plan': {'components': [
            {'id': 'task-s', 'type': 'plan_item', 'text': 'Task S：样机',
             'attributes': {'responsible': pid['eo-ic'], 'start_date': '2041-01-05', 'finish_date': '2041-01-20'}}]}},
        commit=True)
    confirmed = r.act('eo-dri', 'world_confirm_mission', mission, {'outcome': 'accepted'})
    plan = _components(r.view(mission), 'mission_plan')
    check('milestones_and_resource_commitments_are_written_and_read_back',
          _written(plan['ms-1']) == {'target_date': '2041-01-20', 'window_start': '2041-01-10'}
          and _written(plan['res-1']) == {'committed_by': pid['eo-dri'], 'commitment': '试点预算十万元',
                                              'commitment_scope': 'E&O 试点', 'commitment_due': '1 月 15 日前到位'}
          and _components(r.view(mission), 'execution_plan')['task-s']['attributes']['finish_date'] == '2041-01-20')

    task = b.task('合成 Task（结构化字段）', mission)
    items = [{'id': 'a1', 'type': 'plan_item', 'text': '收集需求', 'attributes': {
                 'start_date': '2041-01-05', 'finish_date': '2041-01-09', 'handoff': '交给起草', 'type_label': 'Human Activity'}},
             {'id': 'a2', 'type': 'plan_item', 'text': '起草', 'attributes': {'depends_on': ['a1'], 'type_label': 'Agent Activity'}}]
    r.act('eo-ic', 'world_revise_object', task, {'payload': {'blocks': {'plan': {'components': items}}}})
    found = _components(r.view(task), 'plan')
    check('new_plan_item_attributes_are_written_and_read_back',
          _written(found['a1']) == {'start_date': '2041-01-05', 'finish_date': '2041-01-09', 'handoff': '交给起草',
                                        'type_label': 'Human Activity'}
          and _written(found['a2']) == {'depends_on': ['a1'], 'type_label': 'Agent Activity'})
    point = {'id': 'gp-1', 'type': 'governance_point', 'text': '上线前评审',
             'attributes': {'judge': pid['eo-owner'], 'on_pass': '上线', 'on_fail': '退回起草'}}
    r.act('eo-ic', 'world_revise_object', task, {'payload': {'blocks': {'task_plan': {'components': [point]}}}})
    check('a_governance_point_names_a_judge_of_the_scope_and_where_each_outcome_goes',
          _written(_components(r.view(task), 'task_plan')['gp-1']) == point['attributes'])

    activity = flow.create('eo-ic', 'Activity', 'eo', {'title': '合成 Activity（结构化字段）', 'parent_ref': r.ref(task),
                                                       'blocks': {'instruction': {'components': [
                                                           {'id': 'in-1', 'type': 'business_input', 'text': '客户的验收清单',
                                                            'refs': [r.ref(mission)],
                                                            'attributes': {'authority': '客户签字版', 'priority': '最高'}},
                                                           {'id': 'auto-1', 'type': 'autonomy_boundary',
                                                            'text': '措辞可自行调整，范围变化要问 Task DRI'}]}}})
    activity = activity['result']['object_id']
    instruction = _components(r.view(activity), 'instruction')
    check('an_activity_states_its_business_inputs_and_autonomy_boundary',
          _written(instruction['in-1']) == {'authority': '客户签字版', 'priority': '最高'}
          and instruction['auto-1']['type'] == 'autonomy_boundary' and instruction['in-1']['type'] == 'business_input')

    held = {'id': 'ms-1-check', 'type': 'milestone_status', 'text': '样机已演示',
            'refs': [f"event:{confirmed['event_id']}"], 'artifacts': ['https://example.invalid/prototype-demo'],
            'attributes': {'milestone': 'ms-1', 'achieved': True}}

    def state(subject, components):
        return {'payload': {'title': '合成：执行状态（里程碑）', 'subject_ref': r.ref(subject),
                            'as_of': utc(now - timedelta(minutes=1)), 'payload_type': 'execution_state',
                            'source_event_refs': [f"event:{confirmed['event_id']}"],
                            'blocks': {'milestones': {'components': components}}}}

    written = flow.act('eo-owner', 'world_refresh_state', state(mission, [held]))['result']
    snapshot = flow.state(flow.reader, mission)['snapshot']
    milestone, = next(block for block in snapshot['blocks'] if block['id'] == 'milestones')['components']
    check('a_milestone_status_is_recorded_with_evidence_in_the_mission_state',
          snapshot['object_id'] == written['object_id'] and _written(milestone) == {'milestone': 'ms-1', 'achieved': True}
          and milestone['type'] == 'milestone_status')

    def refused(actor, kind, oid, params, says):
        body = flow.targeted(kind, oid, params) if oid else flow.command(kind, params)
        flow.deny(actor, body, codes={'INVALID_REQUEST'}, says=says)

    for wrong, says in (({'depends_on': ['a9']}, 'a9'), ({'depends_on': ['a3']}, 'a3'),
                        ({'start_date': '2041-02-30'}, 'start_date')):
        refused('eo-ic', 'world_revise_object', task, {'payload': {'blocks': {'plan': {'components': [
            {'id': 'a3', 'type': 'plan_item', 'text': '不成立的条目', 'attributes': wrong}]}}}}, says)
    refused('eo-ic', 'world_revise_object', task, {'payload': {'blocks': {'task_plan': {'components': [
        {**point, 'id': 'gp-2', 'attributes': {'judge': NOWHERE}}]}}}}, 'judge')
    refused('eo-owner', 'world_refresh_state', None, state(mission, [{**held, 'refs': [], 'artifacts': []}]),
            'cites its evidence')
    refused('eo-owner', 'world_refresh_state', None, state(mission, [{**held, 'attributes': {'milestone': 'ms-9',
                                                                                             'achieved': True}}]), 'ms-9')
    refused('eo-ic', 'world_refresh_state', None, state(task, [held]), 'mission_plan')
    check('malformed_structured_values_are_refused')

    markdown = flow.context(flow.reader, activity, {'question': '这件事怎么做'})['context_pack']['markdown']
    mission_md = flow.context(flow.reader, mission, {'question': '里程碑到哪了'})['context_pack']['markdown']
    check('the_context_renders_the_new_fields_as_text',
          '必要业务输入' in markdown and '权威来源：客户签字版' in markdown and '自主判断边界' in markdown
          and '里程碑：`ms-1`' in mission_md and '已成立：是' in mission_md)


def delegation(book, w):
    """代记（#173 与契约 0.3 第 14 节）：0.3 登记的六个族各代记一条，事件与回执记下被代记的人、外部记录与用到的委托；
    Agent 自己不建对象、没有委托、委托不覆盖那个域、被代记的人本人没权限都被拒；撤销即时生效。"""
    check = book.check
    r, flow, b, f = w.rehearsal, w.flow, w.builder, w.f
    made, pid = r.made, r.pid
    eo = f['domains']['eo']
    now = datetime.now(timezone.utc)
    until = utc(now + timedelta(days=1))

    def on_behalf(person, tag):
        return {'principal_id': pid[person], 'external_record_id': f'synthetic:{tag}',
                'external_confirmed_at': utc(now - timedelta(minutes=1))}

    flow.deny('tianshu', flow.command('world_grant_delegation', {
        'delegate_principal_id': pid['exec-agent'], 'families': ['create'], 'domain_ids': [eo], 'valid_until': until}),
        codes={'FORBIDDEN'})
    check('an_agent_cannot_grant_a_delegation')
    by_ic = flow.act('eo-ic', 'world_grant_delegation', {
        'delegate_principal_id': pid['tianshu'], 'families': ['create', 'revise', 'gate', 'lifecycle'], 'domain_ids': [eo],
        'valid_until': until})['result']
    # Mission DRI 升级前给天枢登记的指派族、议题族委托（0.2）先由 0.3 撤掉，下面代记用到的只能是这条新登记的。
    for family in ('assign', 'issue'):
        flow.act('eo-owner', 'world_revoke_delegation', {'delegation_event_id': r.at[f'grant.{family}']})
    by_owner = flow.act('eo-owner', 'world_grant_delegation', {
        'delegate_principal_id': pid['tianshu'], 'families': ['assign', 'issue'], 'domain_ids': [eo],
        'valid_until': until})['result']
    events = {item['event_id']: item for item in flow.events(flow.reader, made['company'])['events']}
    check('a_0_3_grant_of_every_family_is_recorded_by_the_grantor',
          by_ic['detail']['families'] == ['create', 'revise', 'gate', 'lifecycle']
          and by_owner['detail']['families'] == ['assign', 'issue'] and by_ic['contract_version'] == V03
          and events[by_ic['event_id']]['kind'] == 'delegation.granted'
          and events[by_ic['event_id']]['principal']['principal_id'] == pid['eo-ic'])

    mission = b.mission('合成 Mission（代记）', commit=True, confirm=True, start=True)
    task = b.task('合成 Task（代记）', mission)
    created = flow.act('tianshu', 'world_create_object', {
        'domain_id': eo, 'object_type': 'Activity', 'on_behalf_of': on_behalf('eo-ic', 'create'),
        'payload': {'blocks': {}, 'title': '合成：代 Task DRI 建的 Activity', 'parent_ref': r.ref(task)}})['result']
    event = {item['event_id']: item for item in flow.events(flow.reader, created['object_id'])['events']}[created['event_id']]
    check('the_agent_creates_on_behalf_of_the_person_under_the_create_family',
          created['on_behalf_of']['delegation_event_id'] == by_ic['event_id']
          and (event['kind'], event['principal']['principal_id'], event['on_behalf_of']['principal_id'])
          == ('object.created', pid['tianshu'], pid['eo-ic'])
          and event['external_confirmation']['external_record_id'] == 'synthetic:create')
    revised = r.act('tianshu', 'world_revise_object', task, {
        'payload': {'blocks': {'plan': {'text': '合成：代 Task DRI 改的 Activity 全景'}}}, 'on_behalf_of': on_behalf('eo-ic', 'revise')})
    check('the_agent_revises_on_behalf_of_the_person_under_the_revise_family',
          revised['on_behalf_of']['principal_id'] == pid['eo-ic']
          and revised['on_behalf_of']['delegation_event_id'] == by_ic['event_id'])
    planned = r.act('tianshu', 'world_confirm_task_plan', task, {'on_behalf_of': on_behalf('eo-ic', 'gate')})
    check('the_agent_confirms_a_task_plan_on_behalf_under_the_gate_family',
          planned['on_behalf_of']['delegation_event_id'] == by_ic['event_id'])
    other = b.task('合成 Task（代指派）', mission, assign=None)
    assigned = r.act('tianshu', 'world_assign', other, {'principal_id': pid['eo-ic'],
                                                       'on_behalf_of': on_behalf('eo-owner', 'assign')})
    check('the_agent_assigns_on_behalf_under_the_assign_family',
          assigned['on_behalf_of']['delegation_event_id'] == by_owner['event_id']
          and r.view(other)['records']['lifecycle']['status'] == 'assigned')
    r.act('eo-ic', 'world_start', task)
    done = r.act('tianshu', 'world_confirm_completion', task, {'content': EVIDENCE,
                                                              'on_behalf_of': on_behalf('eo-ic', 'lifecycle')})
    check('the_agent_confirms_completion_on_behalf_under_the_lifecycle_family',
          done['on_behalf_of']['delegation_event_id'] == by_ic['event_id']
          and r.view(task)['records']['lifecycle']['event_id'] == done['event_id'])
    owned = flow.commit('tianshu', flow.prepare('tianshu', flow.command('world_own_issue', {
        'issue_ref': r.issues['iss-routed'], 'on_behalf_of': on_behalf('eo-owner', 'issue')})))['result']
    check('the_agent_owns_an_issue_on_behalf_under_the_issue_family',
          owned['on_behalf_of']['delegation_event_id'] == by_owner['event_id'] and owned['issue']['status'] == 'owned')

    activity = {'domain_id': eo, 'object_type': 'Activity',
                'payload': {'blocks': {}, 'title': '合成：被拒的代建', 'parent_ref': r.ref(other)}}
    declared = {'scene': r.ref(other), 'trigger': '合成', 'human_acceptance': {'required': False}}
    flow.deny('tianshu', flow.command('world_create_object', {**activity, 'declaration': declared}), codes={'FORBIDDEN'},
              says='does not create objects')
    check('an_agent_does_not_create_for_itself')
    flow.deny('tianshu', flow.command('world_create_object', {**activity, 'on_behalf_of': on_behalf('eo-owner2', 'none')}),
              codes={'FORBIDDEN'}, says='No delegation in force')
    flow.deny('tianshu', flow.command('world_create_object', {
        'domain_id': f['domains']['company'], 'object_type': 'LongTermGoal', 'on_behalf_of': on_behalf('eo-ic', 'company'),
        'payload': {'blocks': {}, 'title': '合成：越域', 'scope': 'company', 'horizon': '2032',
                    'parent_ref': r.ref(made['company'])}}), codes={'FORBIDDEN'}, says='No delegation in force')
    check('creating_on_behalf_needs_a_delegation_covering_the_new_objects_domain')
    flow.deny('tianshu', flow.command('world_create_object', {
        'domain_id': eo, 'object_type': 'Mission', 'on_behalf_of': on_behalf('eo-ic', 'authority'),
        'payload': {'blocks': {}, 'title': '合成：越权', 'goal_ref': r.ref(made['PG_anchor'])}}),
        codes={'FORBIDDEN'}, says='responsible person up the spine')
    check('creating_on_behalf_needs_the_persons_own_authority')
    flow.deny('tianshu', flow.command('world_create_object', {**activity, 'on_behalf_of': on_behalf('eo-ic', 'both'),
                                                             'declaration': declared}), codes={'INVALID_REQUEST'})
    check('a_write_on_behalf_carrying_a_declaration_is_refused')
    flow.deny('eo-owner', flow.command('world_revoke_delegation', {'delegation_event_id': by_ic['event_id']}),
              codes={'FORBIDDEN'})
    check('revoking_someone_elses_delegation_is_refused')
    revoked = flow.act('eo-ic', 'world_revoke_delegation', {'delegation_event_id': by_ic['event_id']})['result']
    flow.deny('tianshu', flow.command('world_create_object', {**activity, 'on_behalf_of': on_behalf('eo-ic', 'revoked')}),
              codes={'FORBIDDEN'}, says='No delegation in force')
    check('the_grantor_revokes_and_the_next_record_on_behalf_is_refused',
          revoked['contract_version'] == V03
          and by_ic['event_id'] not in {item['event_id'] for item in r.view(task)['identity']['delegations']})
