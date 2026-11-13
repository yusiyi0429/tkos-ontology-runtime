import assert from 'node:assert/strict';
import { appendFile, mkdir, readFile, readdir, rename, stat, writeFile } from 'node:fs/promises';
import { execFile } from 'node:child_process';
import { createRequire, syncBuiltinESMExports } from 'node:module';
import { randomUUID } from 'node:crypto';
import { promisify } from 'node:util';
import { join } from 'node:path';
import { test } from 'node:test';
import { CaptureHost } from '../host.mjs';
import { block, fixture, until, worldObject } from './fixture.mjs';

const RAW = 'RAW_SYNTHETIC_CONTENT_STAYS_LOCAL';

async function agent(f) {
  const descriptor = JSON.parse(await readFile(join(f.directory, 'agent-channel.json'), 'utf8'));
  const header = (await readFile(descriptor.header_file, 'utf8')).trim();
  const split = header.indexOf(': ');
  const call = async (path, body, headers = {}) => {
    const response = await fetch(descriptor.base_url + path, { method: body === undefined ? 'GET' : 'POST',
      headers: { [header.slice(0, split)]: header.slice(split + 2), ...(body === undefined ? {} : { 'Content-Type': 'application/json' }), ...headers },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
    return { status: response.status, body: await response.json() };
  };
  const pending = async (format = 'codex-rollout-jsonl/1') => (await call(`/v1/pending?format=${encodeURIComponent(format)}`)).body;
  const submit = (results, format = 'codex-rollout-jsonl/1') => call('/v1/results', { format, results });
  return { descriptor, call, pending, submit };
}

const fact = f => ({ classification: 'fact', target_ref: `${f.selection.choice.target_task_ids[0]}@1`, field_key: 'state/current_state',
  occurred_at: new Date(Date.now() - 2000).toISOString(), value: '合成必要进展', quote: '合成依据' });

async function private_files(f) {
  const names = await readdir(f.directory);
  return Promise.all(names.map(async name => [name, await readFile(join(f.directory, name), 'utf8')]));
}

test('without an extractor the host starts, records metadata-only pending extraction and never sends an unknown placeholder', async t => {
  const f = await fixture(t, { semantic: false });
  const view = await f.host.start();
  assert.equal(view.can_start, true);
  assert.equal(view.enabled, true);
  assert.equal(view.status, 'awaiting_extraction');
  assert.equal(view.extraction.pending, 1);
  assert.ok(view.extraction.since);
  assert.equal(f.batches.length, 0);
  assert.equal(f.reports.at(-1).coverage_code, 'coverage_incomplete');
  assert.deepEqual(f.reports.at(-1).issues.map(issue => issue.code), ['extraction_pending']);
  assert.deepEqual(f.reports.at(-1).pending.map(item => item.reason), ['extraction_pending']);
  assert.notEqual(f.reports.at(-1).delivery_status, 'accepted');
  for (const [name, text] of await private_files(f)) assert.equal(text.includes(RAW), false, name);
  assert.equal(JSON.stringify(f.host.view()).includes(RAW), false);
  assert.equal(JSON.stringify(f.reports).includes(RAW), false);
  const queue = JSON.parse(await readFile(join(f.directory, `extraction-${f.selection.selection_id}.json`), 'utf8'));
  assert.deepEqual(Object.keys(queue.pending[0]).sort(), ['file_id', 'first_observed_at', 'item_id', 'item_version', 'locator', 'reported_at']);
  if (process.platform !== 'win32') {
    for (const name of ['agent-channel.json', 'agent-channel.header', `extraction-${f.selection.selection_id}.json`]) {
      assert.equal((await stat(join(f.directory, name))).mode & 0o777, 0o600, name);
    }
  }
});

test('the original Agent reads its own pending text over the local channel and returns null or a bounded SourceItem', async t => {
  const logged = [];
  for (const method of ['log', 'info', 'warn', 'error', 'debug']) t.mock.method(console, method, (...values) => { logged.push(values.join(' ')); });
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  await appendFile(f.file, f.record('turn-b'));
  await until(() => f.host.view().extraction.pending === 2 && !f.host.busy);
  const a = await agent(f);
  const listed = await a.pending();
  assert.equal(listed.items.length, 2);
  assert.ok(listed.items.every(item => item.text === RAW && item.role === 'assistant' && item.locator.endsWith(`@${item.item_version}`)));
  const [first, second] = listed.items;
  const sent = await a.submit([{ item_id: first.item_id, item_version: first.item_version, result: fact(f) },
    { item_id: second.item_id, item_version: second.item_version, result: null }]);
  assert.equal(sent.status, 200);
  assert.equal(sent.body.accepted.length, 2);
  await until(() => f.batches.length === 1 && !f.host.busy && f.host.view().extraction.pending === 0);
  const [item] = f.batches[0].increment.items;
  assert.equal(f.batches[0].increment.items.length, 1);
  assert.equal(item.item_id, first.item_id);
  assert.equal(item.item_version, first.item_version);
  assert.equal(item.locator, first.locator);
  assert.equal(f.batches[0].increment.source_ready_at, new Date(first.reported_at).toISOString(), 'waiting keeps the original source_ready_at');
  assert.equal(f.reports.at(-1).coverage_status, 'ready');
  assert.equal(f.host.view().status, 'accepted');
  const again = await a.submit([{ item_id: first.item_id, item_version: first.item_version, result: { ...fact(f), value: '改写' } }]);
  assert.deepEqual(again.body.rejected.map(entry => entry.code), ['not_pending']);
  assert.equal(f.batches.length, 1);
  for (const [name, text] of await private_files(f)) assert.equal(text.includes(RAW), false, name);
  assert.equal(JSON.stringify(f.host.view()).includes(RAW), false, 'the renderer state carries no source text');
  assert.equal(logged.join('\n').includes(RAW), false);
});

test('the window\'s backlog adds up: collected = delivered + waiting + handed back, delivered counts null results and survives a restart', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  await appendFile(f.file, f.record('turn-b'));
  await until(() => f.host.view().extraction.pending === 2 && !f.host.busy);
  const counts = host => { const { delivered, pending, submitted } = host.view().extraction; return [delivered, pending, submitted]; };
  assert.deepEqual(counts(f.host), [0, 2, 0]);
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const report = f.connection.report;
  f.connection.report = async (id, body) => { await gate; return report(id, body); };
  const a = await agent(f);
  const [first, second] = (await a.pending()).items;
  await a.submit([{ item_id: first.item_id, item_version: first.item_version, result: fact(f) },
    { item_id: second.item_id, item_version: second.item_version, result: null }]);
  assert.deepEqual(counts(f.host), [0, 0, 2]);
  release();
  await until(() => !f.host.busy && counts(f.host)[2] === 0);
  assert.deepEqual(counts(f.host), [2, 0, 0], 'the entry judged to need no write counts as delivered too');

  await f.host.stop();
  const restarted = await CaptureHost.open({ directory: f.directory, version: '0.1.1', connection: f.connection, timing: f.timing });
  f.hosts.push(restarted);
  await restarted.refresh();
  assert.deepEqual(counts(restarted), [2, 0, 0]);
  await restarted.start();
  await appendFile(f.file, f.record('turn-c'));
  await until(() => counts(restarted)[1] === 1 && !restarted.busy);
  assert.deepEqual(counts(restarted), [2, 1, 0]);
});

test('an extracted version is immutable before delivery, and invalid or foreign results are rejected', async t => {
  const f = await fixture(t, { semantic: false });
  const long = `LONG_SYNTHETIC_${'合成长消息。'.repeat(120)}`;
  await appendFile(f.file, JSON.stringify({ type: 'event_msg', timestamp: new Date(Date.now() - 1000).toISOString(),
    payload: { type: 'task_complete', turn_id: 'turn-long', last_agent_message: long } }) + '\n');
  await f.host.start();
  const a = await agent(f);
  const [entry, longEntry] = (await a.pending()).items;
  assert.equal(longEntry.text, long);
  const copied = await a.submit([{ item_id: longEntry.item_id, item_version: longEntry.item_version, result: { ...fact(f), quote: long } }]);
  assert.deepEqual(copied.body.rejected.map(item => item.code), ['conversation_copy']);
  const one = result => [{ item_id: entry.item_id, item_version: entry.item_version, result }];
  const rejected = async (result, code) => {
    const response = await a.submit(one(result));
    assert.equal(response.status, 200);
    assert.deepEqual(response.body.rejected.map(item => item.code), [code], JSON.stringify(result).slice(0, 80));
  };
  await rejected({ ...fact(f), quote: 'x'.repeat(2001) }, 'invalid_increment');
  await rejected({ ...fact(f), value: 'x'.repeat(4001) }, 'invalid_increment');
  await rejected({ ...fact(f), transcript: 'user: a' }, 'invalid_increment');
  await rejected({ ...fact(f), quote: 'Authorization: Bearer abcdefghijklmnop' }, 'invalid_increment');
  await rejected({ ...fact(f), quote: 'user: 请处理\nassistant: 已处理\nuser: 继续' }, 'conversation_copy');
  await rejected({ ...fact(f), value: '见 /Users/synthetic/project/notes.md' }, 'local_path');
  await rejected({ ...fact(f), occurred_at: new Date(Date.now() + 3600000).toISOString() }, 'invalid_increment');
  const foreign = await a.submit(one(fact(f)), 'claude-session-jsonl/1');
  assert.equal(foreign.status, 403);
  assert.equal(foreign.body.code, 'format_not_owned');
  assert.equal((await a.call('/v1/pending?format=claude-session-jsonl%2F1')).status, 403);
  assert.deepEqual((await a.submit([{ item_id: entry.item_id, item_version: 'f'.repeat(64), result: null }])).body.rejected.map(item => item.code), ['not_pending']);
  assert.equal(f.batches.length, 0);
  const receive = f.connection.receive;
  f.connection.receive = async () => { throw new Error('Synthetic unavailable receiver'); };
  const reported = f.reports.length;
  assert.equal((await a.submit(one(fact(f)))).body.accepted.length, 1);
  await until(() => f.reports.length > reported && !f.host.busy);
  assert.deepEqual((await a.submit(one({ ...fact(f), value: '另一种提炼' }))).body.rejected.map(item => item.code), ['already_extracted']);
  f.connection.receive = receive;
  await f.host.run('manual_retry');
  await until(() => f.batches.length === 1 && !f.host.busy);
  assert.equal(f.batches[0].increment.items[0].value, '合成必要进展');
});

test('the channel accepts only its private key from a non-browser local caller', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  const a = await agent(f);
  const url = `${a.descriptor.base_url}/v1/pending?format=codex-rollout-jsonl%2F1`;
  assert.match(a.descriptor.base_url, /^http:\/\/127\.0\.0\.1:\d+$/);
  assert.equal((await fetch(url)).status, 401);
  assert.equal((await fetch(url, { headers: { Authorization: 'Bearer wrong' } })).status, 401);
  assert.equal((await a.call('/v1/pending?format=codex-rollout-jsonl%2F1', undefined, { Origin: 'https://example.invalid' })).status, 403);
  assert.equal((await a.call('/v1/status')).body.pending, 1);
  await f.host.stop();
  assert.equal((await readdir(f.directory)).some(name => name.startsWith('agent-channel')), false);
  await assert.rejects(fetch(url));
});

