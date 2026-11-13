import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { chmod, copyFile, mkdir, mkdtemp, readFile, realpath, rm, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { test } from 'node:test';
import { AutoRounds, GAP, LEASE, MAX_GAP, WAIT } from '../auto-rounds.mjs';
import { block, fixture, until, worldObject } from './fixture.mjs';

const hook = resolve(dirname(fileURLToPath(import.meta.url)), '../../../plugins/world/hooks/auto-extract.sh');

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
  f.world.objects.set(task, worldObject(task, { version: 4 }));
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
  assert.deepEqual(listed.targets, [{ ref: `${task}@4`, type: 'Task', title: '合成任务', field_key: 'state/current_state', criteria: [], recorded: [] }]);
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

test('background extraction is offered for Codex and Claude Code on macOS, and never for pi or Grok', async t => {
  for (const [format, offered] of [['codex-rollout-jsonl/1', true], ['claude-session-jsonl/1', true], ['pi-session-jsonl/1', false],
    ['grok-updates-jsonl/1', false]]) {
    const f = await fixture(t, { format });
    assert.equal(f.host.view().auto_supported, offered && process.platform === 'darwin', format);
  }
});

const ROUND = '11111111-2222-3333-4444-555555555555';

// The directory name has a space, like the real "Application Support".
async function hookWorld(t, { format = 'codex-rollout-jsonl/1', claim = { run: true, round_id: ROUND } } = {}) {
  const directory = await mkdtemp(join(tmpdir(), 'world hook '));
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
  const claude = join(directory, 'fake-claude');
  await writeFile(claude, `#!/bin/sh\nprintf '%s\\n' "$@" > "${directory}/claude-args"\nenv > "${directory}/claude-env"\n`
    + `pwd -P > "${directory}/claude-cwd"\nls -A > "${directory}/claude-cwd-files"\ncat > "${directory}/claude-prompt"\n`
    + `echo '{"type":"result","is_error":false,"result":"SYNTHETIC_AGENT_OUTPUT","usage":{"input_tokens":3,"cache_creation_input_tokens":1000,`
    + `"cache_read_input_tokens":5000,"output_tokens":321,"iterations":[{"input_tokens":99,"cache_creation_input_tokens":99,"cache_read_input_tokens":99,"output_tokens":99}]}}'\n`);
  await chmod(claude, 0o755);
  const run = (event, env = {}, agent = 'codex') => promisify(execFile)('sh', [hook, agent, event], { env: { PATH: process.env.PATH, HOME: directory,
    WORLD_CAPTURE_DIR: directory, WORLD_CAPTURE_CODEX: codex, WORLD_CAPTURE_CLAUDE: claude, ...env } });
  const finished = () => until(() => calls.some(call => call.path === '/v1/auto/finish'));
  return { directory, calls, run, claude, finished, finish: () => calls.find(call => call.path === '/v1/auto/finish') };
}

const lines = async (w, name) => (await readFile(join(w.directory, name), 'utf8')).trim().split('\n');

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
  const limits = prompt.slice(0, prompt.indexOf('通道描述文件：'));
  assert.ok(limits.includes('`limit` 用 20') && limits.includes('`source_format`') && limits.includes('5 批') && limits.includes('单行'));
  assert.equal(limits.includes('rollout-jsonl'), false);
  const finish = w.calls.find(call => call.path === '/v1/auto/finish');
  assert.deepEqual(finish.body, { round_id: '11111111-2222-3333-4444-555555555555', exit_code: 0,
    usage: { input_tokens: 15234, cached_input_tokens: 11000, output_tokens: 321 } });
  assert.equal(JSON.stringify(w.calls).includes('SYNTHETIC_AGENT_OUTPUT'), false);
});

