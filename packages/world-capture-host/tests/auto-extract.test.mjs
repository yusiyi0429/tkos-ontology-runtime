import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { chmod, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { test } from 'node:test';
import { AutoRounds, GAP, LEASE, MAX_GAP, WAIT } from '../auto-rounds.mjs';
import { fixture, until } from './fixture.mjs';

const hook = resolve(dirname(fileURLToPath(import.meta.url)), '../../../plugins/world/codex-hooks/auto-extract.sh');

async function channel(f) {
  const descriptor = JSON.parse(await readFile(join(f.directory, 'agent-channel.json'), 'utf8'));
  const header = (await readFile(descriptor.header_file, 'utf8')).trim();
  const split = header.indexOf(': ');
  return async (path, body) => {
    const response = await fetch(descriptor.base_url + path, { method: body === undefined ? 'GET' : 'POST',
      headers: { [header.slice(0, split)]: header.slice(split + 2), ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
    return response.json();
  };
}

test('a background round is due only when the oldest pending entry has waited, or the session ends, never twice at once and never back to back', async t => {
  const directory = await mkdtemp(join(tmpdir(), 'world-auto-'));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const rounds = await AutoRounds.open(directory);
  const now = Date.parse('2026-11-03T10:00:00Z');
  const fresh = { pending: 3, since: new Date(now - WAIT + 60000).toISOString() };
  const old = { pending: 3, since: new Date(now - WAIT - 60000).toISOString() };
  assert.deepEqual(await rounds.claim('stop', { pending: 0, since: null }, now), { run: false, reason: 'nothing_pending' });
  assert.deepEqual(await rounds.claim('stop', fresh, now), { run: false, reason: 'not_due' });
  assert.deepEqual(await rounds.claim('other', old, now), { run: false, reason: 'invalid_trigger' });
  const first = await rounds.claim('session_end', fresh, now);
  assert.equal(first.run, true);
  assert.deepEqual(await rounds.claim('stop', old, now + 1000), { run: false, reason: 'round_running' });
  await rounds.accepted(2, now + 2000);
  assert.equal(await rounds.finish({ round_id: first.round_id, exit_code: 0, usage: { input_tokens: 100, cached_input_tokens: 80, output_tokens: 7 } }), true);
  assert.equal(await rounds.finish({ round_id: first.round_id, exit_code: 0 }), false);
  assert.equal(rounds.view(now + 3000).failed, false);
  // Even a session end waits GAP after a productive round's start.
  assert.deepEqual(await rounds.claim('session_end', old, now + LEASE + 1000), { run: false, reason: 'too_soon' });
  const second = await rounds.claim('stop', old, now + GAP + 1000);
  assert.equal(second.run, true);
  // The second never reports back: once its lease is over it counts as unproductive and the gap doubles.
  const start = now + GAP + 1000;
  assert.deepEqual(await rounds.claim('stop', old, start + GAP + 1000), { run: false, reason: 'too_soon' });
  const third = await rounds.claim('stop', old, start + 2 * GAP + 1000);
  assert.equal(third.run, true);
  await rounds.finish({ round_id: third.round_id, exit_code: 1 });
  assert.equal(rounds.view(start + 2 * GAP + 2000).failed, true);
  assert.equal(rounds.gap(start + 2 * GAP + 2000), 4 * GAP);
  for (let index = 0; index < 6; index += 1) rounds.rounds.push({ ...rounds.rounds.at(-1), round_id: `failed-${index}` });
  assert.equal(rounds.gap(start + 2 * GAP + 2000), MAX_GAP);
  rounds.rounds.splice(3);
  await rounds.save();
  const reopened = await AutoRounds.open(directory);
  assert.equal(reopened.rounds.length, 3);
  assert.equal(reopened.rounds[0].accepted, 2);
  assert.deepEqual(reopened.rounds[0].usage, { input_tokens: 100, cached_input_tokens: 80, output_tokens: 7 });
  assert.equal(reopened.lastClaimAt, new Date(start + 2 * GAP + 1000).toISOString());
});

test('the component channel answers the hook, counts the round\'s results and lists the selected targets; off means manual only', async t => {
  const f = await fixture(t, { semantic: false });
  const task = f.selection.choice.target_task_ids[0];
  f.connection.object = async id => ({ object_id: id, business: { object_type: 'Task', title: '合成任务', version: 4 } });
  await f.host.start();
  const call = await channel(f);
  // New Codex entries but no hook call: after a while background extraction counts as not running.
  const later = Date.now() + 11 * 60 * 1000;
  assert.equal(f.host.autoSilent(Date.now()), false);
  assert.equal(f.host.autoSilent(later), true);
  assert.equal((await call('/v1/auto/claim', { trigger: 'stop' })).reason, 'not_due');
  assert.equal(f.host.autoSilent(later), false);
  const claimed = await call('/v1/auto/claim', { trigger: 'session_end' });
  assert.equal(claimed.run, true);
  const listed = await call('/v1/pending?format=codex-rollout-jsonl/1');
  assert.deepEqual(listed.targets, [{ ref: `${task}@4`, type: 'Task', title: '合成任务' }]);
  assert.equal(listed.time_zone, f.selection.choice.history.time_zone);
  const submitted = await call('/v1/results', { format: 'codex-rollout-jsonl/1',
    results: listed.items.map(item => ({ item_id: item.item_id, item_version: item.item_version, result: null })) });
  assert.equal(submitted.accepted.length, listed.items.length);
  assert.deepEqual(await call('/v1/auto/finish', { round_id: claimed.round_id, exit_code: 0, usage: { input_tokens: 9 } }), { recorded: true });
  const status = await call('/v1/status');
  assert.equal(status.auto.last.accepted, listed.items.length);
  assert.equal(status.auto.today.rounds, 1);
  assert.equal(status.auto.today.input_tokens, 9);
  await f.host.remember({ auto_extract: false });
  assert.deepEqual(await call('/v1/auto/claim', { trigger: 'session_end' }), { run: false, reason: 'off' });
  assert.equal(f.host.view().auto_extract, false);
});

async function hookWorld(t, { format = 'codex-rollout-jsonl/1', claim = { run: true, round_id: '11111111-2222-3333-4444-555555555555' } } = {}) {
  const directory = await mkdtemp(join(tmpdir(), 'world-hook-'));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const calls = [];
  const { createServer } = await import('node:http');
  const server = createServer(async (request, response) => {
    let raw = '';
    for await (const chunk of request) raw += chunk;
    calls.push({ path: request.url, authorized: request.headers.authorization === 'Bearer SYNTHETIC_CHANNEL_KEY', body: raw ? JSON.parse(raw) : null });
    response.writeHead(200, { 'Content-Type': 'application/json' });
    response.end(JSON.stringify(request.url === '/v1/auto/claim' ? claim : { recorded: true }));
  });
  await new Promise(done => server.listen(0, '127.0.0.1', done));
  t.after(() => new Promise(done => server.close(done)));
  const header = join(directory, 'agent-channel.header');
  await writeFile(header, 'Authorization: Bearer SYNTHETIC_CHANNEL_KEY\n');
  await writeFile(join(directory, 'agent-channel.json'), JSON.stringify({ format: 'world-capture-agent-channel/0.1',
    base_url: `http://127.0.0.1:${server.address().port}`, header_file: header, source_format: format }));
  // Stands in for Codex: records its arguments and prompt, answers like `codex exec --json`.
  const codex = join(directory, 'fake-codex');
  await writeFile(codex, `#!/bin/sh\nprintf '%s\\n' "$@" > "${directory}/codex-args"\ncat > "${directory}/codex-prompt"\n`
    + `echo '{"type":"item.completed","item":{"type":"agent_message","text":"SYNTHETIC_AGENT_OUTPUT"}}'\n`
    + `echo '{"type":"turn.completed","usage":{"input_tokens":15234,"cached_input_tokens":11000,"cache_write_input_tokens":0,"output_tokens":321}}'\n`);
  await chmod(codex, 0o755);
  const run = (event, env = {}) => promisify(execFile)('sh', [hook, event], { env: { PATH: process.env.PATH, HOME: directory,
    WORLD_CAPTURE_DIR: directory, WORLD_CAPTURE_CODEX: codex, ...env } });
  return { directory, calls, run };
}

test('the Codex hook starts one restricted, ephemeral background round and reports its usage back', { skip: process.platform !== 'darwin' }, async t => {
  const w = await hookWorld(t);
  const { stdout } = await w.run('Stop');
  assert.equal(stdout, '');
  await until(() => w.calls.some(call => call.path === '/v1/auto/finish'));
  assert.deepEqual(w.calls[0], { path: '/v1/auto/claim', authorized: true, body: { trigger: 'stop' } });
  const args = (await readFile(join(w.directory, 'codex-args'), 'utf8')).trim().split('\n');
  for (const flag of ['exec', '--ephemeral', '--ignore-user-config', '--json']) assert.ok(args.includes(flag), flag);
  assert.ok(args.includes('permissions.world-extract.network.domains={"127.0.0.1"="allow"}'));
  assert.ok(args.includes(`permissions.world-extract.filesystem={":minimal"="read", "${w.directory}"="read", "/private/tmp"="deny", "/tmp"="deny"}`));
  assert.equal(args.some(arg => /sandbox|danger|bypass/.test(arg)), false);
  const prompt = await readFile(join(w.directory, 'codex-prompt'), 'utf8');
  assert.ok(prompt.startsWith('$world-source-extract'));
  assert.ok(prompt.includes(join(w.directory, 'agent-channel.json')));
  assert.ok(prompt.includes('name: world-source-extract'));
  const finish = w.calls.find(call => call.path === '/v1/auto/finish');
  assert.deepEqual(finish.body, { round_id: '11111111-2222-3333-4444-555555555555', exit_code: 0,
    usage: { input_tokens: 15234, cached_input_tokens: 11000, output_tokens: 321 } });
  assert.equal(JSON.stringify(w.calls).includes('SYNTHETIC_AGENT_OUTPUT'), false);
});

test('the hook does nothing for another Agent\'s format, a round that is not due, or inside a background round', { skip: process.platform !== 'darwin' }, async t => {
  const other = await hookWorld(t, { format: 'claude-session-jsonl/1' });
  await other.run('Stop');
  assert.deepEqual(other.calls, []);
  const notDue = await hookWorld(t, { claim: { run: false, reason: 'not_due' } });
  await notDue.run('SessionEnd');
  await new Promise(done => setTimeout(done, 300));
  assert.deepEqual(notDue.calls.map(call => call.body.trigger), ['session_end']);
  await assert.rejects(readFile(join(notDue.directory, 'codex-args')));
  const inside = await hookWorld(t);
  await inside.run('Stop', { WORLD_AUTO_EXTRACT_ROUND: 'already-a-round' });
  assert.deepEqual(inside.calls, []);
  const unknown = await hookWorld(t);
  await unknown.run('UserPromptSubmit');
  assert.deepEqual(unknown.calls, []);
});
