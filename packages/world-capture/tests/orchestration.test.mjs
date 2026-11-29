import assert from 'node:assert/strict';
import { appendFile, mkdtemp, realpath, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { test } from 'node:test';
import { leased } from '@world-ontology/world-capture';
import { runSource, watchSource } from '@world-ontology/world-capture/orchestration';

const at = '2026-10-28T12:00:00Z';
async function changeUntilObserved(file, observed) {
  let failed;
  const writeFailed = new Promise((_, reject) => { failed = reject; });
  const append = () => appendFile(file, '\n').catch(failed);
  const changes = setInterval(append, 50);
  try {
    await append();
    return await Promise.race([observed, writeFailed]);
  } finally { clearInterval(changes); }
}

async function fixture(t) {
  const root = await mkdtemp(join(tmpdir(), 'world-runs-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const source = { source_id: 'source:synthetic', device_id: 'device:a', root, canonical_root: await realpath(root), format: 'codex-rollout-jsonl/1',
    binding: { scope_id: randomUUID(), principal_id: randomUUID() }, selection_id: randomUUID(), selection_version: 1,
    history: { from: '2026-10-20T00:00:00Z', to: null } };
  const file = join(root, 'session.jsonl');
  const content = [
    { type: 'session_meta', payload: { id: 'synthetic-session' } },
    { type: 'event_msg', timestamp: at, payload: { type: 'task_complete', turn_id: 'turn-a', last_agent_message: '合成来源结论。' } },
  ].map(row => JSON.stringify(row)).join('\n') + '\n';
  await writeFile(file, content);
  const options = { source, device_id: source.device_id, authorize: async () => true, observed_at: at,
    request_key: `run:${randomUUID()}`, trigger: 'source_change', resolve: () => ({ classification: 'fact',
      target_ref: `${randomUUID()}@1`, field_key: 'state/current_state', value: '合成结果', quote: '合成来源结论。', occurred_at: at }) };
  const reports = [];
  const business = [];
  const callbacks = { now: () => at,
    receive: async batch => { business.push(batch); return { accepted: true, import_ids: [randomUUID()] }; },
    report: async (id, body) => { reports.push(body); return { run: { ...body, run_id: randomUUID(), selection_id: id, binding: source.binding } }; } };
  return { source, file, content, options, callbacks, reports, business };
}

test('source change sends the increment once; end-of-day checks progress and creates no empty business batch', async t => {
  const f = await fixture(t);
  const changed = await runSource(f.options, f.callbacks);
  assert.equal(changed.status, 'accepted');
  assert.equal(f.business.length, 1);
  assert.equal(f.business[0].increment.items[0].occurred_at, '2026-10-28T12:00:00.000Z');
  const checked = await runSource({ ...f.options, request_key: `run:${randomUUID()}`, trigger: 'end_of_day', progress: JSON.parse(JSON.stringify(changed.progress)) }, f.callbacks);
  assert.equal(checked.status, 'accepted');
  assert.equal(f.business.length, 1);
  assert.equal(checked.report.coverage_code, 'no_new_content');
  assert.equal(checked.report.planned_batches, 0);
  assert.equal(checked.report.import_ids.length, 0);
  assert.deepEqual(f.reports.map(v => v.trigger), ['source_change', 'end_of_day']);
});

test('parse failure and unreadable source are operational gaps, not successful empty work', async t => {
  const f = await fixture(t);
  await writeFile(f.file, '{invalid json}\n');
  const failed = await runSource(f.options, f.callbacks);
  assert.equal(failed.report.coverage_status, 'partial');
  assert.equal(failed.report.coverage_code, 'coverage_incomplete');
  assert.ok(failed.report.issues.some(v => v.code === 'parse_failed'));
  assert.equal(f.business.length, 0);
  const absent = await runSource({ ...f.options, request_key: `run:${randomUUID()}`, source: { ...f.source, root: join(f.source.root, 'absent') } }, f.callbacks);
  assert.equal(absent.report.coverage_status, 'unavailable');
  assert.equal(absent.report.delivery_status, 'blocked');
  assert.equal(f.business.length, 0);
});

test('lost operational acknowledgement preserves exact report and does not commit progress', async t => {
  const f = await fixture(t);
  const lost = await runSource(f.options, { ...f.callbacks, report: async () => { throw new Error('synthetic response loss'); } });
  assert.equal(lost.status, 'run_receipt_unknown');
  assert.equal(lost.progress, null);
  assert.equal(f.business.length, 1);
  const stored = await f.callbacks.report(f.source.selection_id, lost.report);
  assert.deepEqual(stored.run.request_key, lost.report.request_key);
  assert.equal(stored.run.started_at, '2026-10-28T12:00:00.000Z');
  assert.equal(JSON.stringify(lost.report).includes('合成来源结论'), false);
});

test('real source filesystem changes enter the public runner, with no parallel reads', { timeout: 6000 }, async t => {
  const f = await fixture(t);
  let progress = null;
  let active = 0;
  let maximum = 0;
  let complete;
  const completed = new Promise(resolve => { complete = resolve; });
  const errors = [];
  const watcher = await watchSource({ source: f.source, authorize: f.options.authorize, settle_ms: 20, gap_ms: 20,
    onError: value => { errors.push(value); complete(); }, onChange: async () => {
    maximum = Math.max(maximum, ++active);
    const result = await runSource({ ...f.options, request_key: `run:${randomUUID()}`, progress }, f.callbacks);
    progress = result.progress;
    active -= 1;
    complete();
  } });
  t.after(() => watcher.close());
  // Native filesystem events may coalesce; exercise real changes until observed.
  await changeUntilObserved(f.file, completed);
  watcher.close();
  assert.equal(maximum, 1);
  assert.equal(errors.length, 0);
  assert.equal(f.business.length, 1);
});

test('source revocation stops an existing watcher before processing the next change', { timeout: 6000 }, async t => {
  const f = await fixture(t);
  let allowed = true;
  let changes = 0;
  let complete;
  const done = new Promise(resolve => { complete = resolve; });
  // A lease shorter than the time the first change takes to settle, so the next change finds the revocation.
  const watcher = await watchSource({ source: f.source, authorize: leased(async () => allowed, { ttl_ms: 10 }), settle_ms: 40, gap_ms: 40,
    onChange: async () => { changes += 1; }, onError: complete });
  t.after(() => watcher.close());
  allowed = false;
  const failure = await changeUntilObserved(f.file, done);
  assert.equal(failure.code, 'source_authorization_changed');
  assert.equal(failure.handler.principal_id, f.source.binding.principal_id);
  assert.equal(changes, 0);
});
