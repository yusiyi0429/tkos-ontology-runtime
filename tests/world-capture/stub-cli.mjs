// 替身 claude / codex：后台轮测试里放在 PATH 上（或经 WORLD_CAPTURE_CLAUDE / WORLD_CAPTURE_CODEX 指定），
// 记下每次被调用时的命令行、环境、工作目录和标准输入，再按场景文件扮演模型和 world，输出与真 CLI 同形的事件流。
// 用法：node stub-cli.mjs <场景目录> <claude|codex> [CLI 的参数...]。不连任何网络。
// claude 带 --input-format stream-json 时（连 world 的那几次调用）按行读标准输入：先答 initialize、mcp_status 两种控制请求，
// world 的状态按场景的 mcp 给；收到用户消息才把它当提示词，照原来的样子出事件流。没收到用户消息、标准输入就关了，什么都不再出、退出码 0（同真 CLI，实测）。
import { randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync, writeSync } from 'node:fs';
import { join } from 'node:path';
import { WORLD_TOOLS, candidatesOf, untouched } from './harness.mjs';

const [, , dir, agent, ...argv] = process.argv;
const PREFIX = 'mcp__plugin_world_world__';
const world = () => JSON.parse(readFileSync(join(dir, 'world.json'), 'utf8'));
const save = state => writeFileSync(join(dir, 'world.json'), JSON.stringify(state, null, 2));
const streaming = agent === 'claude' && argv.includes('--input-format') && argv[argv.indexOf('--input-format') + 1] === 'stream-json';
// 提示词：stream-json 时是收到的用户消息，没收到就一直是 null。
let stdin = streaming ? null : readFileSync(0, 'utf8');

// 这次调用能用的工具：Claude 看 --allowedTools，Codex 看 mcp_servers.world.enabled_tools。都没有就是一个工具都没有（判断）。
function allowed() {
  if (agent === 'claude') {
    if (!argv.includes('--allowedTools')) return [];
    return argv[argv.indexOf('--allowedTools') + 1].split(',').filter(Boolean)
      .map(name => name.startsWith(PREFIX) ? name.slice(PREFIX.length) : `!${name}`);
  }
  const flag = argv.find(arg => arg.startsWith('mcp_servers.world.enabled_tools='));
  return flag ? JSON.parse(flag.slice(flag.indexOf('=') + 1)) : [];
}
const tools = allowed();
// world 连接只在带了 world 插件（claude 的 --plugin-dir）或配了它（codex 的 mcp_servers.world）时才有。
const connected = agent === 'claude' ? argv.includes('--plugin-dir') : argv.some(arg => arg.startsWith('mcp_servers.world.'));
// 真 claude 把 --disallowedTools 里的工具从模型看到的工具里拿掉，init 的 tools 也不再列它们（CLI 说明）；--allowedTools 只管免确认。
const disallowed = agent === 'claude' && argv.includes('--disallowedTools') ? argv[argv.indexOf('--disallowedTools') + 1].split(',') : [];
const visible = connected ? WORLD_TOOLS.map(t => PREFIX + t).filter(name => !disallowed.includes(name)) : [];
let kind = tools.includes('world_app_sources_ingest') ? 'send' : tools.includes('world_app_sources_report_run') ? 'report'
  : tools.includes('world_app_sources_targets') ? 'prepare' : !connected && tools.length === 0 ? 'judge' : 'unknown';

mkdirSync(join(dir, 'calls'), { recursive: true });
// 不带工具、不连 world 的调用出现在这一轮的回执之后，就是每周复核：命令行、提示词和批的形状都和判断一样，替身按场景的 audit 那一份判。
const earlier = readdirSync(join(dir, 'calls')).map(name => JSON.parse(readFileSync(join(dir, 'calls', name), 'utf8')));
if (kind === 'judge' && earlier.some(c => c.kind === 'report' && c.env.WORLD_AUTO_EXTRACT_ROUND === process.env.WORLD_AUTO_EXTRACT_ROUND)) {
  kind = 'audit';
}
const number = earlier.length + 1;
const record = { n: number, agent, kind, argv, cwd: process.cwd(), env: process.env, stdin, tool_calls: [], ...(streaming ? { control: [] } : {}) };
const writeRecord = () => writeFileSync(join(dir, 'calls', `${String(number).padStart(3, '0')}.json`), JSON.stringify(record, null, 2));
writeRecord();

