// 「开始采集」与迁移（ADR-0024 决定七、八）：启动脚本的 check、enable、import 三个子命令，以及组件还在采集时
// 钩子只排队、不起后台轮。子命令由对话里的 Agent 调用；选择记录是 world_app_sources_select / _read 交回的 selection。
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, readFileSync, readdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import { capture, extractionPending, prepareSourceLocation } from '../../packages/world-capture/index.mjs';
import { CLAUDE, CODEX, rows } from './fixtures.mjs';
import { FORMAT, SELECTION, calls, componentDir, delivered, hook, item, queue, repo, results, rounds, sandbox, setup, transcript,
  windows, world, worldState } from './harness.mjs';

const DEVICE_ID = '5d7d2c8e-1f3a-4b6c-9d0e-2a4b6c8d0e1f';
const OTHER_DEVICE = '0b1c2d3e-4f50-4617-8293-a4b5c6d7e8f9';
const COMPONENT_SELECTION = '7a1b2c3d-4e5f-4061-8273-9a8b7c6d5e4f';
const BINDING = { scope_id: '2152aa31-8d55-4cae-8523-7069980997b6', principal_id: '2d418fcb-fd1c-4529-85ad-e958ef9a2178' };
const TASK = 'a6b1c2d3-0000-4000-8000-00000000c0de';
const START = '2026-11-17T00:00:00Z';
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const FOLDER = { claude: ['.claude', 'projects'], codex: ['.codex', 'sessions'] };
const MILESTONE = item('【ac-1】里程碑A 完成（实测）', { quote: '里程碑A 已完成' });

// 确认原话的模板在 world 插件的 world-capture-start 技能里（两段 ```text），这里把尖括号占位换成合成的值。
const skill = readFileSync(join(repo, 'plugins', 'world', 'skills', 'world-capture-start', 'SKILL.md'), 'utf8').replace(/\r\n/g, '\n');
const templates = [...skill.matchAll(/```text\n([\s\S]*?)\n```/g)].map(match => match[1]);
const fill = text => text.replace(/<[^<>]+>/g, '合成');
const TEXT = { claude: fill(templates.find(text => text.includes('Claude Code'))), codex: fill(templates.find(text => text.includes('Codex'))) };

function view(agent, { device = DEVICE_ID, selection_id = SELECTION[agent], edit = v => v } = {}) {
  const source_id = `local-capture-${agent}-${device}`;
  return edit({ selection_id, version: 1, status: 'active', binding: BINDING, created_at: '2026-11-17T02:00:05Z', recorded_at: '2026-11-17T02:00:05Z',
    choice: { source: { adapter: 'work-increment/0.1', source_id, locator: `local-capture:${source_id}` }, version_scope: 'authorized_increments',
      target_task_ids: [TASK], audience: 'current_scope_members',
      read_evidence: { kind: 'own_material', reference: `world-capture:dialogue/${device}/read` },
      transfer_evidence: { kind: 'own_material', reference: `world-capture:dialogue/${device}/transfer` },
      history: { start_at: START, end_at: null, calendar_reference: 'world-capture:history/from-confirmation', time_zone: 'Asia/Singapore' } },
    confirmation: { mode: 'current_dialogue', decision: 'confirm', approved_digest: 'a'.repeat(64), text: TEXT[agent],
      confirmed_at: '2026-11-17T08:00:30+08:00' },
    authorization_basis: 'reported_current_dialogue' });
}

function selectionFile(s, value, name = 'selection.json') {
  const file = join(s.root, name);
  writeFileSync(file, typeof value === 'string' ? value : JSON.stringify(value));
  return file;
}

const config = s => JSON.parse(readFileSync(join(s.home, 'config.json'), 'utf8'));
function snapshot(dir) {
  if (!existsSync(dir)) return {};
  const out = {};
  for (const entry of readdirSync(dir, { withFileTypes: true, recursive: true })) {
    const path = join(entry.parentPath ?? entry.path, entry.name);
    out[path.slice(dir.length)] = entry.isFile() ? readFileSync(path).toString('base64') : 'dir';
  }
  return out;
}

