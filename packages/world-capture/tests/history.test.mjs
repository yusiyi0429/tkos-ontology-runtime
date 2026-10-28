import assert from 'node:assert/strict';
import { appendFile, mkdtemp, realpath, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { capture, deliver, selectedHistoryMatches, selectedSource } from '../index.mjs';

async function setup(t) {
  const root = await mkdtemp(join(tmpdir(), 'world-history-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const location = { root, canonical_root: await realpath(root) };
  const selection = { selection_id: '6cbeb7c9-5887-4af7-99c3-ab7aac2335fb', version: 1, status: 'active',
    binding: { scope_id: 'db545d32-b2ba-4874-a2a0-fb0e52b5df42', principal_id: '4e3cdb8b-91a6-402e-8a33-26ad47d29592' },
    choice: { source: { source_id: 'selected-local-history', locator: 'local-capture:selected-history' }, version_scope: 'authorized_increments',
      read_evidence: { kind: 'own_material' }, transfer_evidence: { kind: 'own_material' },
      history: { start_at: '2026-10-20T00:00:00Z', end_at: null, calendar_reference: 'profile:personal-weekdays', time_zone: 'Asia/Singapore' } } };
  const source = selectedSource({ selection, location, device_id: 'personal-device-a', format: 'codex-rollout-jsonl/1' });
  const path = join(root, 'old-session.jsonl');
  await writeFile(path, JSON.stringify({ type: 'session_meta', timestamp: '2025-01-01T00:00:00Z', payload: { id: 'synthetic-history' } }) + '\n');
  const report = (id, day) => JSON.stringify({ type: 'event_msg', timestamp: `${day}T09:00:00Z`,
    payload: { type: 'task_complete', turn_id: id, last_agent_message: `Synthetic ${id}` } }) + '\n';
  return { selection, source, path, report };
}

test('离线多日恢复遍历全部已确认缺口，保留原时间和进度，不只补前一个工作日', async t => {
  const { selection, source, path, report } = await setup(t);
  const authorize = async context => selectedHistoryMatches(context, selection);
  const resolve = entry => ({ classification: 'fact', target_ref: '1d067f23-0dc5-4c36-b50f-c094c8b1e481@1',
    field_key: 'state/current_state', quote: '必要合成结论', value: entry.text, occurred_at: entry.reported_at });
  const received = new Map();
  const receive = async batch => {
    for (const item of batch.increment.items) received.set(`${item.item_id}@${item.item_version}`, item.occurred_at);
    return { accepted: true };
  };
  await appendFile(path, report('outside-history', '2026-10-19') + report('first', '2026-10-20'));
  const first = await capture({ source, device_id: source.device_id, authorize, resolve, observed_at: '2026-10-21T00:00:00Z' });
  const firstAck = await deliver(first, { authorize, receive });
  assert.equal(received.size, 1);

  for (const day of ['2026-10-22', '2026-10-23', '2026-10-26']) await appendFile(path, report(`offline-${day}`, day));
  const recovered = await capture({ source, device_id: source.device_id, authorize, resolve,
    progress: JSON.parse(JSON.stringify(firstAck.progress)), observed_at: '2026-10-27T01:00:00Z' });
  const items = recovered.batches.flatMap(batch => batch.increment.items);
  assert.equal(items.length, 3);
  assert.deepEqual(items.map(item => item.occurred_at), ['2026-10-22T09:00:00.000Z', '2026-10-23T09:00:00.000Z', '2026-10-26T09:00:00.000Z']);
  const finalAck = await deliver(JSON.parse(JSON.stringify(recovered)), { authorize, receive });
  assert.equal(received.size, 4);
  const again = await capture({ source, device_id: source.device_id, authorize,
    resolve: () => assert.fail('已确认接收的历史不可重新提炼'), progress: finalAck.progress, observed_at: '2026-10-28T01:00:00Z' });
  assert.deepEqual(again.batches, []);
  assert.equal(again.coverage.code, 'no_new_content');
});

test('撤销、范围变化与换版使待执行补传停止；已接收的历史不被删除', async t => {
  const { selection, source, path, report } = await setup(t);
  let current = selection;
  const authorize = async context => selectedHistoryMatches(context, current);
  await appendFile(path, report('unsubmitted', '2026-10-21'));
  const plan = await capture({ source, device_id: source.device_id, authorize, observed_at: '2026-10-22T00:00:00Z' });
  const calls = [];
  const receive = async batch => { calls.push(batch); return { accepted: true }; };
  current = { ...selection, status: 'revoked', version: 2 };
  assert.equal((await deliver(plan, { authorize, receive })).status, 'permission_denied');
  const denied = await capture({ source, device_id: source.device_id, authorize, observed_at: '2026-10-23T00:00:00Z' });
  assert.equal(denied.coverage.read_files, 0);
  assert.deepEqual(calls, []);

  current = { ...selection, choice: { ...selection.choice, history: { ...selection.choice.history, start_at: '2026-10-21T00:00:00Z' } } };
  assert.equal((await deliver(plan, { authorize, receive })).status, 'permission_denied');
  current = { ...selection, version: 2 };
  assert.equal((await deliver(plan, { authorize, receive })).status, 'permission_denied');
  current = selection;
  assert.equal((await deliver(plan, { authorize, receive })).status, 'accepted');
  assert.equal(calls.length, 1);
});

test('现在补传闭合旧区间：版本就绪采用实际报告时间，观察和事实时间保持分别表达', async t => {
  const { selection, source, path, report } = await setup(t);
  const current = { ...selection, choice: { ...selection.choice,
    history: { ...selection.choice.history, end_at: '2026-10-27T00:00:00Z' } } };
  const selected = selectedSource({ selection: current, location: source, device_id: source.device_id, format: source.format });
  await appendFile(path, report('old-one', '2026-10-21') + report('old-two', '2026-10-26') + report('outside-end', '2026-10-28'));
  const plan = await capture({ source: selected, device_id: source.device_id,
    authorize: async context => selectedHistoryMatches(context, current), observed_at: '2026-10-29T01:00:00Z',
    resolve: () => ({ classification: 'fact', target_ref: '1d067f23-0dc5-4c36-b50f-c094c8b1e481@1',
      field_key: 'state/current_state', quote: 'A newly available report of an older fact.',
      value: 'An older fact remains dated as originally happened.', occurred_at: '2026-10-01T01:00:00Z' }) });
  assert.equal(plan.coverage.status, 'ready');
  assert.equal(plan.coverage.checked_at, '2026-10-29T01:00:00.000Z');
  assert.equal(plan.batches.length, 1);
  assert.equal(plan.batches[0].increment.items.length, 2);
  assert.equal(plan.batches[0].increment.source_ready_at, '2026-10-26T09:00:00.000Z');
  assert.ok(plan.batches[0].increment.items.every(item => item.occurred_at === '2026-10-01T01:00:00.000Z'));
});

test('固定单快照授权不能变成持续扫描历史范围的许可', async t => {
  const { selection, source } = await setup(t);
  const snapshot = { ...selection, choice: { ...selection.choice, version_scope: 'selected_snapshot', selected_snapshot: 'one-version' } };
  assert.throws(() => selectedSource({ selection: snapshot, location: source, device_id: source.device_id, format: source.format }), TypeError);
  assert.throws(() => selectedHistoryMatches(source, snapshot), TypeError);
});
