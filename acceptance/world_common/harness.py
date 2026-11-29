"""验收共用的进程控制与库探针：MethodHarness 起带检查点控制的真 API 进程，immutable_owner_probe 在回滚的 owner
事务里试改不可变历史。"""
from pathlib import Path
import json
import sys
import uuid

import psycopg
from psycopg import sql

from acceptance.protocol_a1_independent.support import Harness, wait


class MethodHarness(Harness):
    def start_api(self, source: Path, *, old=False, updates=None):
        if old:
            return super().start_api(source, old=True, updates=updates)
        ready = self.private / ('api-ready-' + uuid.uuid4().hex + '.json')
        args = [sys.executable, '-I', str(Path(__file__).with_name('api_process.py')),
                '--source', str(source.resolve()), '--ready-file', str(ready),
                '--control-dir', str(self.control), '--key-file', str(self.key_file)]
        process = self.spawn('method-api', args, updates=updates)

        def started():
            if ready.exists():
                return json.loads(ready.read_text())
            if process.poll() is not None:
                raise AssertionError('Method API exited before readiness; inspect redacted process log')
            return None

        info = wait(started)
        assert Path(info['application_source']).resolve().is_relative_to(source.resolve())
        return process, info['url'], ready


def immutable_owner_probe(h,f,*, table: str, column: str, key_column: str, key: str):
    before=h.snapshot(f);failure=None
    conn=psycopg.connect(h.env.values['MIGRATION_DATABASE_URL'])
    try:
        conn.execute("SELECT set_config('app.runtime_write_capability','world-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)",(f['scope_id'],))
        count=conn.execute(sql.SQL('SELECT count(*) FROM {} WHERE scope_id=%s AND {}=%s').format(
            sql.Identifier(table),sql.Identifier(key_column)),(f['scope_id'],key)).fetchone()[0]
        assert count==1
        try:
            conn.execute(sql.SQL('UPDATE {} SET {}={} WHERE scope_id=%s AND {}=%s').format(
                sql.Identifier(table),sql.Identifier(column),sql.Identifier(column),sql.Identifier(key_column)),
                (f['scope_id'],key))
        except psycopg.Error as error:failure=error.sqlstate
        # gov_reject_mutation (0016) deliberately returns object_not_in_prerequisite_state.
        assert failure == '55000','immutable history accepted an owner UPDATE'
    finally:conn.rollback();conn.close()
    assert h.snapshot(f)==before
    return {'table':table,'owner_write_rejected':True,'sqlstate':failure,'all_state_unchanged':True}
