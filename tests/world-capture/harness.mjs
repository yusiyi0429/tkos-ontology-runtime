// 后台轮测试的公共部分：隔离的本机状态目录、装好的 world 插件、PATH 上的替身 claude / codex、替身 world 的场景文件。
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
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

export const plugin = join(repo, 'plugins', 'world-capture');
const POWERSHELL = ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File'];
// 经 bin/ 的包装调启动程序：Mac 上 sh bin/run.sh，Windows 上 powershell.exe -File bin/run.ps1。
export function invocationOf(...args) {
  return windows ? ['powershell.exe', [...POWERSHELL, join(plugin, 'bin', 'run.ps1'), ...args]]
    : ['/bin/sh', [join(plugin, 'bin', 'run.sh'), ...args]];
}

// 让这台 Mac 显得不受支持：报一个低于 15 的系统版本。
export const UNSUPPORTED = { env: { TKOS_CAPTURE_OS_VERSION: '14.7.1' }, reason: 'macos_too_old' };

// real 为假时路径保留系统临时目录本来的写法（Mac 上 /var 是指向 /private/var 的符号链接，读取测试要经过它）。
export function sandboxRoot(prefix, { real = true } = {}) {
  const base = real ? realpathSync(tmpdir()) : tmpdir();
  return real ? realpathSync(mkdtempSync(join(base, prefix))) : mkdtempSync(join(base, prefix));
}

// 钩子的标准输出会被 Agent 当作指令解析，所以每次都核：退出码 0，标准输出和标准错误都是空的。
export function hook(s, { agent = 'claude', event = 'SessionEnd', transcript = s.transcript[agent], env = {} } = {}) {
  const input = JSON.stringify({ session_id: 'syn-session', transcript_path: transcript, cwd: s.root, hook_event_name: event });
  const started = Date.now();
  const result = spawnSync(...invocationOf(agent, event), { input, env: environment(s, env), timeout: 180000 });
  const elapsed = Date.now() - started;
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
// PATH 上是替身。config 为 false 时不写 config.json，像还没有「开始采集」过的机器。audited 为真时两种格式各放一份刚做完的每周复核，
// 后台轮的测试不会顺带起复核；复核的测试另放或不放。
export function sandbox(t, { agents = ['claude', 'codex'], skill = SKILL, config = true, device = DEVICE, audited: recent = config } = {}) {
  const root = sandboxRoot('world-capture-round-');
  t.after(() => rmSync(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }));
  const s = { root, profile: join(root, 'profile'), sessions: join(root, 'sessions'), bin: join(root, 'bin'), stub: join(root, 'stub') };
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
  if (recent) for (const agent of ['claude', 'codex']) audited(s, agent);
  return s;
}

// 每周复核：audits/<格式>/<UTC 日期>.json。audited 放一份在 finished 那一刻做完的（文件名取它的 UTC 日期），只写起轮要看的几项。
export const auditDir = (s, agent) => join(s.home, 'audits', ...FORMAT[agent].split('/'));
export function audited(s, agent, finished = new Date()) {
  const at = finished.toISOString().replace(/\.\d{3}Z$/, 'Z');
  mkdirSync(auditDir(s, agent), { recursive: true });
  writeFileSync(join(auditDir(s, agent), `${at.slice(0, 10)}.json`), JSON.stringify({ audit_id: 'syn-audit', agent, format: FORMAT[agent],
    finished_at: at }));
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
  const result = spawnSync(...invocationOf(command, agent, ...extra), { env: environment(s, env), timeout: 300000 });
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
export const audits = (s, agent) => listJson(auditDir(s, agent));

// 复核不该动的本机状态（delivered/、队列、results/ 里每个文件的内容）和替身 world 收到的导入、送出与运行回执。
// 替身在复核那次调用开始时记一份，测试拿它和跑完以后的比。前文存放不在里面：一轮结束时照常清扫已结束的会话。
export function untouched(home, state) {
  const files = {};
  for (const top of ['delivered', 'queue', 'results']) {
    const dir = join(home, top);
    if (!existsSync(dir)) continue;
    for (const entry of readdirSync(dir, { withFileTypes: true, recursive: true })) {
      const path = join(entry.parentPath ?? entry.path, entry.name);
      if (entry.isFile()) files[path.slice(home.length)] = readFileSync(path, 'utf8');
    }
  }
  return { files, imports: state.imports ?? [], ingests: state.ingests ?? [], runs: state.runs ?? [] };
}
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
// start 缺省是固定时刻；要和「现在往前 N 天」的窗口比较的用例传一个相对现在的时刻，免得日子一过就失效。
export function transcript(s, agent, messages, start = '2026-11-17T01:00:00Z') {
  const at = n => new Date(Date.parse(start) + n * 60000).toISOString();
  const lines = agent === 'claude'
    ? messages.map(([role, text], n) => role === 'user' ? rows.cu(`u${n}`, at(n), text) : rows.ca(`a${n}`, `m${n}`, at(n), text))
    : [rows.meta('syn-codex-round'), ...messages.map(([role, text], n) => role === 'user' ? rows.um(at(n), text) : rows.tc(at(n), `turn-${n}`, text))];
  writeFileSync(s.transcript[agent], rows.lines(lines));
}

// 判断那次提示词「这一批」里的候选：带 key 的条目，按 key 的顺序（前后文不带 key）。
export const candidatesOf = batch => (batch?.sessions ?? []).flatMap(group => group.entries.filter(entry => 'key' in entry));

export const item = (value, extra = {}) => ({ classification: 'fact', target_ref: TARGET, field_key: 'state/current_state', value,
  quote: '合成原文', occurred_at: '2026-11-17T09:30:00+08:00', ...extra });