test('an Agent shell can call the channel with curl and the private header file, without the key in arguments', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  const { descriptor } = await agent(f);
  let output;
  try {
    ({ stdout: output } = await promisify(execFile)(process.platform === 'win32' ? 'curl.exe' : 'curl',
      ['-sS', '-H', `@${descriptor.header_file}`, `${descriptor.base_url}/v1/pending?format=codex-rollout-jsonl%2F1`]));
  } catch (error) {
    if (error.code === 'ENOENT') { t.skip('curl is not available on this runner'); return; }
    throw error;
  }
  assert.equal(JSON.parse(output).items[0].text, RAW);
});

test('while every Agent is closed, continuing source changes accumulate a reported extraction gap', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  for (const turn of ['closed-b', 'closed-c']) {
    const reports = f.reports.length;
    await appendFile(f.file, f.record(turn));
    await until(() => f.reports.length > reports && !f.host.busy);
  }
  await until(() => f.host.view().extraction.pending === 3);
  const last = f.reports.at(-1);
  assert.equal(last.coverage_status, 'partial');
  assert.equal(last.pending_count, 3);
  assert.equal(last.issue_count, 3);
  assert.equal(f.batches.length, 0);
  const view = f.host.view();
  assert.equal(view.status, 'awaiting_extraction');
  assert.ok(Date.parse(view.extraction.since) <= Date.parse(last.observed_at), 'waiting starts at the first observation, not the latest');
});

