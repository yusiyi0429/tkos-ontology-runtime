"""world 0.1 验收独有的激活策略与世界绑定门探针；合成身份与登记在 acceptance/world_common/fixture.py。"""
from __future__ import annotations

import json

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from acceptance.protocol_a1_independent.control_adapter import ControlAdapter
from acceptance.protocol_a1_independent.support import private_json
from acceptance.world_common.fixture import ROOT, WORLD_ROLES, owner_rows, uid

REGISTRY_ACTIONS = json.loads((ROOT / 'docs/contracts/world-registry-0.1.json').read_text())['actions']
WORLD_ACTIONS = [a['action'] for a in REGISTRY_ACTIONS]
GATE_ROLES = {a['action']: a['gate_roles'] for a in REGISTRY_ACTIONS if a['gate_roles'] is not None}


def activation_policy(env, scope_id, domain_id, name):
    """在该域当前的激活策略上开放 world 动作：门动作的角色取登记的门表（ADR-0005）；通用动作对全部角色开放，
    谁能做什么由服务代码的责任人规则拦下，这样拒绝用例证明的是代码规则，而不是策略没配。唯一例外是
    outsider 域的策略不列外部事件，用来证明外部事件按 scope 判权、不看调用者所在域的策略。"""
    content = owner_rows(env, scope_id, 'SELECT content FROM gov_activation_policies WHERE scope_id=%s AND domain_id=%s '
                                        'ORDER BY policy_seq DESC LIMIT 1', (scope_id, domain_id))[0]['content']
    roles = {action: GATE_ROLES.get(action, WORLD_ROLES) for action in WORLD_ACTIONS
             if not (name == 'outsider' and action == 'world_record_event')}
    return {**content, 'action_roles': {**content['action_roles'], **roles}}


def install_activation_policies(h, source, f):
    """经真实维护 CLI 给两个 scope 的每个域装激活策略；返回 world scope 各域的安装结果。"""
    adapter = ControlAdapter(h, source, 'memory_service_runtime.governed.control')
    installed = {}
    for scope_id, domains in ((f['foreign_scope_id'], f['foreign_domains']), (f['scope_id'], f['domains'])):
        for name, domain in domains.items():
            tag = uid()[:8]
            path = h.private / f'activation-{tag}.json'
            private_json(path, activation_policy(h.env, scope_id, domain, name))
            record = adapter.cli('world-activation-' + tag, [
                'install-activation-policy', '--scope-id', scope_id, '--domain-id', domain,
                '--content-json', str(path), '--reason', 'Synthetic world 0.1 gates and actions'], expected_exit=0)
            if scope_id == f['scope_id']:
                installed[name] = record['response']
    return installed


def probe_binding_gate(env, f, forged_contract_sha):
    """在回滚的 owner 事务里伪造一份 world profile（契约字节不对），看 world 绑定门是否拒绝。"""
    with psycopg.connect(env.values['MIGRATION_DATABASE_URL'], row_factory=dict_row) as conn:
        conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (f['scope_id'],))
        profile = json.loads((ROOT / 'docs/contracts/world-profile-0.1.json').read_text())
        forged = {**profile, 'profile_id': 'urn:tkos:world:forged',
                  'action_contract_ref': {**profile['action_contract_ref'], 'content_sha256': forged_contract_sha}}
        object_id = uid()
        try:
            conn.execute('''INSERT INTO gov_method_profile_revisions
                (scope_id, profile_id, revision, schema_version, canonical_hash, action_contract_ref,
                 record_origin, experimental, content, installed_by, install_reason)
                VALUES (%s,%s,%s,%s,%s,%s,'synthetic',true,%s,'acceptance-probe','forged world profile')''',
                (f['scope_id'], forged['profile_id'], forged['revision'], forged['profile_core_schema_version'],
                 'f' * 64, Jsonb(forged['action_contract_ref']), Jsonb(forged)))
            conn.execute("INSERT INTO gov_objects(object_id,scope_id,domain_id,object_type,lifecycle_status) VALUES (%s,%s,%s,'Company','recorded')",
                         (object_id, f['scope_id'], f['domains']['company']))
            conn.execute('''INSERT INTO gov_object_protocol_bindings
                (scope_id, object_id, binding_version, protocol_id, contract_version, profile_id, profile_revision,
                 profile_canonical_hash, record_origin, registered_by, detail)
                VALUES (%s,%s,1,'tkos.world','tkos.world/0.1',%s,%s,%s,'synthetic','acceptance-probe','{}')''',
                (f['scope_id'], object_id, forged['profile_id'], forged['revision'], 'f' * 64))
        except psycopg.errors.CheckViolation as exc:
            conn.rollback()
            return str(exc).splitlines()[0]
        conn.rollback()
        return None
