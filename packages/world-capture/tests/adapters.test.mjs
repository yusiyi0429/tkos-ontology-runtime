import assert from 'node:assert/strict';
import { mkdtemp, copyFile, readFile, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { capture, prepareSourceLocation } from '../index.mjs';

async function fixture(t, name, format) {
  const root = await mkdtemp(join(tmpdir(), 'world-capture-formats-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const path = join(root, name === 'grok-history.jsonl' ? 'chat_history.jsonl' : name === 'grok-updates.jsonl' ? 'updates.jsonl' : 'session.jsonl');
  await copyFile(fileURLToPath(new URL(`./fixtures/${name}`, import.meta.url)), path);
  return { path, source: { ...await prepareSourceLocation(root), format, source_id: 'format-source', device_id: 'device-a',
    selection_id: '8bcc1024-f20a-4baf-a55b-a017f3564606', selection_version: 1,
    binding: { scope_id: '2152aa31-8d55-4cae-8523-7069980997b6', principal_id: '2d418fcb-fd1c-4529-85ad-e958ef9a2178' },
    history: { from: '2026-10-28T00:00:00Z', to: '2026-10-29T00:00:00Z' } } };
}
const base = { device_id: 'device-a', authorize: async () => true, observed_at: '2026-10-28T03:00:00Z' };

test('Claude复用真实消息格式：只给本机提炼用户请求和每轮末答，不携带工具或思考', async t => {
  const { source } = await fixture(t, 'claude-session.jsonl', 'claude-session-jsonl/1');
  const local = [];
  const result = await capture({ ...base, source, resolve: entry => { local.push(entry); return null; } });
  assert.equal(result.coverage.status, 'ready');
  assert.equal(local.length, 2);
  assert.equal(local[0].text, '验证这份合成计划。');
  assert.equal(local[1].text, '合成最终报告：尚待本人决定，未执行。');
  assert.equal(local[1].reported_at, '2026-10-28T02:02:00.000Z');
  assert.deepEqual(result.batches, []);
});

test('Grok已完成更新流提供报告时刻，历史文件没有时间则保留覆盖缺口', async t => {
  const { source } = await fixture(t, 'grok-updates.jsonl', 'grok-updates-jsonl/1');
  const local = [];
  const result = await capture({ ...base, source, resolve: entry => { local.push(entry); return { classification: 'unknown' }; } });
  assert.equal(result.coverage.status, 'ready');
  assert.equal(local.length, 2);
  assert.equal(local[1].text, '合成报告第一段。尚待有权本人确认。');
  assert.equal(local[1].reported_at, '2026-10-28T02:00:11.000Z');
  assert.ok(!JSON.stringify(result).includes('Synthetic reasoning'));
  assert.ok(result.batches[0].increment.items.every(i => i.classification === 'unknown' && !i.occurred_at));
  const history = await fixture(t, 'grok-history.jsonl', 'grok-history-jsonl/1');
  const gaps = await capture({ ...base, source: history.source, resolve: () => assert.fail('没有时间无法证明在所选历史范围内') });
  assert.equal(gaps.coverage.status, 'partial');
  assert.ok(gaps.coverage.issues.some(i => i.code === 'report_time_unknown'));
  assert.ok(gaps.pending.every(i => i.reason === 'time_unknown' && i.handler.role === 'current_person'));
  assert.deepEqual(gaps.batches, []);
});

test('Grok尚未完成的流和JSONL半行保留缺口，补齐后原样恢复', async t => {
  const { source, path } = await fixture(t, 'grok-updates.jsonl', 'grok-updates-jsonl/1');
  const full = await readFile(path, 'utf8');
  const lines = full.trimEnd().split('\n');
  await writeFile(path, lines.slice(0, -1).join('\n') + '\n');
  const incomplete = await capture({ ...base, source });
  assert.equal(incomplete.coverage.status, 'partial');
  assert.ok(incomplete.coverage.issues.some(i => i.code === 'incomplete_turn'));
  assert.deepEqual(incomplete.batches, []);
  await writeFile(path, full.slice(0, -8));
  const tail = await capture({ ...base, source });
  assert.ok(tail.coverage.issues.some(i => i.code === 'incomplete_tail'));
  await writeFile(path, full);
  const complete = await capture({ ...base, source });
  assert.equal(complete.coverage.status, 'ready');
  assert.equal(complete.batches[0].increment.items.length, 2);
});

test('Claude已知消息格式的非法content产生解析缺口，不能回报没有新增', async t => {
  const { source, path } = await fixture(t, 'claude-session.jsonl', 'claude-session-jsonl/1');
  for (const role of ['user', 'assistant']) {
    for (const content of [123, false, {}, null, [123], [{ type: 'text', text: 123 }]]) {
      await writeFile(path, JSON.stringify({ type: role, sessionId: 'synthetic-invalid-content', uuid: 'synthetic-message',
        timestamp: '2026-10-28T02:00:00Z', message: { role, content } }) + '\n');
      const result = await capture({ ...base, source, resolve: () => assert.fail('无效消息不可交给提炼器') });
      assert.equal(result.coverage.status, 'partial');
      assert.ok(result.coverage.issues.some(issue => issue.code === 'parse_failed'));
      assert.equal(result.batches.length, 0);
      assert.ok(!['no_new_content', 'no_business_increment'].includes(result.coverage.code));
    }
  }
});
