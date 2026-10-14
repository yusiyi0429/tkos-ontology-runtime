"""计划改动的规则（票 #176，#170、#171 合入后补；契约 0.3 第 3.2、9.1、9.2、10.4、10.5、12、15.1 节，决 0.3-3 至 0.3-6）。

- DRI 维护块（Mission 计划）：草稿时同正式块；已承诺时 409；成立后只有 Mission DRI 本人直接修订，RU DRI、CEO、下级责任人与
  Agent 都是 403。一轮的候选可以带 Mission 计划与 Task 全景，确认接受时写回，写回的修订是新的基线。
- 基线：最近一次立项确认（接受）、再确认 Mission 或一轮写回钉住的版本，0.2 的立项确认也算；changes 列 Mission 计划与 Task
  全景里相对基线新增、删除、改写的组件。
- 治理点：判断人在 Task 之上任一级的由 Mission DRI 记治理点变更，其余由 Task DRI 记，记的人是另一位有权者 409；Task 计划
  确认之后删治理点、改判断人要有对这个治理点的确认在先，一条确认放行一次删改。
- Task 改动：计划确认之后改了工作结果、验收标准是待确认的改动，Mission DRI 确认之前 Task 不能确认完成；没有待确认的改动时
  确认 Task 改动 409。读侧 plan_confirmation 与 pending_change。

对象都在升级后的演练 scope 里按 0.3 新建（features.Builder），只有「升级前成立的 Mission 以 0.2 的立项确认为基线」读演练播种
的 M_prog。期望取自契约与本场景的回执，不从被测实现推。
"""
from __future__ import annotations

from .rehearsal import EVIDENCE

EXPLANATION = {'purpose': '合成：上线前由人把关', 'evidence': '合成：已有自动化回归记录',
               'residual_risk': '合成：边界场景没人看', 'fallback': '合成：出问题回滚到上一版'}