// 一个会话文件：每条 [角色, 原文]，时刻从 START 之后一小时起每分钟一条，uuid 带前缀，几个文件之间不撞。
function session(path, tag, messages) {
  mkdirSync(join(path, '..'), { recursive: true });
  const at = n => new Date(Date.parse(START) + 3600000 + n * 60000).toISOString();
  writeFileSync(path, rows.lines(messages.map(([role, text], n) => role === 'user'
    ? rows.cu(`${tag}-u${n}`, at(n), text) : rows.ca(`${tag}-a${n}`, `${tag}-m${n}`, at(n), text))));
}

// ---------- check ----------

test('check：给出设备 id、来源标识和要读的文件夹名（不给路径），什么都不写', t => {
  const s = sandbox(t, { config: false });
  for (const agent of ['claude', 'codex']) {
    const { status, out } = setup(s, 'check', agent);
    assert.equal(status, 0);
    assert.equal(out.supported, true);
    assert.match(out.device_id, UUID);
    assert.deepEqual({ ...out, device_id: 'x', source_id: out.source_id.replace(out.device_id, 'x'), system: null, os_version: null }, {
      supported: true, system: null, os_version: null, agent, format: FORMAT[agent], data_dir: agent === 'claude' ? '~/.claude' : '~/.codex',
      folder: FOLDER[agent][1], folder_present: false, device_id: 'x', device_from: 'new', source_id: `local-capture-${agent}-x`,
      capturing: null, component: null });
  }
  assert.deepEqual(readdirSync(s.home), []);
  mkdirSync(join(s.root, 'claude-data', 'projects'), { recursive: true });
  const moved = setup(s, 'check', 'claude', undefined, { CLAUDE_CONFIG_DIR: join(s.root, 'claude-data') }).out;
  assert.deepEqual([moved.data_dir, moved.folder_present], ['CLAUDE_CONFIG_DIR', true]);
  assert.ok(!JSON.stringify(moved).includes(s.root), '不把本人的路径交给对话');
});

test('check：设备 id 先用 config.json 的，没有再用组件的；已在采集的给出选择，组件在不在、采不采也给出', t => {
  const s = sandbox(t, { agents: ['codex'], device: DEVICE_ID });
  const codex = setup(s, 'check', 'codex').out;
  assert.deepEqual([codex.device_id, codex.device_from], [DEVICE_ID, 'config']);
  assert.deepEqual(codex.capturing, { selection_id: SELECTION.codex, selection_version: 1, history_from: '2026-10-01T00:00:00Z',
    confirmed_at: '2026-10-01T00:00:00Z' });
  assert.equal(setup(s, 'check', 'claude').out.capturing, null);
  const fresh = sandbox(t, { config: false });
  component(fresh, { capture_enabled: true });
  writeFileSync(join(componentDir(fresh), 'agent-channel.json'), JSON.stringify({ format: 'world-capture-agent-channel/0.1', source_format: CLAUDE }));
  const claude = setup(fresh, 'check', 'claude').out;
  assert.deepEqual([claude.device_id, claude.device_from], [DEVICE_ID, 'component']);
  assert.deepEqual(claude.component, { selection_id: COMPONENT_SELECTION, source_format: CLAUDE, capture_enabled: true, running: true,
    open_at_login: true });
});

test('check：不支持的机器照实说原因，不写 unsupported.json 以外的东西', { skip: windows && '只有 sh 版能换掉 jq' }, t => {
  const s = sandbox(t, { config: false });
  const { status, out } = setup(s, 'check', 'claude', undefined, { TKOS_CAPTURE_JQ: '/nonexistent/jq' });
  assert.equal(status, 0);
  assert.deepEqual([out.supported, out.reason, out.system], [false, 'jq_missing', 'Darwin']);
  assert.deepEqual(readdirSync(s.home), []);
});

// ---------- enable ----------

