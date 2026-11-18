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

test('Claude压缩上下文后自动写的续接摘要不交提炼，也不打断这一轮', async t => {
  const { source, path } = await fixture(t, 'claude-session.jsonl', 'claude-session-jsonl/1');
  const row = (uuid, second, type, content, extra = {}) => JSON.stringify({ type, sessionId: 'synthetic-continued', uuid,
    timestamp: `2026-10-28T02:40:${second}Z`, message: type === 'assistant' ? { id: `m-${uuid}`, role: type, content: [{ type: 'text', text: content }] }
      : { role: type, content }, ...extra });
  const summary = 'This session is being continued from a previous conversation that ran out of context.\n合成摘要';
  await writeFile(path, [row('u1', '00', 'user', '核对合成清单。'), row('a1', '01', 'assistant', '压缩前的中间答复'),
    row('u2', '02', 'user', summary, { isCompactSummary: true }), row('u3', '03', 'user', [{ type: 'text', text: `  ${summary}` }]),
    row('a3', '04', 'assistant', '续接后这一轮最后的答复'), row('u4', '05', 'user', `"${summary.slice(0, 61)}" 是什么意思`)].join('\n') + '\n');
  const local = [];
  await capture({ ...base, source, resolve: entry => { local.push(entry); return null; } });
  assert.deepEqual(local.map(entry => entry.text), ['核对合成清单。', '续接后这一轮最后的答复', `"${summary.slice(0, 61)}" 是什么意思`]);
});

const pi = 'pi-session-jsonl/1';
const piRow = (id, parentId, second, role, content) => ({ type: 'message', id, parentId, timestamp: `2026-10-28T02:30:${second}.000Z`,
  message: { role, content, timestamp: Date.parse(`2026-10-28T02:30:${second}.000Z`) } });
const piFile = (rows, id = 'synthetic-pi') => [{ type: 'session', version: 3, id, timestamp: '2026-10-28T02:30:00.000Z', cwd: '/synthetic' }, ...rows]
  .map(row => JSON.stringify(row)).join('\n') + '\n';
async function piCapture(t, text) {
  const { source, path } = await fixture(t, 'pi-session.jsonl', pi);
  if (text !== undefined) await writeFile(path, text);
  const local = [];
  const result = await capture({ ...base, source, resolve: entry => { local.push(entry); return null; } });
  return { result, local };
}

test('pi会话按树取答：每个请求取同一祖先链上文件里最后出现的有文字答复，只交文字，不带思考、工具或会话头', async t => {
  const { result, local } = await piCapture(t);
  assert.equal(result.coverage.status, 'ready');
  assert.deepEqual(local.map(entry => [entry.role, entry.text]), [
    ['user', '验证这份合成计划。'],
    ['assistant', '合成最终报告：尚待本人决定，未执行。'],
    ['user', '再核一遍合成数字。'],
    ['user', '沿分支一继续合成。'],
    ['assistant', '合成分支二续：已复核。'],
    ['assistant', '合成分支一续：已完成。'],
  ]);
  assert.equal(local[1].reported_at, '2026-10-28T02:02:00.000Z');
  assert.ok(!JSON.stringify(local).includes('Synthetic'));
  assert.ok(!JSON.stringify(local).includes('/synthetic'));
});

test('pi分叉文件原样复制的历史与源文件是同一批条目，同一轮里只交一次；只有分叉后的新内容另交', async t => {
  const { source } = await fixture(t, 'pi-session.jsonl', pi);
  await copyFile(fileURLToPath(new URL('./fixtures/pi-fork.jsonl', import.meta.url)), join(source.root, 'fork.jsonl'));
  const local = [];
  const result = await capture({ ...base, source, resolve: entry => { local.push(entry); return null; } });
  assert.equal(result.coverage.status, 'ready');
  assert.equal(result.coverage.read_files, 2);
  assert.equal(new Set(local.map(entry => entry.locator)).size, local.length);
  assert.deepEqual(local.map(entry => entry.text).sort(), ['验证这份合成计划。', '合成最终报告：尚待本人决定，未执行。', '再核一遍合成数字。',
    '沿分支一继续合成。', '合成分支二续：已复核。', '合成分支一续：已完成。', '合成分叉后的新请求。', '合成分叉答复。'].sort());
});

