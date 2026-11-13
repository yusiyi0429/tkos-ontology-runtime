import { randomUUID } from 'node:crypto';
import { readdir, readFile, stat, unlink, writeFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { basename, dirname, isAbsolute, join } from 'node:path';
import { LEASE_MS, leased, prepareSourceLocation, selectedSource } from '@tkos/world-capture';
import { watchSource } from '@tkos/world-capture/orchestration';
import { renameOver, runStoredSource } from '@tkos/world-capture/checkpoint';
import { privateDirectory } from './private-directory.mjs';
import { AgentExtraction, channelFiles, openChannel } from './extraction.mjs';
import { AutoRounds } from './auto-rounds.mjs';
import { criteriaOf, fieldKeys, recordedOf, recordedSince, withinRecordedBudget } from './targets.mjs';

// The kinds of session the window offers: the name on screen, and the name inside this device's window source id.
// Grok is offered only as updates.jsonl: its history export (chat_history.jsonl) has no time on each entry.
export const formats = new Map([
  ['codex-rollout-jsonl/1', { label: 'Codex', name: 'codex', auto: true }],
  ['claude-session-jsonl/1', { label: 'Claude Code', name: 'claude', auto: true }],
  ['pi-session-jsonl/1', { label: 'pi', name: 'pi', auto: true }],
  ['grok-updates-jsonl/1', { label: 'Grok', name: 'grok-updates' }],
]);
// pi reads a leading ~ in its folder variables as the home folder.
const tilde = (path, home) => path === '~' ? home : /^~[\\/]/.test(path) ? join(home, path.slice(2)) : path;
// Where Codex, Claude Code and pi keep their sessions unless the person moved them. Codex also moves sessions it has
// finished with into archived_sessions beside sessions, and compresses idle ones to .jsonl.zst in both, so `also` names
// the folder read together with the first when the person keeps this default; a folder they pick themselves is read
// alone. Before the person confirms, the window only checks that each folder exists; it never lists or reads it.
export function defaultLocations({ home = homedir(), env = process.env } = {}) {
  const codex = env.CODEX_HOME || join(home, '.codex');
  const pi = env.PI_CODING_AGENT_SESSION_DIR ? tilde(env.PI_CODING_AGENT_SESSION_DIR, home)
    : join(env.PI_CODING_AGENT_DIR ? tilde(env.PI_CODING_AGENT_DIR, home) : join(home, '.pi', 'agent'), 'sessions');
  return [
    { format: 'codex-rollout-jsonl/1', path: join(codex, 'sessions'), also: [join(codex, 'archived_sessions')] },
    { format: 'claude-session-jsonl/1', path: join(env.CLAUDE_CONFIG_DIR || join(home, '.claude'), 'projects') },
    { format: 'pi-session-jsonl/1', path: pi },
  ];
}

// How long new pending entries may go without a hook call before background extraction counts as not running, and how
// much earlier than an entry's first observation the hook's call may have come (it asks as the turn ends).
const HOOK_SILENCE = 10 * 60 * 1000;
const HOOK_SLACK = 5 * 60 * 1000;
const label = format => formats.get(format)?.label ?? format;
const sourceId = (format, device_id) => formats.has(format) && `local-capture-${formats.get(format).name}-${device_id}`;

// What the confirmation says is read, beyond the kind of session: for Codex the folders (the default pair, or the one
// the person picked) and that compressed session files count. Folder names only, never the person's own paths. The
// window shows the same clause beside the button (`scope` in the view), so what the button says is what is stored.
export function readScope(format, defaults) {
  if (format !== 'codex-rollout-jsonl/1') return '';
  const names = defaults ? [defaults.path, ...(defaults.also ?? [])].map(path => basename(path)) : [];
  const where = names.length ? `Codex 数据目录（$CODEX_HOME，默认 ~/.codex）下的 ${names.join(' 和 ')} ${names.length > 1 ? '两个文件夹' : '文件夹'}`
    : '你选的那个文件夹';
  return `（${where}，包括压缩过的 .jsonl.zst 会话文件）`;
}

// The folders offered beside the first that a confirmation names in its own words. What was confirmed decides what is
// read: a confirmation that never named archived_sessions (every one made before the archive was read, and one for a
// folder the person picked) does not cover it, however the folder is stored now. The words are the person's recorded
// consent as world returns them; a selection without any covers nothing beyond the first folder.
function namedAlso(selection, defaults) {
  const text = selection?.confirmation?.text;
  return typeof text === 'string' ? (defaults?.also ?? []).filter(path => text.includes(basename(path))) : [];
}

// The only choices this component reads under: confirmed by the person in this window, on this device, for this kind
// of session. A choice confirmed in an Agent covers what that Agent said it would read (for example one Codex session),
// which a folder picked here can exceed, and the choice records no format or folder to compare against. Which Codex
// folders a window confirmation covers is read from its recorded words (namedAlso).
export function ownSelection(selection, { device_id, format }) {
  const id = sourceId(format, device_id);
  return !!id && selection?.status === 'active' && selection.confirmation?.mode === 'component_window'
    && selection.choice?.source?.source_id === id && selection.choice.source.locator === `local-capture:${id}`;
}

const workdaysValid = value => Array.isArray(value) && value.length > 0 && value.length <= 7
  && new Set(value).size === value.length && value.every(day => Number.isInteger(day) && day >= 1 && day <= 7);
const days = workdays => [...workdays].sort((a, b) => a - b);
const isDate = value => typeof value === 'string' && /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(value) && !Number.isNaN(Date.parse(`${value}T00:00:00Z`));

const grokHistoryOnly = '只找到 chat_history.jsonl：这个文件没有逐条时间，不能采集。请选 Grok 会话里有 updates.jsonl 的位置。';
const grokMissing = '这里没有找到 Grok 的会话记录 updates.jsonl，请换一个位置。';

// 「其他位置…」 for Grok: the person picks updates.jsonl, a file beside it, or a folder of sessions. Before they confirm
// only names are looked at, never contents; a folder is searched by name until its first updates.jsonl, within a bound
// so a very broad folder answers instead of hanging.
export async function grokLocation(picked) {
  if ((await stat(picked)).isFile()) {
    if (basename(picked).endsWith('updates.jsonl')) return { path: picked };
    const beside = join(dirname(picked), 'updates.jsonl');
    if (await stat(beside).then(info => info.isFile(), () => false)) return { path: beside };
    return { problem: basename(picked) === 'chat_history.jsonl' ? grokHistoryOnly : grokMissing };
  }
  let history = false;
  const folders = [picked];
  for (let seen = 0; folders.length && seen < 20000;) {
    for (const entry of await readdir(folders.pop(), { withFileTypes: true }).catch(() => [])) {
      seen += 1;
      if (entry.isDirectory()) folders.push(join(entry.parentPath, entry.name));
      else if (entry.isFile() && entry.name.endsWith('updates.jsonl')) return { path: picked };
      else if (entry.name === 'chat_history.jsonl') history = true;
    }
  }
  return { problem: history ? grokHistoryOnly : grokMissing };
}

// The local calendar date of an instant in the person's time zone.
export function zonedDate(instant, timeZone) {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-CA', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' })
    .formatToParts(new Date(instant)).map(part => [part.type, part.value]));
  return `${parts.year}-${parts.month}-${parts.day}`;
}

