// 后台轮（ADR-0024 决定三、九）：启动脚本起替身 claude / codex，核对每次调用拿到的命令行与提示词，
// 以及跑完后的 queue/、results/、delivered/、rounds/ 和替身 world 收到的导入与运行回执。
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, readFileSync, readdirSync, utimesSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import { FORMAT, SELECTION, SKILL, SOURCE, WORLD_TOOLS, WORLD_URL, ageRounds, hooks, calls, clearCalls, delivered, hook, item, queue,
  results, rounds, sandbox, transcript, windows, world, worldState } from './harness.mjs';

const PREFIX = 'mcp__plugin_world_world__';
const TOOLS = { judge: ['world_app_sources_read', 'world_app_sources_targets'], send: ['world_app_sources_ingest', 'world_app_sources_imports'],
  report: ['world_app_sources_report_run'] };
const MILESTONE = item('【ac-1】里程碑A 完成（实测）', { quote: '里程碑A 已完成' });
// Windows 上 git 检出（以及装插件时克隆）可能把技能换成 CRLF；启动脚本统一换成 LF 再交给模型，这里照样比。
const rulesOf = text => { text = text.replace(/\r\n/g, '\n'); return text.slice(text.indexOf('## 什么值得记'), text.indexOf('\n## 交回并核对')).trimEnd(); };
const key = e => `${e.item_id}@${e.item_version}`;

function conversation(s, agent) {
  transcript(s, agent, [['user', '里程碑A 已完成，请记一下'], ['assistant', '好的，里程碑A 已完成'], ['user', '随便聊聊天气'],
    ['assistant', '今天天气不错'], ['user', 'PR 合并了，版本号升到 0.2.0'], ['assistant', '收到']]);
}

const argvOf = (call, flag) => call.argv[call.argv.indexOf(flag) + 1];