test('after source revocation stored or new extraction results are not sent', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  const a = await agent(f);
  const [entry] = (await a.pending()).items;
  const receive = f.connection.receive;
  f.connection.receive = async () => { throw new Error('Synthetic unavailable receiver'); };
  const reported = f.reports.length;
  await a.submit([{ item_id: entry.item_id, item_version: entry.item_version, result: fact(f) }]);
  await until(() => f.reports.length > reported && !f.host.busy);
  f.connection.receive = receive;
  f.revoke();
  assert.equal((await a.call('/v1/pending?format=codex-rollout-jsonl%2F1')).status, 403);
  await f.host.run('manual_retry');
  await until(() => !f.host.busy);
  assert.equal(f.batches.length, 0);
  assert.equal(f.host.view().enabled, false);
  const restarted = await CaptureHost.open({ directory: f.directory, version: '0.1.0', connection: f.connection });
  f.hosts.push(restarted);
  await restarted.start();
  assert.equal(f.batches.length, 0);
});

test('the Agent\'s own requests ask world directly: a revocation is refused to them at once, though the rounds hold a lease', async t => {
  const f = await fixture(t, { semantic: false, timing: { settle_ms: 20, gap_ms: 20 } });
  await f.host.start();
  const a = await agent(f);
  assert.equal((await a.call('/v1/pending?format=codex-rollout-jsonl%2F1')).status, 200);
  const asked = f.authorizations();
  f.revoke();
  assert.equal((await a.call('/v1/pending?format=codex-rollout-jsonl%2F1')).status, 403);
  assert.ok(f.authorizations() > asked, 'the request reached world');
  const refused = await a.submit([{ item_id: 'entry-x', item_version: 'y', result: fact(f) }]);
  assert.equal(refused.status, 403);
});

test('a restarted host restores the pending queue and sends a stored extraction exactly once', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  await appendFile(f.file, f.record('restart-b'));
  await until(() => f.host.view().extraction.pending === 2 && !f.host.busy);
  const a = await agent(f);
  const [first] = (await a.pending()).items;
  const receive = f.connection.receive;
  f.connection.receive = async () => { throw new Error('Synthetic process interruption'); };
  const reported = f.reports.length;
  await a.submit([{ item_id: first.item_id, item_version: first.item_version, result: fact(f) }]);
  await until(() => f.reports.length > reported && !f.host.busy);
  await f.host.stop();
  f.connection.receive = receive;
  const restarted = await CaptureHost.open({ directory: f.directory, version: '0.1.1', connection: f.connection });
  f.hosts.push(restarted);
  await restarted.refresh();
  assert.deepEqual([restarted.view().extraction.pending, restarted.view().extraction.submitted], [1, 1],
    'the queue and the unsent extraction are visible before the first new run');
  await restarted.start();
  assert.equal(f.batches.length, 1);
  assert.deepEqual([restarted.view().extraction.pending, restarted.view().extraction.submitted], [1, 0]);
  await restarted.stop();
  const again = await CaptureHost.open({ directory: f.directory, version: '0.1.1', connection: f.connection });
  f.hosts.push(again);
  await again.start();
  assert.equal(f.batches.length, 1);
  assert.equal(again.view().extraction.pending, 1);
});

const queueFile = f => join(f.directory, `extraction-${f.selection.selection_id}.json`);
const queue = async f => JSON.parse(await readFile(queueFile(f), 'utf8'));
const exists = path => stat(path).then(() => true, () => false);
async function changed(f, write) {
  const reports = f.reports.length;
  await write();
  await until(() => f.reports.length > reports && !f.host.busy);
}