test('pi另一会话碰巧用了同一个短条目id，仍是不同条目', async t => {
  const { source } = await fixture(t, 'pi-session.jsonl', pi);
  await writeFile(join(source.root, 'other.jsonl'), piFile([piRow('u0000001', null, '10', 'user', '另一个合成会话的请求。')], 'synthetic-other'));
  const local = [];
  await capture({ ...base, source, resolve: entry => { local.push(entry); return null; } });
  const item = text => local.find(entry => entry.text === text)?.locator.split('@')[0];
  assert.ok(item('验证这份合成计划。') && item('另一个合成会话的请求。'));
  assert.notEqual(item('验证这份合成计划。'), item('另一个合成会话的请求。'));
});

test('pi里显式调用待提炼或日进展技能的那一轮不交提炼，相近名字和别的技能照常', async t => {
  const answer = [{ type: 'text', text: '合成答复：已处理。' }];
  const skill = name => `<skill name="${name}" location="/synthetic/skills/${name}/SKILL.md">\nReferences are relative to /synthetic/skills/${name}.\n\n# 合成技能正文\n</skill>`;
  for (const text of ['/skill:world-source-extract', '/skill:world-daily', '/skill:tkos-world-daily', skill('world-source-extract'),
    skill('world-daily'), skill('tkos-world-daily'), `${skill('world-daily')}\n\n今天的合成参数`]) {
    for (const content of [text, [{ type: 'text', text }]]) {
      const { result, local } = await piCapture(t, piFile([piRow('u1', null, '10', 'user', content), piRow('a1', 'u1', '11', 'assistant', answer)]));
      assert.equal(result.coverage.code, 'no_new_content', text);
      assert.deepEqual(local, [], text);
    }
  }
  for (const text of ['/skill:world-daily-notes', skill('world-daily-notes'), skill('world-sources')]) {
    const { local } = await piCapture(t, piFile([piRow('u1', null, '10', 'user', text), piRow('a1', 'u1', '11', 'assistant', answer)]));
    assert.ok(local.some(entry => entry.text === '合成答复：已处理。'), text);
  }
});

test('pi里写日进展的工具调用之后的答复不交，之前已有的答复照常', async t => {
  const daily = { type: 'toolCall', id: 'c1', name: 'mcp__plugin_world_world__world_record_event', arguments: { title: '【日进展】合成' } };
  const { local } = await piCapture(t, piFile([
    piRow('u1', null, '10', 'user', '合成请求。'),
    piRow('a1', 'u1', '11', 'assistant', [{ type: 'text', text: '合成中间结论。' }]),
    piRow('a2', 'a1', '12', 'assistant', [{ type: 'text', text: '顺手写日进展。' }, daily]),
    piRow('a3', 'a2', '13', 'assistant', [{ type: 'text', text: '日进展已写入。' }]),
  ]));
  assert.deepEqual(local.map(entry => entry.text), ['合成请求。', '合成中间结论。']);
});

test('pi消息content形状不对时产生解析缺口；不是pi会话的文件、只有会话头的文件不认', async t => {
  for (const role of ['user', 'assistant']) {
    for (const content of [123, false, {}, null, [123], [{ type: 'text', text: 123 }]]) {
      const { result } = await piCapture(t, piFile([piRow('m1', null, '10', role, content)]));
      assert.equal(result.coverage.status, 'partial');
      assert.ok(result.coverage.issues.some(issue => issue.code === 'parse_failed'));
      assert.equal(result.batches.length, 0);
    }
  }
  const claude = await fixture(t, 'claude-session.jsonl', pi);
  const foreign = await capture({ ...base, source: claude.source, resolve: () => assert.fail('不是pi会话') });
  assert.ok(foreign.coverage.issues.some(issue => issue.code === 'format_not_recognized'));
  const headerOnly = await piCapture(t, piFile([]));
  assert.ok(headerOnly.result.coverage.issues.some(issue => issue.code === 'format_not_recognized'));
});