for (const agent of ['claude', 'codex']) {
  test(`${agent}: 会话结束时起一轮——判断、落盘、送出、回执各是一次调用，只带各自的 world 工具`, t => {
    const s = sandbox(t);
    world(s, { decide: { 里程碑A: MILESTONE } }, { selection: { selection_id: SELECTION[agent] } });
    conversation(s, agent);
    hook(s, { agent, event: 'Stop' });
    const queued = new Map(queue(s, agent).map(e => [e.value.text, e.value]));
    hook(s, { agent });
    const made = calls(s);
    // 一次都没调到替身时，看这一轮记下的失败在哪一步。
    assert.deepEqual(made.map(c => c.kind), ['judge', 'send', 'report'], JSON.stringify(rounds(s)));
    const [round] = rounds(s);
    for (const [n, c] of made.entries()) {
      assert.equal(c.env.WORLD_AUTO_EXTRACT_ROUND, round.round_id, '后台轮里的钩子靠它一进来就退出');
      assert.equal(c.cwd, join(s.home, 'work'));
      assert.equal(c.env.HOME, s.profile);
      assert.deepEqual(Object.keys(c.env).filter(name => /^(CLAUDE_CODE|TKOS_CAPTURE|ANTHROPIC)/.test(name)), [], '不把钩子环境里的变量带进后台轮');
      if (agent === 'claude') {
        // 账号上的 claude.ai 连接器连上后，Claude Code 会在下一次请求里补发它们的工具定义（本机实测约 12 万 token，ADR-0025 决定六第 4 条）；
        // --setting-sources、--tools、--disallowedTools 都拦不住，只有这个环境变量能关掉。
        assert.equal(c.env.ENABLE_CLAUDEAI_MCP_SERVERS, 'false', '后台轮不连 claude.ai 连接器');
        // 第一次调用还不知道 world 有哪些工具，看得到全部；之后按 init 里列过的，把这次用不到的 world 工具都关掉，模型就看不到它们的 schema。
        const hidden = n === 0 ? [] : ['--disallowedTools', WORLD_TOOLS.filter(name => !TOOLS[c.kind].includes(name)).sort().map(name => PREFIX + name).join(',')];
        assert.deepEqual(c.argv, ['-p', '--no-session-persistence', '--setting-sources', '', '--plugin-dir', s.claudeWorld, '--tools', '',
          '--allowedTools', TOOLS[c.kind].map(name => PREFIX + name).join(','), ...hidden, '--permission-mode', 'dontAsk',
          '--output-format', 'stream-json', '--verbose', '--model', 'sonnet']);
        assert.equal(round.calls[n].visible_tools, n === 0 ? WORLD_TOOLS.length : TOOLS[c.kind].length);
      } else {
        assert.equal(c.env.ENABLE_CLAUDEAI_MCP_SERVERS, undefined, '这个开关只管 claude');
        assert.deepEqual(c.argv.slice(0, 8), ['exec', '--ephemeral', '--ignore-user-config', '--skip-git-repo-check', '--sandbox', 'read-only',
          '-C', join(s.home, 'work')]);
        const settings = c.argv.filter((_, n) => c.argv[n - 1] === '-c');
        assert.deepEqual(settings, ['features.shell_tool=false', 'features.view_image=false', 'web_search="disabled"',
          'tools.experimental_request_user_input.enabled=false', 'agents.enabled=false', 'features.goals=false', 'features.sleep_tool=false',
          'features.image_generation=false', 'features.tool_suggest=false', 'features.apps=false', 'cloud.skills.enabled=false',
          'features.code_mode=false', `mcp_servers.world.url="${WORLD_URL}"`, `mcp_servers.world.enabled_tools=${JSON.stringify(TOOLS[c.kind])}`,
          'mcp_servers.world.default_tools_approval_mode="approve"', 'mcp_servers.world.required=true',
          'mcp_servers.world.omit_tools_from=["deferred","code_mode"]']);
        assert.deepEqual(c.argv.slice(-2), ['--json', '-']);
        assert.equal(round.calls[n].visible_tools, null);
      }
    }
    if (agent === 'claude') {
      assert.deepEqual(JSON.parse(readFileSync(join(s.home, 'world-tools.json'), 'utf8')), [...WORLD_TOOLS].sort(), '记下 world 的全部工具名');
      assert.deepEqual(round.calls.map(c => c.requests), [2, 2, 2], '判断那次两个读工具在同一次回复里调，一共两次请求（按 assistant 消息 id 计）');
    }
    const [judge, send, report] = made;
    assert.equal(judge.rules_present, true);
    assert.ok(judge.stdin.includes(rulesOf(readFileSync(SKILL, 'utf8'))), '判断规则与 world-source-extract 逐字相同');
    assert.equal(judge.batch.selection_id, SELECTION[agent]);
    assert.equal(judge.batch.items.length, 6);
    assert.deepEqual(judge.batch.items.map(e => e.key), ['1', '2', '3', '4', '5', '6'], '批内用短编号，不抄 64 位的 item_id、item_version');
    assert.ok(judge.batch.items.every(e => !('item_id' in e) && !('item_version' in e)));
    const earliest = judge.batch.items.map(e => e.reported_at).sort()[0];
    assert.equal(judge.batch.since, new Date(Date.parse(earliest) - 86400000).toISOString().replace(/\.\d{3}Z$/, 'Z'));
    assert.ok(send.persisted.length > 0 && send.persisted.every(p => p.on_disk && p.same), '送出前判断已在 results/，送的就是落盘的那一份');
    const { ingests, imports, runs } = worldState(s);
    assert.equal(ingests.length, 1);
    const sent = ingests[0];
    assert.deepEqual([sent.selection_id, sent.selection_version, sent.increment.source_id, sent.increment.format],
      [SELECTION[agent], 1, SOURCE[agent], 'world-source-increment/0.1']);
    const valuable = judge.batch.items.filter(e => e.text.includes('里程碑A')).map(e => queued.get(e.text));
    assert.deepEqual(sent.increment.items, valuable.map(e => ({ item_id: e.item_id, item_version: e.item_version, ...MILESTONE,
      locator: `local-capture:${SOURCE[agent]}/${key(e)}` })));
    assert.deepEqual(queue(s, agent), []);
    assert.deepEqual(results(s), []);
    const lines = delivered(s, agent);
    assert.equal(lines.length, 6);
    assert.deepEqual(lines.filter(l => l.status === 'imported').map(l => [key(l), l.import_id]).sort(),
      imports.map(row => [key(row.item), row.import_id]).sort());
    assert.equal(lines.filter(l => l.status === 'null').length, 6 - valuable.length);
    assert.deepEqual(pick(round), { agent, format: FORMAT[agent], trigger: 'session_end', taken: 6, accepted: valuable.length,
      nulls: 6 - valuable.length, failure: null, backlog: 0, report: { status: 'reported' } });
    assert.deepEqual(round.calls.map(c => c.kind), ['judge', 'send', 'report']);
    assert.ok(round.usage.input_tokens > 0);
    assert.equal(runs.length, 1);
    assert.deepEqual(pickRun(runs[0]), { request_key: `run-${round.round_id}`, selection_id: SELECTION[agent], coverage_status: 'ready',
      coverage_code: 'increment_ready', pending_count: 0, import_count: valuable.length, delivery_status: 'accepted' });
    assert.equal(report.tool_calls[0].name, 'world_app_sources_report_run');
    assert.equal(existsSync(join(s.home, 'round.lock')), false);
    if (agent === 'claude') {
      const projects = join(s.profile, '.claude', 'projects');
      assert.deepEqual(existsSync(projects) ? readdirSync(projects) : [], [], 'claude -p 留下的空 projects 目录删掉');
    }
  });
}

