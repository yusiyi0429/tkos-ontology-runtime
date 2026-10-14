"""world 0.3 验收的身份、安装、升级与数据库探针。

- 身份只由 owner SQL 播种（scope、域、主体、角色指派与凭证摘要），形态照 deploy/world-02/ 的 spec：公司域加几个责任单元，
  人（CEO、各单元 DRI、Mission DRI、Task DRI、公司域的 IC）与 Agent（天枢的服务主体、Co-Agent、执行 Agent）。
- profile、策略、支持登记与激活策略一律经真实控制面 CLI 安装。激活策略从登记与支持登记现建（门动作取登记的门表，其余对全部
  world 角色开放，同 deploy/world-02/provision.py 的规则），不在域的旧策略上合并——合并会把 0.2 的验收通过、退回留在 0.3 的策略里。
- 原地升级用控制面命令 tkos-governed-control upgrade-world（#174），经安装后的命令入口跑（console）；别的控制面命令照 0.2
  验收经 ControlAdapter 跑同一个模块。
- 探针都在回滚的事务里，不留任何行。
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import timezone
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import sys

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from acceptance.method_independent.fixture import uid
from acceptance.protocol_a1_independent.control_adapter import ControlAdapter
from acceptance.protocol_a1_independent.support import private_json, public_json
from acceptance.world_v01.fixture import ROOT, WORLD_ROLES, owner_rows, register_world
from acceptance.world_v02.fixture import register_world_v02

V01, V02, V03 = 'tkos.world/0.1', 'tkos.world/0.2', 'tkos.world/0.3'
CONTRACTS = ROOT / 'docs/contracts'
CONTRACT = CONTRACTS / 'tkos-world-0.3.md'
REGISTRY = CONTRACTS / 'world-registry-0.3.json'
PROFILE_PATH = CONTRACTS / 'world-profile-0.3.json'
SUPPORT = ROOT / 'docs/runtime-world-support-0.3.json'
SUPPORT_02 = ROOT / 'docs/runtime-world-support-0.2.json'
PROFILE = json.loads(PROFILE_PATH.read_text())
PROFILE_02 = json.loads((CONTRACTS / 'world-profile-0.2.json').read_text())
CLI = 'memory_service_runtime.governed.control'

# 演练的 scope：world-02 的形态（deploy/world-02/spec.example.json），多一个运营单元与一位第二 Mission DRI、一位之后会被
# 撤掉指派的人，给状态表逐格与重放用。主体的键也是本验收里的称呼。
REHEARSAL = {
    'domains': {'company': '合成公司域', 'eo': 'E&O（责任单元）', 'agents': 'Agents（责任单元）', 'ops': '运营（责任单元）'},
    'principals': {
        'ceo': ('human', {'company': ['CEO'], 'eo': ['CEO'], 'agents': ['CEO'], 'ops': ['CEO']}),
        'eo-dri': ('human', {'eo': ['DOMAIN_DRI']}),
        'agents-dri': ('human', {'agents': ['DOMAIN_DRI']}),
        'ops-dri': ('human', {'ops': ['DOMAIN_DRI']}),
        'eo-owner': ('human', {'eo': ['OWNER', 'IC']}),
        'eo-owner2': ('human', {'eo': ['OWNER', 'IC']}),
        'eo-ic': ('human', {'eo': ['IC']}),
        'agents-ic': ('human', {'agents': ['IC']}),
        'company-ic': ('human', {'company': ['IC']}),
        'eo-leaver': ('human', {'eo': ['IC'], 'ops': ['IC']}),
        'tianshu': ('agent', {'company': ['AGENT'], 'eo': ['AGENT'], 'agents': ['AGENT']}),
        'eo-coagent': ('agent', {'eo': ['AGENT']}),
        'exec-agent': ('agent', {'eo': ['AGENT']}),
    },
}
# 一直留在 0.2 的对照 scope 与一个 0.1 的 scope（同库回归）。
CONTROL_02 = {
    'domains': {'company': '对照公司域', 'eo': '对照单元'},
    'principals': {
        'ceo': ('human', {'company': ['CEO'], 'eo': ['CEO']}),
        'eo-dri': ('human', {'eo': ['DOMAIN_DRI']}),
        'eo-owner': ('human', {'eo': ['OWNER', 'IC']}),
        'eo-ic': ('human', {'eo': ['IC']}),
    },
}
SCOPE_01 = {
    'domains': {'company': '0.1 公司域'},
    'principals': {'ceo': ('human', {'company': ['CEO']})},
}


def utc(moment):
    """带时区的时刻写成 UTC 的 ISO 8601（Z 结尾，有微秒才写微秒）。"""
    text = moment.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
    return text + (f'.{moment.microsecond:06d}' if moment.microsecond else '') + 'Z'


def seed_scope(env, spec, label, private):
    """按 spec 建一个 scope：域、主体、角色指派与凭证（令牌只在返回的夹具与私有文件里）。返回夹具：scope_id、tenant_id、
    company_id、domains（键 → 域 id）、actors（键 → principal_id、token、type、assignments（(域键, 角色) → 指派 id））。"""
    f = {'scope_id': uid(), 'tenant_id': f'runtime-acceptance-world-v03-{label}-{uid()[:8]}', 'company_id': uid(),
         'domains': {key: uid() for key in spec['domains']}, 'actors': {}}
    with psycopg.connect(env.values['MIGRATION_DATABASE_URL'], row_factory=dict_row) as conn:
        conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (f['scope_id'],))
        conn.execute('INSERT INTO gov_scopes(scope_id,tenant_id,company_id) VALUES (%s,%s,%s)',
                     (f['scope_id'], f['tenant_id'], f['company_id']))
        for key, name in spec['domains'].items():
            conn.execute('INSERT INTO gov_domains(domain_id,scope_id,name) VALUES (%s,%s,%s)',
                         (f['domains'][key], f['scope_id'], name))
        for key, (kind, roles) in spec['principals'].items():
            principal, token = uid(), secrets.token_urlsafe(48)
            digest = hashlib.sha256(token.encode()).hexdigest()
            conn.execute('INSERT INTO gov_principals(principal_id,scope_id,principal_type,display_name) VALUES (%s,%s,%s,%s)',
                         (principal, f['scope_id'], kind, f'Synthetic world 0.3 {key}'))
            assignments = {}
            for domain, names in roles.items():
                for role in names:
                    assignment = uid()
                    conn.execute('INSERT INTO gov_role_assignments(assignment_id,scope_id,principal_id,domain_id,role)'
                                 ' VALUES (%s,%s,%s,%s,%s)', (assignment, f['scope_id'], principal, f['domains'][domain], role))
                    assignments[f'{domain}:{role}'] = assignment
            conn.execute("SELECT set_config('app.governed_credential_digest',%s,true)", (digest,))
            conn.execute('INSERT INTO gov_credentials(scope_id,principal_id,credential_digest,label) VALUES (%s,%s,%s,%s)',
                         (f['scope_id'], principal, digest, f'Synthetic world 0.3 {key}'))
            f['actors'][key] = {'principal_id': principal, 'token': token, 'type': kind, 'assignments': assignments}
    private_json(private / f'identities-{label}.json', f)
    return f


def action_roles(registry, support):
    """支持登记里已实现的动作 → 角色：门动作取登记的门表（ADR-0005），其余对全部 world 角色开放，谁能做什么由服务代码的
    责任人规则拦下。"""
    implemented = set(support['actions'])
    return {item['action']: list(item['gate_roles'] or WORLD_ROLES) for item in registry['actions']
            if item['action'] in implemented}


def install_activation(h, source, f, registry_path, support_path, note):
    """经真实维护 CLI 给 scope 的每个域装一版现建的激活策略（整份替换），返回 action_roles。"""
    roles = action_roles(json.loads(registry_path.read_text()), json.loads(support_path.read_text()))
    adapter = ControlAdapter(h, source, CLI)
    for domain in f['domains'].values():
        tag = uid()[:8]
        path = h.private / f'activation-v03-{tag}.json'
        private_json(path, {'action_roles': roles, 'notes': note})
        adapter.cli('world-v03-activation-' + tag, [
            'install-activation-policy', '--scope-id', f['scope_id'], '--domain-id', domain,
            '--content-json', str(path), '--reason', note], expected_exit=0)
    return roles


def install_v02(h, source, f):
    """按 0.2 供给（同 deploy/world-02/provision-and-install.sh 第 5 步）：0.2 profile、默认契约 0.2 的 scope 策略、0.2 支持登记、
    各域 0.2 已实现动作的激活策略。"""
    register_world_v02(h, source, f['scope_id'])
    return install_activation(h, source, f, CONTRACTS / 'world-registry-0.2.json', SUPPORT_02,
                              'Synthetic world 0.2 actions (world 0.3 acceptance)')


def install_v01(h, source, f):
    """0.1 的 scope：0.1 profile、默认契约 0.1 的策略、0.1 支持登记、各域 0.1 动作的激活策略。"""
    register_world(h, source, f)
    return install_activation(h, source, f, CONTRACTS / 'world-registry-0.1.json',
                              ROOT / 'docs/runtime-world-support-0.1.json', 'Synthetic world 0.1 actions (world 0.3 acceptance)')


def install_profile_v03(h, source, scope_id, *, contract=CONTRACT, registry=REGISTRY, expected_exit=0,
                        expected_error_code=None):
    """经真实维护 CLI 装 0.3 profile（核契约与登记字节，contract、registry 给出要交上去的文件）。"""
    tag = uid()[:8]
    ControlAdapter(h, source, CLI).cli('world-v03-profile-' + tag, [
        'install-profile', '--scope-id', scope_id, '--reason', 'Synthetic world 0.3 upgrade',
        '--profile-json', str(PROFILE_PATH), '--contract-file', str(contract), '--world-registry-file', str(registry),
    ], expected_exit=expected_exit, expected_error_code=expected_error_code)


def console(h, source, case_id, arguments, *, expected_exit, expected_error_code=None):
    """经安装后的命令入口 tkos-governed-control 跑一条控制面命令（owner 身份，DSN 只在环境变量里），返回它输出的 JSON；记录
    同 ControlAdapter（脱敏后写进输出目录）。命令入口导入的必须是这份源码。"""
    env = h.env.child(owner=True)
    env.update({'MIGRATION_DATABASE_URL': h.env.values['MIGRATION_DATABASE_URL'], 'PYTHONPATH': str(source)})
    origin = subprocess.run([sys.executable, '-c', 'import importlib.util; print(importlib.util.find_spec('
                             '"memory_service_runtime.governed.control").origin)'], env=env, text=True,
                            capture_output=True, timeout=60, cwd=ROOT).stdout.strip()
    assert Path(origin).resolve().is_relative_to(source.resolve()), 'the control command does not run the accepted source'
    done = subprocess.run([str(Path(sys.executable).with_name('tkos-governed-control')), *arguments], env=env, text=True,
                          capture_output=True, timeout=300, cwd=ROOT)
    out, err = h.env.redact(done.stdout), h.env.redact(done.stderr)
    response = json.loads(out if done.returncode == 0 else err)
    public_json(h.output / f'control-{case_id}.json', {'case_id': case_id, 'entry': 'tkos-governed-control',
                                                       'arguments': arguments, 'exit_code': done.returncode,
                                                       'stdout': out, 'stderr': err, 'response': response})
    assert done.returncode == expected_exit, f'control command exit mismatch: {case_id}'
    assert response['ok'] is (done.returncode == 0), 'control command result/exit disagreement'
    assert expected_error_code is None or response['error']['code'] == expected_error_code, f'error code: {case_id}'
    return response


@contextmanager
def owner(env, scope_id=None, *, plane=True):
    """owner 连接（事务级打开控制面）；给 scope 时 RLS 限定到该 scope。退出时提交，除非调用方已回滚。"""
    with psycopg.connect(env.values['MIGRATION_DATABASE_URL'], row_factory=dict_row) as conn:
        conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane',%s,true)", ('on' if plane else 'off',))
        if scope_id is not None:
            conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (scope_id,))
        yield conn


def bind(conn, scope_id, object_id, version, contract_version, profile, registered_by='world-v03-acceptance'):
    """追加一行 world 绑定（在调用方的事务里）。"""
    conn.execute(
        """INSERT INTO gov_object_protocol_bindings
           (scope_id, object_id, binding_version, protocol_id, contract_version, profile_id, profile_revision,
            profile_canonical_hash, record_origin, run_id, registered_by, receipt_id, detail)
           VALUES (%s,%s,%s,'tkos.world',%s,%s,%s,%s,'synthetic',NULL,%s,NULL,'{}')""",
        (scope_id, object_id, version, contract_version, profile['profile_id'], profile['revision'],
         profile['canonical_hash'], registered_by))


def forged_profile():
    """契约哈希不符的一份 0.3 profile（只在回滚的探针事务里装）。"""
    return {**PROFILE, 'revision': f"{PROFILE['revision']}-forged-{uid()[:8]}", 'canonical_hash': 'f' * 64,
            'action_contract_ref': {**PROFILE['action_contract_ref'], 'content_sha256': '0' * 64}}


def install_profile_row(conn, scope_id, content):
    conn.execute("""INSERT INTO gov_method_profile_revisions
                    (scope_id, profile_id, revision, schema_version, canonical_hash, action_contract_ref,
                     record_origin, experimental, content, installed_by, install_reason)
                    VALUES (%s,%s,%s,%s,%s,%s,'synthetic',true,%s,'acceptance-probe','world 0.3 binding gate probe')""",
                 (scope_id, content['profile_id'], content['revision'], content['profile_core_schema_version'],
                  content['canonical_hash'], Jsonb(content['action_contract_ref']), Jsonb(content)))


def synthetic_object(conn, scope_id, domain_id, profile, contract_version=V02):
    """回滚事务里的一个合成对象（Task）与它的第 1 版绑定，返回 id。"""
    object_id = uid()
    conn.execute("INSERT INTO gov_objects(object_id,scope_id,domain_id,object_type,lifecycle_status) "
                 "VALUES (%s,%s,%s,'Task','draft')", (object_id, scope_id, domain_id))
    bind(conn, scope_id, object_id, 1, contract_version, profile, 'acceptance-probe')
    return object_id


def probe(conn, attempt):
    """在当前事务里试一次写，回滚；返回 (SQLSTATE, 约束名, 首行信息)，成功写入时返回 None。"""
    try:
        attempt(conn)
    except psycopg.Error as exc:
        conn.rollback()
        return exc.sqlstate, exc.diag.constraint_name, str(exc).splitlines()[0]
    conn.rollback()
    return None


def probe_rebind(env, f, attempt, *, plane=True):
    """owner 的回滚事务里做 attempt(conn)。"""
    with owner(env, f['scope_id'], plane=plane) as conn:
        return probe(conn, attempt)


def probe_rebind_as_app(env, f, attempt):
    """应用角色的回滚事务里做 attempt(conn)：声明写入能力、带上控制面设置（0018 对应用角色不认它）。"""
    with psycopg.connect(env.values['APP_DATABASE_URL'], row_factory=dict_row) as conn:
        conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (f['scope_id'],))
        return probe(conn, attempt)


def probe_event(env, f, contract_version, kind, **columns):
    """owner 的回滚事务里直接插一条 world 事件（发生时刻等于记录时刻，主体是一个对象形式），返回被哪条检查约束拒绝
    （约束名；没被拒绝返回 None）。"""
    values = {'scope_id': f['scope_id'], 'contract_version': contract_version, 'kind': kind,
              'subject_refs': Jsonb([{'object_id': uid()}]), 'principal_id': f['actors']['ceo']['principal_id'],
              'action_id': uid(), **columns}
    names = ', '.join(values) + ', occurred_at, recorded_at'
    marks = ', '.join(['%s'] * len(values)) + ', now(), now()'
    with owner(env, f['scope_id']) as conn:
        found = probe(conn, lambda c: c.execute(f'INSERT INTO gov_world_events ({names}) VALUES ({marks})',
                                                tuple(values.values())))
    return found and found[1]


def control_rows(env, scope_id, statement, params=()):
    """独立观察控制面写的表（owner SQL，只读）。"""
    return owner_rows(env, scope_id, statement, params)