// 真 claude -p 在 projects 下按工作目录留一个只有空 memory/ 的目录（ADR 核查 9），替身照做。
if (agent === 'claude') {
  const config = process.env.CLAUDE_CONFIG_DIR || join(process.env.HOME, '.claude');
  mkdirSync(join(config, 'projects', process.cwd().replace(/[^A-Za-z0-9]/g, '-'), 'memory'), { recursive: true });
}

let blocks = [];
const out = [];
const emit = line => out.push(JSON.stringify(line));
let state = world();
const scenario = state.scenario ?? {};
const failure = (scenario.fail ?? {})[kind] ?? (scenario.fail ?? {})['*'];
// 场景 take_lock：这次调用期间锁被判为无主、由另一轮接手（锁目录换成别人的 owner）。
if ((scenario.take_lock ?? null) === kind) {
  const lock = join(state.capture_home, 'round.lock');
  rmSync(lock, { recursive: true, force: true });
  mkdirSync(lock);
  writeFileSync(join(lock, 'owner'), JSON.stringify({ pid: 1, round_id: 'other-round', started_at: '2026-11-17T00:00:00.000Z' }) + '\n');
}
const usage = { input_tokens: 1000, output_tokens: 50, cache_creation_input_tokens: 10, cache_read_input_tokens: 200 };

function finish(code) {
  process.stdout.write(out.map(line => line + '\n').join(''));
  writeRecord();
  process.exit(code);
}


function run() {
  // 场景 slow：这种调用先等这么多秒再答，用来吃掉一轮的时间。
  const delay = (scenario.slow ?? {})[kind];
  if (delay) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, delay * 1000);
  if (failure === 'garbage') { process.stdout.write('this is not json\n'); process.exit(0); }
  if (agent === 'codex' && failure === 'world_down') {
    process.stderr.write('ERROR codex_core::session: Failed to create session: required MCP servers failed to initialize: world: handshaking with MCP server failed: AuthRequired\n');
    process.exit(1);
  }
  if (agent === 'claude') {
    emit({ type: 'system', subtype: 'init', cwd: process.cwd(), session_id: 'stub', tools: failure === 'world_down' ? [] : visible,
      mcp_servers: connected ? [{ name: 'plugin:world:world', status: answered ?? (failure === 'world_down' ? 'failed' : 'connected'), source: 'plugin' }] : [],
      model: 'stub' });
  } else {
    emit({ type: 'thread.started', thread_id: 'stub' });
    emit({ type: 'turn.started' });
  }
  // busy 是模型服务过载或限流（报错的字是合成的：claude 照 API 的错误体，codex 照它重试用完时的那句）。
  if (failure === 'login' || failure === 'network' || failure === 'busy') {
    const message = { login: 'Invalid API key · Fix external API key', network: 'API Error: Connection refused (ECONNREFUSED)',
      busy: 'API Error: 529 {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}' }[failure];
    if (agent === 'claude') emit({ type: 'result', subtype: 'success', is_error: true, result: message, api_error_status: { login: 401, busy: 529 }[failure] ?? null, usage });
    else {
      const text = { login: 'unexpected status 401 Unauthorized: Incorrect API key provided',
        network: 'stream disconnected before completion: error sending request for url', busy: 'exceeded retry limit, last status: 429 Too Many Requests' }[failure];
      emit({ type: 'error', message: text });
      emit({ type: 'turn.failed', error: { message: text } });
    }
    return finish(1);
  }
  let final = 'done';
  if (failure === 'world_down') {
    // world 连不上时真模型照样会答一句；启动脚本只认事件流里 world 的返回。
  } else if (kind === 'prepare') prepare();
  else if (kind === 'judge' || kind === 'audit') final = judge();
  else if (kind === 'send') send();
  else if (kind === 'report') report();
  if (agent === 'claude') {
    emit({ type: 'assistant', message: { id: `msg_${++request}`, role: 'assistant', content: [{ type: 'text', text: final }] } });
    emit({ type: 'result', subtype: 'success', is_error: false, result: final, usage, permission_denials: [] });
  } else {
    emit({ type: 'item.completed', item: { id: 'item_final', type: 'agent_message', text: final } });
    emit({ type: 'turn.completed', usage: { input_tokens: 1000, cached_input_tokens: 200, output_tokens: 50 } });
  }
  finish(failure === 'exit2' ? 2 : 0);
}

