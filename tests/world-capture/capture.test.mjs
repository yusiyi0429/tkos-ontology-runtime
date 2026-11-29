// 对照测试：同一组样例分别交给 Node 库（packages/world-capture）和本机的启动程序（经 bin/ 的包装调 Go 程序），
// 要求队列里每一条的 item_id、item_version、locator、role、text、reported_at 与库逐字相同。
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { appendFileSync, chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, symlinkSync,
  writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { capture, prepareSourceLocation } from '../../packages/world-capture/index.mjs';
import { CLAUDE, CODEX, fixtures, rows } from './fixtures.mjs';
import { UNSUPPORTED, environment as harnessEnvironment, invocationOf, sandboxRoot } from './harness.mjs';

const windows = process.platform === 'win32';
const hooks = fileURLToPath(new URL('../../plugins/world-capture/hooks/', import.meta.url));
const DEVICE = 'syn-device';
const SOURCE = { claude: `local-capture-claude-${DEVICE}`, codex: `local-capture-codex-${DEVICE}` };
const SELECTION = { claude: '8bcc1024-f20a-4baf-a55b-a017f3564606', codex: '3a0c3cc1-6c55-4f43-9d0f-6f5a2e1f0b11' };
const FORMAT = { claude: CLAUDE, codex: CODEX };
const FROM = '2026-10-01T00:00:00Z';
const fixture = name => fixtures.find(f => f.name === name);
const whole = f => Buffer.concat(f.turns);

function sandbox(t, { agents = ['claude', 'codex'], from = FROM } = {}) {
  const root = sandboxRoot('world-capture-plugin-', { real: false });
  t.after(() => rmSync(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }));
  const s = { root, home: join(root, 'home', '.world', 'capture'), profile: join(root, 'profile'), sessions: join(root, 'sessions') };
  mkdirSync(s.profile, { recursive: true });
  mkdirSync(s.sessions, { recursive: true });
  if (agents.length) writeConfig(s, agents, from);
  return s;
}

function writeConfig(s, agents, from = FROM, edit = config => config) {
  mkdirSync(s.home, { recursive: true });
  const config = { device_id: DEVICE, agents: Object.fromEntries(agents.map(agent => [agent, {
    selection_id: SELECTION[agent], selection_version: 1, source_id: SOURCE[agent], format: FORMAT[agent],
    history_from: from, confirmed_at: '2026-10-01T00:00:00Z', folder: s.sessions }])) };
  writeFileSync(join(s.home, 'config.json'), JSON.stringify(edit(config)));
}

// 会话结束时队列不空就会起后台轮。这里不测后台轮，程序位置指向不存在的文件：那一轮记「找不到程序」，
// 不会找到本机真装着的 claude、codex（钩子环境里的 CLAUDE_CODE_EXECPATH 之类也不带进去）。
function environment(s, extra = {}) {
  const env = harnessEnvironment({ ...s, bin: join(s.root, 'bin') }, {
    WORLD_CAPTURE_CLAUDE: join(s.root, 'bin', 'no-claude'), WORLD_CAPTURE_CODEX: join(s.root, 'bin', 'no-codex') });
  Object.assign(env, extra);
  for (const [key, value] of Object.entries(extra)) if (value === undefined) delete env[key];
  return env;
}


function payload(s, transcript, event) {
  return JSON.stringify({ session_id: 'syn-session', transcript_path: transcript, cwd: s.root, hook_event_name: event });
}

// 钩子的标准输出会被 Agent 当作指令解析，所以每一次运行都核：退出码 0，标准输出和标准错误都是空的。
function hook(s, { agent = 'claude', event = 'Stop', transcript, env = {}, input } = {}) {
  const started = Date.now();
  const environ = environment(s, env);
  const result = spawnSync(...invocationOf(agent, event), { input: input ?? payload(s, transcript, event), env: environ, timeout: 120000 });
  const elapsed = Date.now() - started;
  assert.equal(result.error, undefined, String(result.error));
  assert.equal(result.status, 0, `exit ${result.status}`);
  assert.equal(result.stdout.toString('latin1'), '', 'stdout must stay empty');
  assert.equal(result.stderr.toString('latin1'), '', 'stderr must stay empty');
  return elapsed;
}

function transcript(s, name = 'session.jsonl') { return join(s.sessions, name); }