for (const agent of ['claude', 'codex']) {
  test(`enable ${agent}：对话里确认的选择写进 config.json，之后只读数据目录下 ${FOLDER[agent][1]} 文件夹里的会话`, t => {
    const s = sandbox(t, { config: false });
    const { status, out } = setup(s, 'enable', agent, selectionFile(s, view(agent)));
    assert.equal(status, 0);
    assert.deepEqual(out, { ok: true, agent, selection_id: SELECTION[agent], selection_version: 1, history_from: START, replaced: null });
    const folder = join(s.profile, ...FOLDER[agent]);
    assert.deepEqual(config(s), { device_id: DEVICE_ID, agents: { [agent]: { selection_id: SELECTION[agent], selection_version: 1,
      source_id: `local-capture-${agent}-${DEVICE_ID}`, format: FORMAT[agent], history_from: START, confirmed_at: '2026-11-17T08:00:30+08:00',
      folder } } });
    const conversation = [['user', '里程碑A 已完成'], ['assistant', '好的']];
    s.transcript[agent] = join(folder, 'project-a', 'inside.jsonl');
    mkdirSync(join(folder, 'project-a'), { recursive: true });
    transcript(s, agent, conversation);
    hook(s, { agent, event: 'Stop' });
    const inside = queue(s, agent);
    assert.equal(inside.length, 2);
    s.transcript[agent] = join(s.sessions, 'outside.jsonl');
    transcript(s, agent, [['user', '文件夹外的会话'], ['assistant', '不该读']]);
    hook(s, { agent, event: 'Stop' });
    assert.deepEqual(queue(s, agent), inside, '确认过的文件夹以外的会话不读');
  });
}

test('enable：数据目录换过（CLAUDE_CONFIG_DIR、CODEX_HOME）时读的是那里的文件夹', t => {
  const s = sandbox(t, { config: false });
  setup(s, 'enable', 'claude', selectionFile(s, view('claude')), { CLAUDE_CONFIG_DIR: join(s.root, 'claude-data') });
  setup(s, 'enable', 'codex', selectionFile(s, view('codex')), { CODEX_HOME: join(s.root, 'codex-data') });
  assert.deepEqual([config(s).agents.claude.folder, config(s).agents.codex.folder],
    [join(s.root, 'claude-data', 'projects'), join(s.root, 'codex-data', 'sessions')]);
});

test('enable：数据目录（CLAUDE_CONFIG_DIR、CODEX_HOME）是相对路径时拒绝，不写 config.json（否则钩子从此静默不采）', t => {
  const s = sandbox(t, { config: false });
  for (const [agent, env] of [['claude', { CLAUDE_CONFIG_DIR: 'claude-data' }], ['codex', { CODEX_HOME: 'codex-data' }]]) {
    const { status, out } = setup(s, 'enable', agent, selectionFile(s, view(agent)), env);
    assert.deepEqual([status, out], [1, { ok: false, reason: 'data_dir_not_absolute' }], agent);
  }
  assert.equal(existsSync(join(s.home, 'config.json')), false);
});

test('enable：另一种 Agent 的那一项和设备 id 留着；同一种 Agent 换了选择就替换，并说出换掉的是哪一项', t => {
  const s = sandbox(t, { config: false });
  setup(s, 'enable', 'codex', selectionFile(s, view('codex')));
  setup(s, 'enable', 'claude', selectionFile(s, view('claude')));
  const before = config(s);
  assert.deepEqual(Object.keys(before.agents).sort(), ['claude', 'codex']);
  const next = '9e8d7c6b-5a49-4382-9170-6f5e4d3c2b1a';
  const { out } = setup(s, 'enable', 'claude', selectionFile(s, view('claude', { selection_id: next })));
  assert.equal(out.replaced, SELECTION.claude);
  assert.deepEqual(config(s), { ...before, agents: { ...before.agents, claude: { ...before.agents.claude, selection_id: next } } });
});

