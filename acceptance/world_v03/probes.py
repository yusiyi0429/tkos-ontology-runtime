"""数据库探针（票 #176 场景 2）与没切的客户端（场景 5）。

探针照 acceptance/protocol_a1_independent/db_probe_specs.py 与 tests/test_migrations.py 的两条 0041 用例，都在回滚的事务里：
绑定门（重绑回 0.2、同版本重绑、跳号、profile 哈希不符、控制面关着、应用角色、已绑在 0.3 的对象再重绑）与事件约束（0.3 的行写
0.2 独有的种类、0.2 的行写 0.3 独有的种类、0.2 的行代记 0.3 才能代记的种类），各配一个应当放行的对照。核对 SQLSTATE 与约束名
或首行信息，不只看「被拒了」。

没切的客户端：请求声明 0.2，对升级后 scope 里的对象（或域）记 0.2 登记的每一个动作，记录者与参数都是升级前能记成功的，只有
契约版本不对；按契约 0.3 第 1.2 节拿到各自路径的错误码，prepare 与 commit 两个入口上 scope 的库快照都不变。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .fixture import (PROFILE, PROFILE_02, V02, V03, bind, forged_profile, install_profile_row, probe_event, probe_rebind,
                      probe_rebind_as_app, synthetic_object, utc)
from .matrix import (REGISTRY as R03, REGISTRY_02 as R02, kind_token, kinds_only_in, newly_delegable_kinds,
                     unswitched_actions, unswitched_check, unswitched_code)


def database(book, w):
    check = book.check
    h, f, r = w.h, w.f, w.rehearsal
    eo = f['domains']['eo']
    rebound = r.made['T_prog']  # 第 1 版 0.2、第 2 版 0.3

    def refused(found, sqlstate, says):
        return found is not None and found[0] == sqlstate and says in found[2]

    def rebinding(version, contract, profile, *, forged=False, start=V02):
        def attempt(conn):
            if forged:
                install_profile_row(conn, f['scope_id'], profile)
            bind(conn, f['scope_id'], synthetic_object(conn, f['scope_id'], eo, PROFILE if start == V03 else PROFILE_02, start),
                 version, contract, profile)
        return attempt

    check('a_rebinding_back_to_0_2_is_refused', refused(probe_rebind(
        h.env, f, lambda conn: bind(conn, f['scope_id'], rebound, 3, V02, PROFILE_02)), '23514', 'is not implemented'))
    check('a_rebinding_within_the_same_contract_is_refused',
          refused(probe_rebind(h.env, f, rebinding(2, V02, PROFILE_02)), '23514', 'is not implemented'))
    check('a_rebinding_that_skips_a_version_is_refused',
          refused(probe_rebind(h.env, f, rebinding(3, V03, PROFILE)), '23514', 'next binding_version'))
    forged = forged_profile()
    check('a_rebinding_to_a_forged_0_3_profile_is_refused',
          refused(probe_rebind(h.env, f, rebinding(2, V03, forged, forged=True)), '23514', 'world 0.3 requires'))

    def new_forged(conn):
        install_profile_row(conn, f['scope_id'], forged)
        synthetic_object(conn, f['scope_id'], eo, forged, V03)
    check('a_new_binding_to_a_forged_0_3_profile_is_refused',
          refused(probe_rebind(h.env, f, new_forged), '23514', 'world 0.3 requires'))

    def plane_off(conn):
        object_id = synthetic_object(conn, f['scope_id'], eo, PROFILE_02)
        conn.execute("SELECT set_config('app.gov_control_plane','off',true)")
        bind(conn, f['scope_id'], object_id, 2, V03, PROFILE)
    check('a_rebinding_with_the_control_plane_off_is_refused_with_55000',
          refused(probe_rebind(h.env, f, plane_off), '55000', 'requires the control plane'))
    check('the_application_role_cannot_rebind_even_with_the_control_plane_setting', refused(probe_rebind_as_app(
        h.env, f, lambda conn: bind(conn, f['scope_id'], rebound, 3, V03, PROFILE)), '55000', 'requires the control plane'))
    check('a_0_3_object_cannot_be_rebound',
          refused(probe_rebind(h.env, f, rebinding(2, V03, PROFILE, start=V03)), '23514', 'is not implemented'))
    check('the_owner_rebinding_from_0_2_to_0_3_at_the_next_version_is_admitted',
          probe_rebind(h.env, f, rebinding(2, V03, PROFILE)) is None)

    for kind in kinds_only_in(R02, R03):
        check(f'a_0_3_event_row_of_kind_{kind_token(kind)}_is_refused',
              probe_event(h.env, f, V03, kind) == 'ck_gov_world_event_v03')
    for kind in kinds_only_in(R03, R02):
        check(f'a_0_2_event_row_of_kind_{kind_token(kind)}_is_refused',
              probe_event(h.env, f, V02, kind) == 'ck_gov_world_event_v02_kind')
    on_behalf = {'on_behalf_of': f['actors']['eo-ic']['principal_id'], 'external_record_id': 'synthetic:probe',
                 'external_confirmed_at': '2020-01-01T00:00:00Z'}
    for kind in newly_delegable_kinds():
        check(f'a_0_2_event_row_recording_{kind_token(kind)}_on_behalf_is_refused',
              probe_event(h.env, f, V02, kind, **on_behalf) == 'ck_gov_world_event_v02')
    check('the_0_3_kinds_are_admitted_on_0_3_rows',
          all(probe_event(h.env, f, V03, kind) is None for kind in kinds_only_in(R03, R02))
          and all(probe_event(h.env, f, V03, kind, **on_behalf) is None for kind in newly_delegable_kinds()))


def unswitched_clients(book, w):
    check = book.check
    r, flow, f = w.rehearsal, w.flow, w.f
    pid, made, issues = r.pid, r.made, r.issues
    now = datetime.now(timezone.utc)
    scene = r.ref(made['M_prog'])
    declared = {'declaration': {'scene': scene, 'trigger': '没切的客户端（#176）', 'human_acceptance': {'required': False}}}
    snapshot = w.after_upgrade['headers'][made['unit_state']]
    snapshot_target = {'object_id': made['unit_state'], 'revision_id': snapshot['revision_id'],
                       'expected_version': snapshot['object_version']}
    # 0.2 动作 → (记录者, 参数, 目标对象键或 target)。记录者与参数都是升级前能记成功的。
    cases = {
        'world_create_object': ('ceo', {'domain_id': f['domains']['company'], 'object_type': 'LongTermGoal', 'payload': {
            'blocks': {}, 'title': '没切的客户端建的长期目标', 'scope': 'company', 'horizon': '2031',
            'parent_ref': r.ref(made['company'])}}, None),
        'world_revise_object': ('eo-owner', {'payload': {'blocks': {'execution_plan': {'text': '没切的客户端改的 Task 全景'}}}},
                                'M_est'),
        'world_refresh_state': ('eo-coagent', {**declared, 'payload': {
            'title': '没切的客户端写的快照', 'subject_ref': scene, 'as_of': utc(now - timedelta(minutes=5)),
            'payload_type': 'execution_state', 'source_event_refs': [f"event:{r.at['meeting']}"],
            'blocks': {'progress': {'text': '合成'}}}}, None),
        'world_record_event': ('ceo', {'category': 'meeting', 'subject_refs': [r.ref(made['T_prog'])],
                                       'occurred_at': utc(now - timedelta(minutes=5)), 'content': {'text': '没切的客户端'}}, None),
        'world_assign': ('eo-owner', {'principal_id': pid['eo-ic']}, 'T_unassigned'),
        'world_assign_strategy_round': ('ceo', {'principal_ids': [pid['eo-dri']]}, 'S_main'),
        'world_relate': ('eo-dri', {'field': 'depends_on', 'refs': [r.ref(made['PG_draft'])]}, 'PG_anchor'),
        'world_mark_core_battle': ('ceo', {}, 'M_est'),
        'world_raise_issue': ('eo-coagent', {'issue_ref': issues['iss-not-raised'], **declared}, None),
        'world_route_issue': ('eo-coagent', {'issue_ref': issues['iss-pending'], 'to_principal_id': pid['eo-owner'],
                                             **declared}, None),
        'world_own_issue': ('eo-owner', {'issue_ref': issues['iss-routed']}, None),
        'world_dispose_issue': ('eo-owner', {'issue_ref': issues['iss-owned'], 'disposition': 'no_action_close',
                                             'content': {'text': '没切的客户端'}}, None),
        'world_return_issue': ('eo-owner', {'issue_ref': issues['iss-owned']}, None),
        'world_grant_delegation': ('eo-ic', {'delegate_principal_id': pid['tianshu'], 'families': ['lifecycle'],
                                             'domain_ids': [f['domains']['eo']],
                                             'valid_until': utc(now + timedelta(days=1))}, None),
        'world_revoke_delegation': ('eo-ic', {'delegation_event_id': r.at['grant.lifecycle']}, None),
        'world_commit_period_goal': ('eo-dri', {}, 'PG_draft'),
        'world_confirm_period_goal': ('ceo', {'outcome': 'accepted'}, 'PG_cand'),
        'world_reconfirm_period_goal': ('ceo', {}, 'PG_anchor'),
        'world_commit_mission': ('eo-owner', {}, 'M_draft'),
        'world_confirm_mission': ('eo-dri', {'outcome': 'accepted'}, 'M_cand'),
        'world_confirm_long_term_goal': ('ceo', {'outcome': 'accepted'}, 'LTG_draft'),
        'world_reconfirm_long_term_goal': ('ceo', {}, 'LTG_company'),
        'world_agree_strategy': ('eo-dri', {}, 'S_main'),
        'world_confirm_strategy': ('ceo', {'outcome': 'accepted'}, 'S_agreed'),
        'world_reconfirm_strategy': ('ceo', {}, 'S_effective'),
        'world_confirm_review': ('ceo', {}, snapshot_target),
        'world_start': ('eo-ic', {}, 'T_assigned'),
        'world_deliver': ('eo-ic', {}, 'T_prog'),
        'world_accept': ('eo-owner', {}, 'T_deliv'),
        'world_reject': ('eo-owner', {}, 'T_deliv'),
        'world_reopen': ('eo-owner', {}, 'T_closed'),
        'world_cancel': ('eo-owner', {}, 'T_unassigned'),
    }
    assert set(cases) == set(unswitched_actions())
    for action in unswitched_actions():
        actor, params, where = cases[action]
        body = flow.command(action, params, contract=V02)
        if isinstance(where, dict):
            body['target'] = where
        elif where is not None:
            body['target'] = flow.target(made[where])
        flow.deny(actor, body, codes={unswitched_code(action)})
        check(unswitched_check(action))