test('world-tools.json 只记着一个工具：照样关掉它，再按 init 并进全部', t => {
  const s = sandbox(t);
  writeFileSync(join(s.home, 'world-tools.json'), '["world_get_connection"]');
  conversation(s, 'claude');
  hook(s);
  assert.equal(argvOf(calls(s)[0], '--disallowedTools'), PREFIX + 'world_get_connection');
  assert.deepEqual(JSON.parse(readFileSync(join(s.home, 'world-tools.json'), 'utf8')), [...WORLD_TOOLS].sort());
});

for (const [label, broken] of [['坏了', '{坏的'], ['是空文件', '']]) test(`world-tools.json ${label}：这一次不关工具，按 init 重写；下一次照常关掉用不到的`, t => {
  const s = sandbox(t);
  world(s, { decide: { 里程碑A: MILESTONE } });
  writeFileSync(join(s.home, 'world-tools.json'), broken);
  conversation(s, 'claude');
  hook(s);
  const [judge, send] = calls(s);
  assert.equal(judge.argv.includes('--disallowedTools'), false);
  assert.deepEqual(JSON.parse(readFileSync(join(s.home, 'world-tools.json'), 'utf8')), [...WORLD_TOOLS].sort());
  assert.equal(argvOf(send, '--disallowedTools').split(',').length, WORLD_TOOLS.length - TOOLS.send.length);
  assert.equal(rounds(s)[0].failure, null);
});

const pick = ({ agent, format, trigger, taken, accepted, nulls, failure, backlog, report }) =>
  ({ agent, format, trigger, taken, accepted, nulls, failure, backlog, report });
const pickRun = ({ request_key, selection_id, coverage_status, coverage_code, pending_count, import_count, delivery_status }) =>
  ({ request_key, selection_id, coverage_status, coverage_code, pending_count, import_count, delivery_status });
const resultFile = (s, name) => JSON.parse(readFileSync(join(s.home, 'results', `${name}.json`), 'utf8'));

test('queue/ 里有一个被截断的文件（末尾没换行）：只跳过它自己，别的条目照常判断', t => {
  const s = sandbox(t);
  world(s, { decide: { 里程碑A: MILESTONE } });
  conversation(s, 'claude');
  hook(s, { event: 'Stop' });
  const queued = queue(s, 'claude').map(e => e.value.text).sort();
  assert.ok(queued.length > 1);
  // 名字排在所有正常文件前面：几个文件直接拼起来读时，它会和下一个文件的第一行接成一行，两条都读不出。
  writeFileSync(join(s.home, 'queue', ...FORMAT.claude.split('/'), `entry-${'0'.repeat(64)}@${'0'.repeat(64)}.json`), '{"item_id":"entry-');
  hook(s);
  const judge = calls(s).find(c => c.kind === 'judge');
  assert.deepEqual(judge.batch.items.map(e => e.text).sort(), queued, '截断的那个以外，队列里的条目都交给了判断');
});