test('enable：选择对不上这台设备、这种 Agent、对话确认或确认过的文件夹时拒绝，config.json 不动', t => {
  const s = sandbox(t, { config: false });
  setup(s, 'enable', 'codex', selectionFile(s, view('codex')));
  const kept = snapshot(s.home);
  const text = (agent, edit) => view(agent, { edit: v => ({ ...v, confirmation: { ...v.confirmation, text: edit(v.confirmation.text) } }) });
  const cases = [
    ['selection_not_active', 'claude', view('claude', { edit: v => ({ ...v, status: 'revoked' }) })],
    ['confirmation_mismatch', 'claude', view('claude', { edit: v => ({ ...v, confirmation: { ...v.confirmation, mode: 'component_window' } }) })],
    ['scope_not_confirmed', 'claude', text('claude', t => t.replace('projects', 'project'))],
    ['scope_not_confirmed', 'codex', text('codex', t => t.replace('.jsonl', ''))],
    ['scope_not_confirmed', 'claude', text('claude', t => t.replace('持续', ''))],
    ['scope_not_confirmed', 'codex', text('codex', t => t.replace('以后新开', ''))],
    ['history_mismatch', 'claude', view('claude', { edit: v => ({ ...v, choice: { ...v.choice, history: { ...v.choice.history, end_at: '2026-12-01T00:00:00Z' } } }) })],
    ['source_mismatch', 'claude', view('claude', { edit: v => ({ ...v, choice: { ...v.choice, source: { ...v.choice.source, locator: 'local-capture:other' } } }) })],
    ['source_mismatch', 'claude', view('codex')],
    ['device_mismatch', 'claude', view('claude', { device: OTHER_DEVICE })],
    ['selection_unreadable', 'claude', '{"selection_id":'],
  ];
  for (const [reason, agent, value] of cases) {
    const { status, out } = setup(s, 'enable', agent, selectionFile(s, value));
    assert.deepEqual([status, out], [1, { ok: false, reason }], reason);
    assert.deepEqual(snapshot(s.home), kept, reason);
  }
  assert.deepEqual(setup(s, 'enable', 'claude', join(s.root, 'missing.json')).out, { ok: false, reason: 'selection_file_missing' });
  const fresh = sandbox(t, { config: false });
  assert.deepEqual(setup(fresh, 'enable', 'claude', selectionFile(fresh, view('claude', { device: 'not-a-uuid' }))).out,
    { ok: false, reason: 'device_mismatch' }, '新设备的 id 要是 check 起的 UUID');
  if (!windows) {
    const { status, out } = setup(fresh, 'enable', 'claude', selectionFile(fresh, view('claude')), { TKOS_CAPTURE_JQ: '/nonexistent/jq' });
    assert.deepEqual([status, out], [1, { ok: false, reason: 'jq_missing' }]);
  }
  assert.deepEqual(readdirSync(fresh.home), []);
});

test('enable：组件在这台机器上时，新选择的设备 id 要和组件的一致（迁移时来源标识才对得上）', t => {
  const s = sandbox(t, { config: false });
  component(s);
  assert.deepEqual(setup(s, 'enable', 'codex', selectionFile(s, view('codex', { device: OTHER_DEVICE }))).out, { ok: false, reason: 'device_mismatch' });
  assert.equal(setup(s, 'enable', 'codex', selectionFile(s, view('codex'))).status, 0);
});

// ---------- import ----------

const COMPONENT_TEXT = '在 World Capture 窗口点了「确认并开始采集」：读取本机 Claude Code 会话，从 2026-11-17 起把必要进展送到 合成公司（公司成员可见），记到所选 1 个任务。';
const componentView = (edit = v => v) => view('claude', { selection_id: COMPONENT_SELECTION, edit: v => edit({ ...v,
  confirmation: { ...v.confirmation, mode: 'component_window', text: COMPONENT_TEXT }, authorization_basis: 'reported_component_window' }) });

// 组件的 settings.json（packages/world-capture-host/host.mjs 的格式）；checkpoint、extraction 另写。
function component(s, settings = {}) {
  const projects = join(s.profile, '.claude', 'projects');
  mkdirSync(projects, { recursive: true });
  mkdirSync(componentDir(s), { recursive: true });
  writeFileSync(join(componentDir(s), 'settings.json'), JSON.stringify({ format: 'world-capture-host/1', device_id: DEVICE_ID,
    location: { root: projects, canonical_root: realpathSync(projects) }, source_format: CLAUDE, selection_id: COMPONENT_SELECTION,
    capture_enabled: false, open_at_login: true, workdays: [1, 2, 3, 4, 5], ...settings }));
  return projects;
}

const name = e => `${e.item_id}@${e.item_version}`;
const SENT_BEFORE_COMMIT = item('【ac-1】组件交回、已送出但没记进检查点（实测）', { quote: '交回未记' });

