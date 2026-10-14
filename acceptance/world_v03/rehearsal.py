"""升级演练（票 #176 场景 4，可行性验证那组检查同在这里，场景 3）：按 world-02 形态播种一个 0.2 scope，对象停在 0.2 的每一个
状态（含委托、问题、快照、Strategy 的一轮、已确认的公司复盘），升级前经 HTTP 读一遍；照原地升级的几步切到 0.3；升级后在任何
0.3 写入之前再读一遍，按契约 0.3 第 1.3 节的对照表逐个核对。

期望值取自播种时的回执与契约正文的对照表（matrix.MAPPED），不从被测实现推。另起两个 scope：一直留在 0.2 的对照 scope 与一个
0.1 的 scope，供同库回归（regression 场景）与「升级只动一个 scope」核对。
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from urllib.parse import urlencode

from acceptance.method_independent.fixture import uid
from acceptance.protocol_a1_independent.control_adapter import ControlAdapter
from acceptance.protocol_a1_independent.support import private_json

from .agent_face import before_upgrade
from .fixture import (CLI, CONTRACT, CONTROL_02, PROFILE, PROFILE_02, REGISTRY, REHEARSAL, SCOPE_01, SUPPORT, SUPPORT_02,
                      V01, V02, V03, action_roles, console, control_rows, install_profile_v03, install_v01, install_v02,
                      seed_scope, utc)
from .matrix import REGISTRY as R03, REGISTRY_02 as R02, mapped, mapping_check, states_02

AGENTS = {'tianshu', 'eo-coagent', 'exec-agent'}
EVIDENCE = {'text': '合成：验收记录', 'artifacts': ['https://example.invalid/acceptance.pdf']}
NAMES_02 = {t: {s['id']: s['display_name'] for s in spec['states']}
            for t, spec in {**R02['lifecycles'], 'Issue': R02['issue']['lifecycle']}.items()}
NAMES_03 = {t: {s['id']: s['display_name'] for s in spec['states']}
            for t, spec in {**R03['lifecycles'], 'Issue': R03['issue']['lifecycle']}.items()}
ISSUES = ('iss-not-raised', 'iss-pending', 'iss-routed', 'iss-owned', 'iss-forming', 'iss-disposed', 'iss-delegated')


def content(blocks):
    """块里写下的内容：块 id → 值。不看块类（0.3 把 Mission 计划从正式块改成 DRI 维护块）与没写的空块（0.3 新增的块，例如执行
    状态的里程碑判定，升级前的快照读成空块）。"""
    return {block['id']: block['value'] for block in blocks if not block['empty']}


class Rehearsal:
    """演练 scope 的驱动：对象键 → id、各步的事件 id、意图中的 0.2 状态、升级前后的读回。"""

    def __init__(self, w):
        self.w, self.flow, self.f = w, w.flow, w.f
        self.pid = {key: actor['principal_id'] for key, actor in self.f['actors'].items()}
        self.made, self.at, self.intended, self.commands = {}, {}, {}, {}
        self.now = datetime.now(timezone.utc)

    # ------------------------------------------------------------ 读
    def view(self, oid, **options):
        return self.flow.read(self.flow.reader, oid, **options)

    def ref(self, oid):
        return f"{oid}@{self.view(oid)['business']['version']}"

    def declared(self, actor, scene):
        if actor not in AGENTS:
            return {}
        return {'declaration': {'scene': scene, 'trigger': '升级演练（#176）', 'human_acceptance': {'required': False}}}

    # ------------------------------------------------------------ 写（声明的版本取 flow.contract）
    def act(self, actor, kind, oid, params=None, target=None, *, keep=None):
        body = self.flow.prepare(actor, self.flow.targeted(kind, oid, params or {}, target))
        receipt = self.flow.commit(actor, body)
        if keep:  # 升级前提交的命令留着请求体与回执，升级后同键重放（#174）
            self.commands[keep] = {'actor': actor, 'body': deepcopy(body), 'receipt': receipt}
        return receipt['result']

    def create(self, key, actor, object_type, domain, payload, state=None):
        made = self.flow.create(actor, object_type, domain, payload)['result']
        self.made[key], self.at[f'{key}.create'] = made['object_id'], made['event_id']
        if state is not None:
            self.intended[key] = (object_type, state)
        return made

    def walk(self, key, steps, ladder):
        for name in steps:
            actor, kind, params = ladder[name]
            oid = self.made[key]
            extra = self.declared(actor, self.ref(oid)) if kind != 'world_assign' else {}
            self.at[f'{key}.{name}'] = self.act(actor, kind, oid, {**params, **extra}, keep=f'{key}.{name}')['event_id']


def seed(book, w):
    """按 world-02 形态播种（身份 owner SQL，安装控制面 CLI，业务对象全经 0.2 的 HTTP）。"""
    check = book.check
    h, source = w.h, w.source
    w.f = seed_scope(h.env, REHEARSAL, 'rehearsal', h.private)
    w.control = seed_scope(h.env, CONTROL_02, 'control-0-2', h.private)
    w.legacy = seed_scope(h.env, SCOPE_01, 'scope-0-1', h.private)
    roles_02 = install_v02(h, source, w.f)
    install_v02(h, source, w.control)
    install_v01(h, source, w.legacy)
    w.connect()
    f, flow = w.f, w.flow
    domains = {row['domain_id']: row['name'] for row in w.h.sql(f, 'SELECT domain_id::text AS domain_id, name FROM gov_domains WHERE scope_id=%s',
                                                               (f['scope_id'],))}
    assignments = w.h.sql(f, 'SELECT principal_id::text AS principal_id, domain_id::text AS domain_id, role FROM gov_role_assignments '
                          'WHERE scope_id=%s AND active',
                          (f['scope_id'],))
    held = {(row['principal_id'], row['domain_id'], row['role']) for row in assignments}
    expected = {(f['actors'][key]['principal_id'], f['domains'][domain], role)
                for key, (_, roles) in REHEARSAL['principals'].items() for domain, names in roles.items() for role in names}
    kinds = {row['principal_id']: row['principal_type'] for row in w.h.sql(
        f, 'SELECT principal_id::text AS principal_id, principal_type FROM gov_principals WHERE scope_id=%s', (f['scope_id'],))}
    check('the_rehearsal_scope_has_the_world_02_shape',
          set(domains) == set(f['domains'].values()) and held == expected
          and {kinds[f['actors'][key]['principal_id']] for key in AGENTS} == {'agent'}
          and {kinds[actor['principal_id']] for key, actor in f['actors'].items() if key not in AGENTS} == {'human'})
    scope = f['scope_id']
    profiles = control_rows(h.env, scope, 'SELECT revision, canonical_hash FROM gov_method_profile_revisions '
                                          'WHERE scope_id=%s', (scope,))
    policy = control_rows(h.env, scope, 'SELECT content FROM gov_protocol_policies WHERE scope_id=%s AND domain_id IS NULL '
                                        'ORDER BY policy_seq DESC LIMIT 1', (scope,))[0]['content']
    activation = control_rows(h.env, scope, 'SELECT DISTINCT ON (domain_id) content FROM gov_activation_policies '
                                            'WHERE scope_id=%s ORDER BY domain_id, policy_seq DESC', (scope,))
    check('the_0_2_install_pins_the_0_2_profile_and_defaults_to_0_2',
          [(row['revision'], row['canonical_hash']) for row in profiles] == [(PROFILE_02['revision'],
                                                                             PROFILE_02['canonical_hash'])]
          and policy['default_contract_version'] == V02 and len(activation) == len(f['domains'])
          and all(row['content']['action_roles'] == roles_02 for row in activation)
          and {'world_accept', 'world_reject'} <= set(roles_02))

    r = w.rehearsal = Rehearsal(w)
    pid, now = r.pid, r.now
    # ================================================================ 骨架：公司、战略、三个单元、长期目标
    company = r.create('company', 'ceo', 'Company', 'company', {'title': '合成公司（world-02 形态）'})['object_id']
    r.create('S_main', 'ceo', 'Strategy', 'company', {
        'title': '合成战略', 'parent_ref': r.ref(company), 'blocks': {
            'strategy_core': {'text': '合成：聚焦企业经营系统。'},
            'responsibility_structure': {'text': '三个责任单元。', 'components': [
                {'id': key, 'type': 'unit_entry', 'text': name} for key, name in
                (('eo', 'E&O'), ('agents', 'Agents'), ('ops', '运营'))]}}}, 'draft')
    for key in ('eo', 'agents', 'ops'):
        unit = r.create(f'unit_{key}', 'ceo', 'ResponsibilityUnit', key, {
            'title': REHEARSAL['domains'][key], 'unit_kind': 'domain',
            'architecture_ref': f"{r.ref(r.made['S_main'])}#responsibility_structure/{key}",
            'blocks': {'definition': {'text': f'合成责任单元 {key}。'}}})['object_id']
        r.act('ceo', 'world_assign', unit, {'principal_id': pid[f'{key}-dri']})
    r.create('LTG_company', 'ceo', 'LongTermGoal', 'company', {
        'title': '合成公司长期目标', 'scope': 'company', 'horizon': '2030', 'parent_ref': r.ref(company)}, 'confirmed')
    r.walk('LTG_company', ['confirm'], {'confirm': ('ceo', 'world_confirm_long_term_goal', {'outcome': 'accepted'})})

    def unit_goal(key, state, steps=()):
        r.create(key, 'eo-dri', 'LongTermGoal', 'eo', {
            'title': f'合成单元长期目标 {key}', 'scope': 'unit', 'horizon': '2029',
            'parent_ref': r.ref(r.made['unit_eo']), 'goal_ref': r.ref(r.made['LTG_company'])}, state)
        r.walk(key, steps, {'confirm': ('ceo', 'world_confirm_long_term_goal', {'outcome': 'accepted'}),
                            'cancel': ('ceo', 'world_cancel', {})})

    unit_goal('LTG_eo', 'confirmed', ['confirm'])
    unit_goal('LTG_draft', 'draft')
    unit_goal('LTG_terminated', 'terminated', ['cancel'])

    # ================================================================ 已确认的公司复盘（之后的周期目标都以它为依据）
    meeting = flow.record('ceo', {'category': 'meeting', 'subject_refs': [r.ref(company)],
                                  'occurred_at': utc(now - timedelta(hours=3)),
                                  'content': {'text': '合成：经营复盘会'}})['result']
    r.at['meeting'] = meeting['event_id']
    review = flow.refresh('ceo', {'title': '合成：公司复盘', 'subject_ref': r.ref(company),
                                  'as_of': utc(now - timedelta(hours=2, minutes=30)), 'period': '2040-01',
                                  'payload_type': 'company_review', 'source_event_refs': [f"event:{meeting['event_id']}"],
                                  'blocks': {'results': {'text': '合成：上期结果'}}})['result']
    r.made['review'], r.review_ref = review['object_id'], review['ref']
    r.at['review.confirm'] = r.act('ceo', 'world_confirm_review', review['object_id'], target={
        'object_id': review['object_id'], 'revision_id': review['revision_id'], 'expected_version': 1})['event_id']

    # ================================================================ 周期目标
    goal = {'commit': ('eo-dri', 'world_commit_period_goal', {}),
            'commit_c': ('eo-dri', 'world_commit_period_goal', {'payload': {'blocks': {'target': {'text': '候选：本期目标'}}}}),
            'confirm': ('ceo', 'world_confirm_period_goal', {'outcome': 'accepted'}),
            'cancel': ('ceo', 'world_cancel', {})}
    for n, (key, state, steps) in enumerate((('PG_anchor', 'confirmed', ['commit', 'confirm']),
                                             ('PG_draft', 'draft', []), ('PG_cand', 'committed', ['commit_c']),
                                             ('PG_round', 'confirmed', ['commit', 'confirm', 'commit_c']),
                                             ('PG_closed', 'closed', ['commit', 'confirm']),
                                             ('PG_cancelled', 'cancelled', ['cancel']))):
        r.create(key, 'eo-dri', 'PeriodGoal', 'eo', {'title': f'合成周期目标 {key}', 'period': f'2040-{n + 2:02d}',
                                                     'goal_ref': r.ref(r.made['LTG_eo']), 'review_ref': r.review_ref}, state)
        r.walk(key, steps, goal)
    closing = flow.refresh('eo-dri', {'title': '合成：期末目标状态', 'subject_ref': r.ref(r.made['PG_closed']),
                                      'as_of': utc(now - timedelta(hours=2)), 'period': '2040-06', 'payload_type': 'goal_state',
                                      'source_event_refs': [f"event:{meeting['event_id']}"],
                                      'blocks': {'progress': {'text': '合成：期末'}}})['result']
    r.made['closing'] = closing['object_id']
    r.at['PG_closed.review'] = r.act('ceo', 'world_confirm_review', closing['object_id'], target={
        'object_id': closing['object_id'], 'revision_id': closing['revision_id'], 'expected_version': 1})['event_id']

    # ================================================================ Mission（都挂在已确认的 PG_anchor 下，Mission DRI 是 eo-owner）
    mission = {'commit': ('eo-owner', 'world_commit_mission', {}),
               'commit_c': ('eo-owner', 'world_commit_mission', {'payload': {'blocks': {'mission_plan': {'text': '候选：换打法'}}}}),
               'confirm': ('eo-dri', 'world_confirm_mission', {'outcome': 'accepted'}),
               'return': ('eo-dri', 'world_confirm_mission', {'outcome': 'returned'}),
               'start': ('eo-owner', 'world_start', {}), 'deliver': ('eo-owner', 'world_deliver', {}),
               'reject': ('eo-dri', 'world_reject', {}), 'accept': ('eo-dri', 'world_accept', {}),
               'cancel': ('eo-dri', 'world_cancel', {})}
    delivered = ['commit', 'confirm', 'start', 'deliver']
    for key, state, steps in (('M_draft', 'draft', []), ('M_cand', 'committed', ['commit_c']),
                              ('M_cand_wret', 'committed', ['commit_c', 'return']),
                              ('M_est', 'established', ['commit', 'confirm']),
                              ('M_round', 'established', ['commit', 'confirm', 'commit_c']),
                              ('M_prog', 'in_progress', ['commit', 'confirm', 'start']),
                              ('M_prog_round', 'in_progress', ['commit', 'confirm', 'start', 'commit_c']),
                              ('M_deliv', 'delivered', delivered), ('M_deliv_round', 'delivered', [*delivered, 'commit_c']),
                              ('M_adj', 'adjusting', [*delivered, 'reject']),
                              ('M_adj_round', 'adjusting', [*delivered, 'reject', 'commit_c']),
                              ('M_closed', 'closed', [*delivered, 'accept']), ('M_cancelled', 'cancelled', ['cancel'])):
        r.create(key, 'eo-dri', 'Mission', 'eo', {'title': f'合成 Mission {key}', 'goal_ref': r.ref(r.made['PG_anchor']),
                                                  'blocks': {'mission_plan': {'text': 'Play：合成打法。'}}}, state)
        r.act('eo-dri', 'world_assign', r.made[key], {'principal_id': pid['eo-owner']})
        r.walk(key, steps, mission)
    r.at['M_cand_wret.withdraw'] = r.act('eo-dri', 'world_confirm_mission', r.made['M_cand_wret'], {
        'outcome': 'withdrawn', 'supersedes_event_id': r.at['M_cand_wret.return']})['event_id']
    r.at['M_prog.marked'] = r.act('ceo', 'world_mark_core_battle', r.made['M_prog'])['event_id']

    # ================================================================ Task（挂在 M_est 下，Task DRI 是 eo-ic）
    task = {'assign': ('eo-owner', 'world_assign', {'principal_id': pid['eo-ic']}), 'start': ('eo-ic', 'world_start', {}),
            'deliver': ('eo-ic', 'world_deliver', {}), 'reject': ('eo-owner', 'world_reject', {}),
            'accept': ('eo-owner', 'world_accept', {}), 'cancel': ('eo-owner', 'world_cancel', {})}
    delivered = ['assign', 'start', 'deliver']
    for key, state, steps in (('T_unassigned', 'unassigned', []), ('T_assigned', 'assigned', ['assign']),
                              ('T_prog', 'in_progress', ['assign', 'start']), ('T_deliv', 'delivered', delivered),
                              ('T_deliv2', 'delivered', delivered), ('T_adj', 'adjusting', [*delivered, 'reject']),
                              ('T_closed', 'closed', [*delivered, 'accept']), ('T_cancelled', 'cancelled', ['assign', 'cancel']),
                              ('T_wd', 'in_progress', delivered)):
        r.create(key, 'eo-owner', 'Task', 'eo', {'title': f'合成 Task {key}', 'parent_ref': r.ref(r.made['M_est'])}, state)
        r.walk(key, steps, task)
    r.at['T_wd.withdraw'] = r.act('eo-ic', 'world_deliver', r.made['T_wd'], {
        'outcome': 'withdrawn', 'supersedes_event_id': r.at['T_wd.deliver']})['event_id']

    # ================================================================ Activity（挂在 T_prog 下，执行者是 exec-agent）
    activity = {'assign': ('eo-ic', 'world_assign', {'principal_id': pid['exec-agent']}),
                'start': ('exec-agent', 'world_start', {}),
                'deliver': ('exec-agent', 'world_deliver', {'content': {'text': '合成交付'}}),
                'reject': ('eo-ic', 'world_reject', {}), 'accept': ('eo-ic', 'world_accept', {}),
                'cancel': ('eo-ic', 'world_cancel', {})}
    delivered = ['assign', 'start', 'deliver']
    for key, state, steps in (('A_unassigned', 'unassigned', []), ('A_assigned', 'assigned', ['assign']),
                              ('A_prog', 'in_progress', ['assign', 'start']), ('A_deliv', 'delivered', delivered),
                              ('A_adj', 'adjusting', [*delivered, 'reject']), ('A_closed', 'closed', [*delivered, 'accept']),
                              ('A_cancelled', 'cancelled', ['cancel'])):
        r.create(key, 'eo-ic', 'Activity', 'eo', {'title': f'合成 Activity {key}', 'parent_ref': r.ref(r.made['T_prog'])}, state)
        r.walk(key, steps, activity)

    # ================================================================ Strategy：草稿里指定了一轮、已达成判断、已生效且开了带候选的一轮
    designate = ('ceo', 'world_assign_strategy_round', {'principal_ids': [pid['eo-dri']]})
    strategy = {'designate': designate, 'agree': ('eo-dri', 'world_agree_strategy', {}),
                'confirm': ('ceo', 'world_confirm_strategy', {'outcome': 'accepted'}),
                'designate_c': ('ceo', 'world_assign_strategy_round', {
                    'principal_ids': [pid['eo-dri']], 'payload': {'blocks': {'strategy_core': {'text': '候选：调整战略选择'}}}})}
    r.walk('S_main', ['designate'], strategy)
    for key, state, steps in (('S_agreed', 'agreed', ['designate', 'agree']),
                              ('S_effective', 'effective', ['designate', 'agree', 'confirm', 'designate_c'])):
        r.create(key, 'ceo', 'Strategy', 'company', {'title': f'合成战略 {key}', 'parent_ref': r.ref(company),
                                                     'blocks': {'strategy_core': {'text': f'合成：{key} 的战略选择。'}}}, state)
        r.walk(key, steps, strategy)

    # ================================================================ 问题：M_prog 的执行状态快照里七个问题组件，停在问题状态表的各状态
    scene = r.ref(r.made['M_prog'])
    sync = flow.record('eo-coagent', {'category': 'other', 'subject_refs': [scene],
                                      'occurred_at': utc(now - timedelta(hours=1)),
                                      'content': {'text': '合成：每周同步'}, **r.declared('eo-coagent', scene)})['result']
    carried = flow.refresh('eo-coagent', {
        'title': '合成：M_prog 周检', 'subject_ref': scene, 'as_of': utc(now - timedelta(minutes=50)),
        'payload_type': 'execution_state', 'source_event_refs': [f"event:{sync['event_id']}"],
        'blocks': {'issues': {'components': [
            {'id': cid, 'type': 'issue', 'text': f'合成问题 {cid}', 'attributes': {'core_question': f'{cid} 要不要处理？'}}
            for cid in ISSUES]}}}, r.declared('eo-coagent', scene)['declaration'])['result']
    r.made['issues_snapshot'], r.issues = carried['object_id'], {cid: f"{carried['ref']}#issues/{cid}" for cid in ISSUES}

    def issue(actor, kind, cid, params=None):
        body = flow.prepare(actor, flow.command(kind, {'issue_ref': r.issues[cid], **(params or {}),
                                                       **r.declared(actor, scene)}))
        result = flow.commit(actor, body)['result']
        r.at[f'{cid}.{kind[len("world_"):]}'] = result['event_id']
        return result

    route = {'to_principal_id': pid['eo-owner']}
    for cid, steps in (('iss-pending', ['raise']), ('iss-routed', ['raise', 'route']),
                       ('iss-owned', ['raise', 'route', 'own']), ('iss-forming', ['raise', 'route', 'return']),
                       ('iss-disposed', ['raise', 'route', 'own', 'dispose']), ('iss-delegated', ['raise', 'route'])):
        for step in steps:
            actor, kind, params = {
                'raise': ('eo-coagent', 'world_raise_issue', {}), 'route': ('eo-coagent', 'world_route_issue', route),
                'own': ('eo-owner', 'world_own_issue', {}), 'return': ('eo-coagent', 'world_return_issue', {}),
                'dispose': ('eo-owner', 'world_dispose_issue', {'disposition': 'no_action_close',
                                                                 'content': {'text': '合成：不处理'}})}[step]
            issue(actor, kind, cid, params)
    r.issue_states = {'iss-not-raised': 'not_raised', 'iss-pending': 'pending_routing', 'iss-routed': 'routed',
                      'iss-owned': 'owned', 'iss-forming': 'forming', 'iss-disposed': 'disposed',
                      'iss-delegated': 'routed'}

    # ================================================================ 其余几类快照、0.2 的委托（四个族，都给天枢）
    unit_scene = r.ref(r.made['unit_eo'])
    r.made['unit_state'] = flow.refresh('eo-coagent', {
        'title': '合成：E&O 单元状态', 'subject_ref': unit_scene, 'as_of': utc(now - timedelta(minutes=40)),
        'payload_type': 'unit_state', 'source_event_refs': [f"event:{sync['event_id']}"],
        'blocks': {'progress': {'text': '合成：单元进展'}}}, r.declared('eo-coagent', unit_scene)['declaration'])['result'][
        'object_id']
    strategy_scene = r.ref(r.made['S_main'])
    r.made['strategy_state'] = flow.refresh('tianshu', {
        'title': '合成：战略状态', 'subject_ref': strategy_scene, 'as_of': utc(now - timedelta(minutes=35)),
        'payload_type': 'strategy_state', 'source_event_refs': [f"event:{meeting['event_id']}"],
        'blocks': {'validity': {'text': '合成：战略仍然成立'}}}, r.declared('tianshu', strategy_scene)['declaration'])['result'][
        'object_id']
    until = utc(now + timedelta(days=1))
    for key, family, grantor in (('gate', 'gate', 'ceo'), ('assign', 'assign', 'eo-owner'),
                                 ('lifecycle', 'lifecycle', 'eo-ic'), ('issue', 'issue', 'eo-owner'),
                                 ('lifecycle_owner', 'lifecycle', 'eo-owner')):
        r.at[f'grant.{key}'] = flow.act(grantor, 'world_grant_delegation', {
            'delegate_principal_id': pid['tianshu'], 'families': [family], 'domain_ids': [f['domains']['eo']],
            'valid_until': until})['result']['event_id']
    # 天枢按 Mission DRI 的生命周期委托代记取消一个 Task：升级后同键重放，委托被 0.3 撤销以后拒绝（#174）。
    r.create('T_delegated', 'eo-owner', 'Task', 'eo', {'title': '合成 Task（代记取消）', 'parent_ref': r.ref(r.made['M_est'])},
             'cancelled')
    r.at['T_delegated.cancel'] = r.act('tianshu', 'world_cancel', r.made['T_delegated'], {'on_behalf_of': {
        'principal_id': pid['eo-owner'], 'external_record_id': 'synthetic:delegated-cancel',
        'external_confirmed_at': utc(now - timedelta(minutes=1))}}, keep='T_delegated.cancel')['event_id']
    # 升级前提交的几条 0.2 命令的请求体（不含凭证）另存一份在私有目录，供复核。
    private_json(h.private / 'pre-upgrade-0.2-commands.json', r.commands)

    # ================================================================ 对照 scope：一条到 Task 的 0.2 主干；0.1 的 scope 建一个 Company
    w.control_made = seed_control(w)
    w.legacy_made = w.lflow.create('ceo', 'Company', 'company', {'title': '0.1 合成公司'})['result']

    # ================================================================ 契约版本 auto 的客户端在升级前认出 0.2（agent_face 场景核对）
    before_upgrade(w)

    # ================================================================ 升级前读一遍
    w.before = read_all(r)
    states = {key: w.before['objects'][key]['records']['lifecycle']['status'] for key in r.intended}
    check('every_seeded_object_reads_its_intended_0_2_state',
          states == {key: state for key, (_, state) in r.intended.items()}
          and {(t, s) for t, s in r.intended.values()} | {('Issue', s) for s in r.issue_states.values()}
          == set(states_02()))
    open_issues = {item['component_id']: item['lifecycle']['status'] for item in w.before['open_issues']}
    check('every_0_2_issue_state_is_seeded',
          open_issues == {cid: state for cid, state in r.issue_states.items() if state not in ('not_raised', 'disposed')})
    versions = w.h.sql(f, 'SELECT DISTINCT contract_version FROM gov_world_events WHERE scope_id=%s', (scope,))
    bindings = w.h.sql(f, "SELECT DISTINCT contract_version FROM gov_object_protocol_bindings WHERE scope_id=%s", (scope,))
    check('the_rehearsal_scope_holds_only_0_2_rows_before_the_upgrade',
          [row['contract_version'] for row in versions] == [V02] and [row['contract_version'] for row in bindings] == [V02])
    control_policy = control_rows(h.env, w.control['scope_id'], 'SELECT content FROM gov_protocol_policies WHERE scope_id=%s '
                                  'AND domain_id IS NULL ORDER BY policy_seq DESC LIMIT 1', (w.control['scope_id'],))
    legacy_policy = control_rows(h.env, w.legacy['scope_id'], 'SELECT content FROM gov_protocol_policies WHERE scope_id=%s '
                                 'AND domain_id IS NULL ORDER BY policy_seq DESC LIMIT 1', (w.legacy['scope_id'],))
    check('the_control_scopes_are_installed_at_0_2_and_0_1',
          control_policy[0]['content']['default_contract_version'] == V02
          and legacy_policy[0]['content']['default_contract_version'] == V01
          and w.cflow.read('ceo', w.control_made['T_accept'])['records']['lifecycle']['status'] == 'delivered'
          and w.lflow.read('ceo', w.legacy_made['object_id'])['protocol']['interpretation_status'] == 'world_v0_1')


def seed_control(w):
    """对照 scope（一直留在 0.2）：公司、战略、单元、长期目标、周期目标、进行中的 Mission 与两条已交付的 Task。"""
    flow, pid = w.cflow, {key: actor['principal_id'] for key, actor in w.control['actors'].items()}

    def ref(oid):
        return f"{oid}@{flow.read('ceo', oid)['business']['version']}"

    def act(actor, kind, oid, params=None):
        return flow.commit(actor, flow.prepare(actor, flow.targeted(kind, oid, params or {})))['result']

    made = {'company': flow.create('ceo', 'Company', 'company', {'title': '对照公司（0.2）'})['result']['object_id']}
    made['strategy'] = flow.create('ceo', 'Strategy', 'company', {
        'title': '对照战略', 'parent_ref': ref(made['company']), 'blocks': {'responsibility_structure': {
            'text': '一个单元。', 'components': [{'id': 'eo', 'type': 'unit_entry', 'text': '对照单元'}]}}})['result']['object_id']
    made['unit'] = flow.create('ceo', 'ResponsibilityUnit', 'eo', {
        'title': '对照单元', 'unit_kind': 'domain', 'architecture_ref': f"{ref(made['strategy'])}#responsibility_structure/eo",
        'blocks': {'definition': {'text': '对照单元。'}}})['result']['object_id']
    act('ceo', 'world_assign', made['unit'], {'principal_id': pid['eo-dri']})
    made['ltg'] = flow.create('ceo', 'LongTermGoal', 'company', {
        'title': '对照公司长期目标', 'scope': 'company', 'horizon': '2030', 'parent_ref': ref(made['company'])})['result']['object_id']
    act('ceo', 'world_confirm_long_term_goal', made['ltg'], {'outcome': 'accepted'})
    made['unit_goal'] = flow.create('eo-dri', 'LongTermGoal', 'eo', {
        'title': '对照单元长期目标', 'scope': 'unit', 'horizon': '2029', 'parent_ref': ref(made['unit']),
        'goal_ref': ref(made['ltg'])})['result']['object_id']
    act('ceo', 'world_confirm_long_term_goal', made['unit_goal'], {'outcome': 'accepted'})
    made['goal'] = flow.create('eo-dri', 'PeriodGoal', 'eo', {
        'title': '对照周期目标', 'period': '2040-01', 'goal_ref': ref(made['unit_goal'])})['result']['object_id']
    act('eo-dri', 'world_commit_period_goal', made['goal'])
    act('ceo', 'world_confirm_period_goal', made['goal'], {'outcome': 'accepted'})
    made['mission'] = flow.create('eo-dri', 'Mission', 'eo', {
        'title': '对照 Mission', 'goal_ref': ref(made['goal']), 'blocks': {'mission_plan': {'text': 'Play：对照。'}}})[
        'result']['object_id']
    act('eo-dri', 'world_assign', made['mission'], {'principal_id': pid['eo-owner']})
    act('eo-owner', 'world_commit_mission', made['mission'])
    act('eo-dri', 'world_confirm_mission', made['mission'], {'outcome': 'accepted'})
    act('eo-owner', 'world_start', made['mission'])
    for key in ('T_accept', 'T_reject'):
        made[key] = flow.create('eo-owner', 'Task', 'eo', {'title': f'对照 Task {key}', 'parent_ref': ref(made['mission'])})[
            'result']['object_id']
        act('eo-owner', 'world_assign', made[key], {'principal_id': pid['eo-ic']})
        act('eo-ic', 'world_start', made[key])
        act('eo-ic', 'world_deliver', made[key])
    return made


def read_all(r):
    """演练 scope 里每个播种对象的读投影与事件，加 M_prog 上的未处置问题、列对象的对象头（按 id）。"""
    objects = {key: r.view(oid) for key, oid in r.made.items()}
    events = {key: r.flow.events(r.flow.reader, oid)['events'] for key, oid in r.made.items()}
    headers, cursor = {}, None
    while True:
        page = r.flow.clients[r.flow.reader].json(
            'GET', '/v1/world/objects?' + urlencode({'limit': 100, **({'cursor': cursor} if cursor else {})}))
        headers.update({item['object_id']: item for item in page['items']})
        cursor = page['next_cursor']
        if cursor is None:
            break
    return {'objects': objects, 'events': events, 'open_issues': objects['M_prog']['records']['open_issues'],
            'headers': headers}


def scope_counts(w, f):
    return w.h.sql(f, """SELECT (SELECT count(*) FROM gov_world_events WHERE scope_id=%s) AS events,
                                (SELECT count(*) FROM gov_action_receipts WHERE scope_id=%s) AS receipts,
                                (SELECT count(*) FROM gov_object_revisions WHERE scope_id=%s) AS revisions,
                                (SELECT count(*) FROM gov_objects WHERE scope_id=%s) AS objects""",
                   (f['scope_id'],) * 4)[0]


COUNTS = ('objects', 'states', 'open_rounds', 'formation_candidates', 'not_rebound')
CARRIED = ('M_cand', 'M_cand_wret', 'PG_cand')  # 形成期带候选的承诺（播种时承诺带候选、至今没确认也没退回）


def expected_upgrade(w):
    """按升级前经 HTTP 读到的状态与契约 0.3 第 1.3、1.4 节算出升级命令应报的计数与每个对象的映射（干跑的 mapping 形状）。"""
    r, before = w.rehearsal, w.before
    lifecycles = set(R02['lifecycles'])
    mapping = {}
    for key, oid in r.made.items():
        object_type = before['headers'][oid]['object_type']
        status = before['objects'][key]['records']['lifecycle']['status'] if object_type in lifecycles else None
        business = before['objects'][key].get('business') or {}
        mapping[oid] = {'object_id': oid, 'object_type': object_type, 'from_status': status,
                        'to_status': status and mapped(object_type, status), 'open_round': business.get('round') is not None,
                        'formation_candidate': key in CARRIED}
    states = Counter((item['object_type'], item['from_status'], item['to_status']) for item in mapping.values())
    return {'objects': len(mapping),
            'states': [{'object_type': t, 'from_status': s02, 'to_status': s03, 'count': n} for (t, s02, s03), n in
                       sorted(states.items(), key=lambda item: (item[0][0], item[0][1] or '', item[0][2] or ''))],
            'open_rounds': sum(item['open_round'] for item in mapping.values()),
            'formation_candidates': sum(item['formation_candidate'] for item in mapping.values()),
            'not_rebound': {V01: 0, V03: 0}, 'mapping': mapping}


def footprint(w, f):
    """控制面与绑定各表在这个 scope 里的行数与授权纪元（owner，只读）。"""
    tables = ('gov_method_profile_revisions', 'gov_protocol_policies', 'gov_activation_policies',
              'gov_protocol_support_registry', 'gov_protocol_control_events', 'gov_object_protocol_bindings')
    found = control_rows(w.h.env, f['scope_id'], 'SELECT ' + ', '.join(
        f'(SELECT count(*) FROM {table} WHERE scope_id=%(scope)s) AS {table}' for table in tables)
        + ', (SELECT auth_epoch FROM gov_scopes WHERE scope_id=%(scope)s) AS auth_epoch', {'scope': f['scope_id']})[0]
    return dict(found)


def upgrade(book, w):
    """原地升级（控制面，#174）：0.3 profile 的字节核对；升级命令经安装后的命令入口先干跑、再升级，计数与按 0.2 读出的状态
    算的一致，一个事务、一条控制面事件；别的版本、不是 0.2 的 scope、第二次升级被拒；升级的每一步留下的行；别的 scope 不动。"""
    check = book.check
    h, f, scope = w.h, w.f, w.f['scope_id']

    def rows(statement, *params):
        return control_rows(h.env, scope, statement, (scope, *params))

    def v03_profiles():
        return rows('SELECT * FROM gov_method_profile_revisions WHERE scope_id=%s AND revision=%s', PROFILE['revision'])

    def installs():
        return len([row for row in rows('SELECT event_type FROM gov_protocol_control_events WHERE scope_id=%s')
                    if row['event_type'] == 'install_profile'])

    others = {name: h.snapshot(fixture) for name, fixture in (('control', w.control), ('legacy', w.legacy))}
    before_installs = installs()
    other = h.private / f'world-registry-0.3-other-{uid()[:8]}.json'
    other.write_bytes(REGISTRY.read_bytes() + b'\n')
    install_profile_v03(h, w.source, scope, registry=other, expected_exit=2, expected_error_code='PROFILE_CONTENT_CONFLICT')
    check('a_0_3_profile_install_with_other_registry_bytes_is_refused_and_nothing_is_left_behind',
          v03_profiles() == [] and installs() == before_installs)
    other = h.private / f'tkos-world-0.3-other-{uid()[:8]}.md'
    other.write_bytes(CONTRACT.read_bytes() + b'\n')
    install_profile_v03(h, w.source, scope, contract=other, expected_exit=2, expected_error_code='PROFILE_CONTENT_CONFLICT')
    check('a_0_3_profile_install_with_other_contract_bytes_is_refused_and_nothing_is_left_behind',
          v03_profiles() == [] and installs() == before_installs)

    expected = expected_upgrade(w)
    book.metadata['expected_upgrade'] = {key: expected[key] for key in COUNTS}
    command = ['upgrade-world', '--scope', scope, '--to', V03]
    w.counts_before_upgrade = scope_counts(w, f)
    unchanged, kept = h.snapshot(f), footprint(w, f)
    dry = console(h, w.source, 'upgrade-world-dry-run', [*command, '--dry-run'], expected_exit=0)
    found = {item['object_id']: item for item in dry['mapping']}

    def without_round(mapping):
        return {oid: {key: value for key, value in item.items() if key != 'open_round'} for oid, item in mapping.items()}

    check('the_dry_run_counts_every_0_2_state_and_candidate_as_the_0_2_reads_say',
          {key: dry[key] for key in COUNTS if key != 'open_rounds'}
          == {key: expected[key] for key in COUNTS if key != 'open_rounds'}
          and without_round(found) == without_round(expected['mapping']) and dry['dry_run'] is True)
    check('a_dry_run_writes_nothing',
          h.snapshot(f) == unchanged and footprint(w, f) == kept and dry['control_event_id'] is None
          and dry['auth_epoch'] is None and set(dry['registries'].values()) == {None})

    adapter = ControlAdapter(h, w.source, CLI)
    adapter.cli('upgrade-world-0-1-scope', ['upgrade-world', '--scope', w.legacy['scope_id'], '--to', V03],
                expected_exit=2, expected_error_code='PROTOCOL_NOT_SUPPORTED')
    adapter.cli('upgrade-world-to-0-4', ['upgrade-world', '--scope', w.control['scope_id'], '--to', 'tkos.world/0.4'],
                expected_exit=2, expected_error_code='PROTOCOL_NOT_SUPPORTED')
    check('an_upgrade_to_another_version_or_of_a_scope_not_on_0_2_is_refused',
          all(h.snapshot(fixture) == others[name] for name, fixture in (('control', w.control), ('legacy', w.legacy))))

    report = console(h, w.source, 'upgrade-world', command, expected_exit=0)
    w.upgrade_report = report
    w.flow.contract = V03
    after = footprint(w, f)
    # 升级写下的每一行（profile、两条支持登记、创建策略、各域激活策略、追加的绑定、控制面事件，加推进了授权纪元的 scope 行）
    # 逐行取事务号：行数要对得上，事务号只有一个。
    xids = [row['xid'] for row in rows(
        "SELECT xmin::text AS xid FROM gov_method_profile_revisions WHERE scope_id=%s AND revision=%s", PROFILE['revision'])]
    for seq in report['registries'].values():
        xids += [row['xid'] for row in rows("SELECT xmin::text AS xid FROM gov_protocol_support_registry WHERE scope_id=%s "
                                            "AND protocol_id='tkos.world' AND registry_seq=%s", seq)]
    for item in report['creation_policies']:
        xids += [row['xid'] for row in rows("SELECT xmin::text AS xid FROM gov_protocol_policies WHERE scope_id=%s "
                                            "AND domain_id IS NOT DISTINCT FROM %s::uuid AND policy_seq=%s",
                                            item['domain_id'], item['policy_seq'])]
    for item in report['activation_policies']:
        xids += [row['xid'] for row in rows("SELECT xmin::text AS xid FROM gov_activation_policies WHERE scope_id=%s "
                                            "AND domain_id=%s AND policy_seq=%s", item['domain_id'], item['policy_seq'])]
    xids += [row['xid'] for row in rows("SELECT xmin::text AS xid FROM gov_object_protocol_bindings WHERE scope_id=%s "
                                        "AND detail->>'registration'='upgrade_world'")]
    xids += [row['xid'] for row in rows('SELECT xmin::text AS xid FROM gov_protocol_control_events WHERE scope_id=%s '
                                        'AND event_id=%s', report['control_event_id'])]
    xids += [row['xid'] for row in rows('SELECT xmin::text AS xid FROM gov_scopes WHERE scope_id=%s')]
    written = 1 + 2 + len(report['creation_policies']) + len(report['activation_policies']) + report['objects'] + 1 + 1
    check('the_upgrade_command_does_what_the_dry_run_computed_in_one_transaction',
          {key: report[key] for key in COUNTS} == {key: dry[key] for key in COUNTS} and report['dry_run'] is False
          and 'mapping' not in report and len(xids) == written and len(set(xids)) == 1
          and len(report['activation_policies']) == len(f['domains'])
          and {table: after[table] - kept[table] for table in after} == {
              'gov_method_profile_revisions': 1, 'gov_protocol_policies': 1, 'gov_activation_policies': len(f['domains']),
              'gov_protocol_support_registry': 2, 'gov_protocol_control_events': 1,
              'gov_object_protocol_bindings': report['objects'], 'auth_epoch': 1}
          and report['auth_epoch'] == after['auth_epoch'])
    event, = rows('SELECT * FROM gov_protocol_control_events WHERE scope_id=%s AND event_id=%s', report['control_event_id'])
    detail = {key: value for key, value in event['detail'].items() if key not in ('contract_version', 'reason')}
    check('the_upgrade_records_one_control_event_carrying_its_counts',
          (event['event_type'], event['actor'], event['detail']['contract_version']) == ('upgrade_world', 'control-cli', V03)
          and detail == {key: value for key, value in report.items()
                         if key not in ('ok', 'command', 'dry_run', 'control_event_id')}
          and event['detail']['reason'].strip() != '')
    # 带过去的一轮（契约 0.3 第 1.1 节第 5 步、第 1.4 节）：0.2 读投影 business.round 不为空的都算，Strategy 草稿里指定本轮开的、
    # 已达成判断还没确认的也在其中（第 10.1 节把指定本轮叫一轮）。
    opened = {oid for oid, item in expected['mapping'].items() if item['open_round']}
    made = w.rehearsal.made
    check('the_dry_run_and_the_upgrade_count_every_open_round_the_0_2_reads_show',
          dry['open_rounds'] == report['open_rounds'] == len(opened) == expected['open_rounds']
          and {oid for oid, item in found.items() if item['open_round']} == opened
          and {made['S_main'], made['S_agreed'], made['S_effective'], made['M_round'], made['PG_round']} <= opened)
    w.rebound = [row['object_id'] for row in w.h.sql(
        f, "SELECT object_id::text AS object_id FROM gov_object_protocol_bindings WHERE scope_id=%s AND binding_version=2 "
           "ORDER BY object_id", (scope,))]

    installed = v03_profiles()
    check('the_0_3_profile_is_pinned_to_the_contract_and_registry_bytes',
          [(row['schema_version'], row['canonical_hash']) for row in installed]
          == [('tkos.world-profile/0.3', PROFILE['canonical_hash'])]
          and installed[0]['content']['action_contract_ref']['content_sha256'] == hashlib.sha256(CONTRACT.read_bytes()).hexdigest()
          and installed[0]['content']['world_registry_ref']['content_sha256'] == hashlib.sha256(REGISTRY.read_bytes()).hexdigest()
          and report['profile'] == {'profile_id': PROFILE['profile_id'], 'revision': PROFILE['revision'],
                                    'canonical_hash': PROFILE['canonical_hash'], 'already_installed': False})
    support = json.loads(SUPPORT.read_text())
    registered = rows("SELECT * FROM gov_protocol_support_registry WHERE scope_id=%s AND protocol_id='tkos.world' "
                      "ORDER BY registry_seq")
    latest = {}
    for row in registered:
        latest[row['contract_version']] = row['content']
    check('the_0_3_support_registry_lists_only_the_implemented_actions_and_types',
          latest[V03] == support and support['can_write'] is True
          and support['actions'] == sorted(item['action'] for item in R03['actions'])
          and 'world_accept' not in support['actions'] and 'world_confirm_completion' in support['actions'])
    policies = rows('SELECT domain_id, content FROM gov_protocol_policies WHERE scope_id=%s ORDER BY policy_seq')
    scope_policy = [row for row in policies if row['domain_id'] is None][-1]['content']
    check('the_scope_creation_policy_defaults_to_world_0_3',
          (scope_policy['default_protocol'], scope_policy['default_contract_version']) == ('tkos.world', V03)
          and scope_policy['default_profile_ref'] == {'profile_id': PROFILE['profile_id'], 'revision': PROFILE['revision']}
          and not [row for row in policies if row['domain_id'] is not None])
    activation = rows('SELECT DISTINCT ON (domain_id) domain_id, content FROM gov_activation_policies WHERE scope_id=%s '
                      'ORDER BY domain_id, policy_seq DESC')
    expected_roles = action_roles(R03, support)
    check('every_domain_policy_opens_the_implemented_0_3_actions_and_neither_accept_nor_reject',
          {str(row['domain_id']) for row in activation} == set(f['domains'].values())
          and all(row['content']['action_roles'] == expected_roles and row['content']['contract_version'] == V03
                  for row in activation)
          and not {'world_accept', 'world_reject'} & set(expected_roles) and set(expected_roles) == set(support['actions']))
    check('the_0_2_support_registry_keeps_its_actions_with_writes_switched_off',
          latest[V02] == {**json.loads(SUPPORT_02.read_text()), 'can_write': False}
          and {'world_record_event', 'world_grant_delegation', 'world_raise_issue'} <= set(latest[V02]['actions']))
    bindings = w.h.sql(f, """SELECT object_id::text AS object_id, binding_version, contract_version, profile_revision,
                                   profile_canonical_hash, detail FROM gov_object_protocol_bindings WHERE scope_id=%s
                              ORDER BY object_id, binding_version""", (scope,))
    by_object = {}
    for row in bindings:
        by_object.setdefault(row['object_id'], []).append(
            (row['binding_version'], row['contract_version'], row['profile_revision'], row['profile_canonical_hash'],
             (row['detail'] or {}).get('registration')))
    objects = {row['object_id'] for row in w.h.sql(f, 'SELECT object_id::text AS object_id FROM gov_objects WHERE scope_id=%s',
                                                    (scope,))}
    check('every_object_bound_to_0_2_takes_the_next_binding_version_at_0_3_and_keeps_its_old_binding',
          set(w.rebound) == objects == set(by_object) == set(expected['mapping']) and len(objects) == report['objects']
          and all(rows_ == [(1, V02, PROFILE_02['revision'], PROFILE_02['canonical_hash'], None),
                            (2, V03, PROFILE['revision'], PROFILE['canonical_hash'], 'upgrade_world')]
                  for rows_ in by_object.values()))
    upgraded = h.snapshot(f)
    for dry_run in (True, False):
        console(h, w.source, f'upgrade-world-again-{"dry-run" if dry_run else "write"}',
                [*command, *(['--dry-run'] if dry_run else [])], expected_exit=2, expected_error_code='WORLD_ALREADY_UPGRADED')
    check('a_second_upgrade_is_refused_and_writes_nothing', h.snapshot(f) == upgraded and footprint(w, f) == after)
    check('the_other_scopes_are_untouched_by_the_upgrade',
          all(h.snapshot(fixture) == others[name] for name, fixture in (('control', w.control), ('legacy', w.legacy))))


def lifecycle_after(object_type, before):
    """按契约 0.3 第 1.3 节从升级前读到的生命周期推出升级后应读到的。"""
    status = mapped(object_type, before['status'])
    upgraded = None if status == before['status'] else {
        'contract_version': V02, 'status': before['status'], 'display_name': NAMES_02[object_type][before['status']],
        'event_id': before['event_id']}
    return {**before, 'status': status, 'display_name': NAMES_03[object_type][status], 'upgraded_from': upgraded}


def mapping(book, w):
    """升级后、任何 0.3 写入之前再读一遍：按对照表逐个核对；升级不记事件；一轮、正式内容指针、版本与事件原样；读侧标出升级前
    的状态。另按 0.2 读出的状态算出干跑应得的计数，记在报告里（干跑命令随 #174）。"""
    check = book.check
    r, f = w.rehearsal, w.f
    after = read_all(r)
    w.after_upgrade = after
    by_state = {}
    for key, (object_type, state) in r.intended.items():
        by_state.setdefault((object_type, state), []).append(key)
    for object_type, state in states_02():
        if object_type == 'Issue':
            continue
        keys = by_state[(object_type, state)]
        check(mapping_check(object_type, state),
              all(after['objects'][key]['records']['lifecycle']
                  == lifecycle_after(object_type, w.before['objects'][key]['records']['lifecycle']) for key in keys))
    before_issues = {item['component_id']: item for item in w.before['open_issues']}
    after_issues = {item['component_id']: item for item in after['open_issues']}
    for state in (s['id'] for s in R02['issue']['lifecycle']['states']):
        cids = [cid for cid, s in r.issue_states.items() if s == state]
        if state in ('not_raised', 'disposed'):  # 没提出的与已处置的不在 open_issues 里，升级后也不在
            held = all(cid not in before_issues and cid not in after_issues for cid in cids)
        else:
            held = all({key: after_issues[cid].get(key) for key in before_issues[cid]} == before_issues[cid]
                       and after_issues[cid]['lifecycle']['status'] == state for cid in cids)
        check(mapping_check('Issue', state), held and bool(cids))
    counts = scope_counts(w, f)
    check('the_upgrade_writes_no_world_event_and_no_receipt', counts == w.counts_before_upgrade)
    same = ('version', 'revision_id', 'object_version', 'round', 'formal')
    snapshots = {key for key, view in w.before['objects'].items() if 'business' not in view}  # 快照读回不分三组

    def bare(view):
        return {key: value for key, value in view.items() if key not in ('protocol', 'blocks')}

    check('every_open_round_and_formal_pointer_reads_the_same_after_the_upgrade',
          all({k: after['objects'][key]['business'].get(k) for k in same}
              == {k: w.before['objects'][key]['business'].get(k) for k in same} for key in r.made if key not in snapshots)
          and all(bare(after['objects'][key]) == bare(w.before['objects'][key])
                  and content(after['objects'][key]['blocks']) == content(w.before['objects'][key]['blocks'])
                  for key in snapshots) and len(snapshots) == 5
          and all(content(after['objects'][key]['business']['blocks']) == content(w.before['objects'][key]['business']['blocks'])
                  for key in r.made if key not in snapshots)
          and all(after['objects'][key]['business']['round'] is not None
                  for key in ('M_round', 'M_prog_round', 'M_deliv_round', 'M_adj_round', 'PG_round', 'S_main', 'S_agreed',
                              'S_effective')))
    check('the_events_of_every_object_read_the_same_after_the_upgrade_each_by_its_own_version',
          all(after['events'][key] == w.before['events'][key] for key in r.made)
          and {(e['kind'], e['class'], e['action']) for e in after['events']['M_closed']
               if e['event_id'] == r.at['M_closed.accept']} == {('accept', 'lifecycle', 'world_accept')}
          and {(e['kind'], e['action']) for e in after['events']['T_adj']
               if e['event_id'] == r.at['T_adj.reject']} == {('reject', 'world_reject')})
    check('every_rebound_object_reads_as_world_0_3',
          all((view['protocol']['interpretation_status'], view['protocol']['contract_version']) == ('world_v0_3', V03)
              for view in after['objects'].values()))
    headers = after['headers']
    check('the_list_header_names_the_pre_upgrade_state',
          {headers[r.made[key]]['contract_version'] for key in r.made if r.made[key] in headers} == {V03}
          and all(headers[r.made[key]]['lifecycle'] == after['objects'][key]['records']['lifecycle']
                  for key in ('M_deliv', 'M_adj', 'T_deliv', 'T_adj', 'A_deliv', 'A_adj', 'M_est', 'T_closed')))
    response = w.flow.context(w.flow.reader, r.made['M_deliv'], {'question': '进展到哪了'})
    deliver = r.at['M_deliv.deliver']
    check('the_context_names_the_pre_upgrade_state',
          response['contract_version'] == V03
          and (f'生命周期：进行中（事件 `event:{deliver}`），升级前（{V02}）：已交付（事件 `event:{deliver}`）'
               in response['context_pack']['markdown'])
          and response['context_pack']['layers'][0]['object']['lifecycle']['upgraded_from']['status'] == 'delivered')
