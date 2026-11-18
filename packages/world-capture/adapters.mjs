const textBlocks = (value, kinds) => typeof value === 'string' ? [value] : Array.isArray(value)
  ? value.filter(block => block && kinds.includes(block.type) && typeof block.text === 'string').map(block => block.text) : [];
const realRequest = text => text.trim() && !text.trim().startsWith('<')
  && !text.trim().startsWith('# AGENTS.md') && !text.trim().startsWith('[Request interrupted') && !text.trim().startsWith('Caveat:');
// Claude Code writes this summary itself after compacting the context; the person did not say it (ADR-0025 decision 2).
const continuationSummary = text => text.trim().startsWith('This session is being continued from a previous conversation');
// Claude writes a skill's directory line before its body; another skill's body may only mention the name.
const skillDirectory = name => new RegExp(`^Base directory for this skill: .*[\\\\/]${name}\\s*$`, 'm');
// pi stores `/skill:<name> args` as the skill's body, opened by this tag, followed by the args.
const piSkill = name => new RegExp(`^<skill name="${name}"`);
// The plugin skill is world-daily; tkos-world-daily is the name it had before. `\b` would accept `/world-daily-notes`.
const dailyRequest = text => /^[$/](?:tkos-|world:|skill:(?:tkos-)?)?world-daily(?![\w-])/.test(text.trim())
  || /<command-name>\/(?:tkos-|world:)?world-daily<\/command-name>/.test(text)
  || skillDirectory('(?:tkos-)?world-daily').test(text) || piSkill('(?:tkos-)?world-daily').test(text.trim());
// Explicit runs of the pending-extraction skill report on other sessions; they are not new work.
const extractRequest = text => /^[$/](?:world:|skill:)?world-source-extract\b/.test(text.trim())
  || /<command-name>\/(?:world:)?world-source-extract<\/command-name>/.test(text)
  || skillDirectory('world-source-extract').test(text) || piSkill('world-source-extract').test(text.trim());
const selfReport = text => dailyRequest(text) || extractRequest(text);
const dailyWrite = (name, args) => typeof name === 'string' && name.endsWith('world_record_event')
  && (typeof args === 'string' ? args : JSON.stringify(args ?? {})).includes('【日进展');
// Message content as Claude Code and pi store it: a string, or blocks each naming its type, text blocks with string text.
const knownContent = content => typeof content === 'string' || (Array.isArray(content) && content.every(block => block
  && typeof block === 'object' && !Array.isArray(block) && typeof block.type === 'string' && (block.type !== 'text' || typeof block.text === 'string')));

// Reuses the existing collect_sessions.py user/final precedence and daily-run exclusion.
async function codex(rows) {
  let session = null;
  let subagent = false;
  const messages = [];
  for await (const { value: row, line } of rows) {
    const p = row.payload ?? {};
    if (row.type === 'session_meta') {
      session = p.id;
      subagent = p.thread_source === 'subagent' || Boolean(p.source?.subagent);
    }
    const add = (role, text, priority = 0, id = null) => messages.push({ role, text, priority, line,
      id: id ?? row.timestamp ?? `line-${line}`, reported_at: row.timestamp ?? null });
    if (row.type === 'event_msg' && p.type === 'user_message' && typeof p.message === 'string') add('user', p.message, 1);
    if (row.type === 'event_msg' && p.type === 'task_complete' && typeof p.last_agent_message === 'string') {
      add('assistant', p.last_agent_message, 1, p.turn_id);
    }
    if (row.type === 'event_msg' && p.type === 'item_completed' && p.item) {
      if (p.item.type === 'UserMessage') for (const text of textBlocks(p.item.content, ['text'])) add('user', text, 2, p.item.id);
      if (p.item.type === 'AgentMessage' && p.item.phase === 'final_answer') {
        for (const text of textBlocks(p.item.content, ['text', 'Text'])) add('assistant', text, 2, p.item.id);
      }
      if (p.item.type === 'McpToolCall' && dailyWrite(p.item.tool, p.item.arguments)) add('daily', '');
    }
    if (row.type === 'response_item' && p.type === 'message') {
      if (p.role === 'user') for (const text of textBlocks(p.content, ['input_text'])) add('user', text);
      if (p.role === 'assistant' && (p.phase === 'final_answer' || p.channel === 'final')) for (const text of textBlocks(p.content, ['output_text'])) add('assistant', text);
    }
    if (row.type === 'response_item' && ['function_call', 'custom_tool_call'].includes(p.type)
      && dailyWrite(p.name, p.arguments ?? p.input)) add('daily', '');
  }
  const records = [];
  const userPriority = messages.reduce((n, m) => m.role === 'user' ? Math.max(n, m.priority) : n, -1);
  const assistantPriority = messages.reduce((n, m) => m.role === 'assistant' ? Math.max(n, m.priority) : n, -1);
  let daily = false;
  for (const m of messages) {
    if (m.role === 'daily' || (m.role === 'user' && m.priority === userPriority && selfReport(m.text))) daily = true;
    else if (m.role === 'user' && m.priority === userPriority && realRequest(m.text)) {
      daily = false;
      records.push({ ...m, id: `${session}/user/${m.id}` });
    } else if (m.role === 'assistant' && m.priority === assistantPriority && !daily && m.text.trim()) {
      records.push({ ...m, id: `${session}/assistant/${m.id}` });
    }
  }
  return { recognized: typeof session === 'string', records: subagent ? [] : records, issues: [] };
}