// 组件跑过的样子，用库本身算出来：判为无增量的、已送出的进检查点；待提炼的进 extraction 的 pending；
// 交回了还没记进检查点的进 extraction 的 results（它其实已经到了 world）；有一条待提炼的会话文件后来被 Claude Code 清掉了。
async function componentRan(s) {
  const projects = component(s);
  session(join(projects, 'p1', 's1.jsonl'), 's1', [['user', '无增量的闲聊'], ['assistant', '组件已送出的里程碑A']]);
  session(join(projects, 'p1', 's2.jsonl'), 's2', [['user', '待提炼的里程碑C'], ['assistant', '交回未记的结论']]);
  session(join(projects, 'p2', 'gone.jsonl'), 'gone', [['user', '待提炼但文件后来没了']]);
  const source = { ...await prepareSourceLocation(projects), format: CLAUDE, source_id: `local-capture-claude-${DEVICE_ID}`, device_id: DEVICE_ID,
    selection_id: COMPONENT_SELECTION, selection_version: 1, binding: BINDING, history: { from: START, to: null } };
  const observed = '2026-11-17T06:00:00.000Z';
  const texts = new Map();
  const plan = await capture({ source, device_id: DEVICE_ID, authorize: async () => true, observed_at: observed,
    resolve: entry => {
      texts.set(entry.locator, entry.text);
      return entry.text.includes('无增量') ? null : entry.text.includes('组件已送出') ? MILESTONE : extractionPending;
    } });
  const sent = plan.batches.flatMap(batch => batch.increment.items);
  assert.equal(sent.length, 1);
  const pending = plan.pending.filter(entry => entry.reason === 'extraction_pending')
    .map(({ item_id, item_version, file_id, locator }) => ({ item_id, item_version, file_id, locator, reported_at: null, first_observed_at: observed }));
  assert.equal(pending.length, 3);
  const returned = pending.find(entry => texts.get(entry.locator) === '交回未记的结论');
  const gone = pending.find(entry => texts.get(entry.locator) === '待提炼但文件后来没了');
  writeFileSync(join(componentDir(s), `source-${COMPONENT_SELECTION}.json`),
    JSON.stringify({ format: 'world-source-run-checkpoint/0.1', source_hash: 'syn', progress: plan.draft_progress, pending: null }));
  writeFileSync(join(componentDir(s), `extraction-${COMPONENT_SELECTION}.json`), JSON.stringify({ format: 'world-capture-extraction/0.1',
    source_hash: 'syn', source_format: CLAUDE, pending,
    results: [{ item_id: returned.item_id, item_version: returned.item_version, result: SENT_BEFORE_COMMIT, submitted_at: '2026-11-17T05:00:00.000Z' }] }));
  rmSync(join(projects, 'p2', 'gone.jsonl'));
  // 组件停下以后才开的会话：检查点里没有它，迁移那一次补读。
  session(join(projects, 'p2', 's3.jsonl'), 's3', [['user', '组件停了以后的里程碑B']]);
  const lockedIn = { item_id: returned.item_id, item_version: returned.item_version, ...SENT_BEFORE_COMMIT, locator: returned.locator };
  return { projects, plan, sent, returned, gone,
    imports: [...sent, lockedIn].map((entry, n) => ({ import_id: `11111111-1111-4111-8111-00000000000${n}`, item: entry })) };
}

// 库一次读完现在这个文件夹里每个会话文件会交出的条目（迁移那次补读按决定一的规则从头读，应当和它一样）。
async function everything(projects) {
  const source = { ...await prepareSourceLocation(projects), format: CLAUDE, source_id: `local-capture-claude-${DEVICE_ID}`, device_id: DEVICE_ID,
    selection_id: COMPONENT_SELECTION, selection_version: 1, binding: BINDING, history: { from: START, to: null } };
  const found = [];
  await capture({ source, device_id: DEVICE_ID, authorize: async () => true, observed_at: '2100-01-01T00:00:00Z',
    resolve: entry => { found.push(entry); return extractionPending; } });
  return found.map(entry => {
    const [item_id, item_version] = entry.locator.slice(entry.locator.indexOf('/') + 1).split('@');
    return { item_id, item_version, locator: entry.locator, role: entry.role, text: entry.text, reported_at: entry.reported_at };
  });
}