test('a source file that was not completely read keeps its pending extraction and original waiting time', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  const before = (await queue(f)).pending;
  assert.equal(before.length, 1);
  await changed(f, () => appendFile(f.file, '{"type":"event_msg","timestamp":"'));
  assert.ok(f.reports.at(-1).issues.some(issue => issue.code === 'incomplete_tail'));
  assert.deepEqual((await queue(f)).pending, before);
  assert.equal(f.host.view().extraction.pending, 1);
  const listed = await (await agent(f)).pending();
  assert.deepEqual([listed.items.length, listed.waiting_for_source], [0, 1]);
  await changed(f, () => appendFile(f.file, `${new Date(Date.now() - 500).toISOString()}","payload":{"type":"task_complete","turn_id":"turn-tail","last_agent_message":"${RAW}"}}\n`));
  const after = (await queue(f)).pending;
  assert.equal(after.length, 2);
  assert.deepEqual(after[0], before[0], 'the original entry keeps its first observation');
});

test('an early stopped run leaves the pending extraction queue unchanged', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  const before = await readFile(queueFile(f), 'utf8');
  const authorize = f.connection.authorize;
  let calls = 0;
  f.connection.authorize = async context => { calls += 1; if (calls > 1) throw new Error('Synthetic authorization outage'); return authorize(context); };
  await f.host.run('manual_retry');
  await until(() => !f.host.busy);
  assert.equal(f.reports.at(-1).coverage_code, 'authorization_unavailable');
  assert.equal(await readFile(queueFile(f), 'utf8'), before);
  assert.equal(f.host.view().extraction.pending, 1);
});

test('Grok extraction inside the same unfinished session keeps the queue and explains why text is not yet readable', async t => {
  const f = await fixture(t, { semantic: false, format: 'grok-updates-jsonl/1' });
  await mkdir(join(f.local, 'session-a'), { recursive: true });
  const file = join(f.local, 'session-a', 'updates.jsonl');
  const at = Date.now() - 5000;
  const row = (id, kind, text, offset) => JSON.stringify({ params: { sessionId: 'synthetic-grok', _meta: { eventId: id, promptId: `p-${id}`, agentTimestampMs: at + offset },
    update: { sessionUpdate: kind, ...(text ? { content: { type: 'text', text } } : {}) } } }) + '\n';
  await writeFile(file, row('u1', 'user_message_chunk', '合成请求', 0) + row('a1', 'agent_message_chunk', RAW, 1) + row('t1', 'turn_completed', null, 2));
  await f.host.start();
  const before = (await queue(f)).pending;
  assert.equal(before.length, 2);
  await changed(f, () => appendFile(file, row('u2', 'user_message_chunk', '/world-source-extract', 3)));
  assert.ok(f.reports.at(-1).issues.some(issue => issue.code === 'incomplete_turn'));
  assert.deepEqual((await queue(f)).pending, before);
  const listed = await (await agent(f)).pending('grok-updates-jsonl/1');
  assert.deepEqual([listed.items.length, listed.waiting_for_source], [0, 2]);
  await changed(f, () => appendFile(file, row('t2', 'turn_completed', null, 4)));
  assert.deepEqual((await queue(f)).pending, before, 'the explicit extraction turn is not new work');
  assert.equal((await (await agent(f)).pending('grok-updates-jsonl/1')).items.length, 2);
});

test('reading pending originals does not re-authorize every already delivered entry', async t => {
  const f = await fixture(t, { semantic: false });
  for (let turn = 0; turn < 100; turn += 1) await appendFile(f.file, f.record(`history-${turn}`));
  await f.host.start();
  const a = await agent(f);
  while (f.host.view().extraction.pending) {
    const { items } = await a.pending();
    await a.submit(items.slice(0, 20).map(({ item_id, item_version }) => ({ item_id, item_version, result: null })));
    await until(() => !f.host.busy);
  }
  await changed(f, () => appendFile(f.file, f.record('latest')));
  const authorize = f.connection.authorize;
  let calls = 0;
  f.connection.authorize = async context => { calls += 1; return authorize(context); };
  assert.equal((await a.pending()).items.length, 1);
  assert.ok(calls <= 6, `authorization calls must not grow with delivered history: ${calls}`);
});

test('a run that disables capture closes the local channel and removes its files', async t => {
  for (const cause of ['revocation', 'exception']) {
    const f = await fixture(t, { semantic: false });
    await f.host.start();
    const { descriptor } = await agent(f);
    if (cause === 'revocation') f.revoke();
    else f.connection.runs = async () => { throw new Error('Synthetic run status failure'); };
    await f.host.run('manual_retry');
    await until(() => !f.host.busy && !f.host.enabled);
    assert.equal(await exists(join(f.directory, 'agent-channel.json')), false, cause);
    assert.equal(await exists(join(f.directory, 'agent-channel.header')), false, cause);
    await assert.rejects(fetch(`${descriptor.base_url}/v1/status`), cause);
  }
});

test('opening the component removes channel files left behind by a crashed process', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.stop();
  await writeFile(join(f.directory, 'agent-channel.json'), '{"base_url":"http://127.0.0.1:9"}');
  await writeFile(join(f.directory, 'agent-channel.header'), 'Authorization: Bearer stale\n');
  const reopened = await CaptureHost.open({ directory: f.directory, version: '0.1.0', connection: f.connection });
  f.hosts.push(reopened);
  assert.equal(await exists(join(f.directory, 'agent-channel.json')), false);
  assert.equal(await exists(join(f.directory, 'agent-channel.header')), false);
});

test('changing or revoking the source selection discards its extraction queue', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  assert.equal(await exists(queueFile(f)), true);
  await f.host.stop();
  f.selection.status = 'revoked';
  assert.equal((await f.host.refresh()).status, 'permission_denied');
  assert.equal(await exists(queueFile(f)), false);
  const g = await fixture(t, { semantic: false });
  await g.host.start();
  await g.host.chooseLocation(g.local, 'codex-rollout-jsonl/1');
  assert.equal(await exists(queueFile(g)), false);
});