test('送出时 world 的回执丢了（CLI 中途断了）：下一轮不再判断，原样重送落盘的那一份，world 返回原导入', t => {
  const s = sandbox(t);
  world(s, { decide: { 里程碑A: MILESTONE }, lose_receipt: true });
  conversation(s, 'claude');
  hook(s);
  const first = rounds(s)[0];
  assert.equal(first.failure.class, 'other');
  const sent = worldState(s).ingests;
  assert.equal(sent.length, 1, 'world 已经收下了');
  const pending = queue(s, 'claude').map(e => e.name);
  assert.equal(pending.length, 2, '回执没到，条目留在队列');
  assert.deepEqual(results(s).map(r => r.name).sort(), pending.sort());
  assert.ok(delivered(s, 'claude').every(l => l.status === 'null'));
  clearCalls(s);
  world(s, { decide: { 里程碑A: item('【ac-1】这一轮模型会给出不同的判断') } });
  ageRounds(s, 61);
  hook(s);
  assert.deepEqual(calls(s).map(c => c.kind), ['send', 'report'], '已有判断的不再判');
  const { ingests, imports } = worldState(s);
  assert.deepEqual(ingests[1].increment.items, sent[0].increment.items, '重送的条目与第一次逐字相同');
  assert.equal(imports.length, 2, '同一版本只收一次');
  assert.deepEqual(delivered(s, 'claude').filter(l => l.status === 'imported').map(l => l.import_id).sort(),
    imports.map(row => row.import_id).sort());
  assert.deepEqual(queue(s, 'claude'), []);
});

test('results/ 里有一个读不出的文件：只跳过它自己，别的判断照样用，不重判', t => {
  const s = sandbox(t);
  world(s, { decide: { 里程碑A: MILESTONE }, lose_receipt: true });
  conversation(s, 'claude');
  hook(s);
  const sent = worldState(s).ingests;
  assert.equal(sent.length, 1);
  // 名字排在所有正常文件前面：一次把整个目录交给 jq 时，它读到这里就停，后面的文件都读不到。
  writeFileSync(join(s.home, 'results', `entry-${'0'.repeat(64)}@${'0'.repeat(64)}.json`), '{not json');
  clearCalls(s);
  world(s, { decide: { 里程碑A: item('【ac-1】这一轮模型会给出不同的判断') } });
  ageRounds(s, 61);
  hook(s);
  assert.deepEqual(calls(s).map(c => c.kind), ['send', 'report'], '已有判断的不再判');
  assert.deepEqual(worldState(s).ingests[1].increment.items, sent[0].increment.items, '重送的条目与第一次逐字相同');
  assert.deepEqual(queue(s, 'claude'), []);
});

test('world 拒了一条（422 SOURCE_ITEMS_REJECTED）：这一轮只送一次；下一轮带着 code 重判这一条，其余原样重送', t => {
  const s = sandbox(t);
  transcript(s, 'claude', [['user', '里程碑A 已完成'], ['user', '里程碑B 已完成']]);
  hook(s, { event: 'Stop' });
  const [a, b] = queue(s, 'claude').map(e => e.value).sort((x, y) => x.text < y.text ? -1 : 1);
  const reject = { [key(b)]: 'criterion_unlinked' };
  world(s, { decide: { 里程碑A: MILESTONE, 里程碑B: item('里程碑B 完成，没写条目') }, reject });
  hook(s);
  assert.deepEqual(calls(s).map(c => c.kind), ['judge', 'send', 'report']);
  assert.equal(worldState(s).imports.length, 0, '一批在一个事务里，有一条不合格就整批不进');
  assert.deepEqual(resultFile(s, key(b)), { format: FORMAT.claude, item_id: b.item_id, item_version: b.item_version,
    rejected: [{ code: 'criterion_unlinked', round_id: rounds(s)[0].round_id }], attempt: 1 });
  assert.deepEqual(resultFile(s, key(a)).result, MILESTONE);
  assert.equal(rounds(s)[0].rejected, 1);
  assert.equal(worldState(s).runs[0].delivery_status, 'blocked');
  clearCalls(s);
  world(s, { decide: { 里程碑A: MILESTONE }, fix: { criterion_unlinked: item('【ac-1】里程碑B 完成（实测）') }, reject });
  ageRounds(s, 31);
  hook(s);
  const [judge] = calls(s);
  assert.deepEqual(judge.batch.items.map(e => [e.text, e.rejected]), [[b.text, 'criterion_unlinked']]);
  assert.equal(worldState(s).imports.length, 0, 'B 改了以后 world 还是拒（场景如此），A 跟着这一批不进');
  assert.deepEqual(delivered(s, 'claude').map(l => [l.item_id, l.status, l.code]), [[b.item_id, 'dropped', 'criterion_unlinked']],
    '判过两次还被拒的当 null，不一直重判');
  clearCalls(s);
  ageRounds(s, 31);
  world(s, { decide: { 里程碑A: MILESTONE } });
  hook(s);
  assert.deepEqual(calls(s).map(c => c.kind), ['send', 'report']);
  assert.deepEqual(worldState(s).imports.map(row => key(row.item)), [key(a)]);
  assert.deepEqual(queue(s, 'claude'), []);
});