test('the Claude hook starts one sandboxed, session-less background round in an empty directory and reports its usage back', { skip: process.platform !== 'darwin' }, async t => {
  const w = await hookWorld(t, { format: 'claude-session-jsonl/1' });
  const { stdout } = await w.run('Stop', { CLAUDE_CODE_SESSION_ID: 'PARENT_SESSION', CLAUDE_CODE_MESSAGING_SOCKET: '/parent/socket',
    SYNTHETIC_PARENT_VARIABLE: 'x' }, 'claude');
  assert.equal(stdout, '');
  await w.finished();
  assert.deepEqual(w.calls[0], { path: '/v1/auto/claim', authorized: true, body: { trigger: 'stop' } });
  const args = await lines(w, 'claude-args');
  for (const flag of ['-p', '--no-session-persistence', '--safe-mode', '--strict-mcp-config']) assert.ok(args.includes(flag), flag);
  const after = flag => args[args.indexOf(flag) + 1];
  assert.deepEqual([after('--tools'), after('--permission-mode'), after('--output-format'), after('--model')], ['Bash', 'dontAsk', 'json', 'sonnet']);
  assert.equal(args.some(arg => /dangerously|bypass/.test(arg)), false);
  const settings = JSON.parse(after('--settings'));
  assert.equal(settings.disableAllHooks, true);
  assert.deepEqual(settings.sandbox, { enabled: true, failIfUnavailable: true, autoAllowBashIfSandboxed: true, allowUnsandboxedCommands: false,
    network: { allowedDomains: [], allowLocalBinding: true },
    filesystem: { denyRead: ['~', '/private/tmp', '/private/var/tmp', '/private/var/folders', '/Users/Shared', '/Volumes'], allowRead: [w.directory, settings.sandbox.filesystem.allowRead[1]],
      denyWrite: [w.directory] } });
  assert.deepEqual(settings.permissions, { allow: ['Bash(curl *)'], deny: ['WebFetch', 'WebSearch'] });

  const environment = Object.fromEntries((await lines(w, 'claude-env')).map(line => [line.slice(0, line.indexOf('=')), line.slice(line.indexOf('=') + 1)]));
  assert.equal(environment.WORLD_AUTO_EXTRACT_ROUND, ROUND);
  assert.equal(environment.HOME, w.directory);
  assert.equal(environment.PATH, `/usr/bin:/bin:/usr/sbin:/sbin:${w.directory}`);
  assert.equal(environment.BASH_MAX_OUTPUT_LENGTH, '150000');
  const own = ['HOME', 'USER', 'LOGNAME', 'PATH', 'LANG', 'TMPDIR', 'WORLD_AUTO_EXTRACT_ROUND', 'BASH_MAX_OUTPUT_LENGTH', 'CLAUDE_CODE_TMPDIR'];
  const shell = ['PWD', 'OLDPWD', 'SHLVL', '_'];
  assert.deepEqual(Object.keys(environment).filter(key => ![...own, ...shell].includes(key)), []);

  const [cwd] = await lines(w, 'claude-cwd');
  assert.equal(environment.TMPDIR, cwd);
  assert.equal(environment.CLAUDE_CODE_TMPDIR, cwd);
  assert.equal(settings.sandbox.filesystem.allowRead[1], environment.TMPDIR);
  assert.notEqual(cwd, await realpath(w.directory));
  assert.equal(await readFile(join(w.directory, 'claude-cwd-files'), 'utf8'), '');
  await assert.rejects(stat(cwd), { code: 'ENOENT' });
  const prompt = await readFile(join(w.directory, 'claude-prompt'), 'utf8');
  assert.equal(prompt.startsWith('$world-source-extract'), false);
  assert.ok(prompt.includes(join(w.directory, 'agent-channel.json')));
  assert.ok(prompt.includes('name: world-source-extract'));
  assert.deepEqual(w.finish().body, { round_id: ROUND, exit_code: 0,
    usage: { input_tokens: 3 + 1000 + 5000, cached_input_tokens: 5000, output_tokens: 321 } });
  assert.equal(JSON.stringify(w.calls).includes('SYNTHETIC_AGENT_OUTPUT'), false);
});