test('a submitted extraction is not counted again as pending before the next run settles', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  const a = await agent(f);
  const [entry] = (await a.pending()).items;
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const report = f.connection.report;
  f.connection.report = async (id, body) => { await gate; return report(id, body); };
  await a.submit([{ item_id: entry.item_id, item_version: entry.item_version, result: null }]);
  const view = f.host.view().extraction;
  release();
  await until(() => !f.host.busy);
  assert.deepEqual([view.pending, view.submitted], [0, 1]);
});

test('a renamed or archived session file moves its pending entry to the new file', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  const [before] = (await queue(f)).pending;
  const archived = join(f.local, 'archived_sessions', 'session.jsonl');
  await mkdir(join(f.local, 'archived_sessions'));
  await changed(f, () => rename(f.file, archived));
  const deadline = Date.now() + 5000;
  while (f.host.busy || (await queue(f)).pending[0]?.file_id === before.file_id) {
    assert.ok(Date.now() < deadline, 'the moved file was not rescanned with its new file id');
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  const [moved] = (await queue(f)).pending;
  assert.deepEqual({ ...moved, file_id: before.file_id }, before, 'only the file changes; identity and waiting time stay');
  assert.equal(f.reports.at(-1).issues.some(issue => issue.code === 'previous_file_missing'), false, 'the same file in another folder is not a missing one');
  await changed(f, () => appendFile(archived, '{"type":"event_msg","timestamp":"'));
  assert.ok(f.reports.at(-1).issues.some(issue => issue.code === 'incomplete_tail'));
  assert.equal(f.reports.at(-1).issues.some(issue => issue.code === 'previous_file_missing'), false);
  assert.deepEqual((await queue(f)).pending, [moved]);
  assert.equal(f.host.view().extraction.pending, 1);
});

test('authorization lost during the original re-read is an authorization error, not unfinished source text', async t => {
  for (const [outcome, status, code] of [[false, 403, 'source_authorization_changed'], ['throw', 503, 'authorization_unavailable']]) {
    const f = await fixture(t, { semantic: false });
    await f.host.start();
    const a = await agent(f);
    const [entry] = (await a.pending()).items;
    const authorize = f.connection.authorize;
    let calls = 0;
    f.connection.authorize = async context => {
      calls += 1;
      if (calls === 1) return authorize(context);
      if (outcome === 'throw') throw new Error('Synthetic authorization outage');
      return false;
    };
    const listed = await a.call('/v1/pending?format=codex-rollout-jsonl%2F1');
    assert.deepEqual([listed.status, listed.body.code], [status, code], 'GET');
    calls = 0;
    const submitted = await a.submit([{ item_id: entry.item_id, item_version: entry.item_version, result: null }]);
    assert.deepEqual([submitted.status, submitted.body.code], [status, code], 'POST');
    f.connection.authorize = authorize;
  }
});

const DAY = 24 * 60 * 60 * 1000;
const NOW = Date.now();
const ago = minutes => new Date(NOW - minutes * 60000).toISOString();
const note = (at, text, extra = {}) => ({ event_id: randomUUID(), occurred_at: at, content: { text }, withdrawn_by: [], corrected_by: [], ...extra });
const evidence = (at, value, extra) => note(at, JSON.stringify({ format: 'world-source-evidence/0.1', classification: 'fact', value, quote: '合成依据' }), extra);
const brief = text => text.length > 40 ? `${text.slice(0, 12)}…(${[...text].length} 字)` : text;
const briefly = targets => targets.map(target => ({ ...target, criteria: target.criteria?.map(item => ({ ...item, text: brief(item.text) })),
  recorded: target.recorded?.map(entry => ({ ...entry, text: brief(entry.text) })) }));
const progress = (...entries) => ({ blocks: [{ id: 'progress', components: [{ id: 'todo:x', type: 'progress_item', text: '合成进展', attributes: { entries } }] }] });

