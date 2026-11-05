import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { mkdtemp, writeFile, readFile, copyFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { capture, deliver, leased, AdapterRegistry, prepareSourceLocation } from '../index.mjs';

test('隔离HTTP接收后断开响应：不确认读取进度，原批次重放只接收一条原结论', async t => {
  const root = await mkdtemp(join(tmpdir(), 'world-capture-delivery-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const path = join(root, 'synthetic.jsonl');
  await copyFile(fileURLToPath(new URL('./fixtures/codex-old-session.jsonl', import.meta.url)), path);
  const original = await readFile(path);
  const source = { ...await prepareSourceLocation(root), format: 'codex-rollout-jsonl/1', source_id: 'isolated-source', device_id: 'device-a',
    selection_id: '9fb82bf9-07c5-4122-a4d7-f537e67a65e7', selection_version: 1,
    binding: { scope_id: '2edd1594-17a1-4d22-a845-e1ac4bd7f4a1', principal_id: 'f42fd449-7bd4-4d09-ac5e-4dcd1f173d39' },
    history: { from: '2026-10-28T00:00:00Z', to: '2026-10-29T00:00:00Z' } };
  const plan = await capture({ source, device_id: 'device-a', authorize: async () => true, observed_at: '2026-10-28T03:00:00Z',
    resolve: entry => entry.role === 'assistant' ? { classification: 'fact',
      target_ref: '398835c2-31c3-4572-9d81-75b7f452b5aa@1', field_key: 'state.progress',
      value: '仅为Agent报告，未独立确认', quote: '本地回归通过；尚未发布。', occurred_at: '2026-10-28T02:01:00Z' } : null });
  const drafts = join(root, 'local-draft.json');
  await writeFile(drafts, JSON.stringify(plan));
  let calls = 0;
  const accepted = new Map();
  const server = createServer(async (req, res) => {
    calls += 1;
    let bytes = '';
    for await (const part of req) bytes += part.toString('utf8');
    const body = JSON.parse(bytes);
    assert.equal(req.url, `/v1/world-app/sources/${source.selection_id}/imports`);
    assert.ok(Object.keys(body).every(k => ['selection_version', 'increment'].includes(k)));
    assert.equal(body.increment.format, 'world-source-increment/0.1');
    assert.equal(body.increment.items.length, 1);
    const item = body.increment.items[0];
    assert.equal(item.quote, '本地回归通过；尚未发布。');
    assert.equal(item.classification, 'fact');
    assert.equal(item.occurred_at, '2026-10-28T02:01:00.000Z');
    assert.ok(!bytes.includes('Synthetic tool output') && !bytes.includes('last_agent_message') && !bytes.includes('confirmation'));
    const key = `${item.item_id}@${item.item_version}`;
    if (accepted.has(key)) assert.ok(accepted.get(key) === JSON.stringify(item), '原条目版本不可在补传中改写');
    accepted.set(key, JSON.stringify(item));
    if (calls === 1) { res.destroy(); return; }
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end('{"accepted":true}');
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => new Promise(resolve => server.close(resolve)));
  const receive = async ({ selection_id, ...body }) => {
    const response = await fetch(`http://127.0.0.1:${server.address().port}/v1/world-app/sources/${selection_id}/imports`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    return response.json();
  };
  const lost = await deliver(plan, { authorize: async () => true, receive });
  assert.equal(lost.status, 'unknown');
  assert.equal(lost.progress, null);
  const saved = JSON.parse(await readFile(drafts, 'utf8'));
  const recovered = await deliver(saved, { authorize: async () => true, receive });
  assert.equal(recovered.status, 'accepted');
  assert.equal(accepted.size, 1);
  assert.equal(calls, 2);
  assert.ok(original.equals(await readFile(path)), '采集只读，不改提供方日志');
  const noNew = await capture({ source, device_id: 'device-a', authorize: async () => true, observed_at: '2026-10-28T04:00:00Z',
    progress: recovered.progress, resolve: () => assert.fail('已接收原版本不可再次提炼') });
  assert.equal(noNew.batches.length, 0);
});

test('超过50项分批，批次之间每道门都核对授权，撤销后停止，部分接收不推进整批读取进度', async t => {
  const root = await mkdtemp(join(tmpdir(), 'world-capture-batches-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  await writeFile(join(root, 'sample.jsonl'), '{}\n');
  const source = { ...await prepareSourceLocation(root), format: 'open-jsonl/1', source_id: 'bounded-source', device_id: 'device-a',
    selection_id: 'a7fcf212-a402-482c-951b-37dd6165b1ad', selection_version: 1,
    binding: { scope_id: '3bf821ff-e36c-4fc4-90e9-90c3d8273bc9', principal_id: '315717ea-ccdb-4851-b373-a9536f2e041c' },
    history: { from: '2026-10-28T00:00:00Z', to: '2026-10-29T00:00:00Z' } };
  const registry = new AdapterRegistry().register({ format: 'open-jsonl/1', suffixes: ['.jsonl'], parse: async rows => {
    for await (const _ of rows) { /* A synthetic registered export has 51 distinct reports. */ }
    return { recognized: true, issues: [], records: Array.from({ length: 51 }, (_, i) => ({ id: `item-${i}`, role: 'report', line: 1,
      text: '合成报告', reported_at: '2026-10-28T02:00:00Z' })) };
  } });
  const plan = await capture({ source, registry, device_id: 'device-a', authorize: async () => true, observed_at: '2026-10-28T03:00:00Z' });
  assert.equal(plan.batches.length, 2);
  assert.equal(plan.batches[0].increment.items.length, 50);
  assert.equal(plan.batches[1].increment.items.length, 1);
  let active = true;
  let calls = 0;
  const result = await deliver(plan, { authorize: leased(async () => active, { ttl_ms: 0 }), receive: async () => { calls += 1; active = false; return { accepted: true }; } });
  assert.equal(result.status, 'permission_denied');
  assert.equal(calls, 1);
  assert.equal(result.accepted_batches, 1);
  assert.equal(result.progress, null);
});
