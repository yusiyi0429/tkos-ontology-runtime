"""tkos.world/0.3 的状态表逐格（票 #176 场景 7）：按 0.3 登记 ``lifecycles`` 与 ``issue.lifecycle`` 的每一行各走一遍，定义同 0.2
（acceptance/world_v02/state_cells.py，照它复制再改）。

每一行一个新主体（对象，或 Issue 的一个新问题组件），在升级后的演练 scope 里按 0.3 新建、经 HTTP 推到这一行的起始状态，然后
三条检查：
- 拒绝：同一动作由不是这一行「谁记」的人记，FORBIDDEN，prepare 与 commit 两个入口上 scope 的库快照都不变；
- 进入：由「谁记」记下，读回进入状态与推出它的事件（自环：状态与推出它的事件都不变）；
- 幂等：同键重放返回原回执、这张回执只有一条事件、状态不变；换键再记一次不再推进状态——进入状态有同一动作的自环就照记
  （状态与推出事件不变），否则 INVALID_STATE（关注标记只标一次、同一人对同一内容只记一条 Agreement）。

每个动作第一次出现的那一行，进入之前另由「谁记」在同一条命令上只改版本或引用：错期望版本、目标不是最新修订、内容引用不存在
的版本各被拒一次。

与 0.2 的不同：一行可以带多个守卫（``guards``）；重开与确认治理点变更的记录者是合成类别 self_or_parent；Task 开始前要确认 Task
计划；Mission 承诺要带 Task 全景；Task、Mission 由对象 DRI 带证据确认完成，Activity 交付即关闭；重开引用证据或问题；确认治理点
变更要 Task 计划确认过、引用治理点并带四项说明；确认 Task 改动要有待确认的改动。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from .fixture import utc
from .matrix import cell_check, tables
from .rehearsal import AGENTS, EVIDENCE

REASON = {'text': '最低理由：0.3 状态表逐格（#176）。'}
EXPLANATION = {'purpose': '逐格：上线前由人把关', 'evidence': '逐格：已有自动化回归记录', 'residual_risk': '逐格：边界场景没人看',
               'fallback': '逐格：出问题回滚到上一版'}
# 各类型动作的「谁记」（按状态表的 by 取演练 scope 里的人），与记录者不符的人（拒绝那一格用）。
RIGHT = {
    # 确认治理点变更（self_or_parent）：治理点没写判断人，有权的是 Task DRI。
    'Task': {'world_assign': 'eo-owner', 'world_confirm_task_plan': 'eo-ic', 'world_start': 'eo-ic',
             'world_confirm_completion': 'eo-ic', 'world_reopen': 'eo-owner', 'world_cancel': 'eo-owner',
             'world_confirm_checkpoint_change': 'eo-ic', 'world_confirm_task_change': 'eo-owner'},
    'Activity': {'world_assign': 'eo-ic', 'world_start': 'exec-agent', 'world_deliver': 'exec-agent',
                 'world_reopen': 'eo-ic', 'world_cancel': 'eo-ic'},
    # 重开是 self_or_parent：Task 的由 Mission DRI（上一级）记，Mission 的由 Mission DRI 本人记，两支各走一次。
    'Mission': {'world_commit_mission': 'eo-owner', 'world_confirm_mission': 'eo-dri', 'world_reconfirm_mission': 'eo-dri',
                'world_start': 'eo-owner', 'world_confirm_completion': 'eo-owner', 'world_reopen': 'eo-owner',
                'world_cancel': 'eo-dri', 'world_mark_core_battle': 'ceo'},
    'PeriodGoal': {'world_commit_period_goal': 'eo-dri', 'world_confirm_period_goal': 'ceo',
                   'world_reconfirm_period_goal': 'ceo', 'world_confirm_review': 'ceo', 'world_cancel': 'ceo'},
    'LongTermGoal': {'world_confirm_long_term_goal': 'ceo', 'world_reconfirm_long_term_goal': 'ceo', 'world_cancel': 'ceo'},
    'Strategy': {'world_assign_strategy_round': 'ceo', 'world_agree_strategy': 'eo-dri', 'world_confirm_strategy': 'ceo',
                 'world_reconfirm_strategy': 'ceo'},
    'Issue': {'world_raise_issue': 'eo-coagent', 'world_route_issue': 'eo-coagent', 'world_own_issue': 'eo-owner',
              'world_dispose_issue': 'eo-owner', 'world_return_issue': 'eo-coagent'},
}
WRONG = {
    # parent 的动作给对象自己的责任人记，self 的给上一级的责任人记；Mission DRI 持 IC，但不是这个 Task 的 Task DRI。
    # 重开、确认治理点变更（self_or_parent）与确认 Task 改动（parent）给单元里另一位 Mission DRI：持 IC、OWNER，策略放行，
    # 但既不是 Task DRI，也不是它的 Mission DRI。
    'Task': {'world_assign': 'eo-ic', 'world_confirm_task_plan': 'eo-owner', 'world_start': 'eo-owner',
             'world_confirm_completion': 'eo-owner', 'world_reopen': 'eo-owner2', 'world_cancel': 'eo-ic',
             'world_confirm_checkpoint_change': 'eo-owner2', 'world_confirm_task_change': 'eo-owner2'},
    # Activity 的上一级是 Task DRI：parent 的动作给 Mission DRI（再上一级）记，self 的给 Task DRI 记。
    'Activity': {'world_assign': 'eo-owner', 'world_start': 'eo-ic', 'world_deliver': 'eo-ic',
                 'world_reopen': 'eo-owner', 'world_cancel': 'eo-owner'},
    # 承诺、确认完成只由它的 Mission DRI 本人；开始不由 RU DRI；RU DRI 的动作不由 Mission DRI；重开不由单元里另一位 Mission DRI。
    'Mission': {'world_commit_mission': 'eo-owner2', 'world_confirm_mission': 'eo-owner', 'world_reconfirm_mission': 'eo-owner',
                'world_start': 'eo-dri', 'world_confirm_completion': 'eo-dri', 'world_reopen': 'eo-owner2',
                'world_cancel': 'eo-owner', 'world_mark_core_battle': 'eo-dri'},
    'PeriodGoal': {'world_commit_period_goal': 'eo-ic', 'world_confirm_period_goal': 'eo-dri',
                   'world_reconfirm_period_goal': 'eo-dri', 'world_confirm_review': 'eo-dri', 'world_cancel': 'eo-dri'},
    'LongTermGoal': {'world_confirm_long_term_goal': 'eo-dri', 'world_reconfirm_long_term_goal': 'eo-dri',
                     'world_cancel': 'eo-dri'},
    # 指定本轮只由 Strategy 的责任人（公司域的 IC 策略放行，不是责任人）；Agreement 只由本轮被指定的人。
    'Strategy': {'world_assign_strategy_round': 'company-ic', 'world_agree_strategy': 'ops-dri',
                 'world_confirm_strategy': 'eo-dri', 'world_reconfirm_strategy': 'eo-dri'},
    # 提出与路由不由 Mission 主干以外的人（Task DRI）；承接、处置、退回不由单元里另一位 Mission DRI。
    'Issue': {'world_raise_issue': 'eo-ic', 'world_route_issue': 'eo-ic', 'world_own_issue': 'eo-owner2',
              'world_dispose_issue': 'eo-owner2', 'world_return_issue': 'eo-owner2'},
}


def repeats(object_type, row):
    """换键再记一次是否照记：进入状态有同一动作、同一结果与处置的自环，且不受「只标一次」「同一人对同一内容只记一条
    Agreement」「改动确认过就没有待确认的改动」所限——这几条守卫由记下的这一条自己变成不成立。否则应被拒（INVALID_STATE）。"""
    if {'once', 'task_change_pending'} & set(row['guards']) or row['action'] == 'world_agree_strategy':
        return False
    return any(item['from'] == item['to'] == row['to'] and item['action'] == row['action']
               and item['outcome'] == row['outcome'] and item['disposition'] == row['disposition']
               for item in tables()[object_type]['transitions'])


def state_cells(book, h, w):
    check = book.check
    r, flow, f = w.rehearsal, w.flow, w.f
    made, who = r.made, r.pid
    scope = f['scope_id']
    periods = iter(f'{year}-{month:02d}' for year in (2050, 2051) for month in range(1, 13))
    now = datetime.now(timezone.utc)

    def view(oid):
        return flow.read(flow.reader, oid)

    def life(oid):
        found = view(oid)['records']['lifecycle']
        return {'status': found['status'], 'event_id': found['event_id']}

    def ref(oid):
        return f"{oid}@{view(oid)['business']['version']}"

    def act(actor, kind, oid, params=None, target=None):
        return flow.commit(actor, flow.prepare(actor, flow.targeted(kind, oid, params or {}, target)))['result']

    def events_of(receipt):
        return flow.rows('SELECT event_id FROM gov_world_events WHERE scope_id=%s AND action_id=%s',
                         (scope, receipt['receipt_id']))

    def declared(actor, scene):
        if actor not in AGENTS:
            return {}
        return {'declaration': {'scene': scene, 'trigger': '0.3 状态表逐格（#176）', 'human_acceptance': {'required': False}}}

    source = flow.record('ceo', {'category': 'meeting', 'subject_refs': [ref(made['company'])],
                                 'occurred_at': utc(now - timedelta(seconds=90)),
                                 'content': {'text': '0.3 状态表逐格的经营复盘会（#176）'}})['result']
    cite = {'text': '依据见引用（#176）。', 'refs': [f"event:{source['event_id']}"]}

    def snapshot(actor, oid, payload_type, as_of, blocks):
        """写一条带独有周期的快照，返回回执结果另加以它为目标时用的 target（期望版本取列对象头）。"""
        period = next(periods)
        written = flow.refresh(actor, {
            'title': f'0.3 状态表逐格 {payload_type} {period}', 'subject_ref': ref(oid), 'as_of': utc(as_of),
            'period': period, 'payload_type': payload_type, 'source_event_refs': [f"event:{source['event_id']}"],
            'blocks': blocks}, declared(actor, ref(oid)).get('declaration'))['result']
        header, = flow.clients[flow.reader].json(
            'GET', '/v1/world/objects?' + urlencode({'type': 'StateSnapshot', 'period': period}))['items']
        written['target'] = {'object_id': written['object_id'], 'revision_id': written['revision_id'],
                             'expected_version': header['object_version']}
        return written

    driven = set()

    def stale_or_unresolved(actor, kind, body, cited, read, before):
        """一个动作第一次出现时，由「谁记」在这一格本来就能记的那条命令上只改版本或引用：错期望版本 VERSION_CONFLICT、
        目标不是最新修订 STALE_DEPENDENCY、内容引用不存在的版本 INVALID_REQUEST，库快照与状态都不变。没有目标的动作
        （Issue）把期望版本写在 expected_versions 里；指派与指定本轮不带内容。"""
        prepared = flow.prepare(actor, body(actor))
        if prepared.get('target'):
            prepared['target'] = {**prepared['target'], 'expected_version': prepared['target']['expected_version'] + 5}
        else:
            prepared['expected_versions'] = [{'object_id': cited, 'expected_version': 99}]
        flow.deny(actor, prepared, codes={'VERSION_CONFLICT'}, prepare=False)
        check(f'{kind}_with_a_wrong_expected_version_is_refused', read() == before)
        sent = body(actor)
        if sent.get('target'):  # 目标修订写成演练 scope 主战略的修订（不是这个对象的最新修订），期望版本照旧
            sent['target'] = {**sent['target'], 'revision_id': w.after_upgrade['objects']['S_main']['business']['revision_id']}
            # 确认治理点变更的 checkpoint_ref 钉在目标那一版：目标修订换掉以后它就不指向目标了，参数错先于过期（#171）。
            codes = {'STALE_DEPENDENCY', 'INVALID_REQUEST'} if 'checkpoint_ref' in sent['params'] else {'STALE_DEPENDENCY'}
            flow.deny(actor, sent, codes=codes, prepare=False)
            check(f'{kind}_whose_target_is_not_the_latest_revision_is_refused', read() == before)
        if kind not in ('world_assign', 'world_assign_strategy_round'):
            sent = body(actor)
            content = sent['params'].get('content') or {'text': '依据见引用（#176）。'}
            sent['params']['content'] = {**content, 'refs': [f'{cited}@99']}
            flow.deny(actor, sent, codes={'INVALID_REQUEST'})
            check(f'{kind}_citing_an_unknown_version_is_refused', read() == before)

    def run_row(object_type, row, body, read, entered=lambda receipt: True, cited=None):
        """一行的三条检查。body(actor) 给出这条命令（每次新的幂等键），read() 读回 {status, event_id}；cited 是
        引用不存在的版本时用的对象。"""
        right, wrong = RIGHT[object_type][row['action']], WRONG[object_type][row['action']]
        if object_type == 'Issue' and row['action'] == 'world_return_issue' and row['from'] == 'owned':
            right = 'eo-owner'  # 已承接时由承接人本人退回，已路由时由路由者（Co-Agent）退回
        name = lambda kind: cell_check(object_type, row, kind)  # noqa: E731
        before = read()
        assert before['status'] == row['from'], (object_type, row, before)
        flow.deny(wrong, body(wrong), codes={'FORBIDDEN'})
        check(name('refused'), read() == before)
        if row['action'] not in driven:
            driven.add(row['action'])
            stale_or_unresolved(right, row['action'], body, cited, read, before)

        prepared = flow.prepare(right, body(right))
        receipt = flow.commit(right, prepared)
        after = read()
        if row['from'] == row['to']:
            producer = before['event_id']
        elif object_type == 'Issue' and row['to'] == 'disposed':
            producer = None  # 已处置的问题不在读投影的 open_issues 里
        else:
            producer = receipt['result']['event_id']
        check(name('enter'), after == {'status': row['to'], 'event_id': producer} and entered(receipt)
              and receipt['result']['contract_version'] == 'tkos.world/0.3')

        replay = flow.commit(right, deepcopy(prepared))
        replayed = replay['receipt_id'] == receipt['receipt_id'] and len(events_of(receipt)) == 1 and read() == after
        if repeats(object_type, row):
            flow.commit(right, flow.prepare(right, body(right)))
        else:
            flow.deny(right, body(right), codes={'INVALID_STATE'})
        check(name('idempotent'), replayed and read() == after)

    def object_rows(object_type, new, path, params):
        """对象的各行：new(row) 建一个新对象，path(row) 是推到起始状态的步骤 [(人, 动作, 参数)]，params(row, oid) 是这一行
        的参数。"""
        for row in tables()[object_type]['transitions']:
            oid = new(row)
            for actor, kind, step in path(row):
                act(actor, kind, oid, {**step, **(declared(actor, f'{oid}@1') if kind != 'world_assign' else {})})
            target = None
            if row['action'] == 'world_confirm_review':  # 目标是以周期目标为主体的期末快照
                closing = snapshot('eo-dri', oid, 'goal_state', now - timedelta(seconds=30),
                                   {'progress': {'text': '期末（0.3 状态表逐格）'}})
                target, subject = closing['target'], closing['object_id']
            else:
                subject = oid

            def body(actor, row=row, oid=oid, subject=subject, target=target):
                extra = declared(actor, f'{oid}@1') if row['action'] != 'world_assign' else {}
                return flow.targeted(row['action'], subject, {**params(row, oid), **extra}, target)

            run_row(object_type, row, body, lambda oid=oid: life(oid), cited=oid)

    def row_params(row, oid=None):
        if row['action'] == 'world_confirm_completion':
            return {'content': EVIDENCE}
        if row['action'] == 'world_reopen':
            return {'content': cite}
        if row['action'] == 'world_confirm_checkpoint_change':  # 治理点钉在请求目标那一版
            return {'checkpoint_ref': f'{ref(oid)}#task_plan/gp-cell', 'explanation': EXPLANATION}
        return {'outcome': row['outcome']} if row['outcome'] else {}

    # ================================================================ 公共的锚定对象（演练 scope 里已有已确认的公司复盘）
    goal_ltg = flow.create('eo-dri', 'LongTermGoal', 'eo', {
        'title': '0.3 状态表逐格的单元长期目标', 'scope': 'unit', 'horizon': '2032',
        'parent_ref': ref(made['unit_eo']), 'goal_ref': ref(made['LTG_company'])})['result']['object_id']
    act('ceo', 'world_confirm_long_term_goal', goal_ltg, {'outcome': 'accepted'})

    def period_goal(title):
        return flow.create('eo-dri', 'PeriodGoal', 'eo', {'title': title, 'period': next(periods), 'goal_ref': ref(goal_ltg),
                                                         'review_ref': r.review_ref})['result']['object_id']

    anchor = period_goal('0.3 状态表逐格的周期目标')
    act('eo-dri', 'world_commit_period_goal', anchor)
    act('ceo', 'world_confirm_period_goal', anchor, {'outcome': 'accepted'})

    def mission(title):
        oid = flow.create('eo-dri', 'Mission', 'eo', {'title': title, 'goal_ref': ref(anchor), 'blocks': {
            'mission_plan': {'text': 'Play：0.3 状态表逐格。'},
            'execution_plan': {'components': [{'id': 'task-cell', 'type': 'plan_item', 'text': '逐格 Task',
                                               'attributes': {'responsible': who['eo-ic']}}]}}})['result']['object_id']
        act('eo-dri', 'world_assign', oid, {'principal_id': who['eo-owner']})
        return oid

    # ================================================================ Mission
    commit, confirm = ('eo-owner', 'world_commit_mission', {}), ('eo-dri', 'world_confirm_mission', {'outcome': 'accepted'})
    start = ('eo-owner', 'world_start', {})
    complete = ('eo-owner', 'world_confirm_completion', {'content': EVIDENCE})
    ladder = {'draft': [], 'committed': [commit], 'established': [commit, confirm],
              'in_progress': [commit, confirm, start], 'closed': [commit, confirm, start, complete]}
    object_rows('Mission', lambda row: mission(f"逐格 Mission（{row['from']}）"), lambda row: ladder[row['from']],
                row_params)

    # ================================================================ Task 与 Activity
    # Task 挂在一条已指派 Mission DRI 的 Mission 下；Activity 挂在一条指派给 eo-ic 的 Task 下，由执行 Agent 执行。
    above = {'Task': mission('逐格 Task 的上级 Mission')}
    above['Activity'] = flow.create('eo-owner', 'Task', 'eo', {'title': '逐格 Activity 的上级 Task',
                                                              'parent_ref': ref(above['Task'])})['result']['object_id']
    act('eo-owner', 'world_assign', above['Activity'], {'principal_id': who['eo-ic']})
    assign = ('eo-owner', 'world_assign', {'principal_id': who['eo-ic']})
    plan, task_start = ('eo-ic', 'world_confirm_task_plan', {}), ('eo-ic', 'world_start', {})
    change = ('eo-ic', 'world_revise_object', {'payload': {'blocks': {'definition': {'components': [
        {'id': 'out-cell', 'type': 'outcome', 'text': '逐格：改后的工作结果'}]}}}})
    task_steps = {'unassigned': [], 'assigned': [assign], 'in_progress': [assign, plan, task_start],
                  'closed': [assign, plan, task_start, ('eo-ic', 'world_confirm_completion', {'content': EVIDENCE})]}

    def task_path(row):
        """开始与确认治理点变更要 Task 计划确认过（守卫 task_plan_confirmed）；确认 Task 改动另要计划确认之后改了工作结果
        （守卫 task_change_pending）。已指派时补上计划确认，进行中的推到那里时已经确认过。"""
        steps = task_steps[row['from']]
        if row['from'] == 'assigned' and ({'task_plan_confirmed', 'task_change_pending'} & set(row['guards'])):
            steps = [*steps, plan]
        if 'task_change_pending' in row['guards']:
            steps = [*steps, change]
        return steps

    object_rows('Task', lambda row: flow.create('eo-owner', 'Task', 'eo', {
        'title': f"逐格 Task（{row['from']}）", 'parent_ref': ref(above['Task']),
        'blocks': {'task_plan': {'components': [{'id': 'gp-cell', 'type': 'governance_point', 'text': '逐格：上线前评审'}]}}})[
        'result']['object_id'], task_path,
        lambda row, oid: {'principal_id': who['eo-ic']} if row['action'] == 'world_assign' else row_params(row, oid))
    a_assign = ('eo-ic', 'world_assign', {'principal_id': who['exec-agent']})
    a_start, a_deliver = ('exec-agent', 'world_start', {}), ('exec-agent', 'world_deliver', {'content': {'text': '逐格交付'}})
    activity_steps = {'unassigned': [], 'assigned': [a_assign], 'in_progress': [a_assign, a_start],
                      'closed': [a_assign, a_start, a_deliver]}
    object_rows('Activity', lambda row: flow.create('eo-ic', 'Activity', 'eo', {
        'title': f"逐格 Activity（{row['from']}）", 'parent_ref': ref(above['Activity'])})['result']['object_id'],
        lambda row: activity_steps[row['from']],
        lambda row, oid: {'principal_id': who['exec-agent']} if row['action'] == 'world_assign' else row_params(row))

    # ================================================================ 周期目标与长期目标
    pg_commit, pg_confirm = ('eo-dri', 'world_commit_period_goal', {}), ('ceo', 'world_confirm_period_goal',
                                                                          {'outcome': 'accepted'})
    pg_ladder = {'draft': [], 'committed': [pg_commit], 'confirmed': [pg_commit, pg_confirm]}
    object_rows('PeriodGoal', lambda row: period_goal(f"逐格周期目标（{row['from']}）"),
                lambda row: pg_ladder[row['from']], row_params)
    ltg_ladder = {'draft': [], 'confirmed': [('ceo', 'world_confirm_long_term_goal', {'outcome': 'accepted'})]}
    object_rows('LongTermGoal', lambda row: flow.create('eo-dri', 'LongTermGoal', 'eo', {
        'title': f"逐格长期目标（{row['from']}）", 'scope': 'unit', 'horizon': '2033',
        'parent_ref': ref(made['unit_eo']), 'goal_ref': ref(made['LTG_company'])})['result']['object_id'],
        lambda row: ltg_ladder[row['from']], row_params)

    # ================================================================ Strategy（每行一个新的草稿 Strategy）
    def designate(*people):
        return ('ceo', 'world_assign_strategy_round', {'principal_ids': [who[p] for p in people]})

    agreed = [designate('eo-dri'), ('eo-dri', 'world_agree_strategy', {})]
    effective = agreed + [('ceo', 'world_confirm_strategy', {'outcome': 'accepted'})]

    def strategy_path(row):
        if row['action'] == 'world_agree_strategy':  # 本轮未齐：两人里先记一条；本轮补齐：只指定一人
            return [designate('eo-dri', 'agents-dri')] if 'round_incomplete' in row['guards'] else [designate('eo-dri')]
        return {'draft': [], 'agreed': agreed, 'effective': effective}[row['from']]

    def strategy_params(row, oid):
        if row['action'] == 'world_assign_strategy_round':
            return {'principal_ids': [who['eo-dri']]}
        return {'outcome': row['outcome']} if row['outcome'] else {}

    object_rows('Strategy', lambda row: flow.create('ceo', 'Strategy', 'company', {
        'title': f"逐格 Strategy（{row['from']}）", 'parent_ref': ref(made['company']),
        'blocks': {'strategy_core': {'text': '0.3 逐格验收用的战略选择。'}}})['result']['object_id'],
        strategy_path, strategy_params)

    # ================================================================ Issue（每行一个新的问题组件）
    carrier = mission('逐格 Issue 的主受影响 Mission')
    for step in (commit, confirm, start):
        act(step[0], step[1], carrier, step[2])
    scene = ref(carrier)
    sync = flow.record('eo-coagent', {'category': 'other', 'subject_refs': [scene],
                                      'occurred_at': utc(now - timedelta(seconds=20)),
                                      'content': {'text': '逐格 Issue 的每周同步'}, **declared('eo-coagent', scene)})['result']
    issue_rows = tables()['Issue']['transitions']
    carried = flow.refresh('eo-coagent', {
        'title': '0.3 逐格 Issue 快照', 'subject_ref': scene, 'as_of': utc(now - timedelta(seconds=10)),
        'payload_type': 'execution_state', 'source_event_refs': [f"event:{sync['event_id']}"],
        'blocks': {'issues': {'components': [
            {'id': f'cell-{n:02d}', 'type': 'issue', 'text': f'逐格问题 {n}',
             'attributes': {'core_question': f'逐格问题 {n} 要不要处理？'}} for n in range(len(issue_rows))]}}},
        declared('eo-coagent', scene)['declaration'])['result']

    def issue_command(actor, kind, issue_ref, params=None):
        return flow.command(kind, {'issue_ref': issue_ref, **(params or {}), **declared(actor, scene)})

    def issue_life(cid, raised):
        entry = {item['component_id']: item for item in view(carrier)['records']['open_issues']}.get(cid)
        if entry is not None:
            return {'status': entry['lifecycle']['status'], 'event_id': entry['lifecycle']['event_id']}
        return {'status': 'disposed' if raised['yes'] else 'not_raised', 'event_id': None}

    raise_ = ('eo-coagent', 'world_raise_issue', {})
    route = ('eo-coagent', 'world_route_issue', {'to_principal_id': who['eo-owner']})
    issue_ladder = {'not_raised': [], 'pending_routing': [raise_], 'routed': [raise_, route],
                    'owned': [raise_, route, ('eo-owner', 'world_own_issue', {})],
                    'forming': [raise_, route, ('eo-coagent', 'world_return_issue', {})]}
    for n, row in enumerate(issue_rows):
        cid = f'cell-{n:02d}'
        issue_ref = f"{carried['ref']}#issues/{cid}"
        for actor, kind, params in issue_ladder[row['from']]:
            flow.commit(actor, flow.prepare(actor, issue_command(actor, kind, issue_ref, params)))
        if row['disposition']:
            params = {'disposition': row['disposition'], 'content': REASON}
        elif row['action'] == 'world_route_issue':  # 已路由时改路由给 RU DRI
            params = {'to_principal_id': who['eo-dri' if row['from'] == 'routed' else 'eo-owner']}
        else:
            params = {}
        raised = {'yes': row['from'] != 'not_raised'}
        run_row('Issue', row,
                lambda actor, kind=row['action'], issue_ref=issue_ref, params=params:
                    issue_command(actor, kind, issue_ref, params),
                lambda cid=cid, raised=raised: issue_life(cid, raised),
                lambda receipt, row=row: receipt['result']['issue']['status'] == row['to'], cited=carrier)