test('the Claude hook looks for claude in order: its variable, PATH, ~/.local/bin, the running Claude Code; with none it reports 127', { skip: process.platform !== 'darwin' }, async t => {
  const plan = async (name, { home = false, execpath = false, onPath = false, variable = false }) => {
    const w = await hookWorld(t, { format: 'claude-session-jsonl/1' });
    const decoy = join(w.directory, 'decoy-bin', 'claude');
    await mkdir(dirname(decoy), { recursive: true });
    await writeFile(decoy, `#!/bin/sh\ncat > /dev/null\necho '{}'\ntouch "${w.directory}/decoy-ran"\n`);
    await chmod(decoy, 0o755);
    if (home) { await mkdir(join(w.directory, '.local/bin'), { recursive: true }); await copyFile(w.claude, join(w.directory, '.local/bin/claude')); }
    await w.run('Stop', { PATH: onPath ? `${dirname(decoy)}:/usr/bin:/bin` : '/usr/bin:/bin', WORLD_CAPTURE_CLAUDE: variable ? w.claude : '',
      ...(execpath ? { CLAUDE_CODE_EXECPATH: w.claude } : {}) }, 'claude');
    await w.finished();
    const ran = await Promise.all([stat(join(w.directory, 'claude-args')), stat(join(w.directory, 'decoy-ran'))].map(p => p.then(() => true, () => false)));
    return { name, real: ran[0], decoy: ran[1], exit_code: w.finish().body.exit_code };
  };
  assert.deepEqual(await plan('variable beats PATH', { variable: true, onPath: true }), { name: 'variable beats PATH', real: true, decoy: false, exit_code: 0 });
  assert.deepEqual(await plan('PATH beats home', { onPath: true, home: true }), { name: 'PATH beats home', real: false, decoy: true, exit_code: 0 });
  assert.deepEqual(await plan('home beats the running one', { home: true }), { name: 'home beats the running one', real: true, decoy: false, exit_code: 0 });
  assert.deepEqual(await plan('the running one', { execpath: true }), { name: 'the running one', real: true, decoy: false, exit_code: 0 });
  assert.deepEqual(await plan('none', {}), { name: 'none', real: false, decoy: false, exit_code: 127 });
  const none = await hookWorld(t, { format: 'claude-session-jsonl/1' });
  await none.run('Stop', { PATH: '/usr/bin:/bin', WORLD_CAPTURE_CLAUDE: '' }, 'claude');
  await none.finished();
  assert.deepEqual(none.finish().body, { round_id: ROUND, exit_code: 127, usage: { input_tokens: null, cached_input_tokens: null, output_tokens: null } });
});

test('the hook does nothing for another Agent\'s format, a round that is not due, or inside a background round', { skip: process.platform !== 'darwin' }, async t => {
  const other = await hookWorld(t, { format: 'claude-session-jsonl/1' });
  await other.run('Stop');
  assert.deepEqual(other.calls, []);
  const codexFormat = await hookWorld(t, { format: 'codex-rollout-jsonl/1' });
  await codexFormat.run('Stop', {}, 'claude');
  assert.deepEqual(codexFormat.calls, []);
  const grokFormat = await hookWorld(t, { format: 'grok-updates-jsonl/1' });
  await grokFormat.run('Stop');
  await grokFormat.run('Stop', {}, 'claude');
  assert.deepEqual(grokFormat.calls, []);
  const insideClaude = await hookWorld(t, { format: 'claude-session-jsonl/1' });
  await insideClaude.run('Stop', { WORLD_AUTO_EXTRACT_ROUND: 'already-a-round' }, 'claude');
  assert.deepEqual(insideClaude.calls, []);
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
  const stranger = await hookWorld(t);
  await stranger.run('Stop', {}, 'grok');
  assert.deepEqual(stranger.calls, []);
});