// 库的判断：把这份字节当作所选目录里唯一的文件交给 capture()，收下 resolve 拿到的每一条。
async function reference(format, bytes, { from = FROM } = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'world-capture-reference-'));
  try {
    writeFileSync(join(dir, 'session.jsonl'), bytes);
    const agent = format === CLAUDE ? 'claude' : 'codex';
    const source = { ...await prepareSourceLocation(dir), format, source_id: SOURCE[agent], device_id: DEVICE,
      selection_id: SELECTION[agent], selection_version: 1,
      binding: { scope_id: '2152aa31-8d55-4cae-8523-7069980997b6', principal_id: '2d418fcb-fd1c-4529-85ad-e958ef9a2178' },
      history: { from, to: null } };
    const entries = [];
    const result = await capture({ source, device_id: DEVICE, authorize: async () => true, observed_at: '2100-01-01T00:00:00Z',
      resolve: entry => { entries.push(entry); return null; } });
    return {
      entries: sorted(entries.map(({ role, text, reported_at, locator }) => {
        const [item_id, item_version] = locator.slice(locator.indexOf('/') + 1).split('@');
        return { item_id, item_version, locator, role, text, reported_at };
      })),
      timeUnknown: result.pending.filter(p => p.reason === 'time_unknown').length,
      issues: result.coverage.issues.map(issue => issue.code),
    };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

const sorted = entries => [...entries].sort((a, b) => a.locator < b.locator ? -1 : a.locator > b.locator ? 1 : 0);
const union = (...lists) => sorted([...new Map(lists.flat().map(e => [e.locator, e])).values()]);
const queueDir = (s, format) => join(s.home, 'queue', ...format.split('/'));

function queue(s, format) {
  const dir = queueDir(s, format);
  if (!existsSync(dir)) return [];
  return sorted(readdirSync(dir).map(name => {
    const entry = JSON.parse(readFileSync(join(dir, name), 'utf8'));
    assert.equal(name, `${entry.item_id}@${entry.item_version}.json`);
    assert.match(entry.first_seen_at, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
    assert.deepEqual(Object.keys(entry).sort(), ['first_seen_at', 'item_id', 'item_version', 'line', 'locator', 'reported_at', 'role', 'session',
      'text']);
    assert.match(entry.session, /^[0-9a-f]{64}$/);
    assert.ok(Number.isInteger(entry.line) && entry.line >= 1, `line ${entry.line}`);
    const { first_seen_at, session, line, ...rest } = entry;
    return rest;
  }));
}

function positions(s) {
  const dir = join(s.home, 'transcripts');
  if (!existsSync(dir)) return [];
  return readdirSync(dir).filter(name => name.endsWith('.json')).map(name => JSON.parse(readFileSync(join(dir, name), 'utf8')));
}

function snapshot(dir) {
  if (!existsSync(dir)) return {};
  const out = {};
  for (const entry of readdirSync(dir, { withFileTypes: true, recursive: true })) {
    if (entry.isFile()) {
      const path = join(entry.parentPath ?? entry.path, entry.name);
      out[path.slice(dir.length)] = readFileSync(path).toString('base64');
    }
  }
  return out;
}

const count = (buffer, byte) => buffer.reduce((n, b) => n + (b === byte), 0);

for (const f of fixtures) {
  test(`${f.name}: 一次读完整份文件，队列与库逐字相同`, async t => {
    const s = sandbox(t);
    const bytes = whole(f);
    const expected = await reference(f.format, bytes);
    assert.deepEqual(expected.issues.filter(code => code !== 'report_time_unknown'), [], '样例本身要能被库完整读出');
    writeFileSync(transcript(s), bytes);
    hook(s, { agent: f.agent, transcript: transcript(s) });
    assert.deepEqual(queue(s, f.format), expected.entries);
    const [position] = positions(s);
    assert.equal(position.path, transcript(s));
    assert.equal(position.format, f.format);
    assert.equal(position.offset, bytes.length);
    assert.equal(position.size, bytes.length);
    assert.equal(position.lines, count(bytes, 10));
    assert.match(position.head_sha256, /^[0-9a-f]{64}$/);
    assert.equal(position.issues?.time_unknown ?? 0, expected.timeUnknown);
  });

  test(`${f.name}: 每轮结束读一次增量，结果与一次读完相同；重跑不改队列和位置`, async t => {
    const s = sandbox(t);
    const path = transcript(s);
    writeFileSync(path, Buffer.alloc(0));
    for (const turn of f.turns) {
      appendFileSync(path, turn);
      hook(s, { agent: f.agent, transcript: path });
    }
    hook(s, { agent: f.agent, event: 'SessionEnd', transcript: path });
    assert.deepEqual(queue(s, f.format), (await reference(f.format, whole(f))).entries);
    const before = { queue: snapshot(join(s.home, 'queue')), transcripts: snapshot(join(s.home, 'transcripts')) };
    hook(s, { agent: f.agent, transcript: path });
    hook(s, { agent: f.agent, event: 'SessionEnd', transcript: path });
    assert.deepEqual({ queue: snapshot(join(s.home, 'queue')), transcripts: snapshot(join(s.home, 'transcripts')) }, before);
  });
}

// 增量边界落在一轮中间时，结果是库在每个边界上各读一次的并集（README 里写的分歧情形）。
for (const name of ['claude-pending', 'claude-self-report', 'claude-meta-sidechain', 'codex-p2', 'codex-self-report', 'codex-p0']) {
  test(`${name}: 每一行后都读一次，结果是库在每个前缀上读到的并集`, async t => {
    const f = fixture(name);
    const s = sandbox(t);
    const path = transcript(s);
    const bytes = whole(f);
    writeFileSync(path, Buffer.alloc(0));
    const prefixes = [];
    let start = 0;
    for (let end = bytes.indexOf(10); end >= 0; end = bytes.indexOf(10, end + 1)) {
      appendFileSync(path, bytes.subarray(start, end + 1));
      start = end + 1;
      prefixes.push(bytes.subarray(0, start));
      hook(s, { agent: f.agent, transcript: path });
    }
    const expected = union(...await Promise.all(prefixes.map(prefix => reference(f.format, prefix).then(r => r.entries))));
    assert.deepEqual(queue(s, f.format), expected);
  });
}

test('Claude 一轮中途读到的中间答复会多出一条，一次读完只留这一轮最后的答复', async t => {
  const f = fixture('claude-pending');
  const s = sandbox(t);
  const path = transcript(s);
  const firstTurn = f.turns[0];
  const cut = firstTurn.indexOf(10, firstTurn.indexOf(10) + 1) + 1;
  writeFileSync(path, firstTurn.subarray(0, cut));
  hook(s, { agent: 'claude', transcript: path });
  appendFileSync(path, Buffer.concat([firstTurn.subarray(cut), ...f.turns.slice(1)]));
  hook(s, { agent: 'claude', event: 'SessionEnd', transcript: path });
  const all = (await reference(CLAUDE, whole(f))).entries;
  const interim = (await reference(CLAUDE, firstTurn.subarray(0, cut))).entries.find(e => e.text === '中间答复 A');
  assert.ok(interim && !all.some(e => e.locator === interim.locator));
  assert.deepEqual(queue(s, CLAUDE), union(all, [interim]));
});

test('Codex 文件中途换成更高优先级的表示时，前面已读的轮次按当时的优先级入队，与一次读完不同', async t => {
  const { meta, um, tc, icu, ica, lines } = rows;
  const turns = [
    lines([meta('syn-codex-upgrade'), um('2026-10-28T11:00:00Z', '升级前的请求'), tc('2026-10-28T11:00:05Z', 'turn-1', '升级前的答复')]),
    lines([um('2026-10-28T11:01:00Z', '升级后的请求'), icu('2026-10-28T11:01:00Z', 'item-u', '升级后的请求'),
      ica('2026-10-28T11:01:04Z', 'item-a', '升级后的答复'), tc('2026-10-28T11:01:05Z', 'turn-2', '升级后的答复')]),
  ];
  const s = sandbox(t);
  const path = transcript(s);
  writeFileSync(path, turns[0]);
  hook(s, { agent: 'codex', transcript: path });
  appendFileSync(path, turns[1]);
  hook(s, { agent: 'codex', event: 'SessionEnd', transcript: path });
  const all = (await reference(CODEX, Buffer.concat(turns))).entries;
  const early = (await reference(CODEX, turns[0])).entries;
  assert.deepEqual(all.map(e => e.text).sort(), ['升级后的答复', '升级后的请求'].sort(), '一次读完时只取最高优先级的表示');
  assert.deepEqual(queue(s, CODEX), union(all, early));
});

test('读不出的行跳过并记缺口，其余条目照常入队（库会因此整份文件都不交）', async t => {
  const { cu, ca, lines } = rows;
  const good = [cu('g1', '2026-10-28T12:00:00Z', '坏行前的请求'), ca('g1a', 'gm1', '2026-10-28T12:00:05Z', '坏行前的答复'),
    cu('g2', '2026-10-28T12:01:00Z', '坏行后的请求'), ca('g2a', 'gm2', '2026-10-28T12:01:05Z', '坏行后的答复')];
  const bad = [
    Buffer.from('{"type":"user","sessionId":"x"\n'),
    Buffer.concat([Buffer.from('{"type":"user","sessionId":"syn","uuid":"b","timestamp":"2026-10-28T12:00:30Z","message":{"role":"user","content":"坏'),
      Buffer.from([0xff]), Buffer.from('"}}\n')]),
    Buffer.concat([Buffer.from('{"type":"user","sessionId":"syn","uuid":"c","timestamp":"2026-10-28T12:00:31Z","message":{"role":"user","content":"代理'),
      Buffer.from([0xed, 0xa0, 0x80]), Buffer.from('"}}\n')]),
    Buffer.from(JSON.stringify(cu('b3', '2026-10-28T12:00:32Z', 123)) + '\n'),
    Buffer.from('﻿\n'),
    Buffer.from('\r\n'),
    Buffer.from('[1,2]\n'),
    Buffer.from('﻿﻿' + JSON.stringify(cu('b4', '2026-10-28T12:00:33Z', '两个 BOM')) + '\n'),
    Buffer.from('{"type":"user","message":{"role":"user","content":"\u0001"}}\n'),
  ];
  const s = sandbox(t);
  const path = transcript(s);
  const withBad = Buffer.concat([lines(good.slice(0, 2)), ...bad, lines(good.slice(2))]);
  writeFileSync(path, withBad);
  hook(s, { agent: 'claude', transcript: path });
  assert.deepEqual(queue(s, CLAUDE), (await reference(CLAUDE, lines(good))).entries);
  assert.equal((await reference(CLAUDE, withBad)).entries.length, 0, '库遇到坏行时整份文件不交');
  assert.equal(positions(s)[0].issues.parse_failed, bad.length);
});

// ADR-0025 决定二：Claude Code 压缩上下文后自动写的续接摘要不是本人说的话，不入队，也不打断这一轮。
// 两处压缩：提交新请求时（摘要在请求前面），一轮中途（摘要之后接着答，摘要前的中间答复不算这一轮的答复）。
test('Claude 的续接摘要不入队，正文里提到这句话的请求照常入队', async t => {
  const { cu, ca, lines } = rows;
  const summary = 'This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion.\n合成摘要';
  const mention = `解释一下 "${summary.slice(0, 61)}" 这句话`;
  const turns = [
    lines([cu('c1', '2026-10-28T14:00:00Z', '整理合成发布清单'), ca('c1a', 'cm1', '2026-10-28T14:00:05Z', '压缩前的结论：清单已核对')]),
    lines([
      cu('c2', '2026-10-28T14:10:00Z', summary, { isCompactSummary: true, isVisibleInTranscriptOnly: true }),
      cu('c2b', '2026-10-28T14:10:01Z', '接着核对发布时间'),
      ca('c2c', 'cm2c', '2026-10-28T14:10:03Z', '压缩前的中间答复'),
      cu('c3', '2026-10-28T14:10:04Z', [{ type: 'text', text: ` \n${summary}` }], { isCompactSummary: true }),
      ca('c3a', 'cm3', '2026-10-28T14:10:05Z', '续接后这一轮最后的答复'),
    ]),
    lines([cu('c4', '2026-10-28T14:11:00Z', mention), ca('c4a', 'cm4', '2026-10-28T14:11:05Z', '这是压缩后自动写的')]),
  ];
  const s = sandbox(t);
  const path = transcript(s);
  writeFileSync(path, Buffer.alloc(0));
  for (const turn of turns) {
    appendFileSync(path, turn);
    hook(s, { agent: 'claude', transcript: path });
  }
  assert.deepEqual(queue(s, CLAUDE).map(e => e.text).sort(), ['整理合成发布清单', '压缩前的结论：清单已核对', '接着核对发布时间',
    '续接后这一轮最后的答复', mention, '这是压缩后自动写的'].sort());
  assert.deepEqual(queue(s, CLAUDE), (await reference(CLAUDE, Buffer.concat(turns))).entries);
});

// 启动程序按 JSON.parse 读，原文里的孤立代理项（高低都算）同库的 isWellFormed。
test('条目原文含孤立代理项时只丢这一条并记缺口（库会因此整份文件都不交）', async t => {
  const { cu, ca, meta, um, tc, lines } = rows;
  for (const lone of ['\ud800', '\udc00']) for (const [agent, format, build] of [
    ['claude', CLAUDE, mark => [cu('s1', '2026-10-28T13:00:00Z', `含孤立代理的请求${mark}`), ca('s1a', 'sm1', '2026-10-28T13:00:05Z', '正常答复'),
      cu('s2', '2026-10-28T13:01:00Z', '正常请求'), ca('s2a', 'sm2', '2026-10-28T13:01:05Z', `含孤立代理的答复${mark}`),
      cu('s3', '2026-10-28T13:02:00Z', '最后的请求')]],
    ['codex', CODEX, mark => [meta('syn-codex-lone'), um('2026-10-28T13:00:00Z', `含孤立代理的请求${mark}`), tc('2026-10-28T13:00:05Z', 'x1', '正常答复'),
      um('2026-10-28T13:01:00Z', '正常请求'), tc('2026-10-28T13:01:05Z', 'x2', `含孤立代理的答复${mark}`)]],
  ]) {
    const s = sandbox(t);
    const path = transcript(s);
    writeFileSync(path, lines(build(lone)));
    hook(s, { agent, transcript: path });
    const clean = (await reference(format, lines(build('X')))).entries;
    assert.deepEqual(queue(s, format), clean.filter(e => !e.text.endsWith('X')));
    assert.equal(positions(s)[0].issues.text_not_well_formed, 2);
    assert.equal((await reference(format, lines(build(lone)))).entries.length, 0, '库遇到不合法的原文时整份文件不交');
  }
});

// 条目 id 里的孤立代理项：库把字符串按 UTF-8 编码时换成 U+FFFD 再算摘要（Node 的 Buffer），Go 程序照做。
test('条目 id 里有孤立代理项时，条目身份仍与库逐字节相同', async t => {
  const { cu, ca, meta, um, tc, lines } = rows;
  for (const [agent, format, build] of [
    ['claude', CLAUDE, () => [cu('u\ud800', '2026-10-28T13:00:00Z', '请求'), ca('a\udc00', 'm\udbff', '2026-10-28T13:00:05Z', '答复'),
      cu('v\udfff', '2026-10-28T13:01:00Z', '第二个请求')]],
    ['codex', CODEX, () => [meta('syn-\udc00-codex'), um('2026-10-28T13:00:00Z', '请求'), tc('2026-10-28T13:00:05Z', 'x\ud800', '答复')]],
  ]) {
    const s = sandbox(t);
    writeFileSync(transcript(s), lines(build()));
    hook(s, { agent, transcript: transcript(s) });
    const expected = (await reference(format, lines(build()))).entries;
    assert.ok(expected.length >= 2);
    assert.deepEqual(queue(s, format), expected);
  }
});

// 队列文件原样读出来（不去掉 session、line）。
const rawQueue = (s, format) => existsSync(queueDir(s, format))
  ? readdirSync(queueDir(s, format)).map(name => JSON.parse(readFileSync(join(queueDir(s, format), name), 'utf8'))) : [];
const keyOf = path => createHash('sha256').update(path).digest('hex');

// 后台轮按会话分组、按行号排序（ADR-0025 决定五）：session 是这个会话文件的位置文件 key（transcripts/<key>.json），
// line 是条目在会话文件里的行号（从 1 起，空行也算），分几段读也是整份文件里的行号。
test('队列条目带会话（位置文件的 key）和它在会话文件里的行号', t => {
  const { cu, ca, meta, um, tc, lines } = rows;
  for (const [agent, format, first, second, expected] of [
    ['claude', CLAUDE, [cu('l1', '2026-10-28T13:00:00Z', '第一个请求'), ca('l2', 'lm2', '2026-10-28T13:00:03Z', '中间的答复'),
      ca('l3', 'lm3', '2026-10-28T13:00:05Z', '这一轮最后的答复')], ['', cu('l5', '2026-10-28T13:01:00Z', '第二个请求'),
      ca('l6', 'lm6', '2026-10-28T13:01:05Z', '第二轮的答复')],
    [['user', '第一个请求', 1], ['assistant', '这一轮最后的答复', 3], ['user', '第二个请求', 5], ['assistant', '第二轮的答复', 6]]],
    ['codex', CODEX, [meta('syn-codex-lines'), um('2026-10-28T13:00:00Z', '第一个请求'), tc('2026-10-28T13:00:05Z', 'l1', '第一轮的答复')],
      [um('2026-10-28T13:01:00Z', '第二个请求'), tc('2026-10-28T13:01:05Z', 'l2', '第二轮的答复')],
    [['user', '第一个请求', 2], ['assistant', '第一轮的答复', 3], ['user', '第二个请求', 4], ['assistant', '第二轮的答复', 5]]],
  ]) {
    const s = sandbox(t);
    const path = transcript(s);
    writeFileSync(path, lines(first));
    hook(s, { agent, transcript: path });
    appendFileSync(path, lines(second));
    hook(s, { agent, transcript: path });
    const got = rawQueue(s, format).sort((a, b) => a.line - b.line);
    assert.deepEqual(got.map(e => [e.role, e.text, e.line]), expected, agent);
    assert.ok(got.every(e => e.session === keyOf(path)), '同一个会话文件的条目 session 相同');
    assert.deepEqual(readdirSync(join(s.home, 'transcripts')), [`${keyOf(path)}.json`]);
  }
});

// 会话结束才算可判的那一条（ADR-0025「后文从哪来」）：SessionEnd 读过这份文件就在位置文件里写上 ended_at，
// 这时没有新内容也写；之后的读取不去掉它。
test('SessionEnd 读过的会话文件，位置文件记上 ended_at；没有新内容也记，之后不去掉', async t => {
  const f = fixture('claude-pending');
  const s = sandbox(t);
  const path = transcript(s);
  writeFileSync(path, whole(f));
  hook(s, { agent: 'claude', transcript: path });
  assert.equal(positions(s)[0].ended_at, undefined, 'Stop 不记');
  const before = positions(s)[0];
  hook(s, { agent: 'claude', event: 'SessionEnd', transcript: path });
  const [ended] = positions(s);
  assert.match(ended.ended_at, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
  assert.deepEqual({ ...ended, ended_at: undefined }, { ...before, ended_at: undefined }, '只多了 ended_at，位置照旧');
  await new Promise(resolve => setTimeout(resolve, 1100));
  appendFileSync(path, rows.lines([rows.cu('p9', '2026-10-28T15:00:00Z', '会话续上以后的请求')]));
  hook(s, { agent: 'claude', transcript: path });
  hook(s, { agent: 'claude', event: 'SessionEnd', transcript: path });
  assert.equal(positions(s)[0].ended_at, ended.ended_at, '已记的不改');
  assert.ok(positions(s)[0].offset > ended.offset);
  const fresh = sandbox(t);
  writeFileSync(transcript(fresh), whole(f));
  hook(fresh, { agent: 'claude', event: 'SessionEnd', transcript: transcript(fresh) });
  assert.match(positions(fresh)[0].ended_at, /Z$/, '读到新内容的那一次也记');
});

// 会话恢复（SessionStart 的 resume）：会话又在说话了，恢复后的新候选要照常等后文，所以去掉 ended_at；再结束时重新记。
test('SessionStart 读到已记了 ended_at 的位置文件，去掉 ended_at；有没有新内容都去掉', async t => {
  const f = fixture('claude-pending');
  for (const extra of [null, rows.cu('r9', '2026-10-28T15:00:00Z', '恢复以后的请求')]) {
    const s = sandbox(t);
    const path = transcript(s);
    writeFileSync(path, whole(f));
    hook(s, { event: 'SessionEnd', transcript: path });
    const { ended_at: endedAt, ...ended } = positions(s)[0];
    assert.match(endedAt, /Z$/);
    if (extra) appendFileSync(path, rows.lines([extra]));
    hook(s, { event: 'SessionStart', transcript: path });
    const resumed = positions(s)[0];
    assert.equal('ended_at' in resumed, false, extra ? '读到新内容时' : '没有新内容时');
    if (!extra) assert.deepEqual(resumed, ended, '只去掉 ended_at，位置照旧');
    hook(s, { event: 'Stop', transcript: path });
    assert.equal('ended_at' in positions(s)[0], false, '之后的 Stop 不再带回来');
    hook(s, { event: 'SessionEnd', transcript: path });
    assert.match(positions(s)[0].ended_at, /Z$/, '再结束时重新记');
  }
});

test('末行没写完时只读到最后一个换行；写完后补读，与库一致', async t => {
  const f = fixture('claude-meta-sidechain');
  const s = sandbox(t);
  const path = transcript(s);
  const [first, second] = f.turns;
  writeFileSync(path, Buffer.concat([first, second.subarray(0, 25)]));
  hook(s, { agent: 'claude', transcript: path });
  assert.deepEqual(queue(s, CLAUDE), (await reference(CLAUDE, first)).entries);
  assert.equal(positions(s)[0].offset, first.length);
  appendFileSync(path, second.subarray(25));
  hook(s, { agent: 'claude', transcript: path });
  assert.deepEqual(queue(s, CLAUDE), (await reference(CLAUDE, whole(f))).entries);
});

test('末行是完整的 JSON 但还没有换行时先不读（库会把它当作最后一行读进来）', async t => {
  const { cu, ca, lines } = rows;
  const head = lines([cu('n1', '2026-10-28T14:00:00Z', '有换行的请求'), ca('n1a', 'nm1', '2026-10-28T14:00:05Z', '有换行的答复')]);
  const tail = Buffer.from(JSON.stringify(cu('n2', '2026-10-28T14:01:00Z', '还没换行的请求')));
  const s = sandbox(t);
  const path = transcript(s);
  writeFileSync(path, Buffer.concat([head, tail]));
  hook(s, { agent: 'claude', transcript: path });
  assert.deepEqual(queue(s, CLAUDE), (await reference(CLAUDE, head)).entries);
  assert.ok((await reference(CLAUDE, Buffer.concat([head, tail]))).entries.some(e => e.text === '还没换行的请求'));
  appendFileSync(path, '\n');
  hook(s, { agent: 'claude', transcript: path });
  assert.deepEqual(queue(s, CLAUDE), (await reference(CLAUDE, Buffer.concat([head, tail, Buffer.from('\n')]))).entries);
});

test('文件变小或开头变了就当被改写，从头重读；已入队的条目留着', async t => {
  const { cu, ca, lines } = rows;
  const first = lines([cu('r1', '2026-10-28T15:00:00Z', '改写前的请求'), ca('r1a', 'rm1', '2026-10-28T15:00:05Z', '改写前的答复'),
    cu('r2', '2026-10-28T15:01:00Z', '改写前的第二个请求'), ca('r2a', 'rm2', '2026-10-28T15:01:05Z', '改写前的第二个答复')]);
  const shorter = lines([cu('r3', '2026-10-28T15:02:00Z', '截短后的请求')]);
  const longer = lines([cu('r1', '2026-10-28T15:00:00Z', '开头被改过的请求'), ca('r1a', 'rm1', '2026-10-28T15:00:05Z', '改写前的答复'),
    cu('r2', '2026-10-28T15:01:00Z', '改写前的第二个请求'), ca('r2a', 'rm2', '2026-10-28T15:01:05Z', '改写前的第二个答复'),
    cu('r4', '2026-10-28T15:03:00Z', '追加的请求')]);
  const s = sandbox(t);
  const path = transcript(s);
  writeFileSync(path, first);
  hook(s, { agent: 'claude', transcript: path });
  writeFileSync(path, shorter);
  hook(s, { agent: 'claude', transcript: path });
  assert.deepEqual(queue(s, CLAUDE), union((await reference(CLAUDE, first)).entries, (await reference(CLAUDE, shorter)).entries));
  assert.equal(positions(s)[0].offset, shorter.length);
  writeFileSync(path, longer);
  hook(s, { agent: 'claude', transcript: path });
  assert.deepEqual(queue(s, CLAUDE), union((await reference(CLAUDE, first)).entries, (await reference(CLAUDE, shorter)).entries,
    (await reference(CLAUDE, longer)).entries));
  assert.equal(positions(s)[0].offset, longer.length);
});

test('已送出的条目不再入队；队列里已有的条目不重写', async t => {
  const f = fixture('claude-self-report');
  const s = sandbox(t);
  const path = transcript(s);
  writeFileSync(path, whole(f));
  hook(s, { agent: 'claude', transcript: path });
  const all = queue(s, CLAUDE);
  assert.ok(all.length >= 6);
  const delivered = all.filter((_, n) => n % 2 === 0);
  mkdirSync(join(s.home, 'delivered', 'claude-session-jsonl'), { recursive: true });
  writeFileSync(join(s.home, 'delivered', 'claude-session-jsonl', '1.jsonl'),
    delivered.map(e => JSON.stringify({ item_id: e.item_id, item_version: e.item_version, import_id: 'syn-import' })).join('\n') + '\n{"item_id":"half');
  for (const e of delivered) rmSync(join(queueDir(s, CLAUDE), `${e.item_id}@${e.item_version}.json`));
  const kept = snapshot(queueDir(s, CLAUDE));
  rmSync(join(s.home, 'transcripts'), { recursive: true });
  hook(s, { agent: 'claude', transcript: path });
  assert.deepEqual(snapshot(queueDir(s, CLAUDE)), kept);
});

test('历史起点之前的条目丢掉，规则与库相同（按 UTC 比较，小数位补零）', async t => {
  for (const [name, from] of [['claude-history', '2026-10-28T02:00:00.5Z'], ['claude-history', '2026-10-28T10:00:00.5+08:00'],
    ['codex-p2', '2026-10-28T08:10:03Z'], ['claude-time', '2026-10-28T02:00:00.123456789Z']]) {
    const f = fixture(name);
    const s = sandbox(t, { from });
    writeFileSync(transcript(s), whole(f));
    hook(s, { agent: f.agent, transcript: transcript(s) });
    const expected = await reference(f.format, whole(f), { from });
    assert.ok(expected.entries.length < (await reference(f.format, whole(f))).entries.length, `${name} ${from} 要真的滤掉一些`);
    assert.deepEqual(queue(s, f.format), expected.entries, `${name} ${from}`);
  }
});

test('起轮决定：会话结束、或最早一条等了 30 分钟以上才起；队列空时不起', async t => {
  const f = fixture('claude-pending');
  const s = sandbox(t);
  const path = transcript(s);
  const decisionFile = join(s.root, 'decision.json');
  const decide = event => {
    rmSync(decisionFile, { force: true });
    hook(s, { agent: 'claude', event, transcript: path, env: { WORLD_CAPTURE_DECISION_FILE: decisionFile } });
    return JSON.parse(readFileSync(decisionFile, 'utf8'));
  };
  writeFileSync(path, rows.lines([rows.meta('not-a-message')]));
  assert.deepEqual(pick(decide('SessionEnd')), { agent: 'claude', event: 'SessionEnd', format: CLAUDE, due: false, reason: null, queued: 0 });
  writeFileSync(path, whole(f));
  const stop = decide('Stop');
  assert.deepEqual(pick(stop), { agent: 'claude', event: 'Stop', format: CLAUDE, due: false, reason: null, queued: queue(s, CLAUDE).length });
  assert.match(stop.oldest_first_seen_at, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
  assert.equal(pick(decide('SessionEnd')).due, true);
  assert.equal(decide('SessionEnd').reason, 'session_end');
  const [oldest] = readdirSync(queueDir(s, CLAUDE));
  const age = minutes => {
    const file = join(queueDir(s, CLAUDE), oldest);
    const entry = JSON.parse(readFileSync(file, 'utf8'));
    entry.first_seen_at = new Date(Date.now() - minutes * 60000).toISOString().replace(/\.\d{3}Z$/, 'Z');
    writeFileSync(file, JSON.stringify(entry));
  };
  age(29);
  assert.equal(decide('Stop').due, false);
  age(31);
  assert.deepEqual([decide('Stop').due, decide('Stop').reason], [true, 'waited']);
  assert.equal(readdirSync(s.root).includes('decision.json'), true);
  rmSync(decisionFile);
  hook(s, { agent: 'claude', transcript: path });
  assert.equal(existsSync(decisionFile), false, '没设 WORLD_CAPTURE_DECISION_FILE 时不写决定');
});

const pick = ({ agent, event, format, due, reason, queued }) => ({ agent, event, format, due, reason, queued });

test('钩子模式拉起脱离的启动脚本后马上返回，条目稍后入队', async t => {
  const f = fixture('codex-p2');
  const s = sandbox(t);
  const path = transcript(s);
  writeFileSync(path, whole(f));
  const elapsed = hook(s, { agent: 'codex', transcript: path, env: { WORLD_CAPTURE_FOREGROUND: undefined } });
  assert.ok(elapsed < 1000, `钩子用了 ${elapsed} ms`);
  const expected = (await reference(CODEX, whole(f))).entries;
  for (let waited = 0; waited < 30000 && !(positions(s).length && queue(s, CODEX).length === expected.length); waited += 200) {
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  assert.deepEqual(queue(s, CODEX), expected);
});

test('后台轮里（WORLD_AUTO_EXTRACT_ROUND）钩子一进来就退出，什么都不写', t => {
  const s = sandbox(t, { agents: [] });
  writeFileSync(transcript(s), whole(fixture('claude-pending')));
  hook(s, { agent: 'claude', transcript: transcript(s), env: { WORLD_AUTO_EXTRACT_ROUND: 'round-1' } });
  assert.equal(existsSync(s.home), false);
});

test('没有这种 Agent 的选择、格式对不上、配置坏了、路径不对时什么都不做', async t => {
  const f = fixture('claude-pending');
  const s = sandbox(t, { agents: ['codex'] });
  const path = transcript(s);
  writeFileSync(path, whole(f));
  const untouched = () => assert.deepEqual(readdirSync(s.home), ['config.json']);
  hook(s, { agent: 'claude', transcript: path });
  untouched();
  writeConfig(s, ['claude'], FROM, config => ({ ...config, agents: { claude: { ...config.agents.claude, format: CODEX } } }));
  hook(s, { agent: 'claude', transcript: path });
  untouched();
  writeConfig(s, ['claude'], 'not-a-time');
  hook(s, { agent: 'claude', transcript: path });
  untouched();
  writeFileSync(join(s.home, 'config.json'), '{"agents":');
  hook(s, { agent: 'claude', transcript: path });
  untouched();
  writeConfig(s, ['claude']);
  for (const input of ['', 'not json', JSON.stringify({ transcript_path: 42 }), payload(s, 'relative/session.jsonl', 'Stop'),
    payload(s, join(s.sessions, 'missing.jsonl'), 'Stop'), payload(s, join(s.sessions, 'session.txt'), 'Stop')]) {
    writeFileSync(join(s.sessions, 'session.txt'), whole(f));
    hook(s, { agent: 'claude', input });
    untouched();
  }
  hook(s, { agent: 'pi', transcript: path });
  hook(s, { agent: 'claude', event: 'Bad Event;', transcript: path });
  untouched();
  if (!windows) {
    symlinkSync(path, join(s.sessions, 'link.jsonl'));
    hook(s, { agent: 'claude', transcript: join(s.sessions, 'link.jsonl') });
    untouched();
  }
  hook(s, { agent: 'claude', transcript: path });
  assert.deepEqual(queue(s, CLAUDE), (await reference(CLAUDE, whole(f))).entries);
});

// 读的范围收紧到「开始采集」时确认过的文件夹（config.json 的 folder）：钩子给的路径要实际在它下面。
test('只读确认过的文件夹里的会话：文件夹外的、用 .. 或符号链接绕出去的、名字只是前缀相同的都不读；缺 folder 的配置不用', async t => {
  const f = fixture('claude-pending');
  const s = sandbox(t);
  const untouched = () => assert.deepEqual(readdirSync(s.home), ['config.json']);
  const outside = join(s.root, 'elsewhere');
  const sibling = `${s.sessions}-other`;
  for (const dir of [outside, sibling]) {
    mkdirSync(dir);
    writeFileSync(join(dir, 'session.jsonl'), whole(f));
  }
  for (const path of [join(outside, 'session.jsonl'), join(sibling, 'session.jsonl'),
    `${s.sessions}${sep}..${sep}elsewhere${sep}session.jsonl`]) {
    hook(s, { agent: 'claude', transcript: path });
    untouched();
  }
  if (!windows) {
    symlinkSync(outside, join(s.sessions, 'linked'));
    hook(s, { agent: 'claude', transcript: join(s.sessions, 'linked', 'session.jsonl') });
    untouched();
  }
  mkdirSync(join(s.sessions, 'project-a'));
  const inside = join(s.sessions, 'project-a', 'session.jsonl');
  writeFileSync(inside, whole(f));
  writeConfig(s, ['claude'], FROM, config => { delete config.agents.claude.folder; return config; });
  hook(s, { agent: 'claude', transcript: inside });
  untouched();
  writeConfig(s, ['claude'], FROM, config => { config.agents.claude.folder = 'relative/sessions'; return config; });
  hook(s, { agent: 'claude', transcript: inside });
  untouched();
  writeConfig(s, ['claude']);
  hook(s, { agent: 'claude', transcript: inside });
  assert.deepEqual(queue(s, CLAUDE), (await reference(CLAUDE, whole(f))).entries);
});

// PowerShell 5.1 读没有 BOM 的脚本时按系统 ANSI 代码页解码；代码里的非 ASCII 字面量（含被编辑工具解码掉的 \u 转义）会变成乱码。
test('capture.ps1 带 UTF-8 BOM，注释以外只有 ASCII', () => {
  const bytes = readFileSync(join(hooks, 'capture.ps1'));
  assert.deepEqual([...bytes.subarray(0, 3)], [0xef, 0xbb, 0xbf]);
  const code = bytes.subarray(3).toString('utf8').split('\n').filter(line => !line.trimStart().startsWith('#'));
  assert.deepEqual(code.filter(line => /[^\x00-\x7f]/.test(line)), []);
});

test('本机状态目录 0700、文件 0600', { skip: windows && 'Windows 用 icacls，不看 POSIX 权限位' }, t => {
  const s = sandbox(t);
  writeFileSync(transcript(s), whole(fixture('claude-pending')));
  hook(s, { agent: 'claude', transcript: transcript(s) });
  for (const entry of readdirSync(s.home, { withFileTypes: true, recursive: true })) {
    const path = join(entry.parentPath ?? entry.path, entry.name);
    if (path.endsWith('config.json')) continue;
    assert.equal(statSync(path).mode & 0o777, entry.isDirectory() ? 0o700 : 0o600, path);
  }
  assert.equal(statSync(s.home).mode & 0o777, 0o700);
});

test('Git Bash 里跑到 sh 那段时直接退出', { skip: windows && '只有 Mac 上的 sh 那段有这一条' }, t => {
  const s = sandbox(t);
  const bin = join(s.root, 'bin');
  mkdirSync(bin);
  writeFileSync(join(bin, 'uname'), '#!/bin/sh\necho MINGW64_NT-10.0-26100\n');
  chmodSync(join(bin, 'uname'), 0o755);
  writeFileSync(transcript(s), whole(fixture('claude-pending')));
  hook(s, { agent: 'claude', transcript: transcript(s), env: { PATH: `${bin}:${process.env.PATH}` } });
  assert.deepEqual(readdirSync(s.home), ['config.json']);
});

test('不支持的机器只写 unsupported.json；之后支持了就删掉它', { skip: windows && 'Windows 上没有不支持的情形' }, async t => {
  const s = sandbox(t);
  const path = transcript(s);
  writeFileSync(path, whole(fixture('claude-pending')));
  hook(s, { agent: 'claude', transcript: path, env: UNSUPPORTED.env });
  assert.deepEqual(readdirSync(s.home).sort(), ['config.json', 'unsupported.json']);
  const first = JSON.parse(readFileSync(join(s.home, 'unsupported.json'), 'utf8'));
  assert.equal(first.reason, UNSUPPORTED.reason);
  assert.equal(first.system, 'Darwin');
  assert.match(first.os_version, /^\d+(\.\d+)*$/);
  assert.equal(first.first_seen_at, first.last_seen_at);
  await new Promise(resolve => setTimeout(resolve, 1100));
  hook(s, { agent: 'codex', transcript: path, env: UNSUPPORTED.env });
  const second = JSON.parse(readFileSync(join(s.home, 'unsupported.json'), 'utf8'));
  assert.equal(second.first_seen_at, first.first_seen_at);
  assert.ok(second.last_seen_at > first.last_seen_at);
  assert.deepEqual(readdirSync(s.home).sort(), ['config.json', 'unsupported.json']);
  const fresh = sandbox(t, { agents: [] });
  hook(fresh, { agent: 'claude', transcript: path, env: UNSUPPORTED.env });
  assert.deepEqual(readdirSync(fresh.home), ['unsupported.json'], '没有配置也报这台机器为什么不采集');
  writeConfig(s, ['claude']);
  hook(s, { agent: 'claude', transcript: path });
  assert.equal(existsSync(join(s.home, 'unsupported.json')), false);
  assert.ok(queue(s, CLAUDE).length > 0);
});