async function claude(rows) {
  const records = [];
  const issues = [];
  let recognized = false;
  let pending = null;
  let daily = false;
  for await (const { value: row, line } of rows) {
    if (typeof row.sessionId === 'string' && ['user', 'assistant'].includes(row.type)) recognized = true;
    if (row.isSidechain || !['user', 'assistant'].includes(row.type)) continue;
    const content = row.message?.content;
    if (!knownContent(content)) {
      issues.push({ code: 'parse_failed', line });
      continue;
    }
    const texts = textBlocks(content, ['text']).filter(text => text.trim());
    const make = (role, text) => ({ role, text, line, reported_at: row.timestamp ?? null,
      id: `${row.sessionId}/${role}/${row.message?.id ?? row.uuid ?? row.timestamp ?? line}` });
    const entersDaily = texts.some(selfReport) || (Array.isArray(content) && content.some(block =>
      block?.type === 'tool_use' && dailyWrite(block.name, block.input)));
    if (entersDaily) {
      if (pending && !daily) records.push(pending);
      pending = null;
      daily = true;
    } else if (row.type === 'assistant' && texts.length && !daily) pending = make('assistant', texts.at(-1));
    else if (row.type === 'user' && !row.isMeta) {
      const requests = texts.filter(text => realRequest(text) && !continuationSummary(text));
      if (requests.length) {
        if (pending) records.push(pending);
        pending = null;
        daily = false;
        records.push(make('user', requests.join('\n')));
      }
    }
  }
  if (pending) records.push(pending);
  return { recognized, records, issues };
}

// A pi session is a tree: every entry names the one it follows (parentId), so a branch left and taken up again later in
// the file still answers the request it grew from. A turn starts at a request or a self-report; the turn's answer is the
// last text an assistant wrote below it, in file order. /fork and /clone copy the path to the chosen entry, and
// `pi --fork` the whole file, under a new header, keeping each entry's id and time; ids come from those two and never from the session, so a copy is the entry already
// taken up, while another session's 8-character id that happens to match stays a different entry.
async function pi(rows) {
  const requests = [];
  const issues = [];
  const root = { selfReport: false };
  const turnOf = new Map();
  const answers = new Map();
  let header = null;
  let recognized = false;
  for await (const { value: row, line } of rows) {
    header ??= row.type === 'session' && typeof row.id === 'string';
    if (!header || row.type === 'session' || typeof row.id !== 'string') continue;
    const turn = turnOf.get(row.parentId) ?? root;
    turnOf.set(row.id, turn);
    const message = row.type === 'message' ? row.message : null;
    if (!['user', 'assistant'].includes(message?.role)) continue;
    recognized = true;
    if (!knownContent(message.content)) {
      issues.push({ code: 'parse_failed', line });
      continue;
    }
    const texts = textBlocks(message.content, ['text']).filter(text => text.trim());
    const make = (role, text) => ({ role, text, line, reported_at: row.timestamp ?? null, id: `${row.id}@${row.timestamp ?? ''}/${role}` });
    if (texts.some(selfReport) || (Array.isArray(message.content) && message.content.some(block =>
      block.type === 'toolCall' && dailyWrite(block.name, block.arguments)))) turnOf.set(row.id, { selfReport: true });
    else if (message.role === 'user') {
      const asked = texts.filter(realRequest);
      if (asked.length) {
        turnOf.set(row.id, { selfReport: false });
        requests.push(make('user', asked.join('\n')));
      }
    } else if (texts.length && !turn.selfReport) answers.set(turn, make('assistant', texts.at(-1)));
  }
  return { recognized, records: [...requests, ...answers.values()].sort((a, b) => a.line - b.line), issues };
}

