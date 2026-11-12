"""tkos.world/0.3 独立 API 验收（票 #176）：真 API 进程、隔离库、真 HTTP 与 PostgreSQL。

业务成功只来自 /v1/actions/prepare 与 /v1/actions；SQL 只用于播种身份、独立核对与回滚的数据库探针；原地升级用控制面命令
tkos-governed-control upgrade-world（经安装后的命令入口）。每个拒绝用例都在它能到达的入口上核对 scope 的库快照不变。每条
检查记下所在的场景，按矩阵（matrix.py）判覆盖：检查全过、场景全跑完、矩阵没有未覆盖的格、没有矩阵外的检查、源码运行中
不变时 passed 为 true、退出码为 0。只有 passed 为 true、且用 --commit 钉在一个提交上（工作区开跑前与跑完后
都与该提交一致）时，才写 world_v03_accepted: true。报告同目录另写中文的 report.md。
库可以是 isolated_db 的工具（acceptance.isolated_db.database）新建的，也可以是刚跑完 0.2 独立验收、再升级到本分支的同一个库（同库回归，见 README）。
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess

from psycopg.conninfo import conninfo_to_dict

from acceptance.protocol_a1_independent.support import now, public_json, safe_traceback_frames, source_manifest
from acceptance.runtime.client import Client
from acceptance.world_common.flow import Flow as V01Flow
from acceptance.world_common.harness import MethodHarness
from .agent_face import agent_face
from .features import delegation, guards, records, structured_fields
from .fixture import CONTRACT, PROFILE, REGISTRY, ROOT, V01, V02, V03, owner
from .matrix import REGISTRY as R03, REGISTRY_02 as R02, evaluate, render_markdown
from .plans import plan_rules
from .probes import database, unswitched_clients
from .regression import fingerprint, regression, replay
from .rehearsal import mapping, seed, upgrade
from .state_cells import state_cells
from .upgraded import boundary, cross_version

MIGRATION = '0041_world_v03.sql'
SCENARIOS = ['migration', 'seed', 'upgrade', 'mapping', 'database', 'unswitched_clients', 'boundary', 'cross_version',
             'records', 'guards', 'structured_fields', 'delegation', 'plan_rules', 'agent_face', 'state_cells', 'replay',
             'regression']
# 0.3 锁版钉定的文件（ADR-0009：契约、登记、profile、支持登记、迁移 0041 与随包登记），钉提交时逐个记下 SHA256。
FROZEN = ('docs/contracts/tkos-world-0.3.md', 'docs/contracts/world-registry-0.3.json',
          'docs/contracts/world-profile-0.3.json', 'docs/runtime-world-support-0.3.json',
          'src/memory_service_app/migrations/0041_world_v03.sql',
          'src/memory_service_runtime/governed/resources/world-registry-0.3.json',
          'src/memory_service_runtime/governed/world_v03_profile.py')
SCOPE = (f"tkos.world/0.3 APIs and the in-place upgrade from tkos.world/0.2 "
         f"({'locked' if R03['status'] == 'frozen' else 'unlocked'}: registry status {R03['status']}, profile {PROFILE['profile_id']} "
         f"{PROFILE['revision']} canonical_hash {PROFILE['canonical_hash']}, contract sha256 "
         f"{PROFILE['action_contract_ref']['content_sha256']}, registry {PROFILE['world_registry_ref']['revision']} sha256 "
         f"{PROFILE['world_registry_ref']['content_sha256']})")


def _git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True).strip()


def drift(sha):
    """工作区里与该提交不一致的文件（改过的与未跟踪的，忽略的产物目录不算）。"""
    return _git('diff', '--name-only', sha).split() + _git('ls-files', '--others', '--exclude-standard').split()


def pin(commit):
    """钉定的完整提交号；工作区与它不一致就拒绝开跑。"""
    sha = _git('rev-parse', '--verify', commit + '^{commit}')
    if drift(sha):
        raise ValueError('the working tree differs from the pinned commit: ' + ', '.join(drift(sha)))
    return sha


class Book:
    """记账：检查按名字记一次、记下它所在的场景，不成立即记为失败并中止这次运行；报告带上矩阵的判定。"""

    def __init__(self, output: Path):
        self.output, self.checks, self.where, self.metadata, self.started_at = output, {}, {}, {}, now()

    def check(self, name, value=True):
        if name in self.checks:
            raise ValueError('a check cannot be silently replaced')
        running = [scenario for scenario, row in self.metadata.get('scenarios', {}).items() if row['status'] == 'running']
        self.checks[name], self.where[name] = bool(value), running[0] if running else None
        self.save()
        print(('PASS ' if value else 'FAIL ') + name, flush=True)
        if not value:
            raise AssertionError(name)

    def save(self, **extra):
        self.metadata.update(extra)
        scenarios = self.metadata.get('scenarios', {})
        complete = all(scenarios.get(name, {}).get('status') == 'completed' for name in SCENARIOS)
        matrix = evaluate(self.checks, self.where, scenarios)
        passed = (complete and all(self.checks.values()) and not self.metadata.get('run_error')
                  and matrix['matrix_passed'] and self.metadata.get('source_unchanged', True) is True)
        result = {**self.metadata, 'scope': SCOPE,
                  'started_at': self.started_at, 'updated_at': now(), 'checks': self.checks,
                  'check_scenarios': self.where,
                  'checks_passed': sum(self.checks.values()), 'checks_failed': len(self.checks) - sum(self.checks.values()),
                  'all_scenarios_completed': complete, **matrix, 'passed': passed,
                  'world_v03_accepted': passed and bool(self.metadata.get('source_commit')),
                  'released': False, 'deployed': False}
        public_json(self.output / 'report.json', result)
        return result


class Flow(V01Flow):
    """world 的公开 HTTP 驱动：命令默认声明 self.contract（演练 scope 升级前 0.2、升级后 0.3），contract 给出时按它发；
    目标取当前最新修订（0.2、0.3 的读投影把修订 id 与对象行的并发版本放在 business 组里，0.1 在顶层）。"""

    def __init__(self, h, url, f, contract, reader):
        super().__init__(h, url, f)
        self.contract, self.reader = contract, reader

    def command(self, kind, params, *, key=None, expected_versions=None, contract=None):
        body = Client.command(kind, deepcopy(params), expected_versions=expected_versions, key=key)
        body['contract_version'] = contract or self.contract
        return body

    def target(self, oid):
        view = self.read(self.reader, oid)
        found = view.get('business', view)
        return {'object_id': oid, 'revision_id': found['revision_id'], 'expected_version': found['object_version']}

    def targeted(self, kind, oid, params, target=None, contract=None):
        body = self.command(kind, params, contract=contract)
        body['target'] = target or self.target(oid)
        return body


class World:
    """一次运行里各场景共用的东西：harness、源码、两个 scope 的夹具与 HTTP 驱动、演练的对象与读回。"""

    def __init__(self, h, source, url, regress=None):
        self.h, self.source, self.url = h, source, url
        self.regress = regress  # 同库回归：(锁版副本读回的私有文件, 0.2 验收的 identities.json)，没给是 None
        self.flows = []

    def connect(self):
        """身份播种之后建两个 scope 的 HTTP 驱动（每个身份一个客户端）。"""
        self.flow = Flow(self.h, self.url, self.f, V02, 'company-ic')
        self.cflow = Flow(self.h, self.url, self.control, V02, 'ceo')
        self.flows = [self.flow, self.cflow]

    def connect_scope(self, f, contract, reader):
        """给库里之前留下的一个 scope 建 HTTP 驱动（同库回归），随运行一起关。"""
        flow = Flow(self.h, self.url, f, contract, reader)
        self.flows.append(flow)
        return flow

    def close(self):
        for flow in self.flows:
            flow.close()


def migration(book, w, upgrade_evidence):
    """0041 作为升级的一步应用、重复为空；库里应用过的迁移正好是这份源码的迁移；库里的 world 迁移逐个对得上这份源码（文件名
    与 SHA256）；事件约束分开管 0.2 与 0.3 的行；已有的事件（同库回归时是 0.1、0.2 验收留下的）只被校验、不被改写——这里记下
    开跑前每个 scope 的行指纹，regression 场景跑完时再对一遍。"""
    check = book.check
    h, source = w.h, w.source
    upgraded = json.loads(upgrade_evidence.read_text())
    database = conninfo_to_dict(h.env.values['APP_DATABASE_URL'])['dbname']
    check('the_upgrade_applied_0041_to_this_database_and_repeating_it_applies_nothing',
          upgraded['database'] == database and MIGRATION in upgraded['applied'] and upgraded['repeat_applied'] == [])
    with h.app_connection() as conn:
        recorded = {row['name']: row['sha256'] for row in conn.execute('SELECT name, sha256 FROM schema_migrations')}
    files = sorted((source / 'memory_service_app/migrations').glob('*.sql'))
    check('the_applied_migrations_are_exactly_those_of_the_source', sorted(recorded) == [path.name for path in files])
    world = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files if '_world_' in path.name}
    check('the_world_migrations_in_the_database_are_exactly_those_of_the_accepted_source',
          MIGRATION in world and {name: recorded.get(name) for name in world} == world
          and sorted(name for name in recorded if '_world_' in name) == sorted(world)
          and upgraded['applied'] == [path.name for path in files][-len(upgraded['applied']):])
    with owner(h.env) as conn:
        constraints = {row['conname']: row['definition'] for row in conn.execute(
            "SELECT conname, pg_get_constraintdef(oid) AS definition FROM pg_constraint "
            "WHERE conrelid='gov_world_events'::regclass AND contype='c'")}
        existing = conn.execute('SELECT contract_version, kind, count(*) AS n FROM gov_world_events '
                                'GROUP BY contract_version, kind').fetchall()
    check('the_event_log_holds_0_2_rows_to_the_0_2_kinds_and_0_3_rows_to_their_own_check',
          {'ck_gov_world_event_v01', 'ck_gov_world_event_v02', 'ck_gov_world_event_v02_kind',
           'ck_gov_world_event_v03'} <= set(constraints)
          and all(f"'{version}'" in constraints['ck_gov_world_event_contract'] for version in (V01, V02, V03)))
    kinds = {V02: {item['kind'] for item in R02['event_kinds']}, V03: {item['kind'] for item in R03['event_kinds']}}
    book.metadata['existing_events'] = {f"{row['contract_version']} {row['kind']}": row['n'] for row in existing}
    check('existing_events_are_0_1_or_0_2_rows_and_none_is_0_3',
          all(row['contract_version'] in (V01, V02) for row in existing)
          and all(row['kind'] in kinds[V02] for row in existing if row['contract_version'] == V02))
    w.pre_existing = fingerprint(h.env)


def run(book, h, source, upgrade_evidence, regress=None):
    scenarios = book.metadata['scenarios']

    @contextmanager
    def scenario(name):
        scenarios[name] = {'status': 'running'}
        book.save()
        yield
        scenarios[name] = {'status': 'completed'}
        book.save()

    process, url, _ = h.start_api(source)
    w = World(h, source, url, regress)
    try:
        with scenario('migration'):
            migration(book, w, upgrade_evidence)
        with scenario('seed'):
            seed(book, w)
        with scenario('upgrade'):
            upgrade(book, w)
        with scenario('mapping'):
            mapping(book, w)
        with scenario('database'):
            database(book, w)
        with scenario('unswitched_clients'):
            unswitched_clients(book, w)
        with scenario('boundary'):
            boundary(book, w)
        with scenario('cross_version'):
            cross_version(book, w)
        with scenario('records'):
            records(book, w)
        with scenario('guards'):
            guards(book, w)
        with scenario('structured_fields'):
            structured_fields(book, w)
        with scenario('delegation'):
            delegation(book, w)
        with scenario('plan_rules'):
            plan_rules(book, w)
        with scenario('agent_face'):
            agent_face(book, w)
        with scenario('state_cells'):
            state_cells(book, h, w)
        with scenario('replay'):
            replay(book, w)
        with scenario('regression'):
            regression(book, w)
    finally:
        w.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path, required=True)
    parser.add_argument('--private', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--upgrade-evidence', type=Path, required=True,
                        help='isolated_db 的 database upgrade 或同库回归的升级（regress.py upgrade）写的 upgrade.json')
    parser.add_argument('--commit', help='钉定验收的提交（工作区必须与它一致）；不给是开发运行，报告不写验收通过')
    parser.add_argument('--regress-reads', type=Path, help='同库回归：regress.py capture 存下的读回（私有文件）')
    parser.add_argument('--regress-identities', type=Path, help='同库回归：0.2 验收私有目录里的 identities.json')
    args = parser.parse_args()
    if (args.regress_reads is None) != (args.regress_identities is None):
        parser.error('--regress-reads and --regress-identities go together')
    if not __debug__:
        raise SystemExit('the acceptance oracle is written as assertions; run without -O')
    if args.private.exists() or args.output.exists():
        raise ValueError('Use fresh private and output paths')
    commit = pin(args.commit) if args.commit else None
    args.private.mkdir(parents=True, mode=0o700)
    source = (ROOT / 'src').resolve()
    h = MethodHarness(args.env_file.resolve(), args.output.resolve(), args.private.resolve())
    book = Book(h.output)
    book.save(scenarios={}, source_root=str(source), source_commit=commit,
              frozen_files={path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in FROZEN}
              if commit else {}, contract_sha256=hashlib.sha256(CONTRACT.read_bytes()).hexdigest(),
              registry_sha256=hashlib.sha256(REGISTRY.read_bytes()).hexdigest())
    initial = source_manifest(source)
    error = None
    try:
        run(book, h, source, args.upgrade_evidence.resolve(),
            args.regress_reads and (args.regress_reads.resolve(), args.regress_identities.resolve()))
    except BaseException as exc:  # noqa: BLE001 - recorded in the report, re-raised after the harness is closed
        error = exc
        details = {'exception_type': type(exc).__name__, 'frames': safe_traceback_frames(exc)}
        for row in book.metadata['scenarios'].values():
            if row['status'] == 'running':
                row.update(status='failed', **details)
        book.save(run_error=details)
    finally:
        try:
            h.close()
        finally:
            moved = drift(commit) if commit else []
            unchanged = source_manifest(source) == initial and not moved
            result = book.save(source_unchanged=unchanged, working_tree_drift=moved)
            (h.output / 'report.md').write_text(render_markdown(result), encoding='utf-8')
            print(json.dumps({key: result[key] for key in ('passed', 'world_v03_accepted', 'checks_passed',
                                                           'checks_failed', 'all_scenarios_completed',
                                                           'matrix_passed')}
                             | {'cells': result['matrix']['cells'], 'covered': result['matrix']['covered'],
                                'not_applicable': result['matrix']['not_applicable'],
                                'uncovered': len(result['matrix']['uncovered'])}))
            if not unchanged and error is None:
                error = RuntimeError('source changed during the acceptance run; rerun on a stable checkout')
    if error is not None:
        raise error
    if result['passed'] is not True:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