// 一次工具调用：模型发出调用，替身的 world 作答，两边各出一条事件。真 claude 每个内容块一条 assistant 事件，
// 同一次请求里的块 message.id 相同；same 为真时这次调用和上一次在同一次回复里（并行调用）。
let id = 0;
let request = 0;
function tool(name, args, same = false) {
  if (!same) request += 1;
  id += 1;
  let body;
  if (!tools.includes(name)) body = null;
  else body = answer(name, args);
  record.tool_calls.push({ name, args, body });
  // 回执丢了：world 已经收下，CLI 在把工具结果写出来之前就断了。
  if (scenario.lose_receipt && name === 'world_app_sources_ingest' && body && !body.error) {
    if (agent === 'claude') emit({ type: 'assistant', message: { id: `msg_${request}`, role: 'assistant', content: [{ type: 'tool_use', id: `toolu_${id}`, name: PREFIX + name, input: args }] } });
    else emit({ type: 'item.started', item: { id: `item_${id}`, type: 'mcp_tool_call', server: 'world', tool: name, arguments: args, result: null, error: null, status: 'in_progress' } });
    finish(1);
  }
  const text = body === null ? `unsupported call: ${name}` : JSON.stringify(body);
  const isError = body === null || !!body.error;
  if (agent === 'claude') {
    emit({ type: 'assistant', message: { id: `msg_${request}`, role: 'assistant', content: [{ type: 'tool_use', id: `toolu_${id}`, name: PREFIX + name, input: args }] } });
    // 真 claude：返回超过约 50 KB 时模型只看到一句「已存到文件」，完整的返回在 tool_use_result 里，文件存在 projects 下（实测）。
    let shown = [{ type: 'text', text }];
    if (text.length > 50000) {
      const config = process.env.CLAUDE_CONFIG_DIR || join(process.env.HOME, '.claude');
      const saved = join(config, 'projects', process.cwd().replace(/[^A-Za-z0-9]/g, '-'), 'stub-session', 'tool-results');
      mkdirSync(saved, { recursive: true });
      writeFileSync(join(saved, `toolu_${id}.json`), JSON.stringify([{ type: 'text', text }]));
      shown = `<persisted-output>\nOutput too large (${Math.round(text.length / 1024)}KB). Full output saved to: ${join(saved, `toolu_${id}.json`)}\n</persisted-output>`;
    }
    // 真 claude 2.1.317 的 MCP 工具结果：tool_use_result 是对象，content 是完整文字，另带 _meta 与 structuredContent（11/17 本人机器实测）。
    // 场景 result_shape 换成别的形状：legacy 是只有一块文字的内容块数组，content_only 是没有 structuredContent 的对象，
    // noted 是 content 里在正文后面拼了一段服务端提示（正文不再是一个 JSON），只有 structuredContent 可靠。
    const meta = { 'io.modelcontextprotocol/serverInfo': { name: 'world', version: 'stub' } };
    const full = { legacy: [{ type: 'text', text }], content_only: { content: text, _meta: meta },
      noted: { content: `${text}\n\nworld 服务提示：合成的版本说明。`, _meta: meta, structuredContent: body } }[scenario.result_shape]
      ?? { content: text, _meta: meta, structuredContent: body };
    emit({ type: 'user', message: { role: 'user', content: [{ type: 'tool_result', tool_use_id: `toolu_${id}`, is_error: isError, content: shown }] },
      tool_use_result: full });
  } else if (body !== null) {
    const item = { id: `item_${id}`, type: 'mcp_tool_call', server: 'world', tool: name, arguments: args, result: null, error: null, status: 'in_progress' };
    emit({ type: 'item.started', item });
    emit({ type: 'item.completed', item: { ...item, result: { content: [{ type: 'text', text }], structured_content: null }, status: 'completed' } });
  }
  return body;
}

const key = item => `${item.item_id}@${item.item_version}`;
const view = row => ({ import_id: row.import_id, version: 1, status: 'completed', selection_id: state.selection.selection_id,
  selection_version: state.selection.version, source_item_id: row.item.item_id, source_version: row.item.item_version, item: row.item });

