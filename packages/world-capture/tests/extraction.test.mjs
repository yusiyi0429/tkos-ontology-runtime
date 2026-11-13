import assert from 'node:assert/strict';
import { mkdtemp, mkdir, copyFile, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { randomUUID } from 'node:crypto';
import test from 'node:test';
import { capture, deliver, extractionPending, itemBody, prepareSourceLocation } from '../index.mjs';
import { runSource } from '../orchestration.mjs';

const now = '2026-10-28T03:00:00Z';
const later = '2026-10-28T09:00:00Z';
const target = '1d067f23-0dc5-4c36-b50f-c094c8b1e481@1';
const authorize = async () => true;

async function source(t, name = 'codex-old-session.jsonl', format = 'codex-rollout-jsonl/1', file = 'session.jsonl') {
  const root = await mkdtemp(join(tmpdir(), 'world-extraction-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  await mkdir(join(root, 'nested'));
  const path = join(root, 'nested', file);
  await copyFile(fileURLToPath(new URL(`./fixtures/${name}`, import.meta.url)), path);
  return { path, source: { source_id: 'agent-source', device_id: 'device-a', ...await prepareSourceLocation(root), format,
    selection_id: randomUUID(), selection_version: 1,
    binding: { scope_id: randomUUID(), principal_id: randomUUID() },
    history: { from: '2026-10-28T00:00:00Z', to: null } } };
}

test('等待原来源 Agent 提炼时不抢占条目版本，覆盖回执如实显示待提炼及本人处理', async t => {
  const { source: selected } = await source(t);
  const seen = [];
  const waiting = await capture({ source: selected, device_id: 'device-a', authorize, observed_at: now,
    resolve: entry => { seen.push(entry); return extractionPending; } });
  assert.equal(seen.length, 2);
  assert.deepEqual(waiting.batches, []);
  assert.equal(waiting.coverage.status, 'partial');
  assert.equal(waiting.coverage.code, 'coverage_incomplete');
  assert.ok(waiting.coverage.issues.length === 2 && waiting.coverage.issues.every(issue => issue.code === 'extraction_pending'
    && issue.handler.role === 'current_person' && issue.handler.principal_id === selected.binding.principal_id));
  assert.deepEqual(waiting.pending.map(item => item.reason), ['extraction_pending', 'extraction_pending']);
  assert.deepEqual(waiting.pending.map(item => item.locator), seen.map(entry => entry.locator));
  assert.deepEqual(waiting.draft_progress.entries, {});
  assert.ok(!JSON.stringify(waiting).includes('请验证合成示例') && !JSON.stringify(waiting).includes('本地回归通过'));
  const gap = await deliver(waiting, { authorize, receive: () => assert.fail('待提炼不能发送 unknown 占位') });
  assert.equal(gap.status, 'accepted_with_gaps');
  assert.deepEqual(gap.progress.entries, {});

  const answer = seen.find(entry => entry.role === 'assistant');
  const extracted = await capture({ source: selected, device_id: 'device-a', authorize, observed_at: later, progress: gap.progress,
    resolve: entry => {
      assert.equal(seen.find(original => original.locator === entry.locator).text, entry.text, '按原定位重读同一原文');
      return entry.locator === answer.locator ? { classification: 'fact', target_ref: target, field_key: 'state/progress',
        quote: '本地回归通过；尚未发布。', occurred_at: '2026-10-28T02:01:00Z' } : null;
    } });
  assert.equal(extracted.coverage.status, 'ready');
  const [item] = extracted.batches[0].increment.items;
  assert.equal(item.locator, answer.locator);
  assert.equal(extracted.batches[0].increment.source_ready_at, '2026-10-28T02:02:00.000Z', '等待提炼不重置来源就绪时点');
});

test('运行回执沿现有 report_run 字段报告待提炼数量与原因，不报无工作', async t => {
  const { source: selected } = await source(t);
  const reports = [];
  const result = await runSource({ source: selected, device_id: 'device-a', authorize, observed_at: now, trigger: 'source_change',
    request_key: `run:${randomUUID()}`, resolve: () => extractionPending }, {
    now: () => now, receive: () => assert.fail('没有可送出的提炼结果'),
    report: async (id, body) => { reports.push(body); return { run: { ...body, selection_id: id, binding: selected.binding } }; } });
  assert.equal(result.status, 'accepted_with_gaps');
  assert.equal(reports[0].coverage_code, 'coverage_incomplete');
  assert.equal(reports[0].pending_count, 2);
  assert.ok(reports[0].pending.every(item => item.reason === 'extraction_pending'));
  assert.ok(reports[0].issues.every(issue => issue.code === 'extraction_pending'));
  assert.notEqual(reports[0].delivery_status, 'accepted');
});

test('库公开的条目校验拒绝整段对话字段、超长引用与凭据形状', () => {
  assert.equal(itemBody({ classification: 'fact', quote: '必要依据' }).quote, '必要依据');
  for (const value of [{ classification: 'fact', transcript: 'x' }, { classification: 'fact', quote: 'x'.repeat(2001) },
    { classification: 'fact', value: 'x'.repeat(4001) }, { classification: 'fact', quote: 'api_key=synthetic-only-123' }]) {
    assert.throws(() => itemBody(value), TypeError);
  }
});

const extractInvocations = {
  'codex-rollout-jsonl/1': text => [
    { type: 'session_meta', payload: { id: 'synthetic-extract-session' } },
    { type: 'event_msg', timestamp: '2026-10-28T02:10:00Z', payload: { type: 'user_message', message: text } },
    { type: 'event_msg', timestamp: '2026-10-28T02:11:00Z', payload: { type: 'task_complete', turn_id: 'extract-turn', last_agent_message: '已交回合成待提炼结果。' } },
  ],
  'claude-session-jsonl/1': text => [
    { type: 'user', sessionId: 'synthetic-extract', uuid: 'u1', timestamp: '2026-10-28T02:10:00Z', message: { role: 'user', content: text } },
    { type: 'assistant', sessionId: 'synthetic-extract', uuid: 'a1', timestamp: '2026-10-28T02:11:00Z', message: { role: 'assistant', content: [{ type: 'text', text: '已交回合成待提炼结果。' }] } },
  ],
  'grok-updates-jsonl/1': text => [
    { params: { sessionId: 'synthetic-grok-extract', _meta: { eventId: 'u1', agentTimestampMs: 1793153400000 }, update: { sessionUpdate: 'user_message_chunk', content: { type: 'text', text } } } },
    { params: { sessionId: 'synthetic-grok-extract', _meta: { eventId: 'a1', agentTimestampMs: 1793153460000 }, update: { sessionUpdate: 'agent_message_chunk', content: { type: 'text', text: '已交回合成待提炼结果。' } } } },
    { params: { sessionId: 'synthetic-grok-extract', _meta: { eventId: 't1' }, update: { sessionUpdate: 'turn_completed' } } },
  ],
  'pi-session-jsonl/1': text => [
    { type: 'session', version: 3, id: 'synthetic-pi-extract', timestamp: '2026-10-28T02:10:00.000Z', cwd: '/synthetic' },
    { type: 'message', id: 'u1', parentId: null, timestamp: '2026-10-28T02:10:00.000Z', message: { role: 'user', content: text, timestamp: 1793153400000 } },
    { type: 'message', id: 'a1', parentId: 'u1', timestamp: '2026-10-28T02:11:00.000Z', message: { role: 'assistant', content: [{ type: 'text', text: '已交回合成待提炼结果。' }], timestamp: 1793153460000 } },
  ],
};

test('显式调用待提炼技能的会话本身不再成为新的待提炼条目', async t => {
  for (const [format, rows] of Object.entries(extractInvocations)) {
    for (const text of ['$world-source-extract 处理待提炼', '/world:world-source-extract', '<command-name>/world:world-source-extract</command-name>',
      '/skill:world-source-extract']) {
      const { path, source: selected } = await source(t, 'codex-old-session.jsonl', format, format.startsWith('grok') ? 'updates.jsonl' : 'session.jsonl');
      await writeFile(path, rows(text).map(row => JSON.stringify(row)).join('\n') + '\n');
      const result = await capture({ source: selected, device_id: 'device-a', authorize, observed_at: now,
        resolve: () => assert.fail(`${format} 的待提炼调用不应再交给提炼`) });
      assert.equal(result.coverage.code, 'no_new_content', format);
    }
  }
  const history = await source(t, 'grok-history.jsonl', 'grok-history-jsonl/1', 'chat_history.jsonl');
  await writeFile(history.path, [{ type: 'user', content: '/world-source-extract' }, { type: 'assistant', content: '已交回。' }]
    .map(row => JSON.stringify(row)).join('\n') + '\n');
  const skipped = await capture({ source: history.source, device_id: 'device-a', authorize, observed_at: now,
    resolve: () => assert.fail('历史导出中的待提炼调用不应再交给提炼') });
  assert.equal(skipped.coverage.code, 'no_new_content');
});

test('调用日进展技能（插件名 world-daily 与老名 tkos-world-daily）的会话不进采集，名字相近的照常记录', async t => {
  const excluded = ['$world-daily 定时运行', '/world:world-daily', '/world-daily', '<command-name>/world:world-daily</command-name>',
    '<command-name>/world-daily</command-name>', '$tkos-world-daily 定时运行', '/tkos-world-daily', '<command-name>/tkos-world-daily</command-name>',
    '/skill:world-daily', '/skill:tkos-world-daily 定时运行'];
  const kept = ['/world-daily-notes 整理', '$my-world-daily 整理', '/world:world-daily-notes', '$tkos-world-daily-notes 整理',
    '<command-name>/world:world-daily-notes</command-name>', '/skill:world-daily-notes'];
  for (const format of ['codex-rollout-jsonl/1', 'claude-session-jsonl/1', 'pi-session-jsonl/1']) {
    for (const text of excluded) {
      const { path, source: selected } = await source(t, 'codex-old-session.jsonl', format);
      await writeFile(path, extractInvocations[format](text).map(row => JSON.stringify(row)).join('\n') + '\n');
      const result = await capture({ source: selected, device_id: 'device-a', authorize, observed_at: now,
        resolve: () => assert.fail(`${format} 的日进展调用 ${text} 不应交给提炼`) });
      assert.equal(result.coverage.code, 'no_new_content', `${format} ${text}`);
    }
    for (const text of kept) {
      const { path, source: selected } = await source(t, 'codex-old-session.jsonl', format);
      await writeFile(path, extractInvocations[format](text).map(row => JSON.stringify(row)).join('\n') + '\n');
      const seen = [];
      await capture({ source: selected, device_id: 'device-a', authorize, observed_at: now, resolve: entry => { seen.push(entry.text); return null; } });
      assert.ok(seen.includes('已交回合成待提炼结果。'), `${format} 的 ${text} 不是日进展调用，答复不能被丢弃`);
    }
  }
});

const skillBody = name =>`Base directory for this skill: /synthetic/.claude/plugins/world/skills/${name}\n\n`
  + '本机组件显示待提炼时按 `world-source-extract` 技能处理；日进展另见 tkos-world-daily。';

test('只认技能目录那一行：正文提到提炼或日进展技能名的会话照常记录', async t => {
  const answer = '合成答复：来源已归位。';
  const cases = {
    'claude-session-jsonl/1': name => [
      { type: 'user', sessionId: 's', uuid: 'u1', timestamp: '2026-10-28T02:10:00Z', message: { role: 'user', content: '核对来源覆盖。' } },
      { type: 'user', sessionId: 's', uuid: 'u2', isMeta: true, timestamp: '2026-10-28T02:10:01Z', message: { role: 'user', content: [{ type: 'text', text: skillBody(name) }] } },
      { type: 'assistant', sessionId: 's', uuid: 'a1', timestamp: '2026-10-28T02:11:00Z', message: { role: 'assistant', content: [{ type: 'text', text: answer }] } },
    ],
    'codex-rollout-jsonl/1': name => [
      { type: 'session_meta', payload: { id: 'synthetic-mention' } },
      { type: 'event_msg', timestamp: '2026-10-28T02:10:00Z', payload: { type: 'user_message', message: `${skillBody(name)}\n请核对来源。` } },
      { type: 'event_msg', timestamp: '2026-10-28T02:11:00Z', payload: { type: 'task_complete', turn_id: 't', last_agent_message: answer } },
    ],
    'grok-updates-jsonl/1': name => [
      { params: { sessionId: 'g', _meta: { eventId: 'u1', agentTimestampMs: 1793153400000 }, update: { sessionUpdate: 'user_message_chunk', content: { type: 'text', text: `请核对 ${skillBody(name)}` } } } },
      { params: { sessionId: 'g', _meta: { eventId: 'a1', agentTimestampMs: 1793153460000 }, update: { sessionUpdate: 'agent_message_chunk', content: { type: 'text', text: answer } } } },
      { params: { sessionId: 'g', _meta: { eventId: 't1' }, update: { sessionUpdate: 'turn_completed' } } },
    ],
  };
  for (const [format, rows] of Object.entries(cases)) {
    for (const name of ['world-sources', 'world-source-status']) {
      const { path, source: selected } = await source(t, 'codex-old-session.jsonl', format, format.startsWith('grok') ? 'updates.jsonl' : 'session.jsonl');
      await writeFile(path, rows(name).map(row => JSON.stringify(row)).join('\n') + '\n');
      const seen = [];
      await capture({ source: selected, device_id: 'device-a', authorize, observed_at: now, resolve: entry => { seen.push(entry.text); return null; } });
      assert.ok(seen.includes(answer), `${format} 加载 ${name} 后的答复不能被丢弃`);
    }
  }
  const history = await source(t, 'grok-history.jsonl', 'grok-history-jsonl/1', 'chat_history.jsonl');
  await writeFile(history.path, [{ type: 'user', content: `请核对 ${skillBody('world-sources')}` }, { type: 'assistant', content: answer }]
    .map(row => JSON.stringify(row)).join('\n') + '\n');
  const kept = await capture({ source: history.source, device_id: 'device-a', authorize, observed_at: now });
  assert.equal(kept.pending.length, 2, '历史导出照常记录（无时间时保留 time_unknown）');
  for (const [name, line] of [['world-source-extract', 'Base directory for this skill: C:\\synthetic\\skills\\world-source-extract'],
    ['tkos-world-daily', 'Base directory for this skill: /synthetic/.claude/skills/tkos-world-daily'],
    ['world-daily', 'Base directory for this skill: /synthetic/.claude/plugins/world/skills/world-daily']]) {
    const { path, source: selected } = await source(t, 'codex-old-session.jsonl', 'claude-session-jsonl/1');
    await writeFile(path, cases['claude-session-jsonl/1'](name).map(row => row.uuid === 'u2'
      ? { ...row, message: { role: 'user', content: [{ type: 'text', text: `${line}\n\n# 合成技能正文` }] } } : row)
      .map(row => JSON.stringify(row)).join('\n') + '\n');
    const seen = [];
    await capture({ source: selected, device_id: 'device-a', authorize, observed_at: now, resolve: entry => { seen.push(entry.text); return null; } });
    assert.equal(seen.includes(answer), false, `${name} 的技能目录行仍排除该轮答复`);
  }
});

test('待提炼条目带文件与版本元数据，运行回执的待提炼原因保留版本', async t => {
  const { source: selected } = await source(t);
  const reports = [];
  const result = await runSource({ source: selected, device_id: 'device-a', authorize, observed_at: now, trigger: 'source_change',
    request_key: `run:${randomUUID()}`, resolve: () => extractionPending }, {
    now: () => now, receive: () => assert.fail('没有可送出的提炼结果'),
    report: async (id, body) => { reports.push(body); return { run: { ...body, selection_id: id, binding: selected.binding } }; } });
  for (const item of result.pending) {
    assert.match(item.file_id, /^[0-9a-f]{64}$/);
    assert.ok(item.locator.endsWith(`@${item.item_version}`));
  }
  assert.deepEqual(reports[0].pending, result.pending.map(({ item_id, item_version }) => ({ item_id, reason: 'extraction_pending', item_version })));
});
