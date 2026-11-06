import { randomUUID } from 'node:crypto';
import { mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { prepareSourceLocation } from '@tkos/world-capture';
import { CaptureHost, readScope } from '../host.mjs';

export const worldObject = (object_id, { type = 'Task', title = '合成任务', version = 1, blocks = [], snapshot = null } = {}) =>
  ({ object_id, business: { object_type: type, title, version, blocks }, records: { latest_state: snapshot } });
export const block = (id, ...components) => ({ id, components: components.map(([cid, type, text]) => ({ id: cid, type, text })) });

// A host the person already set up in its window: this device's settings name the selected folder and the window's
// own confirmed choice for that kind of session; capture is not enabled yet. With an archive the confirmation is one
// made now, naming both Codex folders; `legacy` is the one 0.1.4 and earlier recorded, which names none. The lease and
// the watcher's waits are as short as can be unless the test is about them.
export async function fixture(t, { semantic = true, format = 'codex-rollout-jsonl/1', archive = false, legacy = false,
  timing = { lease_ms: 0, settle_ms: 20, gap_ms: 20 } } = {}) {
  const root = await mkdtemp(join(tmpdir(), 'world-host-'));
  const hosts = [];
  t.after(async () => {
    for (const host of hosts) await host.stop();
    await rm(root, { recursive: true, force: true });
  });
  const directory = join(root, 'private');
  const local = join(root, 'selected');
  await mkdir(local);
  const archived = join(root, 'archived_sessions');
  if (archive) await mkdir(archived);
  const at = new Date(Date.now() - 1000).toISOString();
  const binding = { scope_id: randomUUID(), principal_id: randomUUID() };
  const selection = { selection_id: randomUUID(), version: 1, status: 'active', binding,
    confirmation: { mode: 'component_window', decision: 'confirm' } };
  const words = scope => `在 World Capture 窗口点了「确认并开始采集」：读取本机 Codex 会话${scope}，从 2026-01-01 起把必要进展送到 合成测试公司（公司成员可见），记到所选 1 个任务。`;
  if (legacy) selection.confirmation.text = words('');
  await mkdir(directory, { mode: 0o700 });
  await writeFile(join(directory, 'settings.json'), JSON.stringify({ format: 'world-capture-host/1', device_id: randomUUID(),
    location: await prepareSourceLocation(await realpath(local)), source_format: format, selection_id: selection.selection_id,
    capture_enabled: false }), { mode: 0o600 });
  const file = join(local, 'session.jsonl');
  const record = turn => JSON.stringify({ type: 'event_msg', timestamp: at,
    payload: { type: 'task_complete', turn_id: turn, last_agent_message: 'RAW_SYNTHETIC_CONTENT_STAYS_LOCAL' } }) + '\n';
  await writeFile(file, JSON.stringify({ type: 'session_meta', payload: { id: 'synthetic-session' } }) + '\n' + record('turn-a'));
  const reports = [];
  const batches = [];
  const world = { objects: new Map(), events: new Map(), unreadable: new Set(), eventsDown: false, reads: [] };
  let resolved = 0;
  let allowed = true;
  let asked = 0;
  const connection = {
    identity: async () => ({ ...binding, person: '合成测试成员', company: '合成测试公司', access_level: 'full' }),
    selection: async () => selection,
    authorize: async () => { asked += 1; return allowed; },
    resolve: semantic ? () => { resolved += 1; return { classification: 'fact', target_ref: `${selection.choice.target_task_ids[0]}@1`,
      field_key: 'state/current_state', occurred_at: at, value: 'Necessary synthetic progress', quote: 'Synthetic basis' }; } : null,
    object: async id => {
      if (world.unreadable.has(id) || !world.objects.has(id)) throw new Error('connection_unavailable');
      return structuredClone(world.objects.get(id));
    },
    events: async (id, since) => {
      world.reads.push({ id, since });
      if (world.eventsDown) throw new Error('connection_unavailable');
      return { object_id: id, since, events: structuredClone((world.events.get(id) ?? []).filter(event => Date.parse(event.occurred_at) >= Date.parse(since))) };
    },
    receive: async batch => { batches.push(batch); return { accepted: true, import_ids: [randomUUID()] }; },
    report: async (id, body) => {
      reports.push(body);
      return { run: { ...body, selection_id: id, binding, run_id: randomUUID() } };
    },
    runs: async () => ({ last_complete_check_at: reports.at(-1)?.observed_at ?? null }),
  };
  // With an archive, the selected folder is the default Codex one and the archive is the folder read along with it.
  const locations = archive ? [{ format, path: await realpath(local), also: [archived] }] : undefined;
  if (archive && !legacy) selection.confirmation.text = words(readScope(format, locations[0]));
  const host = await CaptureHost.open({ directory, version: '0.1.0', connection, timing, ...(locations ? { locations } : {}) });
  hosts.push(host);
  selection.choice = host.sourceChoice(format, { task_ids: [randomUUID()],
    history: { start_at: '2026-01-01T00:00:00Z', end_at: null, time_zone: 'UTC' } });
  world.objects.set(selection.choice.target_task_ids[0], worldObject(selection.choice.target_task_ids[0]));
  await host.refresh();
  // macOS FSEvents can deliver the setup writes to a watcher opened right after them. fs.watch has no
  // ready or flush event to wait on, so give the setup writes a fixed interval to pass first.
  await new Promise(resolve => setTimeout(resolve, 200));
  return { root, directory, local, archived, file, record, host, hosts, connection, binding, selection, reports, batches, world,
    resolved: () => resolved, authorizations: () => asked, timing, revoke: () => { allowed = false; } };
}

export async function until(predicate) {
  const deadline = Date.now() + 5000;
  while (!predicate()) {
    if (Date.now() > deadline) throw new Error('The expected component state was not observed.');
    await new Promise(resolve => setTimeout(resolve, 20));
  }
}

// Polls the window's component state from the test process: page.waitForFunction does not wait for a promise.
export async function stateUntil(page, predicate, timeout = 30000) {
  const deadline = Date.now() + timeout;
  for (;;) {
    const state = await page.evaluate(() => window.worldCapture.state());
    if (predicate(state)) return state;
    if (Date.now() > deadline) throw new Error(`The expected component state was not observed (status ${state.status}, account ${state.account?.status}).`);
    await new Promise(resolve => setTimeout(resolve, 100));
  }
}

// account.json first records only the registered client; a connected login is reported before its metadata lands.
export async function savedLogin(file, timeout = 10000) {
  const deadline = Date.now() + timeout;
  for (;;) {
    const text = await readFile(file, 'utf8').catch(() => '');
    if (text.includes('"scope_id"')) return text;
    if (Date.now() > deadline) throw new Error('The connected login was not saved.');
    await new Promise(resolve => setTimeout(resolve, 50));
  }
}
