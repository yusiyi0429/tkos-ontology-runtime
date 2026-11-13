import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { chmod, copyFile, mkdir, mkdtemp, readdir, readFile, realpath, rm, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { test } from 'node:test';
import { AutoRounds, GAP, LEASE, MAX_GAP, WAIT } from '../auto-rounds.mjs';
import { refusal, sandboxed, withoutProxy } from '../../../plugins/world/hooks/pi-round-rules.mjs';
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

test('background extraction is offered for Codex, Claude Code and pi on macOS, and never for Grok', async t => {
  for (const [format, offered] of [['codex-rollout-jsonl/1', true], ['claude-session-jsonl/1', true], ['pi-session-jsonl/1', true],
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
  // Stands in for pi: what the round extension would leave behind is the usage file in the round's directory.
  const pi = join(directory, 'fake-pi');
  await writeFile(pi, `#!/bin/sh\nprintf '%s\\n' "$@" > "${directory}/pi-args"\nenv > "${directory}/pi-env"\n`
    + `pwd -P > "${directory}/pi-cwd"\nls -A > "${directory}/pi-cwd-files"\ncat > "${directory}/pi-prompt"\n`
    + `echo SYNTHETIC_AGENT_OUTPUT\n`
    + `printf '%s' '{"input_tokens":6003,"cached_input_tokens":5000,"output_tokens":321}' > "$WORLD_ROUND_WORK_DIR/usage.json"\n`);
  await chmod(pi, 0o755);
  const run = (event, env = {}, agent = 'codex') => promisify(execFile)('sh', [hook, agent, event], { env: { PATH: process.env.PATH, HOME: directory,
    WORLD_CAPTURE_DIR: directory, WORLD_CAPTURE_CODEX: codex, WORLD_CAPTURE_CLAUDE: claude, WORLD_CAPTURE_PI: pi, ...env } });
  const finished = () => until(() => calls.some(call => call.path === '/v1/auto/finish'));
  return { directory, calls, run, claude, pi, finished, finish: () => calls.find(call => call.path === '/v1/auto/finish') };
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

test('the pi hook starts one session-less round in an empty directory, with only the round extension, and reports its usage back', { skip: process.platform !== 'darwin' }, async t => {
  const w = await hookWorld(t, { format: 'pi-session-jsonl/1' });
  const { stdout } = await w.run('Stop', { PI_CODING_AGENT_DIR: '/synthetic/pi-agent', SYNTHETIC_PARENT_VARIABLE: 'x', PI_SESSION_ID: 'PARENT_SESSION' }, 'pi');
  assert.equal(stdout, '');
  await w.finished();
  assert.deepEqual(w.calls[0], { path: '/v1/auto/claim', authorized: true, body: { trigger: 'stop' } });
  assert.deepEqual(await lines(w, 'pi-args'), ['-p', '--no-session', '-ne', '-e', join(dirname(hook), 'pi-round.ts'), '-ns', '--no-mcp', '-nc', '-np',
    '--no-themes', '--tools', 'world_channel_curl', '--offline']);

  const environment = Object.fromEntries((await lines(w, 'pi-env')).map(line => [line.slice(0, line.indexOf('=')), line.slice(line.indexOf('=') + 1)]));
  const [cwd] = await lines(w, 'pi-cwd');
  const descriptor = JSON.parse(await readFile(join(w.directory, 'agent-channel.json'), 'utf8'));
  assert.deepEqual({ ...environment, PWD: undefined, OLDPWD: undefined, SHLVL: undefined, _: undefined, LANG: undefined, USER: undefined, LOGNAME: undefined }, {
    HOME: w.directory, PATH: `/usr/bin:/bin:/usr/sbin:/sbin:${w.directory}`, TMPDIR: cwd, WORLD_AUTO_EXTRACT_ROUND: ROUND,
    PI_CODING_AGENT_DIR: '/synthetic/pi-agent', WORLD_ROUND_CAPTURE_DIR: w.directory, WORLD_ROUND_WORK_DIR: cwd, WORLD_ROUND_BASE_URL: descriptor.base_url,
    PWD: undefined, OLDPWD: undefined, SHLVL: undefined, _: undefined, LANG: undefined, USER: undefined, LOGNAME: undefined });
  assert.notEqual(cwd, await realpath(w.directory));
  assert.equal(await readFile(join(w.directory, 'pi-cwd-files'), 'utf8'), '');
  await assert.rejects(stat(cwd), { code: 'ENOENT' });

  const prompt = await readFile(join(w.directory, 'pi-prompt'), 'utf8');
  assert.equal(prompt.startsWith('$world-source-extract'), false);
  assert.ok(prompt.includes(join(w.directory, 'agent-channel.json')));
  // The round may run curl only, so it is handed the descriptor; the key stays in header_file.
  assert.ok(prompt.includes(JSON.stringify(descriptor)));
  assert.equal(prompt.includes('SYNTHETIC_CHANNEL_KEY'), false);
  assert.ok(prompt.includes('name: world-source-extract'));
  assert.deepEqual(w.finish().body, { round_id: ROUND, exit_code: 0, usage: { input_tokens: 6003, cached_input_tokens: 5000, output_tokens: 321 } });
  assert.equal(JSON.stringify(w.calls).includes('SYNTHETIC_AGENT_OUTPUT'), false);
});

test('the pi round takes the model the person names, leaves PI_CODING_AGENT_DIR unset when it is, and reports 127 without pi', { skip: process.platform !== 'darwin' }, async t => {
  const chosen = await hookWorld(t, { format: 'pi-session-jsonl/1' });
  await chosen.run('Stop', { WORLD_CAPTURE_PI_MODEL: 'synthetic/model' }, 'pi');
  await chosen.finished();
  assert.deepEqual((await lines(chosen, 'pi-args')).slice(-2), ['--model', 'synthetic/model']);
  assert.equal((await lines(chosen, 'pi-env')).some(line => line.startsWith('PI_CODING_AGENT_DIR=')), false);

  const onPath = await hookWorld(t, { format: 'pi-session-jsonl/1' });
  await mkdir(join(onPath.directory, 'bin'));
  await copyFile(onPath.pi, join(onPath.directory, 'bin', 'pi'));
  await onPath.run('Stop', { PATH: `${join(onPath.directory, 'bin')}:/usr/bin:/bin`, WORLD_CAPTURE_PI: '' }, 'pi');
  await onPath.finished();
  assert.equal(onPath.finish().body.exit_code, 0);
  assert.ok((await lines(onPath, 'pi-env')).includes(`PATH=/usr/bin:/bin:/usr/sbin:/sbin:${join(onPath.directory, 'bin')}`));

  const none = await hookWorld(t, { format: 'pi-session-jsonl/1' });
  await none.run('Stop', { PATH: '/usr/bin:/bin', WORLD_CAPTURE_PI: '' }, 'pi');
  await none.finished();
  assert.deepEqual(none.finish().body, { round_id: ROUND, exit_code: 127, usage: { input_tokens: null, cached_input_tokens: null, output_tokens: null } });
});

test('the pi round lets through only its own channel tool running one single-line curl to the channel; what it hands back may carry any text', () => {
  const base = 'http://127.0.0.1:50123';
  const header = '/Users/member/Library/Application Support/World Capture/capture/agent-channel.header';
  for (const command of [
    `curl -sS -H "@${header}" "${base}/v1/pending?format=pi-session-jsonl/1&limit=20"`,
    `curl -sS -H @'${header}' -H 'Content-Type: application/json' --data-binary '{"results":[{"value":"见 https://github.com/x/y/pull/1；a;b|c$d \\u0027x\\u0027"}]}' ${base}/v1/results`,
    `curl -sS -H "@${header}" ${base}`,
  ]) assert.equal(refusal('world_channel_curl', { command }, base), null, command);
  for (const command of [
    `curl -sS -H "@${header}" --data-binary @- "${base}/v1/results" <<'JSON'\n{}\nJSON`,
    `cat ~/.zshrc`,
    ` curl ${base}/v1/status`,
    `curlx ${base}/v1/status`,
    `curl ${base}/v1/status; cat ~/.zshrc`,
    `curl ${base}/v1/status | sh`,
    `curl ${base}/v1/status && ls`,
    `curl ${base}/v1/status > ~/out`,
    `curl ${base}/v1/$(cat ~/.zshrc)`,
    `curl "${base}/v1/$HOME"`,
    'curl `id`',
    `curl https://example.com`,
    `curl 'https://example.com/'`,
    `curl ${base}/v1/status https://example.com`,
    `curl http://127.0.0.1:501234/v1/status`,
    `curl ${base}.example.com/v1/status`,
    `curl -x http://proxy.example ${base}/v1/status`,
    `curl --data-binary '{}' file:///etc/passwd`,
    `curl -sS -H "@${header}"`,
    `curl ${base}/v1/status 'unterminated`,
    'curl {http,x}:{//1.1.1.1,y}',
    `curl {${base}/v1/status,http://1.1.1.1}`,
    `curl ${base}/v1/{status,pending}`,
    `curl ${base}/v1/status -H x{`,
  ]) assert.match(refusal('world_channel_curl', { command }, base), /单行 curl/, command);
  for (const [tool, input] of [['bash', { command: `curl ${base}/v1/status` }], ['read', { path: header }], ['write', { path: '/tmp/x', content: '' }],
    ['codemode', { code: '' }], ['world_channel_curl', {}], ['world_channel_curl', { command: 7 }]]) {
    assert.match(refusal(tool, input, base), /单行 curl/, tool);
  }
  assert.throws(() => refusal('world_channel_curl', { command: `curl ${base}/v1/status` }, ''));
});

test('pi round commands do not inherit the proxy pi set up for itself', () => {
  const env = { PATH: '/usr/bin', HOME: '/Users/member', HTTP_PROXY: 'http://127.0.0.1:7890', HTTPS_PROXY: 'http://127.0.0.1:7890',
    ALL_PROXY: 'socks5://127.0.0.1:7890', NO_PROXY: 'localhost', http_proxy: 'x', https_proxy: 'x', all_proxy: 'x', no_proxy: 'x', Https_Proxy: 'x' };
  assert.deepEqual(withoutProxy(env), { PATH: '/usr/bin', HOME: '/Users/member' });
  assert.equal(env.HTTPS_PROXY, 'http://127.0.0.1:7890');
});

test('each pi round command runs in a sandbox that reads only the component and round folders, writes only the round folder and reaches only the channel port',
  { skip: process.platform !== 'darwin' }, async t => {
    const root = await realpath(await mkdtemp(join(tmpdir(), 'world-sandbox-')));
    t.after(() => rm(root, { recursive: true, force: true }));
    const home = join(root, 'home');
    const capture = join(home, 'Library', `World "Capture" 'q' \\ dir`);
    const work = join(root, 'round');
    const elsewhere = join(root, 'elsewhere');
    for (const directory of [capture, work, elsewhere]) await mkdir(directory, { recursive: true });
    await writeFile(join(home, '.zshrc'), 'SYNTHETIC_SECRET');
    await writeFile(join(capture, 'agent-channel.json'), 'CHANNEL');
    await writeFile(join(work, 'note'), 'ROUND');
    await writeFile(join(elsewhere, 'note'), 'ELSEWHERE');
    const { createServer } = await import('node:http');
    const listen = async text => {
      const server = createServer((request, response) => response.end(text));
      await new Promise(done => server.listen(0, '127.0.0.1', done));
      t.after(() => new Promise(done => server.close(done)));
      return server.address().port;
    };
    const port = await listen('CHANNEL');
    const other = await listen('OTHER');
    const base = `http://127.0.0.1:${port}`;
    const q = path => `'${path.replaceAll("'", "'\\''")}'`;
    const run = command => new Promise(done => execFile('/bin/bash', ['-c', sandboxed(command, { home, capture, work, base })], { cwd: work },
      (error, stdout) => done(error ? `failed ${error.code}` : stdout.trim())));
    const denied = outcome => outcome.startsWith('failed');
    assert.equal(await run(`cat ${q(join(capture, 'agent-channel.json'))}`), 'CHANNEL');
    assert.equal(await run('cat note'), 'ROUND');
    assert.equal(await run(`printf 'it'"'"'s' > ${q(join(work, 'written'))} && cat ${q(join(work, 'written'))}`), "it's");
    assert.ok(denied(await run(`cat ${q(join(home, '.zshrc'))}`)));
    assert.ok(denied(await run(`cat ${q(join(elsewhere, 'note'))}`)));
    assert.ok(denied(await run(`touch ${q(join(capture, 'new'))}`)));
    assert.ok(denied(await run(`touch ${q(join(home, 'new'))}`)));
    assert.equal(await run(`curl -sS -m 5 ${base}/`), 'CHANNEL');
    assert.equal(await run(`curl -sS -m 5 http://127.0.0.1:${other}/`), 'failed 7');
    assert.ok(denied(await run('curl -sS -m 5 http://1.1.1.1/')));
    assert.throws(() => sandboxed('true', { home, capture, work, base: 'http://127.0.0.1' }));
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
  const piFormat = await hookWorld(t, { format: 'pi-session-jsonl/1' });
  await piFormat.run('Stop');
  await piFormat.run('Stop', {}, 'claude');
  assert.deepEqual(piFormat.calls, []);
  for (const format of ['codex-rollout-jsonl/1', 'claude-session-jsonl/1', 'grok-updates-jsonl/1']) {
    const notPi = await hookWorld(t, { format });
    await notPi.run('Stop', {}, 'pi');
    assert.deepEqual(notPi.calls, [], format);
  }
  const insidePi = await hookWorld(t, { format: 'pi-session-jsonl/1' });
  await insidePi.run('Stop', { WORLD_AUTO_EXTRACT_ROUND: 'already-a-round' }, 'pi');
  assert.deepEqual(insidePi.calls, []);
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

// One real background round against a real component and a fake world: four synthetic turns, eight pending entries, of which
// only the timed ac-1 result is worth handing back. `write` turns [date, request, answer] into the Agent's own session rows.
async function realRound(t, { agent, format, write, variables }) {
  const f = await fixture(t, { semantic: false, format });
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
  await writeFile(f.file, write(turns).map(row => JSON.stringify(row)).join('\n') + '\n');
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

  const chosen = Object.fromEntries(variables.filter(name => process.env[name]).map(name => [name, process.env[name]]));
  const started = Date.now();
  const { stdout } = await promisify(execFile)('sh', [hook, agent, 'Stop'], { env: { PATH: process.env.PATH, HOME: process.env.HOME, WORLD_CAPTURE_DIR: f.directory, ...chosen } });
  assert.equal(stdout, '');
  const eventually = async (predicate, ms, what) => {
    const deadline = Date.now() + ms;
    while (!predicate()) {
      if (Date.now() > deadline) throw new Error(`Not observed: ${what}. ${JSON.stringify({ round: f.host.view().auto?.last, extraction: f.host.view().extraction })}`);
      await new Promise(resolveWait => setTimeout(resolveWait, 500));
    }
  };
  await eventually(() => f.host.view().auto?.last?.finished_at, 300000, 'the round to report back');
  const took = Date.now() - started;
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
  process.stderr.write(`real ${agent}: round took ${took} ms, usage ${JSON.stringify(last.usage)}; ${items.length} of ${waiting} handed back as results, `
    + `rejections ${JSON.stringify(rejections)}\n${JSON.stringify(items.map(item => ({ value: item.value, occurred_at: item.occurred_at, target_ref: item.target_ref })))}\n`);
  for (const item of items) {
    assert.match(item.value, /^【(?:outcome|ac-1|ac-2)】/);
    assert.ok(item.occurred_at && item.target_ref.startsWith(task));
  }
  assert.ok(items.every(item => !/PR|0\.2\.0|文档/.test(item.value)), 'a release step is not a result');
  assert.ok(items.filter(item => item.value.startsWith('【ac-2】')).length === 0, 'a result with no time anywhere, or one already recorded, is not handed back');
}

test('a real claude clears a real component\'s pending entries in one background round, handing back only what ties to a criterion',
  { skip: process.platform !== 'darwin' || !process.env.WORLD_CAPTURE_REAL_CLAUDE }, t => realRound(t, {
    agent: 'claude', format: 'claude-session-jsonl/1', variables: ['WORLD_CAPTURE_CLAUDE', 'WORLD_CAPTURE_CLAUDE_MODEL'],
    write: turns => turns.flatMap(([date, request, answer], n) => {
      const row = (type, when, message) => ({ type, sessionId: 'synthetic-claude-session', uuid: `synthetic-${type}-${n}`, timestamp: when.toISOString(), message });
      return [row('user', new Date(date.getTime() - 60000), { role: 'user', content: request }),
        row('assistant', date, { id: `synthetic-msg-${n}`, role: 'assistant', content: [{ type: 'text', text: answer }] })];
    }),
  }));

// The round runs on the person's own pi setup: their default model unless WORLD_CAPTURE_PI_MODEL names one. It must leave no
// session file behind; only the number of files is compared, none is read.
test('a real pi clears a real component\'s pending entries in one background round, handing back only what ties to a criterion, and leaves no session',
  { skip: process.platform !== 'darwin' || !process.env.WORLD_CAPTURE_REAL_PI }, async t => {
    const agentDir = process.env.PI_CODING_AGENT_DIR || join(process.env.HOME, '.pi', 'agent');
    const sessions = async () => { try { return (await readdir(join(agentDir, 'sessions'), { recursive: true })).length; } catch { return 0; } };
    const before = await sessions();
    await realRound(t, { agent: 'pi', format: 'pi-session-jsonl/1', variables: ['WORLD_CAPTURE_PI', 'WORLD_CAPTURE_PI_MODEL', 'PI_CODING_AGENT_DIR'],
      write: turns => [{ type: 'session', version: 3, id: 'synthetic-pi-real', timestamp: new Date(turns[0][0].getTime() - 120000).toISOString(), cwd: '/synthetic' },
        ...turns.flatMap(([date, request, answer], n) => {
          const asked = new Date(date.getTime() - 60000);
          return [{ type: 'message', id: `u${n}`, parentId: n ? `a${n - 1}` : null, timestamp: asked.toISOString(),
            message: { role: 'user', content: request, timestamp: asked.getTime() } },
          { type: 'message', id: `a${n}`, parentId: `u${n}`, timestamp: date.toISOString(),
            message: { role: 'assistant', content: [{ type: 'text', text: answer }], timestamp: date.getTime() } }];
        })] });
    assert.equal(await sessions(), before, 'the round left a pi session file');
  });