test('IDEMPOTENCY_CONFLICT：world 已有这个版本的另一份内容；下一轮先读回导入，找到的记进 delivered，其余照常送', t => {
  const s = sandbox(t);
  transcript(s, 'claude', [['user', '里程碑A 已完成'], ['user', '里程碑C 已完成']]);
  hook(s, { event: 'Stop' });
  const [a, c] = queue(s, 'claude').map(e => e.value).sort((x, y) => x.text < y.text ? -1 : 1);
  const elsewhere = { import_id: '0f0f0f0f-1111-4222-8333-444455556666', item: { item_id: a.item_id, item_version: a.item_version,
    ...item('【ac-1】组件当时送的另一份'), locator: a.locator } };
  world(s, { decide: { 里程碑: MILESTONE } }, { imports: [elsewhere] });
  hook(s);
  assert.equal(resultFile(s, key(a)).conflict, rounds(s)[0].round_id);
  assert.equal(resultFile(s, key(c)).conflict, rounds(s)[0].round_id, '报错不说是哪一条，整份骨架都要读回');
  clearCalls(s);
  ageRounds(s, 31);
  hook(s);
  const [send] = calls(s);
  assert.equal(send.kind, 'send');
  assert.deepEqual(send.tool_calls.map(call => call.name), ['world_app_sources_imports']);
  assert.deepEqual(delivered(s, 'claude').map(l => [l.item_id, l.status, l.import_id]), [[a.item_id, 'conflict', elsewhere.import_id]]);
  assert.equal(resultFile(s, key(c)).conflict, undefined, '读完没找到的去掉标记');
  clearCalls(s);
  ageRounds(s, 31);
  hook(s);
  assert.deepEqual(calls(s).map(call => call.kind), ['send', 'report']);
  assert.deepEqual(queue(s, 'claude'), []);
  assert.equal(worldState(s).imports.length, 2);
});

test('判断里对不上这一批的记进 rounds/，漏判的条目留在队列；不合规的判断算被拒一次', t => {
  const s = sandbox(t);
  world(s, { decide: { 里程碑A: MILESTONE, 天气: { classification: 'fact', value: 'x', operation: { action_type: 'world_assign' } } },
    omit: ['PR 合并'], extra_results: [{ key: '99', result: null }, { item_id: 'entry-old-shape', item_version: 'v', result: null }] });
  conversation(s, 'claude');
  hook(s);
  const [round] = rounds(s);
  assert.deepEqual(round.mismatches.filter(m => m.reason === 'not_in_batch').map(m => m.key), ['99', null]);
  const left = queue(s, 'claude').map(e => e.value);
  assert.deepEqual(left.map(e => e.text).sort(), ['PR 合并了，版本号升到 0.2.0', '今天天气不错', '随便聊聊天气'].sort());
  assert.deepEqual(round.mismatches.filter(m => m.reason === 'unanswered').map(m => m.name), left.filter(e => e.text.includes('PR')).map(key));
  for (const e of left.filter(e => e.text.includes('天气'))) {
    assert.deepEqual(resultFile(s, key(e)).rejected.map(r => r.code), ['invalid_increment']);
  }
  assert.equal(worldState(s).runs[0].pending_count, 3, '回执报积压条数');
  assert.equal(worldState(s).runs[0].coverage_status, 'partial');
});