function answer(name, args) {
  if (name === 'world_app_sources_read') return { selection: state.selection };
  // 同服务端：recorded 只交 since 以来记下的事实。
  if (name === 'world_app_sources_targets') {
    const targets = state.targets.map(target => ({ ...target,
      recorded: (target.recorded ?? []).filter(fact => !args.since || Date.parse(fact.occurred_at) >= Date.parse(args.since)) }));
    return { selection_id: args.selection_id, selection_version: state.selection.version, since: args.since, targets };
  }
  if (name === 'world_app_sources_imports') {
    const size = args.limit ?? 50;
    const start = args.cursor ? Number(args.cursor) : 0;
    const page = state.imports.slice(start, start + size);
    return { items: page.map(view), next_cursor: start + size < state.imports.length ? String(start + size) : null };
  }
  if (name === 'world_app_sources_ingest') {
    const items = args.increment.items;
    const rejected = items.filter(item => (scenario.reject ?? {})[key(item)] && !state.imports.some(row => key(row.item) === key(item)))
      .map(item => ({ item_id: item.item_id, item_version: item.item_version, code: scenario.reject[key(item)] }));
    if (rejected.length) {
      return { error: { code: 'SOURCE_ITEMS_REJECTED', message: 'Some local capture items do not fit the selected targets.', rejected } };
    }
    const rows = [];
    for (const item of items) {
      const known = state.imports.find(row => key(row.item) === key(item));
      if (known && JSON.stringify(sortKeys(known.item)) !== JSON.stringify(sortKeys(item))) {
        return { error: { code: 'IDEMPOTENCY_CONFLICT', message: 'The same source item version has different increment content.' } };
      }
      rows.push(known ?? { import_id: randomUUID(), item });
    }
    for (const row of rows) if (!state.imports.includes(row)) state.imports.push(row);
    state.ingests = [...(state.ingests ?? []), args];
    save(state);
    return { imports: rows.map(row => ({ ...view(row), ...(scenario.pad ? { padding: 'x'.repeat(scenario.pad) } : {}) })), business_successes: rows.length };
  }
  if (name === 'world_app_sources_report_run') {
    state.runs = [...(state.runs ?? []), args];
    save(state);
    return { run: { request_key: args.request_key } };
  }
  return { error: { code: 'NOT_FOUND', message: name } };
}

const sortKeys = value => Array.isArray(value) ? value.map(sortKeys)
  : value && typeof value === 'object' ? Object.fromEntries(Object.keys(value).sort().map(k => [k, sortKeys(value[k])])) : value;

// 准备：照抄提示词里的两份参数读选择和目标。提示词让两个读工具在同一次回复里调，替身照做。
function prepare() {
  const [read, targets] = blocks;
  const together = stdin.includes('同一次回复');
  if (!scenario.skip_read) tool('world_app_sources_read', read);
  if (!scenario.skip_targets) tool('world_app_sources_targets', targets, together && !scenario.skip_read);
}

