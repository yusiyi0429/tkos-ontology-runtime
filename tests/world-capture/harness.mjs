// 后台轮测试的公共部分：隔离的本机状态目录、装好的 world 插件、PATH 上的替身 claude / codex、替身 world 的场景文件。
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { appendFileSync, chmodSync, copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, renameSync, rmSync,
  statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { delimiter, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { CLAUDE, CODEX, rows } from './fixtures.mjs';

export const windows = process.platform === 'win32';
export const repo = fileURLToPath(new URL('../../', import.meta.url));
export const hooks = join(repo, 'plugins', 'world-capture', 'hooks');
export const SKILL = join(repo, 'plugins', 'world', 'skills', 'world-source-extract', 'SKILL.md');
export const WORLD_URL = JSON.parse(readFileSync(join(repo, 'plugins', 'world', 'mcp.json'), 'utf8')).mcpServers.world.url;
export const DEVICE = 'syn-device';
export const SOURCE = { claude: `local-capture-claude-${DEVICE}`, codex: `local-capture-codex-${DEVICE}` };
export const SELECTION = { claude: '8bcc1024-f20a-4baf-a55b-a017f3564606', codex: '3a0c3cc1-6c55-4f43-9d0f-6f5a2e1f0b11' };
export const FORMAT = { claude: CLAUDE, codex: CODEX };
export const TARGET = 'a6b1c2d3-0000-4000-8000-00000000c0de@3';
// 替身 world 连接上的全部工具：后台轮用的五个，加两个用不到的（真 world 有六十来个）。替身 claude 的 init 按 --disallowedTools 去掉被关的。
export const WORLD_TOOLS = ['world_app_sources_read', 'world_app_sources_targets', 'world_app_sources_ingest', 'world_app_sources_imports',
  'world_app_sources_report_run', 'world_get_connection', 'world_app_sources_list'];
export const FROM = '2026-10-01T00:00:00Z';
const SYSTEM_PATH = windows ? [join(process.env.SystemRoot ?? 'C:\\Windows', 'System32'), process.env.SystemRoot ?? 'C:\\Windows',
  join(process.env.SystemRoot ?? 'C:\\Windows', 'System32', 'WindowsPowerShell', 'v1.0')] : ['/usr/bin', '/bin', '/usr/sbin', '/sbin'];
// 钩子从 Agent 继承的环境里只留这些；跑测试的会话自己的 CLAUDE_CODE_*、令牌一类变量一律不带进去。
// Windows 上 LOCALAPPDATA、PSModulePath 真实钩子环境里都有：缺了它们 powershell.exe 每次启动要多花约 20 秒（CI 实测）。
// APPDATA 指到沙箱里，免得启动脚本在 APPDATA\npm 下找到本机真装着的 codex。
const KEEP = windows ? ['SystemRoot', 'SystemDrive', 'windir', 'ComSpec', 'PATHEXT', 'TEMP', 'TMP', 'NUMBER_OF_PROCESSORS',
  'PROCESSOR_ARCHITECTURE', 'OS', 'USERNAME', 'USERDOMAIN', 'ProgramData', 'ProgramFiles', 'ProgramFiles(x86)', 'CommonProgramFiles',
  'LOCALAPPDATA', 'PSModulePath']
  : ['TMPDIR', 'LANG', 'USER', 'LOGNAME'];

export function environment(s, extra = {}) {
  const env = {};
  for (const name of KEEP) if (process.env[name] !== undefined) env[name] = process.env[name];
  Object.assign(env, { HOME: s.profile, USERPROFILE: s.profile, TKOS_CAPTURE_HOME: s.home, TKOS_CAPTURE_FOREGROUND: '1',
    PATH: [s.bin, ...SYSTEM_PATH].join(delimiter) }, windows ? { APPDATA: join(s.profile, 'AppData', 'Roaming') } : {}, extra);
  for (const [key, value] of Object.entries(extra)) if (value === undefined) delete env[key];
  return env;
}

// 跑哪一份：go（默认）经 bin/ 的包装调 Go 程序（Mac 上 sh bin/run.sh，Windows 上 powershell.exe -File bin/run.ps1）；
// sh、ps1 是 0.1.6 的旧脚本，只为对照（parity.mjs 用同一组测试各跑一遍，逐字节比两边写下的东西）。
export const IMPL = process.env.TKOS_CAPTURE_PARITY ? 'go' : process.env.TKOS_CAPTURE_IMPL || 'go';
export const plugin = join(repo, 'plugins', 'world-capture');
const POWERSHELL = ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File'];
export function invocationOf(impl, ...args) {
  if (impl === 'sh') return ['/bin/sh', [join(hooks, 'capture.sh'), ...args]];
  if (impl === 'ps1') return ['powershell.exe', [...POWERSHELL, join(hooks, 'capture.ps1'), ...args]];
  return windows ? ['powershell.exe', [...POWERSHELL, join(plugin, 'bin', 'run.ps1'), ...args]]
    : ['/bin/sh', [join(plugin, 'bin', 'run.sh'), ...args]];
}

// 让这台 Mac 显得不受支持：旧 sh 版换掉 jq；Go 版不用 jq，报一个低于 15 的系统版本。两个变量一起给，各自只认自己的那个。
export const UNSUPPORTED = { env: { TKOS_CAPTURE_JQ: '/nonexistent/jq', TKOS_CAPTURE_OS_VERSION: '14.7.1' },
  reason: IMPL === 'sh' ? 'jq_missing' : 'macos_too_old' };

// ---------- 对照（parity.mjs） ----------
// 设了 TKOS_CAPTURE_PARITY（一个目录）时，每一次钩子和子命令都两份各跑一遍：先存下整个沙箱，跑 0.1.6 的 capture.sh，记下结果；
// 再把沙箱换回跑之前的那一份，跑 Go 程序，测试接着用 Go 的结果。两边比：退出码、标准输出、标准错误，沙箱里每个文件的权限位和内容
// （替身 claude / codex 记下的命令行、环境、工作目录和提示词也在沙箱里）。两边都是从同一个状态、在同一刻起跑，
// 只有跑的那几秒里新取的时刻、round_id、随机 UUID、临时目录名、耗时和进程号不同：跑之前沙箱里没有的 round_id、UUID 按出现的先后换成占位符，
// 临时目录名、耗时、进程号换成固定的占位符；时刻逐个比，两边相同，或者各自落在自己跑的那几秒里，都算一样。每次比的结果写进那个目录。
const PARITY = process.env.TKOS_CAPTURE_PARITY;
// 对照时沙箱的路径按测试名和这个测试里第几个沙箱定下，不随机，失败时好找。
const sandboxes = new Map();
// real 为假时路径保留系统临时目录本来的写法（Mac 上 /var 是指向 /private/var 的符号链接，读取测试要经过它）。
export function sandboxRoot(t, prefix, { real = true } = {}) {
  const base = real ? realpathSync(tmpdir()) : tmpdir();
  if (!PARITY) return real ? realpathSync(mkdtempSync(join(base, prefix))) : mkdtempSync(join(base, prefix));
  const n = (sandboxes.get(t.fullName) ?? 0) + 1;
  sandboxes.set(t.fullName, n);
  const root = join(base, 'world-capture-parity-sandboxes', `${createHash('sha256').update(t.fullName).digest('hex').slice(0, 12)}-${n}`);
  rmSync(root, { recursive: true, force: true });
  mkdirSync(root, { recursive: true });
  return root;
}

const ROUND_ID = /\d{8}T\d{6}Z-[0-9a-f]{8}/g;
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/g;
// 跑之前沙箱里已有的 round_id 和 UUID（文件名和内容里的）：两边一样，原样比。
function idsIn(root) {
  const ids = new Set();
  const walk = dir => {
    for (const name of readdirSync(dir)) {
      const path = join(dir, name);
      for (const m of name.matchAll(ROUND_ID)) ids.add(m[0]);
      const info = statSync(path, { throwIfNoEntry: false });
      if (info?.isDirectory()) walk(path);
      else if (info) for (const re of [ROUND_ID, UUID]) for (const m of readFileSync(path, 'latin1').matchAll(re)) ids.add(m[0]);
    }
  };
  walk(root);
  return ids;
}

function normalizer(known) {
  const seen = { round: new Map(), uuid: new Map() };
  const mark = (kind, value) => {
    if (known.has(value)) return value;
    if (!seen[kind].has(value)) seen[kind].set(value, `<${kind}:${seen[kind].size + 1}>`);
    return seen[kind].get(value);
  };
  return text => text
    .replace(ROUND_ID, id => mark('round', id))
    .replace(/"(seconds|pid)":\d+/g, '"$1":"<n>"')
    .replace(UUID, id => mark('uuid', id))
    .replace(/run\.[A-Za-z0-9]+/g, 'run.<x>');
}

function snapshotCall(s, known, result, from, to) {
  const norm = normalizer(known);
  const out = { window: [from - (from % 1000), to + 1000], status: result.status, stdout: norm(result.stdout.toString('utf8')), stderr: norm(result.stderr.toString('utf8')), files: {} };
  const walk = dir => {
    for (const name of readdirSync(dir).sort()) {
      const path = join(dir, name);
      const info = statSync(path, { throwIfNoEntry: false });
      if (!info) continue;
      const rel = norm(path.slice(s.root.length));
      const mode = (info.mode & 0o777).toString(8);
      if (info.isDirectory()) { out.files[rel + '/'] = { mode }; walk(path); continue; }
      const bytes = readFileSync(path);
      const text = bytes.toString('utf8');
      out.files[rel] = { mode, content: Buffer.from(text, 'utf8').equals(bytes) ? norm(text) : bytes.toString('base64') };
    }
  };
  walk(s.root);
  return out;
}

// 有意不同的只有一处：让这台 Mac 显得不受支持的办法两边不同（旧版换掉 jq，Go 版报一个低于 15 的系统版本，见 UNSUPPORTED），
// 两边各自是这种情形时，原因和系统版本换成占位符再比。
const unsupportedAs = (text, reason) => text.includes(reason)
  ? text.replaceAll(reason, '<unsupported>').replace(/(\\?"os_version\\?":\\?")[0-9.]*/g, '$1<v>') : text;
const ISO = /(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)/;
function sameText(x, y, wx, wy) {
  const [a, b] = [x.split(ISO), y.split(ISO)];
  if (a.length !== b.length) return false;
  const inside = (at, [from, to]) => Date.parse(at) >= from && Date.parse(at) <= to;
  return a.every((part, i) => i % 2 === 0 ? part === b[i] : part === b[i] || (inside(part, wx) && inside(b[i], wy)));
}
function same(a, b, wa, wb) {
  const [x, y] = [JSON.stringify(a ?? null), JSON.stringify(b ?? null)];
  return sameText(x, y, wa, wb) || sameText(unsupportedAs(x, 'jq_missing'), unsupportedAs(y, 'macos_too_old'), wa, wb);
}

function compareCalls(s, kind, args, sh, go) {
  const diffs = [];
  for (const key of ['status', 'stdout', 'stderr']) {
    if (!same(sh[key], go[key], sh.window, go.window)) diffs.push({ path: key, sh: sh[key], go: go[key] });
  }
  for (const path of [...new Set([...Object.keys(sh.files), ...Object.keys(go.files)])].sort()) {
    if (!same(sh.files[path], go.files[path], sh.window, go.window)) diffs.push({ path, sh: sh.files[path], go: go.files[path] });
  }
  mkdirSync(PARITY, { recursive: true });
  appendFileSync(join(PARITY, createHash('sha256').update(s.test).digest('hex').slice(0, 16) + '.jsonl'),
    JSON.stringify({ test: s.test, kind, args: args.map(a => String(a).split(s.root).join('<root>')), expected: s.parityExpected ?? null, diffs }) + '\n');
}

// 上一次调用结束的时刻。新的一次要等到下一秒才起跑：这样跑之前已有的时刻都早于这一次的那几秒，
// 只能逐字相等，从已有状态里抄过来的时刻被错写成「现在」时比得出来。
let lastCallEnded = 0;
const sleep = ms => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);

// parityCall：run(impl) 跑一次。对照时两份各跑一遍（见上），交回 Go 的结果；不对照时只跑 IMPL 那一份。
export function parityCall(s, kind, args, run) {
  if (!PARITY || s.test === undefined) return run(IMPL);
  if (Math.floor(Date.now() / 1000) <= Math.floor(lastCallEnded / 1000)) sleep(1000 - (Date.now() % 1000) + 5);
  const twin = `${s.root}.twin`;
  rmSync(twin, { recursive: true, force: true });
  const copy = spawnSync('/bin/cp', ['-Rp', s.root, twin]);
  assert.equal(copy.status, 0, String(copy.stderr));
  const known = idsIn(s.root);
  let at = Date.now();
  const sh = run('sh');
  lastCallEnded = Date.now();
  const left = snapshotCall(s, known, sh, at, lastCallEnded);
  rmSync(s.root, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  renameSync(twin, s.root);
  at = Date.now();
  const go = run('go');
  lastCallEnded = Date.now();
  compareCalls(s, kind, args, left, snapshotCall(s, known, go, at, lastCallEnded));
  return go;
}

// 钩子的标准输出会被 Agent 当作指令解析，所以每次都核：退出码 0，标准输出和标准错误都是空的。
export function hook(s, { agent = 'claude', event = 'SessionEnd', transcript = s.transcript[agent], env = {} } = {}) {
  const input = JSON.stringify({ session_id: 'syn-session', transcript_path: transcript, cwd: s.root, hook_event_name: event });
  const environ = environment(s, env);
  // 用时只算最后跑的那一份：对照时两份各跑一遍，交回的是后跑的 Go。
  let elapsed = 0;
  const run = impl => {
    const started = Date.now();
    const result = spawnSync(...invocationOf(impl, agent, event), { input, env: environ, timeout: 180000 });
    elapsed = Date.now() - started;
    return result;
  };
  const result = environ.TKOS_CAPTURE_FOREGROUND === '1' ? parityCall(s, 'hook', [agent, event], run) : run(IMPL);
  assert.equal(result.error, undefined, String(result.error));
  assert.equal(result.status, 0, `exit ${result.status}`);
  assert.equal(result.stdout.toString('latin1'), '', 'stdout must stay empty');
  assert.equal(result.stderr.toString('latin1'), '', 'stderr must stay empty');
  return elapsed;
}

function install(root, skill) {
  mkdirSync(join(root, 'skills', 'world-source-extract'), { recursive: true });
  mkdirSync(join(root, '.claude-plugin'), { recursive: true });
  writeFileSync(join(root, '.claude-plugin', 'plugin.json'), JSON.stringify({ name: 'world', version: '0.12.4' }));
  if (skill) copyFileSync(skill, join(root, 'skills', 'world-source-extract', 'SKILL.md'));
}

// 一个隔离的本机：config.json 两种 Agent 各一项（确认过的文件夹是 sessions/），两种 CLI 下都装了 world 插件（只带提炼技能），
// PATH 上是替身。config 为 false 时不写 config.json，像还没有「开始采集」过的机器。
export function sandbox(t, { agents = ['claude', 'codex'], skill = SKILL, config = true, device = DEVICE } = {}) {
  const root = sandboxRoot(t, 'world-capture-round-');
  t.after(() => rmSync(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }));
  const s = { root, test: t.fullName, profile: join(root, 'profile'), sessions: join(root, 'sessions'), bin: join(root, 'bin'), stub: join(root, 'stub') };
  s.home = join(s.profile, '.tkos-world', 'capture');
  s.transcript = { claude: join(s.sessions, 'claude.jsonl'), codex: join(s.sessions, 'codex.jsonl') };
  for (const dir of [s.profile, s.sessions, s.bin, s.stub, s.home]) mkdirSync(dir, { recursive: true });
  const claudeWorld = join(s.profile, '.claude', 'plugins', 'cache', 'tkos-world', 'world', '0.12.4');
  install(claudeWorld, skill);
  writeFileSync(join(s.profile, '.claude', 'plugins', 'installed_plugins.json'), JSON.stringify({ version: 2, plugins: {
    'world@tkos-world': [{ scope: 'user', installPath: claudeWorld, version: '0.12.4' }] } }));
  s.claudeWorld = claudeWorld;
  install(join(s.profile, '.codex', 'plugins', 'cache', 'tkos-world', 'world', '0.9.0'), skill);
  install(join(s.profile, '.codex', 'plugins', 'cache', 'tkos-world', 'world', '0.12.4'), skill);
  if (config) writeFileSync(join(s.home, 'config.json'), JSON.stringify({ device_id: device, agents: Object.fromEntries(agents.map(agent => [agent, {
    selection_id: SELECTION[agent], selection_version: 1, source_id: `local-capture-${agent}-${device}`, format: FORMAT[agent],
    history_from: FROM, confirmed_at: FROM, folder: s.sessions }])) }));
  const stub = join(repo, 'tests', 'world-capture', 'stub-cli.mjs');
  for (const agent of ['claude', 'codex']) {
    if (windows) writeFileSync(join(s.bin, `${agent}.cmd`), `@"${process.execPath}" "${stub}" "${s.stub}" ${agent} %*\r\n`);
    else {
      writeFileSync(join(s.bin, agent), `#!/bin/sh\nexec "${process.execPath}" "${stub}" "${s.stub}" ${agent} "$@"\n`);
      chmodSync(join(s.bin, agent), 0o755);
    }
  }
  world(s, {});
  return s;
}

// 替身 world 的状态：选择、目标、已有的导入、送来的运行回执，以及这一次的场景（模型怎么判、world 怎么答、CLI 怎么坏）。
export function world(s, scenario, { selection = {}, targets, imports = [] } = {}) {
  const previous = existsSync(join(s.stub, 'world.json')) ? JSON.parse(readFileSync(join(s.stub, 'world.json'), 'utf8')) : {};
  const state = {
    capture_home: s.home,
    selection: { selection_id: previous.selection?.selection_id ?? SELECTION.claude, version: 1, status: 'active',
      choice: { history: { time_zone: 'Asia/Singapore' } }, ...previous.selection, ...selection },
    targets: targets ?? previous.targets ?? [{ ref: TARGET, type: 'Task', title: '合成目标', field_key: 'state/current_state',
      criteria: [{ id: 'ac-1', kind: 'acceptance_criterion', text: '里程碑达成' }], recorded: [] }],
    imports: [...(previous.imports ?? []), ...imports], runs: previous.runs ?? [], ingests: previous.ingests ?? [], scenario,
  };
  writeFileSync(join(s.stub, 'world.json'), JSON.stringify(state, null, 2));
  return state;
}

export const worldState = s => JSON.parse(readFileSync(join(s.stub, 'world.json'), 'utf8'));

// World Capture 组件的私有目录（Electron 的 userData 下的 capture/）：迁移从这里只读，组件在采集时这里有 agent-channel.json。
export const componentDir = s => windows ? join(s.profile, 'AppData', 'Roaming', 'World Capture', 'capture')
  : join(s.profile, 'Library', 'Application Support', 'World Capture', 'capture');

// 「开始采集」与回退的子命令：check、enable、import、export（file 可以是几个文件）。它们由对话里的 Agent 调用，结果是标准输出上的一个 JSON 对象。
export function setup(s, command, agent, file, env = {}) {
  const extra = file === undefined ? [] : Array.isArray(file) ? file : [file];
  const environ = environment(s, env);
  const result = parityCall(s, 'setup', [command, agent, ...extra],
    impl => spawnSync(...invocationOf(impl, command, agent, ...extra), { env: environ, timeout: 300000 }));
  assert.equal(result.error, undefined, String(result.error));
  assert.equal(result.stderr.toString('utf8'), '', 'stderr must stay empty');
  const lines = result.stdout.toString('utf8').split('\n').filter(Boolean);
  assert.equal(lines.length, 1, `one JSON line on stdout: ${result.stdout}`);
  return { status: result.status, out: JSON.parse(lines[0]) };
}
export function calls(s) {
  const dir = join(s.stub, 'calls');
  return existsSync(dir) ? readdirSync(dir).sort().map(name => JSON.parse(readFileSync(join(dir, name), 'utf8'))) : [];
}
export function clearCalls(s) { rmSync(join(s.stub, 'calls'), { recursive: true, force: true }); }

const listJson = dir => existsSync(dir) ? readdirSync(dir).filter(name => name.endsWith('.json')).sort()
  .map(name => ({ name: name.replace(/\.json$/, ''), value: JSON.parse(readFileSync(join(dir, name), 'utf8')) })) : [];
export const queue = (s, agent) => listJson(join(s.home, 'queue', ...FORMAT[agent].split('/')));
export const results = s => listJson(join(s.home, 'results'));
// 按开始时刻排：同一秒里起的两轮，round_id 只差随机后缀。
export const rounds = s => listJson(join(s.home, 'rounds')).map(entry => entry.value)
  .sort((a, b) => a.started_at === b.started_at ? (a.round_id < b.round_id ? -1 : 1) : a.started_at < b.started_at ? -1 : 1);
export function delivered(s, agent) {
  const file = join(s.home, 'delivered', ...FORMAT[agent].split('/')) + '.jsonl';
  return existsSync(file) ? readFileSync(file, 'utf8').split('\n').filter(Boolean).map(line => JSON.parse(line)) : [];
}

// 让间隔规则放行下一轮：把已有各轮的开始时刻往前挪。
export function ageRounds(s, minutes) {
  const dir = join(s.home, 'rounds');
  if (!existsSync(dir)) return;
  for (const name of readdirSync(dir)) {
    const round = JSON.parse(readFileSync(join(dir, name), 'utf8'));
    const shift = iso => new Date(Date.parse(iso) - minutes * 60000).toISOString().replace(/\.\d{3}Z$/, 'Z');
    round.started_at = shift(round.started_at);
    round.finished_at = shift(round.finished_at);
    writeFileSync(join(dir, name), JSON.stringify(round));
  }
}

// 会话文件：每条 [角色, 原文]，时刻从 2026-11-17 09:00（UTC+8）起每分钟一条。
export function transcript(s, agent, messages) {
  const at = n => new Date(Date.parse('2026-11-17T01:00:00Z') + n * 60000).toISOString();
  const lines = agent === 'claude'
    ? messages.map(([role, text], n) => role === 'user' ? rows.cu(`u${n}`, at(n), text) : rows.ca(`a${n}`, `m${n}`, at(n), text))
    : [rows.meta('syn-codex-round'), ...messages.map(([role, text], n) => role === 'user' ? rows.um(at(n), text) : rows.tc(at(n), `turn-${n}`, text))];
  writeFileSync(s.transcript[agent], rows.lines(lines));
}

export const item = (value, extra = {}) => ({ classification: 'fact', target_ref: TARGET, field_key: 'state/current_state', value,
  quote: '合成原文', occurred_at: '2026-11-17T09:30:00+08:00', ...extra });
