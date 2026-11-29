import assert from 'node:assert/strict';
import { mkdtemp, readFile, realpath, rm, stat, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { randomUUID } from 'node:crypto';
import { test } from 'node:test';
import { runStoredSource } from '@world-ontology/world-capture/checkpoint';
import { AdapterRegistry } from '../index.mjs';

test('a new caller replays only the original lost run report then checks current source with committed progress', async t => {
  const root = await mkdtemp(join(tmpdir(), 'world-run-state-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const sourceFile = join(root, 'session.jsonl');
  const statePath = join(root, 'component', 'state.json');
  const at = '2026-10-28T12:00:00.000Z';
  const source = { source_id: 'source:checkpoint', device_id: 'device:a', root: sourceFile, canonical_root: sourceFile,
    format: 'codex-rollout-jsonl/1', selection_id: randomUUID(), selection_version: 1,
    binding: { scope_id: randomUUID(), principal_id: randomUUID() }, history: { from: '2026-10-20T00:00:00Z', to: null } };
  await writeFile(sourceFile, [
    { type: 'session_meta', payload: { id: 'synthetic-checkpoint' } },
    { type: 'event_msg', timestamp: at, payload: { type: 'task_complete', turn_id: 'turn-a', last_agent_message: '本机合成结论' } },
  ].map(JSON.stringify).join('\n') + '\n');
  source.canonical_root = await realpath(sourceFile);
  const options = { source, device_id: source.device_id, state_path: statePath, trigger: 'source_change',
    request_key: `source-run:${randomUUID()}`, authorize: async () => true, observed_at: at,
    resolve: () => ({ classification: 'fact', target_ref: `${randomUUID()}@1`, field_key: 'state/current_state',
      quote: '本机合成结论', value: '一次真实必要增量', occurred_at: at }) };
  let writes = 0;
  const reports = [];
  const callbacks = { now: () => at,
    receive: async () => { writes += 1; return { accepted: true, import_ids: [randomUUID()] }; },
    report: async (id, body) => {
      reports.push(body);
      if (reports.length === 1) throw new Error('Committed operational reply lost.');
      return { run: { ...body, run_id: randomUUID(), selection_id: id, binding: source.binding } };
    } };
  const lost = await runStoredSource(options, callbacks);
  assert.equal(lost.status, 'run_receipt_unknown');
  assert.equal(lost.progress, null);
  const saved = JSON.parse(await readFile(statePath, 'utf8'));
  assert.equal(saved.pending.phase, 'report');
  if (process.platform !== 'win32') assert.equal((await stat(statePath)).mode & 0o777, 0o600);
  assert.equal(JSON.stringify(saved).includes('Bearer '), false);
  const recovered = await runStoredSource({ ...options, trigger: 'end_of_day', request_key: `source-run:${randomUUID()}` }, callbacks);
  assert.equal(recovered.status, 'accepted');
  assert.deepEqual(reports[0], reports[1]);
  assert.equal(reports[1].observed_at, at);
  assert.equal(writes, 1);
  assert.equal(recovered.report.planned_batches, 0);
  const committed = JSON.parse(await readFile(statePath, 'utf8'));
  assert.equal(committed.pending, null);
  assert.deepEqual(committed.progress, recovered.progress);
  const blocked = await runStoredSource({ ...options, request_key: `source-run:${randomUUID()}`, registry: new AdapterRegistry() }, callbacks);
  assert.equal(blocked.status, 'blocked');
  assert.equal(JSON.parse(await readFile(statePath, 'utf8')).pending, null);
  const reconnected = await runStoredSource({ ...options, request_key: `source-run:${randomUUID()}` }, callbacks);
  assert.equal(reconnected.status, 'accepted');
  assert.equal(reconnected.report.planned_batches, 0);
  await assert.rejects(runStoredSource({ ...options, source: { ...source,
    binding: { ...source.binding, principal_id: randomUUID() } } }, callbacks), /different person/);
  assert.equal(writes, 1);
});

test('when the replayed report shows its delivery failed, the same call sends that plan again and then checks the source', async t => {
  const root = await mkdtemp(join(tmpdir(), 'world-run-state-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const sourceFile = join(root, 'session.jsonl');
  const statePath = join(root, 'component', 'state.json');
  const at = '2026-10-28T12:00:00.000Z';
  const source = { source_id: 'source:checkpoint', device_id: 'device:a', root: sourceFile, canonical_root: sourceFile,
    format: 'codex-rollout-jsonl/1', selection_id: randomUUID(), selection_version: 1,
    binding: { scope_id: randomUUID(), principal_id: randomUUID() }, history: { from: '2026-10-20T00:00:00Z', to: null } };
  await writeFile(sourceFile, [
    { type: 'session_meta', payload: { id: 'synthetic-checkpoint' } },
    { type: 'event_msg', timestamp: at, payload: { type: 'task_complete', turn_id: 'turn-a', last_agent_message: '本机合成结论' } },
  ].map(JSON.stringify).join('\n') + '\n');
  source.canonical_root = await realpath(sourceFile);
  const options = { source, device_id: source.device_id, state_path: statePath, trigger: 'source_change',
    request_key: `source-run:${randomUUID()}`, authorize: async () => true, observed_at: at,
    resolve: () => ({ classification: 'fact', target_ref: `${randomUUID()}@1`, field_key: 'state/current_state',
      quote: '本机合成结论', value: '一次真实必要增量', occurred_at: at }) };
  // The login expires mid-run: both the delivery and the run report are refused.
  let online = false;
  let writes = 0;
  const reports = [];
  const callbacks = { now: () => at,
    receive: async () => { if (!online) throw new Error('Login expired.'); writes += 1; return { accepted: true, import_ids: [randomUUID()] }; },
    report: async (id, body) => {
      if (!online) throw new Error('Login expired.');
      reports.push(body);
      return { run: { ...body, run_id: randomUUID(), selection_id: id, binding: source.binding } };
    } };
  const lost = await runStoredSource(options, callbacks);
  assert.equal(lost.status, 'run_receipt_unknown');
  assert.equal(JSON.parse(await readFile(statePath, 'utf8')).pending.phase, 'report');
  online = true;
  const resumed = await runStoredSource({ ...options, request_key: `source-run:${randomUUID()}` }, callbacks);
  assert.equal(resumed.status, 'accepted');
  assert.equal(writes, 1);
  assert.equal(reports[0].delivery_status, 'unknown');
  assert.equal(reports[1].accepted_batches, 1);
  assert.equal(resumed.report.planned_batches, 0);
  assert.equal(new Set(reports.map(report => report.request_key)).size, 3);
  assert.equal(JSON.parse(await readFile(statePath, 'utf8')).pending, null);
});

test('replacing a file waits out a brief Windows-style refusal, but not other errors or one that lasts', async t => {
  const { createRequire, syncBuiltinESMExports } = await import('node:module');
  const { renameOver } = await import('@world-ontology/world-capture/checkpoint');
  const fs = createRequire(import.meta.url)('node:fs/promises');
  const real = fs.rename;
  t.after(() => { fs.rename = real; syncBuiltinESMExports(); });
  const root = await mkdtemp(join(tmpdir(), 'world-rename-over-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const target = join(root, 'state.json');
  const refuse = (code, times) => {
    let calls = 0;
    fs.rename = async (from, to) => {
      calls += 1;
      if (calls <= times) throw Object.assign(new Error(`${code}: synthetic`), { code, syscall: 'rename' });
      return real(from, to);
    };
    syncBuiltinESMExports();
    return () => calls;
  };
  for (const code of ['EPERM', 'EACCES', 'EBUSY']) {
    await writeFile(join(root, 'next'), code);
    const calls = refuse(code, 2);
    await renameOver(join(root, 'next'), target, { delay_ms: 1 });
    assert.equal(await readFile(target, 'utf8'), code);
    assert.equal(calls(), 3);
  }
  await writeFile(join(root, 'next'), 'lasting');
  const lasting = refuse('EPERM', Infinity);
  await assert.rejects(renameOver(join(root, 'next'), target, { attempts: 4, delay_ms: 1 }), { code: 'EPERM' });
  assert.equal(lasting(), 4);
  const other = refuse('ENOSPC', Infinity);
  await assert.rejects(renameOver(join(root, 'next'), target, { delay_ms: 1 }), { code: 'ENOSPC' });
  assert.equal(other(), 1);
  assert.equal(await readFile(target, 'utf8'), 'EBUSY');
});