for (const shape of ['legacy', 'content_only', 'noted']) {
  test(`Claude Code 的工具结果换成 ${shape} 形状：照样读到选择、目标和回执，送出并记进 delivered`, t => {
    const s = sandbox(t);
    world(s, { decide: { 里程碑A: MILESTONE }, result_shape: shape });
    conversation(s, 'claude');
    hook(s);
    const [round] = rounds(s);
    assert.equal(round.failure, null, JSON.stringify(round.failure));
    assert.deepEqual(calls(s).map(c => c.kind), ['judge', 'send', 'report']);
    assert.equal(round.report.status, 'reported');
    assert.ok(delivered(s, 'claude').some(row => row.import_id), '送出的那条带着 world 的导入 id');
  });
}

test('模型抄错骨架：照 world 的回执记进 delivered，另记 copy_mismatch', t => {
  const s = sandbox(t);
  world(s, { decide: { 里程碑A: MILESTONE }, copy_error: true });
  conversation(s, 'claude');
  hook(s);
  const imported = delivered(s, 'claude').filter(l => l.status === 'imported');
  assert.equal(imported.length, 2);
  assert.ok(imported.every(l => l.copy_mismatch === true));
  assert.deepEqual(rounds(s)[0].mismatches.map(m => m.reason), ['copy_mismatch']);
});

for (const agent of ['claude', 'codex']) {
  for (const [scenario, expected] of [[{ fail: { judge: 'login' } }, 'login_invalid'], [{ fail: { judge: 'network' } }, 'network'],
    [{ fail: { judge: 'world_down' } }, 'world_unavailable'], [{ fail: { judge: 'garbage' } }, 'other'],
    [{ skip_targets: true }, 'world_unavailable']]) {
    test(`${agent}: 失败归类为 ${expected}（${JSON.stringify(scenario)}），条目留在队列，不落盘、不回执`, t => {
      const s = sandbox(t);
      world(s, scenario, { selection: { selection_id: SELECTION[agent] } });
      conversation(s, agent);
      hook(s, { agent });
      const [round] = rounds(s);
      assert.equal(round.failure.class, expected);
      assert.equal(queue(s, agent).length, 6);
      assert.deepEqual(results(s), [], 'world 连不上时模型交的全是 null 的结果也不收');
      assert.deepEqual(delivered(s, agent), []);
      assert.deepEqual(worldState(s).runs, []);
      assert.equal(existsSync(join(s.home, 'round.lock')), false);
    });
  }
  test(`${agent}: 找不到程序记 program_missing`, t => {
    const s = sandbox(t);
    conversation(s, agent);
    hook(s, { agent, env: { [agent === 'claude' ? 'TKOS_CAPTURE_CLAUDE' : 'TKOS_CAPTURE_CODEX']: join(s.root, 'missing') } });
    assert.equal(rounds(s)[0].failure.class, 'program_missing');
    assert.deepEqual(calls(s), []);
  });
  test(`${agent}: 没装 world 插件记 world_unavailable，不起 CLI`, t => {
    const s = sandbox(t, { skill: null });
    conversation(s, agent);
    hook(s, { agent });
    assert.deepEqual(rounds(s)[0].failure, { class: 'world_unavailable', detail: 'world_plugin_missing' });
    assert.deepEqual(calls(s), []);
  });
}

test('连续失败把间隔加倍，最长 4 小时；下一次成功时回执报积压', t => {
  const s = sandbox(t);
  const decisionFile = join(s.root, 'decision.json');
  conversation(s, 'claude');
  const decide = () => {
    hook(s, { env: { TKOS_CAPTURE_DECISION_FILE: decisionFile } });
    return JSON.parse(readFileSync(decisionFile, 'utf8'));
  };
  world(s, { fail: { judge: 'network' } });
  assert.equal(decide().run, true);
  assert.deepEqual(pickGate(decide()), { due: true, run: false, blocked: 'too_soon', failures: 1 });
  ageRounds(s, 59);
  assert.equal(decide().run, false, '一次失败后隔 60 分钟');
  ageRounds(s, 2);
  assert.equal(decide().run, true);
  assert.equal(rounds(s).length, 2);
  ageRounds(s, 119);
  assert.deepEqual(pickGate(decide()), { due: true, run: false, blocked: 'too_soon', failures: 2 });
  for (let n = 0; n < 4; n += 1) { ageRounds(s, 24 * 60); decide(); }
  assert.equal(rounds(s).length, 6);
  ageRounds(s, 239);
  assert.equal(decide().run, false, '最长 4 小时');
  ageRounds(s, 2);
  world(s, { omit: ['PR'] });
  assert.equal(decide().run, true);
  const last = rounds(s).at(-1);
  assert.equal(last.failure, null);
  assert.deepEqual(pickRun(worldState(s).runs[0]), { request_key: `run-${last.round_id}`, selection_id: SELECTION.claude,
    coverage_status: 'partial', coverage_code: 'coverage_incomplete', pending_count: 1, import_count: 0, delivery_status: 'accepted_with_gaps' });
  assert.deepEqual(worldState(s).runs[0].pending.map(p => p.reason), ['extraction_pending']);
  assert.deepEqual(worldState(s).runs[0].issues, [{ code: 'extraction_pending' }]);
});

