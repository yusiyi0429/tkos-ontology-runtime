import { randomUUID } from 'node:crypto';
import { readFile, rename, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { prepareSourceLocation, selectedSource } from '@tkos/world-capture';
import { watchSource } from '@tkos/world-capture/orchestration';
import { runStoredSource } from '@tkos/world-capture/checkpoint';
import { privateDirectory } from './private-directory.mjs';

export const formats = [
  ['codex-rollout-jsonl/1', 'Codex'], ['claude-session-jsonl/1', 'Claude Code'],
  ['grok-history-jsonl/1', 'Grok 历史导出'], ['grok-updates-jsonl/1', 'Grok 增量'],
];
const messages = {
  not_connected: '请先连接本人 world 账号。此版本尚未接通组件登录，未读取来源内容。',
  source_required: '选择本机目录，再关联已在 world 确认的来源与历史范围。',
  semantic_not_connected: '来源提炼尚未接通，采集已暂停，未读取来源内容。',
  login_required: '本人登录已失效，采集已暂停。请重新连接 world。',
  permission_denied: '来源授权或本人权限已变化，采集已暂停。',
  connection_unavailable: '暂时无法核对 world 授权，采集已暂停。连接恢复后可重试。',
  source_location_changed: '所选目录的位置已变化，请重新选择来源。',
  stopped: '采集已停止。再次启用时会先核对当前授权与原进度。',
  ready: '已就绪。仅在本组件打开、来源与本人授权有效时采集。',
  running: '正在处理获准变化。业务处理结果以 world 中的回执为准。',
  accepted: '本次覆盖已读回。待确认或业务结果仍可在 world 中核对。',
  gap: '本次覆盖存在缺口。已保留原进度，可在连接恢复后重试。',
};

export class CaptureHost {
  static async open(options) {
    const host = new CaptureHost(options);
    await privateDirectory(host.directory);
    try {
      const saved = JSON.parse(await readFile(join(host.directory, 'settings.json'), 'utf8'));
      if (saved.format !== 'world-capture-host/1' || !/^[0-9a-f-]{36}$/.test(saved.device_id)
        || Object.keys(saved).some(key => !['format', 'device_id', 'location', 'source_format', 'selection_id'].includes(key))) {
        throw new Error('Invalid component settings; preserve the original file for recovery.');
      }
      host.settings = saved;
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
      await host.save();
    }
    return host;
  }

  constructor({ directory, version, connection = null, onChange = () => {} }) {
    this.directory = directory;
    this.version = version;
    this.connection = connection;
    this.onChange = onChange;
    this.settings = { format: 'world-capture-host/1', device_id: randomUUID(), location: null,
      source_format: formats[0][0], selection_id: null };
    this.status = 'not_connected';
    this.person = null;
    this.choices = [];
    this.source = null;
    this.enabled = false;
    this.busy = null;
    this.coverage = null;
  }

  async save() {
    const file = join(this.directory, 'settings.json');
    await writeFile(file + '.tmp', JSON.stringify(this.settings), { mode: 0o600 });
    await rename(file + '.tmp', file);
  }

  view() {
    return { version: this.version, device_id: this.settings.device_id, location: this.settings.location?.root ?? null,
      source_format: this.settings.source_format, selection_id: this.settings.selection_id,
      person: this.person, choices: this.choices.map(item => ({ id: item.selection_id, title: item.choice.source.source_id,
        history: item.choice.history, targets: item.choice.target_task_ids })), history: this.selection?.choice.history ?? null,
      enabled: this.enabled, busy: this.busy !== null, status: this.status, message: messages[this.status] ?? messages.gap,
      observed_at: this.coverage?.last_complete_check_at ?? null, coverage_current: false,
      can_start: !!(this.source && this.connection?.resolve && this.person?.access_level === 'full'),
      background: '保持本组件打开时运行；关闭聊天或 Agent 不影响。退出本组件、注销或关机后暂停。' };
  }

  changed(status) { this.status = status; this.onChange(this.view()); }

  async refresh() {
    if (!this.connection) { this.changed('not_connected'); return this.view(); }
    try {
      this.person = await this.connection.identity();
      this.choices = await this.connection.selections();
      this.source = null;
      this.selection = null;
      this.coverage = null;
      if (this.settings.selection_id && this.settings.location) {
        const selection = await this.connection.selection(this.settings.selection_id);
        if (selection.status !== 'active') throw new Error('permission_denied');
        const source = selectedSource({ selection, location: this.settings.location,
          device_id: this.settings.device_id, format: this.settings.source_format });
        if (!await this.connection.authorize(source)) throw new Error('permission_denied');
        this.source = source;
        this.selection = selection;
        this.coverage = await this.connection.runs(source.selection_id);
      }
      this.changed(!this.source ? 'source_required' : !this.connection.resolve ? 'semantic_not_connected' : 'ready');
    } catch (error) {
      await this.stop();
      this.source = null;
      this.selection = null;
      this.coverage = null;
      this.person = null;
      this.choices = [];
      this.changed(messages[error.message] ? error.message : 'connection_unavailable');
    }
    return this.view();
  }

  async chooseLocation(root, format) {
    if (!formats.some(item => item[0] === format)) throw new TypeError('Select a supported local format.');
    await this.stop();
    const location = await prepareSourceLocation(root);
    this.settings = { ...this.settings, location, source_format: format, selection_id: null };
    await this.save();
    return this.refresh();
  }

  async chooseSelection(id) {
    if (!this.connection || !this.settings.location) return this.view();
    await this.stop();
    const selection = this.choices.find(item => item.selection_id === id);
    if (!selection) throw new TypeError('Choose a source authorized for this person and company.');
    const source = selectedSource({ selection, location: this.settings.location,
      device_id: this.settings.device_id, format: this.settings.source_format });
    if (!await this.connection.authorize(source)) throw new Error('permission_denied');
    this.settings.selection_id = id;
    await this.save();
    return this.refresh();
  }

  async start() {
    await this.stop();
    await this.refresh();
    if (!this.view().can_start) return this.view();
    this.enabled = true;
    try {
      this.watcher = await watchSource({ source: this.source, authorize: context => this.authorize(context),
        onChange: () => { void this.run('source_change'); }, onError: issue => {
          const status = { source_location_changed: 'source_location_changed', source_authorization_changed: 'permission_denied',
            authorization_unavailable: 'connection_unavailable' }[issue.code] ?? 'gap';
          void this.stop().then(() => this.changed(status));
        } });
      await this.run('source_change');
      if (this.enabled) this.timer = setInterval(() => { void this.endOfDay(); }, 60000);
    } catch (error) {
      await this.stop();
      this.changed(messages[error.message] ? error.message : 'connection_unavailable');
    }
    return this.view();
  }

  async authorize(context) { return this.enabled && await this.connection.authorize(context); }

  async run(trigger) {
    if (!this.enabled) return this.view();
    this.pendingTrigger = this.pendingTrigger === 'end_of_day' ? this.pendingTrigger : trigger;
    if (this.busy) return this.busy;
    this.busy = (async () => {
      let result;
      while (this.enabled && this.pendingTrigger) {
        const trigger = this.pendingTrigger;
        this.pendingTrigger = null;
        this.changed('running');
        try {
          result = await runStoredSource({ state_path: join(this.directory, `source-${this.source.selection_id}.json`),
            source: this.source, device_id: this.settings.device_id, trigger, request_key: `host-run:${randomUUID()}`,
            observed_at: new Date().toISOString(), authorize: context => this.authorize(context), resolve: this.connection.resolve },
          { receive: this.connection.receive, report: this.connection.report });
          this.coverage = await this.connection.runs(this.source.selection_id);
          if (['permission_denied', 'authorization_unavailable'].includes(result.status)) {
            this.enabled = false;
            this.watcher?.close();
            clearInterval(this.timer);
            this.changed(result.status === 'permission_denied' ? 'permission_denied' : 'connection_unavailable');
          } else this.changed(result.status === 'accepted' ? 'accepted' : 'gap');
        } catch (error) {
          this.enabled = false;
          this.watcher?.close();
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
      if (result.status === 'accepted') this.endDay = day;
    }
  }

  async stop() {
    this.enabled = false;
    this.pendingTrigger = null;
    this.watcher?.close();
    clearInterval(this.timer);
    await this.busy;
    this.changed('stopped');
    return this.view();
  }
}