test('/v1/pending lists each selected target with its field key, its criteria in block order, and what was recorded about it', async t => {
  const f = await fixture(t, { semantic: false });
  const [task] = f.selection.choice.target_task_ids;
  const mission = randomUUID();
  f.selection.choice.target_mission_ids = [mission];
  f.world.objects.set(task, worldObject(task, { version: 4, blocks: [
    block('definition', ['outcome', 'outcome', '合成 Task 的结果'], ['ac-1', 'acceptance_criterion', '验'.repeat(700)], ['ac-2', 'acceptance_criterion', '  ']),
    block('plan', ['a1', 'plan_item', '合成 Activity'], ['n1', 'progress_item', '不是验收类组件']),
  ], snapshot: progress({ at: ago(30 * 60), text: '早于窗口的旧进展' }, { at: ago(90), text: '丙'.repeat(1600) }, { at: ago(80), text: '  ' }) }));
  f.world.objects.set(mission, worldObject(mission, { type: 'Mission', title: '合成战役', version: 3, blocks: [
    block('definition', ['outcome', 'outcome', '合成 Mission 的结果'], ['ac-1', 'acceptance_criterion', '合成验收一']),
    block('mission_plan', ['milestone-1', 'milestone', '合成里程碑']),
    block('execution_plan', ['t1', 'plan_item', '合成 Task 全景']),
  ] }));
  f.world.events.set(task, [
    note(ago(5 * 60), '乙'.repeat(1700)),
    note(ago(4 * 60), `【日进展·合成】${'甲'.repeat(4500)}`),
    evidence(ago(3 * 60), '合成一条已记的结论'),
    evidence(ago(2 * 60), ['第一件', '第二件']),
    evidence(ago(60), '已撤回的结论', { withdrawn_by: [randomUUID()] }),
    note(ago(50), null, { content: null }),
    evidence(ago(40 * 60), '早于窗口的结论'),
  ]);
  await f.host.start();
  const listed = await (await agent(f)).pending();
  assert.equal(listed.items.length, 1);
  assert.deepEqual(briefly(listed.targets), briefly([
    { ref: `${task}@4`, type: 'Task', title: '合成任务', field_key: 'state/current_state',
      criteria: [{ id: 'outcome', kind: 'outcome', text: '合成 Task 的结果' }, { id: 'ac-1', kind: 'acceptance_criterion', text: '验'.repeat(600) },
        { id: 'a1', kind: 'plan_item', text: '合成 Activity' }],
      recorded: [
        { occurred_at: ago(5 * 60), source: 'other', text: '乙'.repeat(1500) },
        { occurred_at: ago(4 * 60), source: 'daily', text: `【日进展·合成】${'甲'.repeat(3992)}` },
        { occurred_at: ago(3 * 60), source: 'capture', text: '合成一条已记的结论' },
        { occurred_at: ago(2 * 60), source: 'capture', text: '第一件；第二件' },
        { occurred_at: ago(90), source: 'snapshot', text: '丙'.repeat(1500) },
      ] },
    { ref: `${mission}@3`, type: 'Mission', title: '合成战役', field_key: 'record/progress',
      criteria: [{ id: 'outcome', kind: 'outcome', text: '合成 Mission 的结果' }, { id: 'ac-1', kind: 'acceptance_criterion', text: '合成验收一' },
        { id: 'milestone-1', kind: 'milestone', text: '合成里程碑' }, { id: 't1', kind: 'plan_item', text: '合成 Task 全景' }],
      recorded: [] },
  ]));
});

test('/v1/pending reads recorded facts from a day before the earliest entry it returns, or before now when it returns none', async t => {
  const f = await fixture(t, { semantic: false });
  const [task] = f.selection.choice.target_task_ids;
  const earlier = NOW - 3 * DAY;
  await appendFile(f.file, JSON.stringify({ type: 'event_msg', timestamp: new Date(earlier).toISOString(),
    payload: { type: 'task_complete', turn_id: 'turn-earlier', last_agent_message: RAW } }) + '\n');
  await f.host.start();
  const a = await agent(f);
  const listed = await a.pending();
  assert.equal(listed.items.length, 2);
  assert.equal(f.world.reads.at(-1).since, new Date(earlier - DAY).toISOString(), 'the earliest reported_at of the returned entries sets the window');
  const one = await a.call('/v1/pending?format=codex-rollout-jsonl%2F1&limit=1');
  const [kept] = one.body.items;
  assert.equal(f.world.reads.at(-1).since, new Date(Date.parse(kept.reported_at) - DAY).toISOString(), 'only the entries actually returned count');
  await a.submit(listed.items.map(({ item_id, item_version }) => ({ item_id, item_version, result: null })));
  await until(() => !f.host.busy && f.host.view().extraction.pending === 0);
  const before = Date.now();
  assert.deepEqual((await a.pending()).items, []);
  assert.ok(Math.abs(Date.parse(f.world.reads.at(-1).since) - (before - DAY)) < 5000, 'no entries: the window is the last day');
  assert.equal(f.world.reads.at(-1).id, task);
});

test('recorded facts are ordered oldest first and only the newest forty are kept', async t => {
  const f = await fixture(t, { semantic: false });
  const [task] = f.selection.choice.target_task_ids;
  f.world.events.set(task, Array.from({ length: 45 }, (_, index) => note(ago(60 + index), `第 ${index} 条`)));
  await f.host.start();
  const [target] = (await (await agent(f)).pending()).targets;
  assert.equal(target.recorded.length, 40);
  assert.deepEqual([target.recorded[0].text, target.recorded.at(-1).text], ['第 39 条', '第 0 条']);
  assert.ok(target.recorded.every((entry, index) => index === 0 || Date.parse(entry.occurred_at) > Date.parse(target.recorded[index - 1].occurred_at)));
});

test('when the events cannot be read recorded is null, not empty, and the entries and criteria are still returned', async t => {
  const f = await fixture(t, { semantic: false });
  const [task] = f.selection.choice.target_task_ids;
  f.world.objects.set(task, worldObject(task, { blocks: [block('definition', ['ac-1', 'acceptance_criterion', '合成验收'])] }));
  f.world.eventsDown = true;
  await f.host.start();
  const listed = await (await agent(f)).pending();
  assert.equal(listed.items.length, 1);
  assert.deepEqual(listed.targets.map(target => [target.ref, target.criteria.length, target.recorded]), [[`${task}@1`, 1, null]]);
});

test('when world cannot show a selected target /v1/pending answers 503 instead of a list without it, so no entry is judged against too few targets', async t => {
  const f = await fixture(t, { semantic: false });
  const lost = randomUUID();
  f.selection.choice.target_mission_ids = [lost];
  f.world.objects.set(lost, worldObject(lost, { type: 'Mission', version: 2 }));
  await f.host.start();
  f.world.unreadable.add(lost);
  const refused = await (await agent(f)).call('/v1/pending?format=codex-rollout-jsonl%2F1');
  assert.deepEqual([refused.status, refused.body], [503, { code: 'target_unavailable' }]);
  f.world.unreadable.delete(lost);
  f.world.objects.set(lost, { object_id: lost });
  const malformed = await (await agent(f)).call('/v1/pending?format=codex-rollout-jsonl%2F1');
  assert.deepEqual([malformed.status, malformed.body], [503, { code: 'target_unavailable' }], 'an object world shows without its business group');
});