// 判断：没有工具，提示词里给了时区、目标、本轮已交出的结论和这一批；按场景里的规则给每条候选（带 key 的）一个结果。
// 每周复核同样判，规则取场景的 audit 那一份；开始时记下本机状态和替身 world，测试核复核什么都没写。
function judge() {
  const [targets, submitted, batch] = blocks.slice(-3);
  Object.assign(record, { batch, targets, submitted, time_zone: stdin.match(/^## 时区\n\n(.*)$/m)?.[1] ?? null,
    rules_present: stdin.includes('## 什么值得记') && stdin.includes('## 按会话提炼') });
  const rules = kind === 'audit' ? scenario.audit ?? {} : scenario;
  if (kind === 'audit') record.untouched = untouched(state.capture_home, state);
  const items = candidatesOf(batch);
  // 场景 crash：这一批里有哪条候选含这几段字之一，这次调用就中途退出（退出码 1，没有答复），扮演跟着内容走的调用失败。
  // 报错里回显那条候选的原文（有的 CLI 出错时把输入的片段打进标准错误）：原文里碰巧有「Overloaded」「quota」这类字样，报错看着就像模型服务不可用。
  const crashed = items.find(item => (rules.crash ?? []).some(text => item.text.includes(text)));
  if (crashed) {
    record.crashed = true;
    process.stderr.write(`Error: request failed while processing input: ${crashed.text}\n`);
    finish(1);
  }
  if ((rules.unreadable ?? []).some(text => items.some(item => item.text.includes(text)))) return '这一批我没法按格式回答。';
  // 判断规则：同一件事已在目标的 recorded 里的交 null。场景里按哪段字判非 null，recorded 里有这段字就当已记过。
  const known = (targets ?? []).flatMap(target => target.recorded ?? []).map(fact => fact.text);
  const results = [];
  for (const item of items) {
    if ((rules.omit ?? []).some(text => item.text.includes(text))) continue;
    const rule = Object.entries(rules.decide ?? {}).find(([text]) => item.text.includes(text) && !known.some(fact => fact.includes(text)));
    let result = rule ? rule[1] : null;
    if (item.rejected && rules.fix?.[item.rejected] !== undefined) result = rules.fix[item.rejected];
    results.push({ key: item.key, result });
  }
  for (const extra of rules.extra_results ?? []) results.push(extra);
  return (rules.chatty ? '好的，结果如下：\n' : '') + JSON.stringify({ results });
}

// 送出：把提示词里的骨架照抄给工具；场景可以让它抄错一个字，或在送出时核对 results/ 里是否已落盘。
function send() {
  const home = state.capture_home;
  const prompt = stdin;
  let index = 0;
  if (prompt.includes('调 `world_app_sources_imports`')) {
    let args = blocks[index++];
    for (let page = 0; page < 10; page += 1) {
      const body = tool('world_app_sources_imports', args);
      if (!body?.next_cursor) break;
      args = { ...args, cursor: body.next_cursor };
    }
  }
  record.persisted = [];
  for (const increment of blocks.slice(index)) {
    for (const item of increment.increment.items) {
      const file = join(home, 'results', `${key(item)}.json`);
      const stored = existsSync(file) ? JSON.parse(readFileSync(file, 'utf8')) : null;
      const { item_id, item_version, locator, ...fields } = item;
      record.persisted.push({ name: key(item), on_disk: !!stored,
        same: !!stored && JSON.stringify(sortKeys(stored.result)) === JSON.stringify(sortKeys(fields)) });
    }
    let args = increment;
    if (scenario.copy_error) {
      args = structuredClone(increment);
      const victim = args.increment.items.find(item => typeof item.value === 'string');
      if (victim) victim.value += '。';
    }
    tool('world_app_sources_ingest', args);
  }
}

function report() {
  const args = structuredClone(blocks.at(-1));
  if (scenario.report_copy_error) args.read_files += 1;
  tool('world_app_sources_report_run', args);
}

// 判断和复核那次的场景 hang（复核取 audit 那一份）：这一批里有哪条候选含这几段字之一，就一直不答，等启动脚本到时限停掉它。
function start() {
  blocks = [...stdin.matchAll(/```json\n([\s\S]*?)\n```/g)].map(match => JSON.parse(match[1]));
  const judging = kind === 'judge' || kind === 'audit';
  const rules = kind === 'audit' ? scenario.audit ?? {} : scenario;
  const hangs = failure === 'hang' || (judging && (rules.hang ?? []).some(text => candidatesOf(blocks.at(-1))
    .some(item => item.text.includes(text))));
  if (hangs) { Object.assign(record, { hung: true, batch: judging ? blocks.at(-1) : undefined }); writeRecord(); setInterval(() => {}, 1000); }
  else run();
}

// stream-json 输入：场景的 mcp 按调用种类给 mcp_status 依次答的 world 状态（最后一个一直重复）；缺省是 connected，
// fail 是 world_down 时是 failed。missing 是列表里没有 world；三个特殊值扮演预检出错：silent 不答 mcp_status，
// error 答一个 subtype 为 error 的回复，exit 在 initialize 时就退出（退出码 1，什么都没写到标准输出）。
let answered = null;
function converse() {
  const statuses = (scenario.mcp ?? {})[kind] ?? [failure === 'world_down' ? 'failed' : 'connected'];
  let asked = 0;
  let buffer = '';
  const reply = (id, response, subtype = 'success') => writeSync(1, JSON.stringify({ type: 'control_response',
    response: subtype === 'success' ? { subtype, request_id: id, response } : { subtype, request_id: id, error: response } }) + '\n');
  const handle = message => {
    if (message.type === 'control_request') {
      record.control.push(message.request.subtype);
      writeRecord();
      if (message.request.subtype === 'initialize') {
        if (statuses[0] === 'exit') { process.stderr.write('stub: exited during initialize\n'); process.exit(1); }
        return reply(message.request_id, { commands: [], models: [], account: {} });
      }
      if (message.request.subtype !== 'mcp_status') return reply(message.request_id, `unknown subtype ${message.request.subtype}`, 'error');
      const status = statuses[Math.min(asked++, statuses.length - 1)];
      if (status === 'silent') return;
      if (status === 'error') return reply(message.request_id, 'stub: mcp_status failed', 'error');
      answered = status;
      return reply(message.request_id, { mcpServers: status === 'missing' ? []
        : [{ name: 'plugin:world:world', status, serverInfo: { name: 'world', version: 'stub' }, scope: 'dynamic' }] });
    }
    if (message.type === 'user' && stdin === null) {
      stdin = message.message.content;
      record.stdin = stdin;
      writeRecord();
      start();
    }
  };
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', chunk => {
    buffer += chunk;
    for (let i = buffer.indexOf('\n'); i >= 0; i = buffer.indexOf('\n')) {
      const line = buffer.slice(0, i);
      buffer = buffer.slice(i + 1);
      if (line.trim()) handle(JSON.parse(line));
    }
  });
  process.stdin.on('end', () => { if (stdin === null) { writeRecord(); process.exit(0); } });
}

if (streaming) converse();
else start();