const byName = (a, b) => name(a) < name(b) ? -1 : name(a) > name(b) ? 1 : 0;

test('import：组件已送出的进 delivered/，待提炼和交回未送的连原文进 queue/、results/；组件目录不动；之后的后台轮不把已送出的再送成新导入', async t => {
  const s = sandbox(t, { config: false });
  const ran = await componentRan(s);
  const before = snapshot(componentDir(s));
  const { status, out } = setup(s, 'import', 'claude', selectionFile(s, componentView()));
  assert.equal(status, 0, JSON.stringify(out));
  const committed = Object.entries(ran.plan.draft_progress.entries).map(([item_id, item_version]) => `${item_id}@${item_version}`).sort();
  assert.equal(committed.length, 2, '无增量的一条、已送出的一条');
  assert.deepEqual(out, { ok: true, agent: 'claude', selection_id: COMPONENT_SELECTION, already: false, delivered: 2, queued: 3, results: 1,
    missing: 1, files: 3, skipped_files: 0, component_plan_pending: false, open_at_login: true });
  assert.deepEqual(snapshot(componentDir(s)), before, '组件目录只读不写');
  assert.deepEqual(delivered(s, 'claude').map(name).sort(), committed);
  assert.ok(delivered(s, 'claude').every(line => line.status === 'component' && line.import_id === null));
  const all = await everything(ran.projects);
  assert.deepEqual(queue(s, 'claude').map(e => { const { first_seen_at, ...rest } = e.value; return rest; }).sort(byName),
    all.filter(e => !committed.includes(name(e))).sort(byName));
  assert.deepEqual(results(s), [{ name: name(ran.returned), value: { format: CLAUDE, item_id: ran.returned.item_id,
    item_version: ran.returned.item_version, result: SENT_BEFORE_COMMIT, attempt: 1, round_id: 'import', judged_at: '2026-11-17T05:00:00.000Z' } }]);
  const record = JSON.parse(readFileSync(join(s.home, 'import.json'), 'utf8'));
  assert.deepEqual(record.missing_items, [{ item_id: ran.gone.item_id, item_version: ran.gone.item_version }]);
  assert.equal(record.selection_id, COMPONENT_SELECTION);
  assert.deepEqual(config(s), { device_id: DEVICE_ID, agents: { claude: { selection_id: COMPONENT_SELECTION, selection_version: 1,
    source_id: `local-capture-claude-${DEVICE_ID}`, format: CLAUDE, history_from: START, confirmed_at: '2026-11-17T08:00:30+08:00',
    folder: ran.projects } } });

  // 之后第一轮：world 里已有组件送过的两条（一条记进了检查点，一条交回后送出但没来得及记）。
  world(s, { decide: { 里程碑B: item('【ac-1】里程碑B 完成（实测）'), 里程碑C: item('【ac-1】里程碑C 完成（实测）') } },
    { selection: { selection_id: COMPONENT_SELECTION }, imports: ran.imports });
  const queued = new Map(queue(s, 'claude').map(e => [e.value.text, e.name]));
  hook(s, { agent: 'claude', event: 'SessionEnd', transcript: join(ran.projects, 'p2', 's3.jsonl') });
  assert.deepEqual(calls(s).map(c => c.kind), ['judge', 'send', 'report']);
  const judged = calls(s)[0].batch.items.map(e => queued.get(e.text));
  assert.ok(judged.every(n => n !== undefined));
  assert.ok(!judged.includes(name(ran.returned)), '交回过的不再判');
  assert.ok(judged.every(n => !committed.includes(n)), '组件已处理的不再判');
  const { ingests, imports } = worldState(s);
  const sentNow = ingests.flatMap(batch => batch.increment.items);
  assert.ok(sentNow.every(e => !committed.includes(name(e))), '组件已送出的不再送');
  assert.deepEqual(sentNow.find(e => name(e) === name(ran.returned)), ran.imports[1].item, '交回未记的原样重送');
  assert.equal(imports.length, ran.imports.length + 2, '只多了里程碑B、里程碑C 两条，交回未记的那条 world 返回原导入');
  assert.equal(delivered(s, 'claude').find(line => name(line) === name(ran.returned)).import_id, ran.imports[1].import_id);
  assert.deepEqual(queue(s, 'claude'), []);
  assert.equal(rounds(s)[0].failure, null);

  // 再导入一次：已经导入过，什么都不改。
  const state = snapshot(s.home);
  const again = setup(s, 'import', 'claude', selectionFile(s, componentView()));
  assert.deepEqual([again.status, again.out.ok, again.out.already], [0, true, true]);
  assert.deepEqual(snapshot(s.home), state);
});

