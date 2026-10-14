"""同库回归的两步工具（票 #176 场景 8，做法见 README「同库回归」）：

- capture：0.2 独立矩阵在锁版副本里跑完之后、库升级之前，用锁版副本的源码起 API，以 0.2 验收留下的身份（它私有目录里的
  identities.json：0.2 scope 的 outsider、0.1 scope 的 CEO）读这两个 scope 里每个对象的取对象与取事件，存进私有文件。0.3 的跑器
  拿 --regress-reads 与 --regress-identities 在同一个库上用这份源码再读一遍，逐个比（regression 场景）。
- upgrade：把这个库从锁版副本的源码升级到这份源码：应用排在库里最新迁移之后的那些（0040、0041），重复为空，再按发布规则
  授予应用角色权限，写下 upgrade.json 交给 0.3 的跑器（--upgrade-evidence）。

只接受 method_v05 的 create/upgrade 建的库（tkos_a1_method_*），端点必须是隔离验收容器的回环端口；不打印凭据，不动别的库与容器。
导入不做任何事。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict

from acceptance.execution_a3_independent.database import grants
from acceptance.method_independent.harness import MethodHarness
from acceptance.method_v05.database import DATABASE, same_instance
from acceptance.protocol_a1_independent.database import source_migrate
from acceptance.protocol_a1_independent.support import Environment, private_json, public_json
from acceptance.runtime.client import Client

READERS = (('scope_id', 'outsider'), ('foreign_scope_id', 'foreign_ceo'))  # 0.2 scope 与 0.1 scope 各一位读者


def objects(env, scope_id):
    """scope 里全部对象的 id（owner，只读，按 id）。"""
    with psycopg.connect(env.values['MIGRATION_DATABASE_URL']) as conn:
        conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (scope_id,))
        return [row[0] for row in conn.execute(
            'SELECT object_id::text FROM gov_objects WHERE scope_id=%s ORDER BY object_id', (scope_id,)).fetchall()]


def read_back(client, oid):
    """一个对象的取对象与取事件：(状态码, 响应体)。"""
    found = {}
    for name, path in (('object', f'/v1/world/objects/{oid}'), ('events', f'/v1/world/objects/{oid}/events')):
        response = client.request('GET', path, expected={200, 404, 409})
        found[name] = {'status': response.status_code, 'body': response.json()}
    return found


def read_scopes(h, url, identities):
    """按 identities 里两位读者读两个 scope 的每个对象，返回 {scope_id: {'reader', 'objects': {对象 id: 读回}}}。"""
    reads = {}
    for scope_key, alias in READERS:
        actor = identities['actors'][alias]
        h.fixture_tokens.append(actor['token'])
        client = Client(url, actor['token'], alias, h.log)
        try:
            scope_id = identities[scope_key]
            reads[scope_id] = {'reader': alias, 'objects': {oid: read_back(client, oid) for oid in objects(h.env, scope_id)}}
        finally:
            client.close()
    return reads


def capture(args):
    h = MethodHarness(args.env_file.resolve(), args.output.resolve(), args.private.resolve())
    try:
        _, url, _ = h.start_api(args.source.resolve())
        reads = read_scopes(h, url, json.loads(args.identities.read_text()))
    finally:
        h.close()
    private_json(args.private / 'reads.json', reads)
    summary = {'source': str(args.source.resolve()), 'reads': str(args.private / 'reads.json'),
               'scopes': {scope: len(row['objects']) for scope, row in reads.items()}}
    public_json(args.output / 'capture.json', summary)
    return summary


def upgrade(args):
    if args.output.exists():
        raise ValueError('upgrade requires a fresh output directory')
    env = Environment(args.env_file)
    database = conninfo_to_dict(env.values['MIGRATION_DATABASE_URL'])['dbname']
    if not DATABASE.fullmatch(database):
        raise ValueError('upgrade requires a database made by acceptance.method_v05.database')
    same_instance(env)
    with psycopg.connect(env.values['MIGRATION_DATABASE_URL']) as conn:
        newest = max(row[0] for row in conn.execute('SELECT name FROM schema_migrations').fetchall())
    source = args.source.resolve()
    expected = sorted(path.name for path in (source / 'memory_service_app/migrations').glob('*.sql') if path.name > newest)
    first = source_migrate(env, source, args.output / 'migrate-first.json')
    second = source_migrate(env, source, args.output / 'migrate-repeat.json')
    assert expected and first['applied'] == expected, (first['applied'], expected)
    assert second['applied'] == []
    grants(env)
    result = {'database': database, 'source': str(source), 'previous_newest': newest, 'applied': first['applied'],
              'repeat_applied': second['applied'], 'existing_databases_modified': False, 'containers_modified': False}
    public_json(args.output / 'upgrade.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    take = commands.add_parser('capture', help='库升级之前用锁版副本的源码读回 0.2 验收留下的两个 scope')
    take.add_argument('--env-file', type=Path, required=True)
    take.add_argument('--identities', type=Path, required=True, help='0.2 验收私有目录里的 identities.json')
    take.add_argument('--source', type=Path, required=True, help='锁版副本的 src')
    take.add_argument('--private', type=Path, required=True)
    take.add_argument('--output', type=Path, required=True)
    lift = commands.add_parser('upgrade', help='把库升级到这份源码（只应用库里还没有的迁移）')
    lift.add_argument('--env-file', type=Path, required=True)
    lift.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[2] / 'src')
    lift.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'capture' and (args.private.exists() or args.output.exists()):
        raise ValueError('Use fresh private and output paths')
    print(json.dumps(capture(args) if args.command == 'capture' else upgrade(args), ensure_ascii=False))


if __name__ == '__main__':
    main()