async function grokUpdates(rows) {
  const records = [];
  const seen = new Set();
  let recognized = false;
  let turn = 0;
  let state = {};
  for await (const { value: row, line } of rows) {
    const p = row.params;
    const update = p?.update;
    if (typeof p?.sessionId !== 'string' || typeof update?.sessionUpdate !== 'string') continue;
    recognized = true;
    const eventId = p._meta?.eventId;
    if (typeof eventId === 'string') {
      if (seen.has(eventId)) continue;
      seen.add(eventId);
    }
    const kind = update.sessionUpdate;
    const role = kind === 'user_message_chunk' ? 'user' : kind === 'agent_message_chunk' ? 'assistant' : null;
    if (role && update.content?.type === 'text' && typeof update.content.text === 'string') {
      state.session = p.sessionId;
      state.prompt ??= p._meta?.promptId;
      const entry = state[role] ?? { text: '', line };
      entry.text += update.content.text;
      const time = p._meta?.agentTimestampMs ?? row.timestamp;
      entry.reported_at = Number.isSafeInteger(time) && time >= 0 && time <= 8640000000000000 ? new Date(time).toISOString() : null;
      state[role] = entry;
    }
    if (kind === 'turn_completed') {
      turn += 1;
      if (!selfReport(state.user?.text ?? '')) for (const role of ['user', 'assistant']) if (state[role]?.text.trim()) {
        records.push({ ...state[role], role, id: `${state.session}/${state.prompt ?? `turn-${turn}`}/${role}` });
      }
      state = {};
    }
  }
  return { recognized, records, issues: state.user || state.assistant ? [{ code: 'incomplete_turn' }] : [] };
}

async function grokHistory(rows) {
  const records = [];
  let recognized = false;
  let skipping = false;
  for await (const { value: row, line } of rows) {
    if (!['user', 'assistant'].includes(row.type)) continue;
    recognized = true;
    const text = textBlocks(row.content, ['text']).join('\n');
    if (row.type === 'user' && (realRequest(text) || selfReport(text))) skipping = selfReport(text);
    if (!skipping && text.trim() && (row.type !== 'user' || realRequest(text))) records.push({ role: row.type, text, line,
      id: `history/${row.id ?? line}`, reported_at: null });
  }
  return { recognized, records, issues: [] };
}

export class AdapterRegistry {
  #formats = new Map();

  register({ format, suffixes, parse }) {
    if (typeof format !== 'string' || !Array.isArray(suffixes) || !suffixes.length
      || suffixes.some(s => typeof s !== 'string' || !/^[A-Za-z0-9_.-]*\.[A-Za-z0-9]+$/.test(s)) || typeof parse !== 'function'
      || this.#formats.has(format)) throw new TypeError('Invalid or duplicate source format registration.');
    this.#formats.set(format, { format, suffixes, parse });
    return this;
  }

  get(format) { return this.#formats.get(format); }
  capabilities() { return [...this.#formats.values()].map(({ format, suffixes }) => ({ format, suffixes: [...suffixes] })); }
}

export function defaultRegistry() {
  return new AdapterRegistry()
    // Codex compresses idle sessions to .jsonl.zst, in place or after archiving them; the rows inside are the same.
    .register({ format: 'codex-rollout-jsonl/1', suffixes: ['.jsonl', '.jsonl.zst'], parse: codex })
    .register({ format: 'claude-session-jsonl/1', suffixes: ['.jsonl'], parse: claude })
    .register({ format: 'pi-session-jsonl/1', suffixes: ['.jsonl'], parse: pi })
    .register({ format: 'grok-updates-jsonl/1', suffixes: ['updates.jsonl'], parse: grokUpdates })
    .register({ format: 'grok-history-jsonl/1', suffixes: ['chat_history.jsonl'], parse: grokHistory });
}