def plan_rules(book, w):
    check = book.check
    r, flow, b = w.rehearsal, w.flow, w.builder
    pid = r.pid

    def baseline(oid):
        return r.view(oid)['business']['baseline']

    def ids(oid, block):
        return [item['id'] for item in next(x for x in r.view(oid)['business']['blocks'] if x['id'] == block)['components']]

    def revise(actor, oid, blocks, **extra):
        return flow.targeted('world_revise_object', oid, {'payload': {'blocks': blocks}, **extra})

    # ================================================================ DRI 维护块
    plan = {'mission_plan': {'components': [{'id': 'kt-1', 'type': 'key_trade_off', 'text': '合成：先样机后量产'}]}}
    draft = b.mission('合成 Mission（草稿里的 Mission 计划）')
    r.act('eo-dri', 'world_revise_object', draft, {'payload': {'blocks': {'mission_plan': {'text': '合成：RU DRI 在草稿里改'}}}})
    r.act('eo-owner', 'world_commit_mission', draft)
    flow.deny('eo-owner', revise('eo-owner', draft, plan), codes={'INVALID_STATE'}, says='returned by its confirmer')
    mission = b.mission('合成 Mission（DRI 维护块）', commit=True, confirm=True)
    b.task('合成 Task（下级责任人）', mission)
    declared = {'scene': r.ref(mission), 'trigger': '合成', 'human_acceptance': {'required': True, 'acceptor': pid['eo-owner']}}
    for actor, extra in (('eo-dri', {}), ('ceo', {}), ('eo-ic', {}), ('eo-coagent', {'declaration': declared})):
        flow.deny(actor, revise(actor, mission, plan, **extra), codes={'FORBIDDEN'})
    before = r.view(mission)['business']['version']
    revised = r.act('eo-owner', 'world_revise_object', mission, {'payload': {'blocks': plan}})
    check('once_established_the_mission_plan_is_revised_directly_only_by_its_mission_dri',
          revised['version'] == before + 1 and ids(mission, 'mission_plan') == ['kt-1']
          and r.view(mission)['records']['lifecycle']['status'] == 'established')

    # ================================================================ 一轮带 Mission 计划与 Task 全景
    rerun = b.mission('合成 Mission（带计划与全景的一轮）', commit=True, confirm=True)
    candidate = {'mission_plan': {'components': [{'id': 'cp-9', 'type': 'core_path', 'text': '合成：换路径'}]},
                 'execution_plan': {'components': [{'id': 'task-z', 'type': 'plan_item', 'text': 'Task Z：合成',
                                                    'attributes': {'responsible': pid['eo-ic']}}]}}
    pinned = ids(rerun, 'execution_plan')
    opened = r.act('eo-owner', 'world_commit_mission', rerun, {'payload': {'blocks': candidate}})
    during = r.view(rerun)
    # 一轮之中 Mission DRI 直接改 Mission 计划：候选带了这一块，写回时整块取「开轮时钉住的修订合并候选」，这条不留。
    r.act('eo-owner', 'world_revise_object', rerun, {'payload': {'blocks': {'mission_plan': {'components': [
        {'id': 'kt-mid', 'type': 'key_trade_off', 'text': '合成：一轮之中加的取舍'}]}}}})
    accepted = r.act('eo-dri', 'world_confirm_mission', rerun, {'outcome': 'accepted'})
    check('a_mission_round_carries_its_plan_and_task_panorama_and_writes_both_back',
          during['business']['round']['opened_by_event_id'] == opened['event_id']
          and r.view(rerun)['business']['round'] is None
          and (ids(rerun, 'mission_plan'), ids(rerun, 'execution_plan')) == (['cp-9'], [*pinned, 'task-z'])
          and baseline(rerun) == {'confirmed_event_id': accepted['event_id'], 'confirmed_version': accepted['version'],
                                  'current_version': accepted['version'], 'changes': []})

    # ================================================================ 基线与差异
    tracked = b.mission('合成 Mission（基线）', commit=True)
    unformed = baseline(tracked)
    confirmed = r.act('eo-dri', 'world_confirm_mission', tracked, {'outcome': 'accepted'})
    first = baseline(tracked)
    r.act('eo-owner', 'world_revise_object', tracked, {'payload': {'blocks': {'mission_plan': {'components': [
        {'id': 'ms-b', 'type': 'milestone', 'text': '合成：样机', 'attributes': {'target_date': '2041-03-15'}}]}}}})
    panorama = next(item['id'] for item in next(x for x in r.view(tracked)['business']['blocks']
                                                if x['id'] == 'execution_plan')['components'])
    changed = r.act('eo-owner', 'world_revise_object', tracked, {'payload': {'blocks': {'execution_plan': {'components': [
        {'id': panorama, 'removed': True},
        {'id': 'task-b', 'type': 'plan_item', 'text': 'Task B：合成', 'attributes': {'responsible': pid['eo-ic']}}]}}}})
    moved = baseline(tracked)
    reconfirmed = r.act('eo-dri', 'world_reconfirm_mission', tracked, {'content': {'text': '合成：定为新基线'}})
    check('the_baseline_is_the_latest_establishing_confirmation_and_lists_the_changes_since',
          unformed is None
          and first == {'confirmed_event_id': confirmed['event_id'], 'confirmed_version': confirmed['version'],
                        'current_version': confirmed['version'], 'changes': []}
          and moved == {'confirmed_event_id': confirmed['event_id'], 'confirmed_version': confirmed['version'],
                        'current_version': changed['version'],
                        'changes': [{'block': 'mission_plan', 'component_id': 'ms-b', 'change': 'added'},
                                    {'block': 'execution_plan', 'component_id': 'task-b', 'change': 'added'},
                                    {'block': 'execution_plan', 'component_id': panorama, 'change': 'removed'}]}
          and baseline(tracked) == {'confirmed_event_id': reconfirmed['event_id'], 'confirmed_version': changed['version'],
                                    'current_version': changed['version'], 'changes': []})
    established = baseline(r.made['M_prog'])
    events = {item['event_id']: item for item in flow.events(flow.reader, r.made['M_prog'])['events']}
    check('a_mission_established_under_0_2_takes_its_0_2_confirmation_as_its_baseline',
          established['confirmed_event_id'] == r.at['M_prog.confirm'] and established['changes'] == []
          and established['confirmed_version'] == events[r.at['M_prog.confirm']]['subject_refs'][0]['object_version'])

    # ================================================================ 治理点：谁记、修订守卫
    def point(cid, judge=None, text='合成：上线前评审'):
        return {'id': cid, 'type': 'governance_point', 'text': text,
                'attributes': {'judge': pid[judge]} if judge else {}}

    def change(oid, cid):
        return {'checkpoint_ref': f'{r.ref(oid)}#task_plan/{cid}', 'explanation': EXPLANATION}

    def confirm_change(actor, oid, cid):
        return flow.targeted('world_confirm_checkpoint_change', oid, change(oid, cid))

    host = b.mission('合成 Mission（治理点）', commit=True, confirm=True, start=True)
    task = b.task('合成 Task（治理点）', host, blocks={'task_plan': {'components': [
        point('gp-own'), point('gp-up', 'eo-owner'), point('gp-ru', 'eo-dri')]}})
    flow.deny('eo-ic', confirm_change('eo-ic', task, 'gp-own'), codes={'INVALID_STATE'}, says='task_plan_confirmed')
    r.act('eo-ic', 'world_confirm_task_plan', task)
    for actor, cid in (('eo-ic', 'gp-up'), ('eo-ic', 'gp-ru'), ('eo-owner', 'gp-own')):
        flow.deny(actor, confirm_change(actor, task, cid), codes={'INVALID_STATE'}, says='checkpoint_authority')
    flow.deny('eo-owner2', confirm_change('eo-owner2', task, 'gp-own'), codes={'FORBIDDEN'})
    before = r.view(task)['business']
    own = r.act('eo-ic', 'world_confirm_checkpoint_change', task, change(task, 'gp-own'))
    up = r.act('eo-owner', 'world_confirm_checkpoint_change', task, change(task, 'gp-up'))
    after = r.view(task)
    events = {item['event_id']: item for item in flow.events(flow.reader, task)['events']}
    check('who_confirms_a_checkpoint_change_follows_the_judge_of_the_checkpoint',
          (after['business']['version'], after['business']['revision_id']) == (before['version'], before['revision_id'])
          and (own['responsible_through'], up['responsible_through']) == (task, host)
          and events[own['event_id']]['kind'] == 'checkpoint_change.confirmed'
          and events[own['event_id']]['detail'] == {'explanation': EXPLANATION}
          and [item['ref'] for item in events[own['event_id']]['subject_refs']]
          == [f"{task}@{before['version']}", f"{task}@{before['version']}#task_plan/gp-own"])

    def task_plan(components):
        return {'payload': {'blocks': {'task_plan': {'components': components}}}}

    flow.deny('eo-ic', flow.targeted('world_revise_object', task, task_plan([{'id': 'gp-ru', 'removed': True}])),
              codes={'INVALID_STATE'}, says='checkpoint_change_confirmed')
    flow.deny('eo-ic', flow.targeted('world_revise_object', task, task_plan([point('gp-ru', 'eo-ic')])),
              codes={'INVALID_STATE'}, says='checkpoint_change_confirmed')
    r.act('eo-ic', 'world_revise_object', task, task_plan([{'id': 'gp-own', 'removed': True}]))  # gp-own 的确认放行一次
    r.act('eo-ic', 'world_revise_object', task, task_plan([point('gp-up', 'eo-ic')]))  # gp-up 的确认放行一次（改判断人）
    flow.deny('eo-ic', flow.targeted('world_revise_object', task, task_plan([point('gp-up', 'eo-owner')])),
              codes={'INVALID_STATE'}, says='checkpoint_change_confirmed')  # 已经用掉了，再改要再确认
    check('a_checkpoint_is_removed_or_its_judge_changed_only_after_one_confirmation_per_change',
          ids(task, 'task_plan') == ['gp-up', 'gp-ru']
          and next(item for item in next(x for x in r.view(task)['business']['blocks'] if x['id'] == 'task_plan')[
              'components'] if item['id'] == 'gp-up')['attributes']['judge'] == pid['eo-ic'])

    # ================================================================ Task 计划确认与待确认的改动
    work = b.task('合成 Task（改动确认）', host, blocks={'definition': {'components': [
        {'id': 'out-a', 'type': 'outcome', 'text': '合成：工作结果 A'}]}})
    drafted = r.view(work)['business']
    plan_event = r.act('eo-ic', 'world_confirm_task_plan', work)
    confirmed_view = r.view(work)['business']
    r.act('eo-ic', 'world_start', work)
    flow.deny('eo-owner', flow.targeted('world_confirm_task_change', work, {}), codes={'INVALID_STATE'},
              says='task_change_pending')
    edited = r.act('eo-ic', 'world_revise_object', work, {'payload': {'blocks': {
        'definition': {'components': [{'id': 'out-a', 'type': 'outcome', 'text': '合成：改后的工作结果'}]},
        'plan': {'components': [{'id': 'act-1', 'type': 'plan_item', 'text': '合成：起草'}]}}}})
    pending = r.view(work)['business']
    check('the_task_plan_confirmation_reads_back_its_status_versions_and_changes',
          drafted['plan_confirmation'] == {'status': '草稿', 'confirmed_event_id': None, 'confirmed_version': None,
                                           'current_version': drafted['version'], 'changes': []}
          and confirmed_view['plan_confirmation'] == {
              'status': '已确认', 'confirmed_event_id': plan_event['event_id'], 'confirmed_version': drafted['version'],
              'current_version': drafted['version'], 'changes': []}
          and pending['plan_confirmation'] == {
              'status': '已确认', 'confirmed_event_id': plan_event['event_id'], 'confirmed_version': drafted['version'],
              'current_version': edited['version'], 'changes': [{'block': 'plan', 'component_id': 'act-1', 'change': 'added'}]})
    flow.deny('eo-ic', flow.targeted('world_confirm_completion', work, {'content': EVIDENCE}), codes={'INVALID_STATE'},
              says='task_change_confirmed')
    flow.deny('eo-ic', flow.targeted('world_confirm_task_change', work, {}), codes={'FORBIDDEN'})
    accepted = r.act('eo-owner', 'world_confirm_task_change', work, {'content': {'text': '合成：改动认可'}})
    flow.deny('eo-owner', flow.targeted('world_confirm_task_change', work, {}), codes={'INVALID_STATE'},
              says='task_change_pending')
    check('a_changed_outcome_is_a_pending_change_until_the_mission_dri_confirms_it',
          pending['pending_change'] == {'since_version': drafted['version'], 'components': ['out-a']}
          and r.view(work)['business']['pending_change'] is None
          and {item['event_id']: item for item in flow.events(flow.reader, work)['events']}[accepted['event_id']]['kind']
          == 'task_change.confirmed')
    done = r.act('eo-ic', 'world_confirm_completion', work, {'content': EVIDENCE})
    check('after_the_mission_dri_confirms_the_change_the_task_confirms_completion',
          r.view(work)['records']['lifecycle'] == {'status': 'closed', 'display_name': '已关闭', 'event_id': done['event_id'],
                                                   'upgraded_from': None})