test('import：组件还开着采集、还在运行，或选择、设备、格式对不上时拒绝，什么都不写', t => {
  const cases = [
    ['component_capture_enabled', s => component(s, { capture_enabled: true })],
    ['component_running', s => { component(s); writeFileSync(join(componentDir(s), 'agent-channel.json'), '{}'); }],
    ['component_missing', () => {}],
    ['component_format_mismatch', s => component(s, { source_format: CODEX })],
    ['selection_mismatch', s => component(s, { selection_id: SELECTION.claude })],
    ['confirmation_mismatch', s => component(s), view('claude', { selection_id: COMPONENT_SELECTION })],
    ['selection_not_active', s => component(s), componentView(v => ({ ...v, status: 'revoked' }))],
    ['device_mismatch', s => { component(s); writeFileSync(join(s.home, 'config.json'), JSON.stringify({ device_id: OTHER_DEVICE, agents: {} })); }],
  ];
  for (const [reason, arrange, selection = componentView()] of cases) {
    const s = sandbox(t, { config: false });
    arrange(s);
    const kept = snapshot(s.home);
    const { status, out } = setup(s, 'import', 'claude', selectionFile(s, selection));
    assert.deepEqual([status, out], [1, { ok: false, reason }], reason);
    assert.deepEqual(snapshot(s.home), kept, reason);
  }
});

// ---------- 单方送出的守卫 ----------

test('组件还在采集（有 agent-channel.json）时钩子照常排队，不起后台轮，记下原因；组件停了以后照常起轮', t => {
  const s = sandbox(t);
  world(s, { decide: { 里程碑A: MILESTONE } });
  transcript(s, 'claude', [['user', '里程碑A 已完成，请记一下'], ['assistant', '好的，里程碑A 已完成']]);
  mkdirSync(componentDir(s), { recursive: true });
  const channel = join(componentDir(s), 'agent-channel.json');
  // 组件一次只采一种来源；它在采 Codex 时，Claude Code 这边也不起后台轮（ADR 决定八第 4 步：组件在采集就不起）。
  writeFileSync(channel, JSON.stringify({ format: 'world-capture-agent-channel/0.1', base_url: 'http://127.0.0.1:1', source_format: CODEX }));
  const decisionFile = join(s.root, 'decision.json');
  hook(s, { env: { TKOS_CAPTURE_DECISION_FILE: decisionFile } });
  assert.deepEqual(calls(s), []);
  assert.equal(queue(s, 'claude').length, 2);
  const decision = JSON.parse(readFileSync(decisionFile, 'utf8'));
  assert.deepEqual([decision.due, decision.run, decision.blocked], [true, false, 'component_capturing']);
  const paused = JSON.parse(readFileSync(join(s.home, 'paused.json'), 'utf8'));
  assert.equal(paused.reason, 'component_capturing');
  assert.match(paused.first_seen_at, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
  assert.equal(existsSync(join(s.home, 'rounds')), false, '没起的轮不记进 rounds/，不算失败');
  rmSync(channel);
  hook(s);
  assert.deepEqual(calls(s).map(c => c.kind), ['judge', 'send', 'report']);
  assert.equal(existsSync(join(s.home, 'paused.json')), false);
});

test('确认原话的两段模板都写明了读哪个文件夹，enable 认得它们', () => {
  assert.equal(templates.length, 2);
  assert.ok(TEXT.claude.includes('projects') && TEXT.codex.includes('sessions') && TEXT.codex.includes('.jsonl'));
});
