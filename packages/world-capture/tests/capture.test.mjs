import assert from 'node:assert/strict';
import { mkdtemp, mkdir, copyFile, appendFile, writeFile, symlink, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { capture, deliver, leased, AdapterRegistry, prepareSourceLocation } from '../index.mjs';

const fixture = name => fileURLToPath(new URL(`./fixtures/${name}`, import.meta.url));
const target = '1d067f23-0dc5-4c36-b50f-c094c8b1e481@1';
const now = '2026-10-28T03:00:00Z';

async function sourceFiles(t, file = '2026/09/01/old.jsonl') {
  const root = await mkdtemp(join(tmpdir(), 'world-capture-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const path = join(root, file);
  await mkdir(join(path, '..'), { recursive: true });
  await copyFile(fixture('codex-old-session.jsonl'), path);
  const source = {
    source_id: 'work-source-1', device_id: 'device-a', ...await prepareSourceLocation(root),
    format: 'codex-rollout-jsonl/1', selection_id: '6cbeb7c9-5887-4af7-99c3-ab7aac2335fb', selection_version: 1,
    binding: { scope_id: 'db545d32-b2ba-4874-a2a0-fb0e52b5df42', principal_id: '4e3cdb8b-91a6-402e-8a33-26ad47d29592' },
    history: { from: '2026-10-28T00:00:00+08:00', to: '2026-10-29T00:00:00+08:00' },
  };
  return { source, path };
}

const authorize = async () => true;
const report = entry => entry.role === 'assistant' ? {
  classification: 'fact', target_ref: target, field_key: 'state.progress',
  quote: '本地回归通过；尚未发布。', value: '合成回归通过', occurred_at: '2026-10-28T02:01:00Z',
} : null;

// A lease of no length asks at every gate, which is how the gates themselves are exercised here.
const everyGate = check => leased(check, { ttl_ms: 0 });

test('a large session passes its gate once per block, and a refusal at a gate stops the read', async t => {
  const { source, path } = await sourceFiles(t);
  await appendFile(path, JSON.stringify({ type: 'response_item', payload: { type: 'function_call_output', output: 'x'.repeat(8 * 1024 * 1024) } }) + '\n');
  let checks = 0;
  const ready = await capture({ source, device_id: 'device-a', observed_at: now,
    authorize: everyGate(async () => { checks += 1; return true; }), resolve: report });
  assert.equal(ready.coverage.status, 'ready');
  assert.ok(checks > 8 && checks <= 24, `Expected bounded block checks, got ${checks}`);
  let deniedChecks = 0;
  const denied = await capture({ source, device_id: 'device-a', observed_at: now,
    authorize: everyGate(async () => ++deniedChecks < 4), resolve: () => assert.fail('Revoked read cannot reach extraction') });
  assert.equal(denied.coverage.code, 'source_authorization_changed');
  assert.equal(deniedChecks, 4);
  assert.equal(denied.coverage.read_files, 0);
  assert.deepEqual(denied.batches, []);
});

test('a large session costs one remote check, not one per block', async t => {
  const { source, path } = await sourceFiles(t);
  await appendFile(path, JSON.stringify({ type: 'response_item', payload: { type: 'function_call_output', output: 'x'.repeat(8 * 1024 * 1024) } }) + '\n');
  let checks = 0;
  const ready = await capture({ source, device_id: 'device-a', observed_at: now,
    authorize: async () => { checks += 1; return true; }, resolve: report });
  assert.equal(ready.coverage.status, 'ready');
  assert.equal(checks, 1);
});

test('旧日期建立的会话今天仍活跃：只交必要结论，报告时间不替代事实时间', async t => {
  const { source } = await sourceFiles(t);
  const result = await capture({ source, device_id: 'device-a', authorize, observed_at: now, resolve: report });
  assert.equal(result.coverage.status, 'ready');
  assert.equal(result.coverage.discovered_files, 1);
  assert.equal(result.batches.length, 1);
  const item = result.batches[0].increment.items[0];
  assert.equal(item.quote, '本地回归通过；尚未发布。');
  assert.equal(item.occurred_at, '2026-10-28T02:01:00.000Z');
  assert.equal(result.batches[0].increment.source_ready_at, '2026-10-28T02:02:00.000Z');
  assert.equal(result.coverage.checked_at, '2026-10-28T03:00:00.000Z');
  assert.ok(!JSON.stringify(result).includes('Synthetic tool output'));
  assert.ok(!JSON.stringify(result.draft_progress).includes('合成报告'));
  const accepted = await deliver(result, { authorize, receive: async () => ({ accepted: true }) });
  const again = await capture({ source, device_id: 'device-a', authorize, observed_at: now,
    progress: accepted.progress, resolve: () => assert.fail('已处理的内容不可再次提炼') });
  assert.equal(again.coverage.status, 'ready');
  assert.equal(again.coverage.code, 'no_new_content');
  assert.deepEqual(again.batches, []);
});

test('新消息沿已读版本发现，复制文件和重复补传不重复产生结论', async t => {
  const { source, path } = await sourceFiles(t);
  const first = await capture({ source, device_id: 'device-a', authorize, observed_at: now, resolve: report });
  const accepted = await deliver(first, { authorize, receive: async () => ({ accepted: true }) });
  await copyFile(path, join(source.root, 'duplicate.jsonl'));
  await appendFile(path, JSON.stringify({ type: 'event_msg', timestamp: '2026-10-28T02:30:00Z', payload: {
    type: 'task_complete', turn_id: 'synthetic-turn-2', last_agent_message: '第二项合成报告。',
  } }) + '\n');
  const next = await capture({ source, device_id: 'device-a', authorize, observed_at: now,
    progress: accepted.progress, resolve: report });
  assert.equal(next.batches.flatMap(b => b.increment.items).length, 1);
  assert.notEqual(next.batches[0].increment.items[0].item_id, first.batches[0].increment.items[0].item_id);
  assert.ok(next.coverage.files.every(f => f.read_offset === f.bytes && f.content_version.length === 64));
});

test('丢失进度后复制来源仍保留同一原条目和版本，不用文件路径重建事实身份', async t => {
  const { source, path } = await sourceFiles(t);
  const first = await capture({ source, device_id: 'device-a', authorize, observed_at: now, resolve: report });
  await copyFile(path, join(source.root, '000-copy.jsonl'));
  const replay = await capture({ source, device_id: 'device-a', authorize, observed_at: now, resolve: report });
  assert.ok(JSON.stringify(replay.batches[0].increment.items) === JSON.stringify(first.batches[0].increment.items), '原条目不可因来源副本改变身份或定位');
});

test('撤回授权及换设备分别阻止读取与尚未交付的批次', async t => {
  const { source } = await sourceFiles(t);
  let reads = 0;
  const denied = await capture({ source, device_id: 'device-a', observed_at: now,
    authorize: async () => false, resolve: () => { reads += 1; } });
  assert.equal(denied.coverage.status, 'permission_denied');
  assert.equal(denied.coverage.read_files, 0);
  const moved = await capture({ source, device_id: 'device-b', observed_at: now,
    authorize: async () => assert.fail('不同设备需重新识别授权位置') });
  assert.equal(moved.coverage.code, 'device_reselection_required');
  assert.equal(reads, 0);
  const ready = await capture({ source, device_id: 'device-a', authorize, observed_at: now, resolve: report });
  const transfer = await deliver(ready, { authorize: async () => false, receive: async () => assert.fail('已撤销来源不可上传') });
  assert.equal(transfer.status, 'permission_denied');
  assert.equal(transfer.progress, null);
});

test('解析失败、不支持、来源不可达和没有业务增量有不同结果', async t => {
  const { source, path } = await sourceFiles(t);
  const unsupported = await capture({ source: { ...source, format: 'future-format/1' }, device_id: 'device-a', authorize, observed_at: now });
  assert.equal(unsupported.coverage.status, 'unsupported');
  assert.deepEqual(unsupported.batches, []);
  await appendFile(path, '{broken\n');
  const broken = await capture({ source, device_id: 'device-a', authorize, observed_at: now, resolve: report });
  assert.equal(broken.coverage.status, 'partial');
  assert.equal(broken.coverage.issues[0].code, 'parse_failed');
  assert.deepEqual(broken.batches, []);
  const missing = await capture({ source: { ...source, root: join(source.root, 'absent') }, device_id: 'device-a', authorize, observed_at: now });
  assert.equal(missing.coverage.status, 'unavailable');
  await copyFile(fixture('codex-old-session.jsonl'), path);
  const empty = await capture({ source, device_id: 'device-a', authorize, observed_at: now, resolve: () => null });
  assert.equal(empty.coverage.status, 'ready');
  assert.equal(empty.coverage.code, 'no_business_increment');
  assert.deepEqual(empty.batches, []);
});

test('仅扫描明确选中的目录，不进入符号链接指向的其他个人来源', async t => {
  const { source } = await sourceFiles(t);
  const outside = await mkdtemp(join(tmpdir(), 'outside-capture-'));
  t.after(() => rm(outside, { recursive: true, force: true }));
  await writeFile(join(outside, 'personal.jsonl'), 'DO NOT READ\n');
  await symlink(outside, join(source.root, 'unselected'), process.platform === 'win32' ? 'junction' : 'dir');
  const result = await capture({ source, device_id: 'device-a', authorize, observed_at: now, resolve: report });
  assert.equal(result.coverage.discovered_files, 1);
  assert.equal(result.coverage.status, 'partial');
  assert.ok(result.coverage.issues.some(i => i.code === 'symlink_not_selected'));
  assert.ok(!JSON.stringify(result).includes('DO NOT READ'));
});

test('新增 Agent 按格式能力注册，未知语义不会自动变成批准或事实', async t => {
  const { source, path } = await sourceFiles(t);
  await writeFile(path, '{"custom":true}\n');
  const registry = new AdapterRegistry().register({ format: 'open-message-jsonl/1', suffixes: ['.jsonl'],
    parse: async rows => {
      for await (const row of rows) assert.equal(row.value.custom, true);
      return { recognized: true, issues: [], records: [{ id: 'open-entry-1', role: 'assistant', line: 1,
        reported_at: '2026-10-28T02:00:00Z', text: '来源说“确认”，不等于当前本人批准。' }] };
    } });
  assert.equal(registry.capabilities()[0].format, 'open-message-jsonl/1');
  const result = await capture({ source: { ...source, format: 'open-message-jsonl/1' }, device_id: 'device-a',
    authorize, observed_at: now, registry });
  assert.equal(result.pending[0].reason, 'semantic_unknown');
  assert.equal(result.pending[0].handler.principal_id, source.binding.principal_id);
  const item = result.batches[0].increment.items[0];
  assert.equal(item.classification, 'unknown');
  assert.equal(item.quote, undefined);
  assert.equal(item.occurred_at, undefined);
  assert.ok(!JSON.stringify(result).includes('来源说'));
});

test('错误时间、未经提炼的正文/批准和凭据形状不进入增量', async t => {
  const { source } = await sourceFiles(t);
  for (const extra of [
    { occurred_at: '2026-02-30T12:00:00Z' }, { occurred_at: '2026-10-28T02:01:00' }, { occurred_at: '2026-10-29T02:01:00Z' },
    { transcript: 'Synthetic raw conversation' }, { confirmation: { decision: 'confirm' } },
    { quote: 'token=synthetic-placeholder-only' },
  ]) {
    const result = await capture({ source, device_id: 'device-a', authorize, observed_at: now,
      resolve: entry => entry.role === 'assistant' ? { ...report(entry), ...extra } : null });
    assert.equal(result.coverage.status, 'partial');
    assert.ok(result.coverage.issues.some(i => i.code === 'invalid_increment'));
    assert.deepEqual(result.batches, []);
    assert.ok(!JSON.stringify(result).includes('Synthetic raw conversation'));
  }
});

test('获准持续增量的开放时间范围跨日沿原进度继续，不重设历史范围', async t => {
  const files = await sourceFiles(t);
  const source = { ...files.source, history: { from: '2026-10-28T00:00:00Z', to: null } };
  const first = await capture({ source, device_id: 'device-a', authorize, observed_at: now, resolve: report });
  const accepted = await deliver(first, { authorize, receive: async () => ({ accepted: true }) });
  await appendFile(files.path, JSON.stringify({ type: 'event_msg', timestamp: '2026-10-29T01:00:00Z', payload: {
    type: 'task_complete', turn_id: 'synthetic-next-day', last_agent_message: '第二天的合成报告。',
  } }) + '\n');
  const next = await capture({ source, device_id: 'device-a', authorize, observed_at: '2026-10-29T02:00:00Z',
    progress: accepted.progress, resolve: entry => entry.role === 'assistant' ? {
      classification: 'unknown',
    } : null });
  assert.equal(next.coverage.status, 'ready');
  assert.equal(next.batches[0].increment.items.length, 1);
  assert.equal(next.pending[0].reason, 'semantic_unknown');
});

test('授权查询和本机提炼失败只返回有职责的覆盖缺口，不暴露异常原文', async t => {
  const { source } = await sourceFiles(t);
  const unknown = await capture({ source, device_id: 'device-a', observed_at: now,
    authorize: async () => { throw new Error('synthetic-private-diagnostic'); } });
  assert.equal(unknown.coverage.status, 'unknown');
  assert.equal(unknown.coverage.code, 'authorization_unavailable');
  assert.equal(unknown.coverage.handler.role, 'component_maintainer');
  assert.deepEqual(unknown.batches, []);
  const extraction = await capture({ source, device_id: 'device-a', authorize, observed_at: now,
    resolve: () => { throw new Error('synthetic-private-diagnostic'); } });
  assert.equal(extraction.coverage.status, 'partial');
  assert.ok(extraction.coverage.issues.some(i => i.code === 'extraction_failed' && i.handler.role === 'component_maintainer'));
  assert.ok(!JSON.stringify(extraction).includes('synthetic-private-diagnostic'));
  assert.deepEqual(extraction.batches, []);
});

test('文件末行是完整JSON时无需换行；曾覆盖的来源消失保留明确缺口', async t => {
  const { source, path } = await sourceFiles(t);
  const { readFile } = await import('node:fs/promises');
  const bytes = await readFile(path, 'utf8');
  await writeFile(path, bytes.trimEnd());
  const first = await capture({ source, device_id: 'device-a', authorize, observed_at: now, resolve: report });
  assert.equal(first.coverage.status, 'ready');
  const accepted = await deliver(first, { authorize, receive: async () => ({ accepted: true }) });
  await rm(path);
  await writeFile(join(source.root, 'replacement.jsonl'), '{"type":"session_meta","payload":{"id":"another-synthetic-session"}}\n');
  const missing = await capture({ source, device_id: 'device-a', authorize, observed_at: now, progress: accepted.progress });
  assert.equal(missing.coverage.status, 'partial');
  assert.ok(missing.coverage.issues.some(i => i.code === 'previous_file_missing' && i.handler.role === 'current_person'));
  assert.deepEqual(missing.batches, []);
});

test('开放适配器的诊断只投影已知原因，不把外部异常正文带进覆盖回执', async t => {
  const { source } = await sourceFiles(t);
  const registry = new AdapterRegistry().register({ format: 'failing-export/1', suffixes: ['.jsonl'], parse: async rows => {
    for await (const _ of rows) { /* Consume only synthetic input. */ }
    return { recognized: true, records: [], issues: [{ code: 'parse_failed', detail: 'synthetic-raw-diagnostic-body', line: 1 }] };
  } });
  const result = await capture({ source: { ...source, format: 'failing-export/1' }, registry, device_id: 'device-a', authorize, observed_at: now });
  assert.equal(result.coverage.status, 'partial');
  assert.ok(!JSON.stringify(result).includes('synthetic-raw-diagnostic-body'));
  assert.equal(result.coverage.issues[0].code, 'parse_failed');
});

test('capture和deliver都拒绝非null的非法引用值，null仍可表示未确定引用', async t => {
  const { source } = await sourceFiles(t);
  const valid = await capture({ source, device_id: 'device-a', authorize, observed_at: now, resolve: report });
  for (const field of ['target_ref', 'source_event_ref']) {
    for (const value of [false, 0, '', [], {}]) {
      const invalid = await capture({ source, device_id: 'device-a', authorize, observed_at: now,
        resolve: entry => entry.role === 'assistant' ? { ...report(entry), [field]: value } : null });
      assert.equal(invalid.coverage.status, 'partial');
      assert.ok(invalid.coverage.issues.some(issue => issue.code === 'invalid_increment'));
      assert.equal(invalid.batches.length, 0);
      const altered = structuredClone(valid);
      altered.batches[0].increment.items[0][field] = value;
      await assert.rejects(deliver(altered, { authorize, receive: () => assert.fail('非法引用不可到接收端') }), TypeError);
    }
    const nullable = await capture({ source, device_id: 'device-a', authorize, observed_at: now,
      resolve: entry => entry.role === 'assistant' ? { ...report(entry), [field]: null } : null });
    assert.equal(nullable.coverage.status, 'ready');
    assert.equal(nullable.batches[0].increment.items[0][field], undefined);
  }
});

test('capture和deliver拒绝数组形式的进度字典，避免JSON静默丢失字符串键', async t => {
  const { source } = await sourceFiles(t);
  const valid = await capture({ source, device_id: 'device-a', authorize, observed_at: now, resolve: report });
  for (const field of ['entries', 'files']) {
    const invalid = structuredClone(valid.draft_progress);
    invalid[field] = [];
    await assert.rejects(capture({ source, device_id: 'device-a', authorize, observed_at: now, progress: invalid,
      resolve: () => assert.fail('非法进度不可重新处理来源') }), TypeError);
    await assert.rejects(deliver({ ...valid, draft_progress: invalid }, {
      authorize, receive: () => assert.fail('非法进度不可提交') }), TypeError);
  }
});

test('合法计划及进度经过JSON持久化往返，条目版本和已读文件均保留', async t => {
  const { source } = await sourceFiles(t);
  const plan = await capture({ source, device_id: 'device-a', authorize, observed_at: now, resolve: report });
  const accepted = await deliver(JSON.parse(JSON.stringify(plan)), { authorize, receive: async () => ({ accepted: true }) });
  const saved = JSON.parse(JSON.stringify(accepted.progress));
  assert.ok(!Array.isArray(saved.entries) && !Array.isArray(saved.files));
  assert.equal(Object.keys(saved.entries).length, 2);
  assert.equal(Object.keys(saved.files).length, 1);
  const resumed = await capture({ source, device_id: 'device-a', authorize, observed_at: now, progress: saved,
    resolve: () => assert.fail('往返后的原版本不可再次提炼') });
  assert.equal(resumed.coverage.code, 'no_new_content');
  assert.equal(resumed.batches.length, 0);
  assert.ok(JSON.stringify(resumed.draft_progress) === JSON.stringify(saved), 'JSON往返不应丢失已接收进度');
});