const pickGate = ({ due, run, blocked, failures }) => ({ due, run, blocked, failures });

test('同一时间只跑一轮：锁新的就不起，比时限再老一截的锁删掉重来', t => {
  const s = sandbox(t);
  conversation(s, 'claude');
  mkdirSync(join(s.home, 'round.lock'));
  hook(s);
  assert.deepEqual(calls(s), []);
  assert.deepEqual(rounds(s), []);
  const old = new Date(Date.now() - 31 * 60000);
  utimesSync(join(s.home, 'round.lock'), old, old);
  hook(s);
  assert.deepEqual(calls(s).map(c => c.kind), ['judge', 'report']);
  assert.equal(existsSync(join(s.home, 'round.lock')), false);
});

test('一轮跑到一半锁被别的轮接手（判为无主）：这一轮结束时不删别人的锁', t => {
  const s = sandbox(t);
  world(s, { take_lock: 'judge' });
  conversation(s, 'claude');
  hook(s);
  assert.equal(rounds(s).length, 1);
  const owner = JSON.parse(readFileSync(join(s.home, 'round.lock', 'owner'), 'utf8'));
  assert.equal(owner.round_id, 'other-round');
});

test('硬时限到了就结束这一轮：CLI 被停掉，条目留在队列，锁放掉', t => {
  const s = sandbox(t);
  world(s, { fail: { judge: 'hang' } });
  conversation(s, 'claude');
  const elapsed = hook(s, { env: { TKOS_CAPTURE_ROUND_LIMIT: '8' } });
  assert.ok(elapsed < 8000, `用了 ${elapsed} ms`);
  const [round] = rounds(s);
  assert.deepEqual(round.failure, { class: 'other', detail: 'timeout' });
  assert.equal(round.calls[0].timed_out, true);
  assert.equal(queue(s, 'claude').length, 6);
  assert.equal(existsSync(join(s.home, 'round.lock')), false);
});

test('一轮最多 5 批、每批 100 条；剩下的留到下一轮，回执报积压条数、只列最早的 20 条', t => {
  const s = sandbox(t);
  transcript(s, 'claude', Array.from({ length: 530 }, (_, n) => ['user', `第 ${n} 条消息`]));
  hook(s);
  const made = calls(s);
  assert.deepEqual(made.map(c => c.kind), ['judge', 'judge', 'judge', 'judge', 'judge', 'report']);
  assert.deepEqual(made.slice(0, 5).map(c => c.batch.items.length), [100, 100, 100, 100, 100]);
  // 按计划的排序键：入队时刻、上报时刻、item_id（同 round.jq 的 plan）。
  const order = e => [e.first_seen_at, e.reported_at, e.item_id];
  const left = queue(s, 'claude').map(e => e.value).sort((a, b) => {
    const [x, y] = [order(a), order(b)];
    for (let i = 0; i < 3; i += 1) if (x[i] !== y[i]) return x[i] < y[i] ? -1 : 1;
    return 0;
  });
  assert.equal(left.length, 30);
  const [run] = worldState(s).runs;
  assert.equal(run.pending_count, 30);
  // 比的时候带上排序键：对不上时一眼看出是哪一边排错了。
  const byId = new Map(left.map(e => [e.item_id, e]));
  const keys = rows => rows.map(e => ({ item_id: e.item_id, item_version: e.item_version, first_seen_at: byId.get(e.item_id)?.first_seen_at,
    reported_at: byId.get(e.item_id)?.reported_at }));
  assert.ok(run.pending.every(p => p.reason === 'extraction_pending'));
  assert.deepEqual(keys(run.pending), keys(left.slice(0, 20)), '服务端只要求至少一条、条数照实报；逐条照抄 200 条太贵');
  assert.equal(rounds(s)[0].nulls, 500);
});