test('recorded facts stay within a total length, newest kept, and the targets come before the entries in the answer', async t => {
  const f = await fixture(t, { semantic: false });
  const [task] = f.selection.choice.target_task_ids;
  f.world.events.set(task, Array.from({ length: 30 }, (_, index) => note(ago(60 + index), `${index}`.padEnd(1500, '长'))));
  await f.host.start();
  const answer = await (await agent(f)).pending();
  const keys = Object.keys(answer);
  assert.ok(keys.indexOf('targets') < keys.indexOf('items'), 'targets first: a cut-off answer loses entries, not the targets');
  const [target] = answer.targets;
  const total = target.recorded.reduce((sum, entry) => sum + entry.text.length, 0);
  assert.ok(total <= 20000, `recorded text ${total} chars`);
  assert.equal(target.recorded.at(-1).text.slice(0, 1), '0', 'the newest fact is kept');
});

test('recorded facts of all selected targets together stay within one total length, the newest kept wherever they are', async t => {
  const f = await fixture(t, { semantic: false });
  const [task] = f.selection.choice.target_task_ids;
  const missions = [randomUUID(), randomUUID()];
  f.selection.choice.target_mission_ids = missions;
  for (const id of missions) f.world.objects.set(id, worldObject(id, { type: 'Mission', version: 2 }));
  for (const [at, id] of [task, ...missions].entries()) {
    f.world.events.set(id, Array.from({ length: 30 }, (_, index) => note(ago(60 + index * 3 + at), `${id === task ? 'T' : 'M'}${index}`.padEnd(1500, '长'))));
  }
  await f.host.start();
  const { targets } = await (await agent(f)).pending();
  const total = targets.flatMap(target => target.recorded).reduce((sum, entry) => sum + entry.text.length, 0);
  assert.ok(total <= 20000, `recorded text across targets ${total} chars`);
  const newest = targets.flatMap(target => target.recorded).sort((a, b) => Date.parse(b.occurred_at) - Date.parse(a.occurred_at))[0];
  assert.equal(newest.text.slice(0, 2), 'T0', 'the newest fact of all targets is kept');
});

test('a selected target world shows in a shape the component cannot read is an outage: 503, not a request failure', async t => {
  const f = await fixture(t, { semantic: false });
  const [task] = f.selection.choice.target_task_ids;
  await f.host.start();
  f.world.objects.set(task, { ...worldObject(task), business: { ...worldObject(task).business, blocks: { not: 'a list' } } });
  const refused = await (await agent(f)).call('/v1/pending?format=codex-rollout-jsonl%2F1');
  assert.deepEqual([refused.status, refused.body], [503, { code: 'target_unavailable' }]);
});

test('with nothing pending /v1/pending reads no target, so an unreadable target does not turn an empty queue into an error', async t => {
  const f = await fixture(t, { semantic: false });
  const [task] = f.selection.choice.target_task_ids;
  await f.host.start();
  const a = await agent(f);
  const [only] = (await a.pending()).items;
  assert.equal((await a.submit([{ item_id: only.item_id, item_version: only.item_version, result: null }])).status, 200);
  f.world.unreadable.add(task);
  const empty = await a.call('/v1/pending?format=codex-rollout-jsonl%2F1');
  assert.deepEqual([empty.status, empty.body.items, empty.body.targets], [200, [], []]);
});

async function waiting(f, count) {
  for (let turn = 1; turn < count; turn += 1) await appendFile(f.file, f.record(`waiting-${turn}`));
  await until(() => f.host.view().extraction.pending === count && !f.host.busy);
}
const verdicts = async (f, results) => {
  const a = await agent(f);
  const listed = (await a.pending()).items;
  const sent = await a.submit(results.map((result, index) => ({ item_id: listed[index].item_id, item_version: listed[index].item_version, result })));
  assert.equal(sent.status, 200);
  return results.map((_, index) => sent.body.rejected.find(item => item.item_id === listed[index].item_id)?.code ?? 'accepted');
};

test('a result without an occurred_at is rejected as occurred_at_missing and an item with one is accepted', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  await waiting(f, 2);
  const { occurred_at, ...undated } = fact(f);
  assert.deepEqual(await verdicts(f, [undated, fact(f)]), ['occurred_at_missing', 'accepted']);
  assert.equal(f.host.view().extraction.pending, 1, 'the rejected entry is still waiting');
});

test('a result must name a target in the person\'s current selection, whatever version it names and whatever the Agent says about it', async t => {
  const f = await fixture(t, { semantic: false });
  const [task] = f.selection.choice.target_task_ids;
  const stranger = randomUUID();
  f.world.objects.set(stranger, worldObject(stranger));
  await f.host.start();
  await waiting(f, 4);
  const { target_ref, ...unnamed } = fact(f);
  assert.deepEqual(await verdicts(f, [unnamed, { ...fact(f), target_ref: `${randomUUID()}@1` }, { ...fact(f), target_ref: `${stranger}@1` },
    { ...fact(f), target_ref: `${task}@9` }]), ['target_not_selected', 'target_not_selected', 'target_not_selected', 'accepted']);
  assert.equal(f.world.reads.length, 1, 'only the /v1/pending inside verdicts read events; checking the results did not');
});