test('a real claude clears a real component\'s pending entries in one background round, handing back only what ties to a criterion',
  { skip: process.platform !== 'darwin' || !process.env.WORLD_CAPTURE_REAL_CLAUDE }, async t => {
    const f = await fixture(t, { semantic: false, format: 'claude-session-jsonl/1' });
    const [task] = f.selection.choice.target_task_ids;
    f.world.objects.set(task, worldObject(task, { version: 4, title: '合成发布任务', blocks: [block('definition',
      ['outcome', 'outcome', '合成 Case 与合成发布说明都走通'],
      ['ac-1', 'acceptance_criterion', '合成 Case 的确认、事件、读回第一次对上'],
      ['ac-2', 'acceptance_criterion', '合成发布说明经对方核对完毕'])] }));
    const at = minutes => new Date(Date.now() - minutes * 60000);
    const clock = date => `${date.toISOString().slice(0, 10)} ${date.toISOString().slice(11, 16)} UTC`;
    const turns = [
      [at(200), '把合成 Case 的全链路走一遍。', `合成 Case 全链路走完了：确认、事件、读回在 ${clock(at(190))} 第一次对上，三步结果一致。`],
      [at(150), '发布一版，并把说明发给同事。', 'PR #12 已合并，版本号升到 0.2.0，说明文档已经发给同事。'],
      [at(100), '合成发布说明那边怎么样了？', '合成发布说明已经核对完毕。'],
      [at(50), '再确认一次合成发布说明。', `${clock(at(45))} 对方报告合成发布说明已核对完毕，没有修改意见。`],
    ];
    f.world.events.set(task, [{ event_id: '00000000-0000-4000-8000-000000000001', occurred_at: at(60).toISOString(), withdrawn_by: [], corrected_by: [],
      content: { text: '【日进展·合成】合成发布说明已经由对方核对完毕。' } }]);
    const row = (type, date, message, n) => JSON.stringify({ type, sessionId: 'synthetic-claude-session', uuid: `synthetic-${type}-${n}`,
      timestamp: date.toISOString(), message });
    await writeFile(f.file, turns.flatMap(([date, request, answer], n) => [
      row('user', new Date(date.getTime() - 60000), { role: 'user', content: request }, n),
      row('assistant', date, { id: `synthetic-msg-${n}`, role: 'assistant', content: [{ type: 'text', text: answer }] }, n),
    ]).join('\n') + '\n');
    const claims = [];
    const claim = f.host.autoClaim.bind(f.host);
    f.host.autoClaim = trigger => { claims.push(trigger); return claim(trigger); };
    await f.host.start();
    const rejections = [];
    const submit = f.host.extraction.submit.bind(f.host.extraction);
    f.host.extraction.submit = async (...args) => { const outcome = await submit(...args); rejections.push(...outcome.rejected.map(entry => entry.code)); return outcome; };
    const waiting = f.host.view().extraction.pending;
    assert.equal(waiting, 8);
    for (const entry of f.host.extraction.state.pending) entry.first_observed_at = new Date(Date.now() - WAIT - 60000).toISOString();

    const chosen = Object.fromEntries(['WORLD_CAPTURE_CLAUDE', 'WORLD_CAPTURE_CLAUDE_MODEL'].filter(name => process.env[name]).map(name => [name, process.env[name]]));
    const { stdout } = await promisify(execFile)('sh', [hook, 'claude', 'Stop'], { env: { PATH: process.env.PATH, HOME: process.env.HOME, WORLD_CAPTURE_DIR: f.directory, ...chosen } });
    assert.equal(stdout, '');
    const eventually = async (predicate, ms, what) => {
      const deadline = Date.now() + ms;
      while (!predicate()) {
        if (Date.now() > deadline) throw new Error(`Not observed: ${what}. ${JSON.stringify({ round: f.host.view().auto?.last, extraction: f.host.view().extraction })}`);
        await new Promise(resolveWait => setTimeout(resolveWait, 500));
      }
    };
    await eventually(() => f.host.view().auto?.last?.finished_at, 300000, 'the round to report back');
    await eventually(() => { const view = f.host.view(); return !view.busy && view.extraction.pending === 0 && view.extraction.submitted === 0; }, 30000,
      'the component to send what the round handed back');
    const { last } = f.host.view().auto;
    assert.equal(last.exit_code, 0);
    assert.equal(last.accepted, waiting);
    assert.ok(last.usage.input_tokens > 0 && last.usage.cached_input_tokens >= 0 && last.usage.output_tokens > 0, JSON.stringify(last.usage));
    assert.equal(f.host.view().status, 'accepted');
    assert.equal(f.reports.at(-1).pending_count, 0);
    assert.equal(f.host.view().extraction.delivered, waiting);
    assert.deepEqual(claims, ['stop']);

    const items = f.batches.flatMap(batch => batch.increment.items);
    process.stderr.write(`real claude: ${items.length} of ${waiting} handed back as results, rejections ${JSON.stringify(rejections)}\n${JSON.stringify(items.map(item => ({ value: item.value, occurred_at: item.occurred_at, target_ref: item.target_ref })))}\n`);
    for (const item of items) {
      assert.match(item.value, /^【(?:outcome|ac-1|ac-2)】/);
      assert.ok(item.occurred_at && item.target_ref.startsWith(task));
    }
    assert.ok(items.every(item => !/PR|0\.2\.0|文档/.test(item.value)), 'a release step is not a result');
    assert.ok(items.filter(item => item.value.startsWith('【ac-2】')).length === 0, 'a result with no time anywhere, or one already recorded, is not handed back');
  });
