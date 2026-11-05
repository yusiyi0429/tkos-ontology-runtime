"""验收与实验共用的合成身份与登记：身份只由 owner SQL 播种，业务成功一律来自 HTTP。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import secrets
import uuid

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from acceptance.protocol_a1_independent.control_adapter import ControlAdapter
from acceptance.protocol_a1_independent.support import Environment, private_json

ROOT = Path(__file__).resolve().parents[2]
WORLD_ROLES = ['AGENT', 'CEO', 'DOMAIN_DRI', 'IC', 'MISSION_DRI', 'OWNER', 'VERIFIER']


def uid():
    return str(uuid.uuid4())


def seed_authority(env: Environment, path: Path, label: str, *, b_seconds: float | None = None) -> dict:
    if path.exists():
        raise ValueError('fixture must be a fresh private file')
    if not label.startswith('runtime-acceptance-'):
        raise ValueError('synthetic acceptance namespace required')
    domains = {name:uid() for name in ('company','a','b','c','outsider')}
    f={'scope_id':uid(),'tenant_id':label+'-'+uuid.uuid4().hex[:8],'company_id':uid(),
       'period_id':uid(),'domains':domains,'actors':{},'record_origin':'synthetic'}
    roles = ['CEO','DOMAIN_DRI','MISSION_DRI','VERIFIER','IC','AGENT']
    action_roles = {'read':roles,'upload_evidence':roles,
                    'create_object':['CEO','DOMAIN_DRI'],'propose_revision':['CEO','DOMAIN_DRI'],
                    'revoke_assignment':['CEO'],
                    'open_formation_round':['CEO'],'amend_formation_round':['CEO'],
                    'publish_domain_submission':['DOMAIN_DRI'],
                    'form_company_composition':['CEO'],
                    'confirm_company_composition':['CEO','DOMAIN_DRI'],
                    'activate_company_composition':['CEO'],
                    # Authorizing an unsupported protocol action must not enable it.
                    'accept_commitment':['CEO','DOMAIN_DRI','IC'],
                    'activate_commitment':['CEO','DOMAIN_DRI'],
                    'confirm_adjustment':['CEO','DOMAIN_DRI'],
                    'confirm_outcome':['CEO']}
    with psycopg.connect(env.values['MIGRATION_DATABASE_URL']) as conn:
        conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)",(f['scope_id'],))
        assert conn.execute('SELECT gov_control_plane_on()').fetchone()[0] is True
        conn.execute('INSERT INTO gov_scopes(scope_id,tenant_id,company_id) VALUES (%s,%s,%s)',
                     (f['scope_id'],f['tenant_id'],f['company_id']))
        for name,domain in domains.items():
            conn.execute('INSERT INTO gov_domains(domain_id,scope_id,name) VALUES (%s,%s,%s)',
                         (domain,f['scope_id'],'Synthetic A2 '+name))
        actors=[('ceo','CEO','company','human'),('a','DOMAIN_DRI','a','human'),
                ('b','DOMAIN_DRI','b','human'),('c','DOMAIN_DRI','c','human'),
                ('wrong_b','DOMAIN_DRI','b','human'),('unrelated','IC','company','human'),
                ('agent','DOMAIN_DRI','a','agent'),('outsider','DOMAIN_DRI','outsider','human')]
        for name,role,domain,ptype in actors:
            principal,assignment,token=uid(),uid(),secrets.token_urlsafe(48)
            expiry = datetime.now(timezone.utc)+timedelta(seconds=b_seconds) if name=='b' and b_seconds else None
            conn.execute('INSERT INTO gov_principals(principal_id,scope_id,principal_type,display_name) VALUES (%s,%s,%s,%s)',
                         (principal,f['scope_id'],ptype,'Synthetic A2 '+name))
            conn.execute('''INSERT INTO gov_role_assignments(assignment_id,scope_id,principal_id,domain_id,role,valid_to)
                         VALUES (%s,%s,%s,%s,%s,%s)''',(assignment,f['scope_id'],principal,domains[domain],role,expiry))
            hashed=hashlib.sha256(token.encode()).hexdigest()
            conn.execute("SELECT set_config('app.governed_credential_digest',%s,true)",(hashed,))
            conn.execute('INSERT INTO gov_credentials(scope_id,principal_id,credential_digest,label) VALUES (%s,%s,%s,%s)',
                         (f['scope_id'],principal,hashed,'Synthetic A2 '+name))
            f['actors'][name]={'principal_id':principal,'assignment_id':assignment,'token':token,
                              'domain_id':domains[domain],'role':role,'valid_to':expiry.isoformat() if expiry else None}
        f['ceo_domain_assignments']={}
        for name in ('a','b','c','outsider'):
            assignment=uid()
            conn.execute('INSERT INTO gov_role_assignments(assignment_id,scope_id,principal_id,domain_id,role) VALUES (%s,%s,%s,%s,%s)',
                         (assignment,f['scope_id'],f['actors']['ceo']['principal_id'],domains[name],'CEO'))
            f['ceo_domain_assignments'][name]=assignment
        # Additional DRI assignment for the SAME CEO is a negative distinct-person fixture.
        f['ceo_as_a_dri_assignment']=uid()
        conn.execute('INSERT INTO gov_role_assignments(assignment_id,scope_id,principal_id,domain_id,role) VALUES (%s,%s,%s,%s,%s)',
                     (f['ceo_as_a_dri_assignment'],f['scope_id'],f['actors']['ceo']['principal_id'],domains['a'],'DOMAIN_DRI'))
        # Same person retains ordinary own-domain read after the named DRI is
        # revoked. This must not preserve their cross-domain participant grant.
        f['a_secondary_ic_assignment']=uid()
        conn.execute('INSERT INTO gov_role_assignments(assignment_id,scope_id,principal_id,domain_id,role) VALUES (%s,%s,%s,%s,%s)',
                     (f['a_secondary_ic_assignment'],f['scope_id'],f['actors']['a']['principal_id'],domains['a'],'IC'))
        for domain in domains.values():
            policy={'version':'tkos.governed-policy/0.2','action_roles':action_roles,
                    'commitment_party_roles':{'BusinessCommitment':['CEO','DOMAIN_DRI'],
                                             'ExecutionCommitment':['DOMAIN_DRI','MISSION_DRI']},
                    'independent_verifier':True}
            conn.execute('''INSERT INTO gov_activation_policies(policy_revision_id,scope_id,domain_id,policy_id,
                         policy_seq,content,recorded_by) VALUES (%s,%s,%s,%s,1,%s,%s)''',
                         (uid(),f['scope_id'],domain,uid(),Jsonb(policy),f['actors']['ceo']['principal_id']))
        conn.execute("SELECT set_config('app.governed_credential_digest','',true)")
    private_json(path,f)
    return f


def seed_world(env, path: Path, label: str):
    """一个 world scope（五个域与 A2 基础身份），外加另一 scope 的一名 CEO 作为 scope 外的读者。
    world 动作的激活策略由 install_activation_policies 经控制面装上。"""
    foreign = seed_authority(env, path.with_name('foreign-' + path.name), label + '-foreign')
    f = seed_authority(env, path, label)
    f['actors']['foreign_ceo'] = foreign['actors']['ceo']
    f['foreign_scope_id'] = foreign['scope_id']
    f['foreign_domains'] = foreign['domains']
    f['bystander_principal_id'] = _seed_bystander(env, f)
    f['actors']['ic_a'] = seed_actor(env, f, 'IC', f['domains']['a'])
    f['actors']['agent_a'] = seed_actor(env, f, 'AGENT', f['domains']['a'], principal_type='agent')
    f['actors']['lapsed'] = seed_actor(env, f, 'IC', f['domains']['a'])
    f['actors']['owner_a'] = seed_actor(env, f, 'OWNER', f['domains']['a'])
    grant(env, f, f['actors']['owner_a']['principal_id'], 'IC', f['domains']['a'])
    f['actors']['owner_c'] = seed_actor(env, f, 'OWNER', f['domains']['c'])
    f['actors']['other_owner_c'] = seed_actor(env, f, 'OWNER', f['domains']['c'])
    private_json(path, f)
    return f


def grant(env, f, principal, role, domain):
    """给已有身份再加一条角色指派（owner SQL，合成的控制面操作）。"""
    with psycopg.connect(env.values['MIGRATION_DATABASE_URL'], row_factory=dict_row) as conn:
        conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (f['scope_id'],))
        conn.execute('INSERT INTO gov_role_assignments(assignment_id,scope_id,principal_id,domain_id,role) VALUES (%s,%s,%s,%s,%s)',
                     (uid(), f['scope_id'], principal, domain, role))


def seed_actor(env, f, role, domain, principal_type='human'):
    """本 scope 里再加一名持凭证的身份，只在给定的域有一条指派（例如单元里的 IC：在域里有角色，但不在任何主干上
    负责；单元里持 AGENT 角色的 Agent）。"""
    principal, assignment, token = uid(), uid(), secrets.token_urlsafe(48)
    digest = hashlib.sha256(token.encode()).hexdigest()
    with psycopg.connect(env.values['MIGRATION_DATABASE_URL'], row_factory=dict_row) as conn:
        conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (f['scope_id'],))
        conn.execute("SELECT set_config('app.governed_credential_digest',%s,true)", (digest,))
        conn.execute('INSERT INTO gov_principals(principal_id,scope_id,principal_type,display_name) VALUES (%s,%s,%s,%s)',
                     (principal, f['scope_id'], principal_type, 'Synthetic world ' + role))
        conn.execute('INSERT INTO gov_role_assignments(assignment_id,scope_id,principal_id,domain_id,role) VALUES (%s,%s,%s,%s,%s)',
                     (assignment, f['scope_id'], principal, domain, role))
        conn.execute('INSERT INTO gov_credentials(scope_id,principal_id,credential_digest,label) VALUES (%s,%s,%s,%s)',
                     (f['scope_id'], principal, digest, 'Synthetic world ' + role))
    return {'principal_id': principal, 'assignment_id': assignment, 'token': token, 'domain_id': domain,
            'role': role, 'valid_to': None}


def _seed_bystander(env, f):
    """本 scope 里一个启用的人，但没有任何角色指派：不算 scope 内有效的人（契约第 12 节）。"""
    principal = uid()
    with psycopg.connect(env.values['MIGRATION_DATABASE_URL'], row_factory=dict_row) as conn:
        conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (f['scope_id'],))
        conn.execute('INSERT INTO gov_principals(principal_id,scope_id,principal_type,display_name) VALUES (%s,%s,%s,%s)',
                     (principal, f['scope_id'], 'human', 'Synthetic world bystander'))
    return principal


def owner_rows(env, scope_id, statement, params=()):
    """独立观察（owner SQL，只读）：控制面写的表与 scope 的授权纪元。"""
    with psycopg.connect(env.values['MIGRATION_DATABASE_URL'], row_factory=dict_row) as conn:
        conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (scope_id,))
        return conn.execute(statement, params).fetchall()


def revoke_assignment(env, f, assignment_id):
    """合成的权限变更（owner SQL）：撤掉一条角色指派，不写任何业务行或回执。"""
    with psycopg.connect(env.values['MIGRATION_DATABASE_URL'], row_factory=dict_row) as conn:
        conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (f['scope_id'],))
        conn.execute('SELECT scope_id FROM gov_scopes WHERE scope_id=%s FOR UPDATE', (f['scope_id'],))
        row = conn.execute('UPDATE gov_role_assignments SET active=false WHERE scope_id=%s AND assignment_id=%s RETURNING 1',
                           (f['scope_id'], assignment_id)).fetchone()
        assert row is not None


def register_world(h, source, f):
    """经真实维护 CLI 安装 world profile（同时核对契约与 world 登记字节）、scope 默认策略与支持登记。"""
    profile_path = ROOT / 'docs/contracts/world-profile-0.1.json'
    profile = json.loads(profile_path.read_text())
    tag = uid()[:8]
    adapter = ControlAdapter(h, source, 'memory_service_runtime.governed.control')
    common = ['--scope-id', f['scope_id'], '--reason', 'Synthetic world 0.1 independent API acceptance']
    adapter.cli('world-profile-' + tag, [
        'install-profile', *common, '--profile-json', str(profile_path),
        '--contract-file', str(ROOT / 'docs/contracts/tkos-world-0.1.md'),
        '--world-registry-file', str(ROOT / 'docs/contracts/world-registry-0.1.json'),
    ], expected_exit=0)
    policy = {
        'default_protocol': 'tkos.world', 'default_contract_version': 'tkos.world/0.1',
        'allow_legacy_create': False, 'record_origin': 'synthetic',
        'default_profile_ref': {'profile_id': profile['profile_id'], 'revision': profile['revision']},
        'experimental': True, 'notes': 'Synthetic world 0.1 fixture; no production authorization',
    }
    policy_file = h.private / ('world-policy-' + tag + '.json')
    private_json(policy_file, policy)
    adapter.cli('world-policy-' + tag, ['install-policy', *common, '--content-json', str(policy_file)], expected_exit=0)
    adapter.cli('world-registry-' + tag, [
        'set-registry', *common, '--protocol-id', 'tkos.world', '--contract-version', 'tkos.world/0.1',
        '--content-json', str(ROOT / 'docs/runtime-world-support-0.1.json'),
    ], expected_exit=0)
    return profile