test('when a target has criteria the value must start with the 【id】 of one of them, and without criteria nothing is required', async t => {
  const f = await fixture(t, { semantic: false });
  const [task] = f.selection.choice.target_task_ids;
  f.world.objects.set(task, worldObject(task, { blocks: [block('definition', ['outcome', 'outcome', '合成结果'], ['ac-1', 'acceptance_criterion', '合成验收'])] }));
  await f.host.start();
  await waiting(f, 7);
  const linked = value => ({ ...fact(f), value });
  assert.deepEqual(await verdicts(f, [
    linked('合成必要进展'), linked('【ac-9】合成必要进展'), linked(' 【ac-1】前面多了空格'), linked(['合成依据', '【ac-1】不在第一项']), linked(undefined),
    linked('【ac-1】实测：合成必要进展'), linked(['【outcome】合成必要进展', '第二项']),
  ]), ['criterion_unlinked', 'criterion_unlinked', 'criterion_unlinked', 'criterion_unlinked', 'criterion_unlinked', 'accepted', 'accepted']);

  const g = await fixture(t, { semantic: false });
  await g.host.start();
  assert.deepEqual(await verdicts(g, [{ ...fact(g), value: '没有 criteria 的目标不查前缀' }]), ['accepted']);
});

test('null is accepted whatever the target, and a rejected item can be handed back again as null', async t => {
  const f = await fixture(t, { semantic: false });
  const [task] = f.selection.choice.target_task_ids;
  f.world.objects.set(task, worldObject(task, { blocks: [block('definition', ['ac-1', 'acceptance_criterion', '合成验收'])] }));
  await f.host.start();
  await waiting(f, 2);
  assert.deepEqual(await verdicts(f, [fact(f), null]), ['criterion_unlinked', 'accepted']);
  const a = await agent(f);
  const [entry] = (await a.pending()).items;
  const again = await a.submit([{ item_id: entry.item_id, item_version: entry.item_version, result: null }]);
  assert.deepEqual([again.body.accepted.length, again.body.rejected.length], [1, 0]);
  await until(() => f.host.view().extraction.pending === 0 && f.host.view().extraction.submitted === 0 && !f.host.busy);
});

// On Windows, replacing a file that another handle has open (the channel reading the checkpoint, an antivirus scan) fails
// for a moment with EPERM. The run that follows an accepted result must ride that out, not stop capture and close the channel.
test('a checkpoint briefly refused with EPERM while being replaced does not stop capture or close the channel', async t => {
  const f = await fixture(t, { semantic: false });
  await f.host.start();
  await waiting(f, 2);
  const fs = createRequire(import.meta.url)('node:fs/promises');
  const real = fs.rename;
  const checkpoint = join(f.directory, `source-${f.selection.selection_id}.json`);
  let refused = 0;
  fs.rename = async (from, to) => {
    if (to === checkpoint && refused < 3) {
      refused += 1;
      throw Object.assign(new Error(`EPERM: operation not permitted, rename '${from}' -> '${to}'`), { code: 'EPERM', syscall: 'rename' });
    }
    return real(from, to);
  };
  syncBuiltinESMExports();
  t.after(() => { fs.rename = real; syncBuiltinESMExports(); });
  const a = await agent(f);
  const listed = (await a.pending()).items;
  const sent = await a.submit(listed.map(item => ({ item_id: item.item_id, item_version: item.item_version, result: null })));
  assert.deepEqual([sent.status, sent.body.accepted.length], [200, 2]);
  await until(() => !f.host.busy && f.host.view().extraction.pending === 0);
  assert.equal(refused, 3, 'the checkpoint replacement was refused before it went through');
  assert.equal(f.host.view().enabled, true);
  assert.equal((await a.call('/v1/status')).status, 200, 'the channel is still open');
});

test('the criteria a result is checked against are read when it is submitted, not remembered from the earlier /v1/pending', async t => {
  const f = await fixture(t, { semantic: false });
  const [task] = f.selection.choice.target_task_ids;
  const criteria = ids => worldObject(task, { blocks: [block('definition', ...ids.map(id => [id, 'acceptance_criterion', `合成验收 ${id}`]))] });
  f.world.objects.set(task, criteria(['ac-1']));
  await f.host.start();
  await waiting(f, 2);
  assert.deepEqual((await (await agent(f)).pending()).targets[0].criteria.map(item => item.id), ['ac-1']);
  f.world.objects.set(task, criteria(['ac-2']));
  const linked = id => ({ ...fact(f), value: `【${id}】合成必要进展` });
  assert.deepEqual(await verdicts(f, [linked('ac-1'), linked('ac-2')]), ['criterion_unlinked', 'accepted']);
});

test('when world cannot show a selected target the results naming it are refused with 503, while handing back only nulls still works', async t => {
  const f = await fixture(t, { semantic: false });
  const [task] = f.selection.choice.target_task_ids;
  await f.host.start();
  await waiting(f, 2);
  const a = await agent(f);
  const [first, second] = (await a.pending()).items;
  f.world.unreadable.add(task);
  const refused = await a.submit([{ item_id: first.item_id, item_version: first.item_version, result: fact(f) },
    { item_id: second.item_id, item_version: second.item_version, result: null }]);
  assert.deepEqual([refused.status, refused.body], [503, { code: 'target_unavailable' }]);
  assert.equal(f.host.view().extraction.submitted, 0, 'nothing from the refused request was accepted');
  const nulls = await a.submit([{ item_id: first.item_id, item_version: first.item_version, result: null },
    { item_id: second.item_id, item_version: second.item_version, result: null }]);
  assert.deepEqual([nulls.status, nulls.body.accepted.length], [200, 2]);
});