test('一批原文合计最多 60000 字：条数没到 100 也另起一批', t => {
  const s = sandbox(t);
  transcript(s, 'claude', Array.from({ length: 30 }, (_, n) => ['user', `第 ${n} 条` + '长'.repeat(5000)]));
  hook(s);
  const made = calls(s).filter(c => c.kind === 'judge');
  assert.deepEqual(made.map(c => c.batch.items.length), [11, 11, 8]);
  assert.ok(made.every(c => c.batch.items.reduce((sum, e) => sum + e.text.length, 0) <= 60000));
  assert.equal(queue(s, 'claude').length, 0);
});

test('很长的原文只交头尾给判断，队列里的原文不动', t => {
  const s = sandbox(t);
  const long = `开头${'中'.repeat(20000)}结尾`;
  transcript(s, 'claude', [['user', long]]);
  hook(s, { event: 'Stop' });
  assert.equal(queue(s, 'claude')[0].value.text, long);
  hook(s);
  const [judge] = calls(s);
  const [entry] = judge.batch.items;
  assert.equal(entry.truncated, long.length);
  assert.ok(entry.text.startsWith('开头') && entry.text.endsWith('结尾') && entry.text.includes(`[中间省略 ${long.length - 8000} 字]`));
  assert.ok(entry.text.length < 8100);
});

test('Claude Code 的回执超过 50 KB：模型只看到「已存到文件」，回执照样从 tool_use_result 读出；存下的文件删掉', t => {
  const s = sandbox(t);
  world(s, { decide: { 里程碑A: MILESTONE }, pad: 60000 });
  conversation(s, 'claude');
  hook(s);
  const imported = delivered(s, 'claude').filter(l => l.status === 'imported');
  assert.equal(imported.length, 2);
  assert.deepEqual(imported.map(l => l.import_id).sort(), worldState(s).imports.map(row => row.import_id).sort());
  const projects = join(s.profile, '.claude', 'projects');
  assert.deepEqual(existsSync(projects) ? readdirSync(projects) : [], []);
});

test('projects 下本人自己留了东西的目录不删', t => {
  const s = sandbox(t);
  conversation(s, 'claude');
  const slug = join(s.home, 'work').replace(/[^A-Za-z0-9]/g, '-');
  mkdirSync(join(s.profile, '.claude', 'projects', slug, 'memory'), { recursive: true });
  writeFileSync(join(s.profile, '.claude', 'projects', slug, 'memory', 'note.md'), '本人自己的');
  hook(s);
  assert.deepEqual(calls(s).map(c => c.kind), ['judge', 'report']);
  assert.equal(existsSync(join(s.profile, '.claude', 'projects', slug, 'memory', 'note.md')), true);
});

test('插件里只有钩子、包装与启动程序、它的源码、后台轮提示词和 0.1.7 的旧脚本；里面的 world 地址与 world 插件逐字一致', () => {
  const root = join(hooks, '..');
  assert.deepEqual(readdirSync(root).sort(), ['.claude-plugin', '.codex-plugin', 'README.md', 'bin', 'hooks', 'launcher', 'plugin.json']);
  assert.deepEqual(readdirSync(hooks).sort(), ['capture.jq', 'capture.ps1', 'capture.sh', 'claude.json', 'codex.json',
    'round-prompt.md', 'round.jq', 'setup.jq']);
  const bin = readdirSync(join(root, 'bin')).sort();
  assert.deepEqual(bin.filter(name => !/^capture-(darwin|windows)-(amd64|arm64)(\.exe)?$/.test(name)), ['run.ps1', 'run.sh']);
  const url = WORLD_URL.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  assert.match(readFileSync(join(root, 'launcher', 'round.go'), 'utf8'), new RegExp(`^const worldURL = "${url}"$`, 'm'));
  assert.match(readFileSync(join(hooks, 'capture.sh'), 'utf8'), new RegExp(`^WORLD_URL=${url}$`, 'm'));
  assert.match(readFileSync(join(hooks, 'capture.ps1'), 'utf8'), new RegExp(`^  \\$script:WorldUrl = '${url}'$`, 'm'));
});