// Midnight of a local calendar date in the person's time zone, as UTC; the second pass settles a DST change that day.
export function zonedMidnight(day, timeZone) {
  const offset = at => {
    const parts = Object.fromEntries(new Intl.DateTimeFormat('en-US', { timeZone, hourCycle: 'h23', year: 'numeric', month: '2-digit',
      day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' }).formatToParts(new Date(at)).map(part => [part.type, part.value]));
    return Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second) - at;
  };
  const wall = Date.parse(`${day}T00:00:00Z`);
  return new Date(wall - offset(wall - offset(wall))).toISOString();
}

export const messages = {
  not_connected: '请先连接本人 world 账号。连接前不读取来源内容。',
  source_required: '选择本机目录或单个会话文件，再关联已在 world 确认的来源与历史范围。',
  login_required: '本人登录已失效，采集已暂停。请重新连接 world。',
  permission_denied: '来源授权或本人权限已变化，采集已暂停。',
  connection_unavailable: '暂时无法核对 world 授权，采集已暂停。连接恢复后可重试。',
  source_location_changed: '所选目录的位置已变化，请重新选择来源。',
  stopped: '采集已停止。再次启用时会先核对当前授权与原进度。',
  confirmation_unsupported: '当前 world 版本还不能在窗口里确认来源，原设置没有改动。请联系管理员把 world 升级后再试。',
  reconfirm_required: '采集已暂停：之前用的是在 Agent 里确认的设置，它不覆盖这里要读的内容。请在第 3 步重新确认从哪天起、记到哪些任务。',
  setup_refused: 'world 没有接受这项来源选择，原设置未改。请重新选择任务或开始日期后再试。',
  source_unsupported: '采集已停止：之前选的 Grok 历史导出（chat_history.jsonl）没有逐条时间，不能采集。请重新选择从哪里采集。',
  ready: '可启动；提炼由在线 Agent 完成，Agent 关闭时显示待提炼。',
  awaiting_extraction: '有变化等待原来源 Agent 在线提炼。Agent 关闭期间保留覆盖缺口，原文仍留在本机来源。',
  running: '正在处理获准变化。业务处理结果以 world 中的回执为准。',
  accepted: '本次覆盖已读回。待确认或业务结果仍可在 world 中核对。',
  gap: '本次覆盖存在缺口。已保留原进度，可在连接恢复后重试。',
};

export class CaptureHost {
  static async open(options) {
    const host = new CaptureHost(options);
    await privateDirectory(host.directory);
    // A crashed process cannot close its channel; never leave its port and key for an Agent to follow.
    for (const name of channelFiles) {
      try { await unlink(join(host.directory, name)); } catch (error) { if (error.code !== 'ENOENT') throw error; }
    }
    try {
      const saved = JSON.parse(await readFile(join(host.directory, 'settings.json'), 'utf8'));
      if (saved.format !== 'world-capture-host/1' || !/^[0-9a-f-]{36}$/.test(saved.device_id)
        || Object.keys(saved).some(key => !['format', 'device_id', 'location', 'source_format', 'selection_id',
          'capture_enabled', 'open_at_login', 'workdays', 'auto_extract'].includes(key))
        || ['capture_enabled', 'open_at_login', 'auto_extract'].some(key => Object.hasOwn(saved, key) && typeof saved[key] !== 'boolean')
        || (Object.hasOwn(saved, 'workdays') && !workdaysValid(saved.workdays))) {
        throw new Error('Invalid component settings; preserve the original file for recovery.');
      }
      host.settings = saved;
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
      await host.save();
    }
    host.rounds = await AutoRounds.open(host.directory);
    return host;
  }

  // `timing` shortens the lease and the watcher's waits for tests; the defaults are the library's.
  constructor({ directory, version, connection = null, onChange = () => {}, locations = defaultLocations(), timing = {} }) {
    this.directory = directory;
    this.locations = locations;
    this.found = {};
    this.foundAlso = {};
    this.version = version;
    this.connection = connection;
    this.onChange = onChange;
    this.settings = { format: 'world-capture-host/1', device_id: randomUUID(), location: null,
      source_format: formats.keys().next().value, selection_id: null, capture_enabled: false, open_at_login: true };
    this.status = 'not_connected';
    this.person = null;
    this.source = null;
    this.enabled = false;
    this.busy = null;
    this.draining = false;
    this.coverage = null;
    this.extraction = null;
    this.channel = null;
    // Why setup is needed again, kept until the person confirms in the window.
    this.notice = null;
    this.lease = null;
    this.timing = timing;
    // What every read, extraction and send of a round asks. A positive answer from world is kept for LEASE_MS, so a round
    // costs the same few requests whatever its size and a revocation is seen within that time; stopping capture here is
    // checked every time and never waits for the lease. The declared age lets the library use this as it is.
    this.authorize = Object.assign(async context => this.enabled && !!this.lease && await this.lease(context),
      { max_age_ms: timing.lease_ms ?? LEASE_MS });
  }

  // Saves can overlap (each weekday ticked asks for a suggestion, and each saves): they are written one at a time, each
  // with the settings as they are when its turn comes, so the last change is the one on disk and none fails another (#390).
  save() {
    const write = async () => {
      const file = join(this.directory, 'settings.json');
      const temporary = `${file}.${randomUUID()}.tmp`;
      try {
        await writeFile(temporary, JSON.stringify(this.settings), { flag: 'wx', mode: 0o600 });
        await renameOver(temporary, file);
      } finally {
        try { await unlink(temporary); } catch (error) { if (error.code !== 'ENOENT') throw error; }
      }
    };
    this.saving = (this.saving ?? Promise.resolve()).catch(() => {}).then(write);
    return this.saving;
  }

  view() {
    // While paused (login, authorization, connection) the window still names the saved source and person it last read.
    const known = this.known?.selection_id === this.settings.selection_id ? this.known : null;
    const choice = this.selection?.choice ?? known?.choice;
    return { version: this.version, device_id: this.settings.device_id, location: this.settings.location?.root ?? null,
      location_default: !!this.settings.location
        && this.settings.location.root === this.locations.find(item => item.format === this.settings.source_format)?.path,
      source_format: this.settings.source_format, source_label: label(this.settings.source_format), selection_id: this.settings.selection_id,
      source_id: choice?.source.source_id ?? null,
      person: this.person ?? known?.person ?? null,
      history: choice?.history ?? null, targets: choice ? choice.target_task_ids.length + (choice.target_mission_ids?.length ?? 0) : 0,
      locations: this.locations.map(item => ({ format: item.format, label: label(item.format), found: this.found[item.format] === true,
        scope: readScope(item.format, item),
        ...(item.also?.length ? { folders: [item.path, ...item.also].map(path => ({ name: basename(path),
          found: path === item.path ? this.found[item.format] === true : this.foundAlso[path] === true })) } : {}) })),
      picked_scope: Object.fromEntries([...formats.keys()].map(format => [format, readScope(format, null)])),
      also_locations: this.source?.extra_roots?.map(item => item.root) ?? [],
      archive_hint: this.archiveHint(),
      workdays: this.settings.workdays ?? null,
      auto_extract: this.settings.auto_extract !== false, auto: this.rounds?.view() ?? null,
      auto_supported: formats.get(this.settings.source_format)?.auto === true && process.platform === 'darwin',
      auto_silent: this.autoSilent(),
      enabled: this.enabled, capture_enabled: this.settings.capture_enabled === true,
      open_at_login: this.settings.open_at_login !== false, busy: this.busy !== null, status: this.status, message: messages[this.status] ?? messages.gap,
      observed_at: this.coverage?.last_complete_check_at ?? null, coverage_current: false, gap: this.status === 'gap' ? this.gap ?? null : null,
      can_start: !!(this.source && this.person?.access_level === 'full'),
      extraction: this.extraction?.view() ?? null };
  }

  changed(status) { this.status = status; this.onChange(this.view()); }

  // Only whether each default folder exists; its contents are not listed or read.
  async locate() {
    const exists = path => stat(path).then(info => info.isDirectory(), () => false);
    for (const item of this.locations) {
      this.found[item.format] = await exists(item.path);
      for (const path of item.also ?? []) this.foundAlso[path] = await exists(path);
    }
  }

  // The default entry for the kind of session being read.
  defaults() { return this.locations.find(location => location.format === this.settings.source_format); }

  // The folders read together with the confirmed one, as locations. Two things must both hold: the location is the
  // default one, and this selection's own confirmation named the folder. A folder the person picked, even one at the
  // default path, was confirmed under words that name only that folder. One that does not exist yet is left out; it is
  // picked up the next time the component starts or retries.
  async alsoRead(selection) {
    const item = this.defaults();
    if (this.settings.location?.root !== item?.path) return [];
    const found = await Promise.all(namedAlso(selection, item).map(path => prepareSourceLocation(path).catch(() => null)));
    return found.filter(Boolean);
  }

  // A confirmation made before the archive was read keeps reading only the first folder and pauses nothing; the window
  // says which folder is not read and how to change that. Only when that folder is there to be read.
  archiveHint() {
    const item = this.defaults();
    const known = this.known?.selection_id === this.settings.selection_id ? this.known : null;
    if (!item?.also?.length || !known || this.settings.location?.root !== item.path) return null;
    const left = item.also.filter(path => !known.also.includes(path) && this.foundAlso[path] === true).map(path => basename(path));
    return left.length ? { reads: basename(item.path), not_read: left } : null;
  }

  async refresh() {
    await this.locate();
    if (!formats.has(this.settings.source_format)) {
      await this.release('source_unsupported', { source_format: formats.keys().next().value, location: null });
    }
    if (!this.connection) { this.changed('not_connected'); return this.view(); }
    try {
      this.person = await this.connection.identity();
      this.source = null;
      this.selection = null;
      this.coverage = null;
      this.extraction = null;
      if (this.settings.selection_id && this.settings.location) {
        const selection = await this.connection.selection(this.settings.selection_id);
        if (selection.status === 'revoked') await AgentExtraction.discard(this.directory, this.settings.selection_id);
        if (selection.status !== 'active') throw new Error('permission_denied');
        if (!ownSelection(selection, { device_id: this.settings.device_id, format: this.settings.source_format })) {
          await this.release('reconfirm_required');
        } else {
          const also = await this.alsoRead(selection);
          const source = selectedSource({ selection, location: { ...this.settings.location, ...(also.length ? { extra_roots: also } : {}) },
            device_id: this.settings.device_id, format: this.settings.source_format });
          if (!await this.connection.authorize(source)) throw new Error('permission_denied');
          this.source = source;
          this.selection = selection;
          this.known = { selection_id: selection.selection_id, choice: selection.choice, person: this.person,
            also: namedAlso(selection, this.defaults()) };
          this.coverage = await this.connection.runs(source.selection_id);
          if (!this.connection.resolve) this.extraction = await AgentExtraction.open(this.directory, source);
        }
      }
      this.changed(this.source ? 'ready' : this.notice ?? 'source_required');
    } catch (error) {
      await this.stop();
      this.source = null;
      this.selection = null;
      this.coverage = null;
      this.extraction = null;
      this.person = null;
      this.changed(messages[error.message] ? error.message : 'connection_unavailable');
    }
    return this.view();
  }

  // Settings this component will not read under: stop, drop what was read under them on this device (pending
  // extraction and checkpoint), keep the folder and format unless the format is no longer offered, and wait for the
  // person to confirm again in the window. The choice itself stays in world, where it still covers what it was
  // confirmed for.
  async release(notice, settings = {}) {
    await this.stop();
    await this.forget(this.settings.selection_id);
    this.settings = { ...this.settings, ...settings, selection_id: null, capture_enabled: false };
    await this.save();
    this.notice = notice;
  }

  async forget(selectionId) {
    await AgentExtraction.discard(this.directory, selectionId);
    if (!selectionId) return;
    try { await unlink(join(this.directory, `source-${selectionId}.json`)); }
    catch (error) { if (error.code !== 'ENOENT') throw error; }
  }

  async chooseLocation(root, format) {
    if (!formats.has(format)) throw new TypeError('Select a supported local format.');
    await this.stop();
    const location = await prepareSourceLocation(root);
    await AgentExtraction.discard(this.directory, this.settings.selection_id);
    this.settings = { ...this.settings, location, source_format: format, selection_id: null, capture_enabled: false };
    this.notice = null;
    await this.save();
    return this.refresh();
  }

  // What the window lists in its third step: the person's open Tasks and Missions and the company it goes to.
  async setupOptions() {
    if (!this.connection || !this.person) return { targets: [], company: null };
    return { targets: await this.connection.targets(this.person.principal_id), company: this.person.company };
  }

  sourceChoice(format, { task_ids = [], mission_ids = [], history = null } = {}) {
    const source_id = sourceId(format, this.settings.device_id);
    const evidence = kind => ({ kind: 'own_material', reference: `world-capture:window/${this.settings.device_id}/${kind}` });
    return { source: { adapter: 'work-increment/0.1', source_id, locator: `local-capture:${source_id}` },
      version_scope: 'authorized_increments', target_task_ids: task_ids, ...(mission_ids.length ? { target_mission_ids: mission_ids } : {}),
      audience: 'current_scope_members', read_evidence: evidence('read'), transfer_evidence: evidence('transfer'),
      ...(history ? { history } : {}) };
  }

  // The seven-workday suggestion is world's, computed from the weekdays the person ticked in their own time zone; it
  // is only a suggestion and the person may pick another date.
  async suggest({ format, workdays, time_zone }) {
    if (!formats.has(format) || !workdaysValid(workdays)) throw new TypeError('Tick the weekdays you actually work.');
    await this.remember({ workdays: days(workdays) });
    const calendar = { kind: 'weekly', reference: `world-capture:calendar/weekly/${days(workdays).join('')}`, time_zone, working_weekdays: days(workdays) };
    const prepared = await this.connection.prepare({ choice: this.sourceChoice(format), calendar });
    const suggestion = prepared.history_suggestion;
    return suggestion?.status === 'suggested' ? { start_date: zonedDate(suggestion.history.start_at, time_zone), working_dates: suggestion.working_dates }
      : { start_date: null, working_dates: [] };
  }

  // 「确认并开始采集」: the person's explicit consent to this one source choice, given in the window. The component
  // prepares and submits it with its own connection, recorded as a window confirmation, then enables capture.
  async setup({ format, root, task_ids = [], mission_ids = [], start_date, time_zone, workdays }) {
    if (!formats.has(format)) throw new TypeError('Select a supported local format.');
    if (!task_ids.length && !mission_ids.length) throw new TypeError('Choose at least one Task or Mission to record progress on.');
    if (!isDate(start_date) || !workdaysValid(workdays)) throw new TypeError('Choose your workdays and a start date.');
    const defaults = this.locations.find(item => item.format === format);
    // A folder the person picked is read alone, whatever its path; only no choice at all means the default folders.
    const picked = root !== null && root !== undefined;
    const path = picked ? root : defaults?.path;
    if (typeof path !== 'string' || !isAbsolute(path)) throw new TypeError('Select an absolute local source location.');
    const location = await prepareSourceLocation(path);
    const history = { start_at: zonedMidnight(start_date, time_zone), end_at: null,
      calendar_reference: `world-capture:calendar/weekly/${days(workdays).join('')}`, time_zone };
    const prepared = await this.connection.prepare({ choice: this.sourceChoice(format, { task_ids, mission_ids, history }) });
    if (prepared.status !== 'source_choice_requires_confirmation' || !prepared.request) { this.changed('setup_refused'); return this.view(); }
    const request = prepared.request;
    const text = `在 World Capture 窗口点了「确认并开始采集」：读取本机 ${label(format)} 会话${readScope(format, picked ? null : defaults)}，从 ${start_date} 起把必要进展送到`
      + ` ${this.person?.company ?? '当前公司'}（公司成员可见），记到所选 ${task_ids.length + mission_ids.length} 个任务。`;
    let selection;
    try {
      selection = await this.connection.choose({ request, confirmation: { mode: 'component_window', decision: 'confirm',
        approved_digest: request.digest, text, confirmed_at: new Date().toISOString() } });
    } catch (error) {
      if (error.message !== 'request_refused') throw error;
      this.changed('confirmation_unsupported');
      return this.view();
    }
    await this.stop();
    // The window's earlier choice on this device (the only kind it reads under) is no longer used once replaced.
    const previous = this.selection;
    if (previous && previous.selection_id !== selection.selection_id) {
      await this.connection.revoke(previous.selection_id, previous.version).catch(() => {});
    }
    await AgentExtraction.handOver(this.directory, this.settings.selection_id, selection.selection_id);
    this.settings = { ...this.settings, location, source_format: format, selection_id: selection.selection_id,
      capture_enabled: true, workdays: days(workdays) };
    this.notice = null;
    await this.save();
    return this.start();
  }

  // The same confirmed source in another folder (it moved, or the person points at its new place): the selection, its
  // tasks and start date stay, so nothing is confirmed again. Reading the new folder starts over; world returns the
  // original receipt for an entry this selection already delivered instead of writing it twice.
  async relocate({ root = null } = {}) {
    if (!this.settings.selection_id || !this.settings.location) throw new TypeError('Set up a source first.');
    const path = root ?? this.locations.find(item => item.format === this.settings.source_format)?.path;
    await this.stop();
    const location = await prepareSourceLocation(path);
    if (location.canonical_root !== this.settings.location.canonical_root) await this.forget(this.settings.selection_id);
    this.settings = { ...this.settings, location, capture_enabled: true };
    await this.save();
    return this.start();
  }

  autoSilent(now = Date.now()) {
    const latest = this.extraction?.view().latest;
    if (this.settings.auto_extract === false || !latest || now - Date.parse(latest) < HOOK_SILENCE) return false;
    const asked = this.rounds?.lastClaimAt;
    return !asked || Date.parse(asked) < Date.parse(latest) - HOOK_SLACK;
  }

  // The plugin's Agent hook asks before starting a background extraction round; off in settings means manual only.
  async autoClaim(trigger) {
    if (this.settings.auto_extract === false) return { run: false, reason: 'off' };
    return this.rounds.claim(trigger, this.extraction?.view());
  }

  selectedIds() {
    const choice = this.selection?.choice;
    return choice ? [...choice.target_task_ids, ...(choice.target_mission_ids ?? [])] : [];
  }

  async targetRefs(items = []) {
    if (!this.selection?.choice || !this.connection?.object) return [];
    const since = recordedSince(items);
    let objects;
    try { objects = await Promise.all(this.selectedIds().map(id => this.connection.object(id))); }
    catch { objects = null; }
    if (!objects || objects.some(object => typeof object?.business?.object_type !== 'string')) {
      throw Object.assign(new Error('target_unavailable'), { status: 503, code: 'target_unavailable' });
    }
    let views;
    try {
      views = await Promise.all(objects.map(async object => {
        const { object_type: type } = object.business;
        return { ref: `${object.object_id}@${object.business.version}`, type, title: object.business.title ?? '',
          field_key: fieldKeys[type] ?? null, criteria: criteriaOf(object), recorded: await this.recordedFor(object, since) };
      }));
    } catch { throw Object.assign(new Error('target_unavailable'), { status: 503, code: 'target_unavailable' }); }
    return withinRecordedBudget(views);
  }

  async targetCriteria(ids) {
    const selected = new Set(this.selectedIds());
    const wanted = [...new Set(ids)].filter(id => selected.has(id));
    try {
      const objects = await Promise.all(wanted.map(id => this.connection.object(id)));
      return new Map(objects.map((object, at) => [wanted[at], criteriaOf(object).map(item => item.id)]));
    } catch { throw Object.assign(new Error('target_unavailable'), { status: 503, code: 'target_unavailable' }); }
  }

  async recordedFor(object, since) {
    try { return recordedOf(object, (await this.connection.events(object.object_id, since)).events, since); }
    catch { return null; }
  }

  // Only the person's own enable and stop change whether capture resumes; pauses for login, authorization or
  // connection keep it, and a changed location or selection must be enabled again.
  async remember(settings) {
    if (Object.entries(settings).every(([key, value]) => this.settings[key] === value)) return;
    this.settings = { ...this.settings, ...settings };
    await this.save();
  }

  async enable() {
    await this.remember({ capture_enabled: true });
    return this.start();
  }

  async disable() {
    try { await this.remember({ capture_enabled: false }); }
    finally { await this.stop(); }
    return this.view();
  }

  // Startup, reconnect and retry: start() rechecks the current login and source authorization before reading.
  async resume() { return this.settings.capture_enabled ? this.start() : this.refresh(); }

  async start() {
    await this.stop();
    await this.refresh();
    if (!this.view().can_start) return this.view();
    this.lease = leased(context => this.connection.authorize(context), { ttl_ms: this.timing.lease_ms ?? LEASE_MS });
    this.enabled = true;
    try {
      this.watcher = await watchSource({ source: this.source, authorize: this.authorize,
        settle_ms: this.timing.settle_ms, gap_ms: this.timing.gap_ms,
        onChange: () => this.run('source_change'), onError: issue => {
          const status = { source_location_changed: 'source_location_changed', source_authorization_changed: 'permission_denied',
            authorization_unavailable: 'connection_unavailable' }[issue.code] ?? 'gap';
          void this.stop().then(() => this.changed(status));
        } });
      if (this.extraction) this.channel = await openChannel({ directory: this.directory, host: this });
      await this.run('source_change');
      if (this.enabled) this.timer = setInterval(() => { void this.endOfDay(); }, 60000);
    } catch (error) {
      await this.stop();
      this.changed(messages[error.message] ? error.message : 'connection_unavailable');
    }
    return this.view();
  }

  async closeChannel() {
    const channel = this.channel;
    this.channel = null;
    await channel?.close();
  }

  // The Agent's own requests, few and each one a person's deliberate step: world is asked directly.
  async authorizeNow(context) { return this.enabled && await this.connection.authorize(context); }

  async run(trigger) {
    if (!this.enabled || this.draining) return this.view();
    this.pendingTrigger = this.pendingTrigger === 'end_of_day' ? this.pendingTrigger : trigger;
    if (this.busy) return this.busy;
    this.busy = (async () => {
      let result;
      while (this.enabled && this.pendingTrigger) {
        const trigger = this.pendingTrigger;
        this.pendingTrigger = null;
        this.changed('running');
        try {
          const observed_at = new Date().toISOString();
          this.extraction?.begin(observed_at);
          result = await runStoredSource({ state_path: join(this.directory, `source-${this.source.selection_id}.json`),
            source: this.source, device_id: this.settings.device_id, trigger, request_key: `host-run:${randomUUID()}`,
            observed_at, authorize: this.authorize,
            resolve: this.connection.resolve ?? (entry => this.extraction.resolve(entry)) },
          { receive: this.connection.receive, report: this.connection.report });
          await this.extraction?.settle(result);
          this.coverage = await this.connection.runs(this.source.selection_id);
          const unavailable = result.status === 'authorization_unavailable' || result.coverage?.code === 'authorization_unavailable';
          if (result.status === 'permission_denied' || result.coverage?.status === 'permission_denied' || unavailable) {
            this.enabled = false;
            this.watcher?.close();
            clearInterval(this.timer);
            await this.closeChannel();
            this.changed(unavailable ? 'connection_unavailable' : result.coverage?.code === 'source_location_changed' ? 'source_location_changed' : 'permission_denied');
          } else {
            this.gap = result.coverage?.code ?? null;
            this.changed(result.status === 'accepted' ? 'accepted' : result.status === 'accepted_with_gaps'
              && result.coverage.issues.every(issue => issue.code === 'extraction_pending') ? 'awaiting_extraction' : 'gap');
          }
        } catch (error) {
          this.enabled = false;
          this.watcher?.close();
          await this.closeChannel();
          this.changed(messages[error.message] ? error.message : 'connection_unavailable');
          result = { status: this.status };
        }
      }
      return result;
    })().finally(() => { this.busy = null; this.onChange(this.view()); });
    return this.busy;
  }

  async endOfDay() {
    if (!this.enabled) return;
    const fields = new Intl.DateTimeFormat('en-CA', { timeZone: this.selection.choice.history.time_zone,
      year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(new Date());
    const value = Object.fromEntries(fields.map(part => [part.type, part.value]));
    const day = `${value.year}-${value.month}-${value.day}`;
    if (`${value.hour}:${value.minute}` >= '20:30' && this.endDay !== day && !this.busy) {
      const result = await this.run('end_of_day');
      // A reported extraction gap waits for the original Agent; rechecking every minute adds no coverage.
      if (result.status === 'accepted' || this.status === 'awaiting_extraction') this.endDay = day;
    }
  }

  async stop({ finishCurrent = false } = {}) {
    if (finishCurrent) {
      this.draining = true;
      this.watcher?.close();
      clearInterval(this.timer);
      try { await this.busy; }
      finally { this.draining = false; }
    }
    this.enabled = false;
    this.pendingTrigger = null;
    this.watcher?.close();
    clearInterval(this.timer);
    await this.closeChannel();
    await this.busy;
    this.changed('stopped');
    return this.view();
  }
}
