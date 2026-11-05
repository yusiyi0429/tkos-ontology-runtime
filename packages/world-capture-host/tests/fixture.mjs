import { randomUUID } from 'node:crypto';
import { mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { prepareSourceLocation } from '@tkos/world-capture';
import { CaptureHost } from '../host.mjs';

// A host the person already set up in its window: this device's settings name the selected folder and the window's
// own confirmed choice for that kind of session; capture is not enabled yet.
export async function fixture(t, { semantic = true, format = 'codex-rollout-jsonl/1' } = {}) {
  const root = await mkdtemp(join(tmpdir(), 'world-host-'));
  const hosts = [];
  t.after(async () => {
    for (const host of hosts) await host.stop();
    await rm(root, { recursive: true, force: true });
  });
  const directory = join(root, 'private');
  const local = join(root, 'selected');
  await mkdir(local);
  const at = new Date(Date.now() - 1000).toISOString();
  const binding = { scope_id: randomUUID(), principal_id: randomUUID() };
  const selection = { selection_id: randomUUID(), version: 1, status: 'active', binding,
    confirmation: { mode: 'component_window', decision: 'confirm' } };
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
  let resolved = 0;
  let allowed = true;
  const connection = {
    identity: async () => ({ ...binding, person: '合成测试成员', company: '合成测试公司', access_level: 'full' }),
    selection: async () => selection,
    authorize: async () => allowed,
    resolve: semantic ? () => { resolved += 1; return { classification: 'fact', target_ref: `${selection.choice.target_task_ids[0]}@1`,
      field_key: 'state/current_state', occurred_at: at, value: 'Necessary synthetic progress', quote: 'Synthetic basis' }; } : null,
    receive: async batch => { batches.push(batch); return { accepted: true, import_ids: [randomUUID()] }; },
    report: async (id, body) => {
      reports.push(body);
      return { run: { ...body, selection_id: id, binding, run_id: randomUUID() } };
    },
    runs: async () => ({ last_complete_check_at: reports.at(-1)?.observed_at ?? null }),
  };
  const host = await CaptureHost.open({ directory, version: '0.1.0', connection });
  hosts.push(host);
  selection.choice = host.sourceChoice(format, { task_ids: [randomUUID()],
    history: { start_at: '2026-01-01T00:00:00Z', end_at: null, time_zone: 'UTC' } });
  await host.refresh();
  // macOS FSEvents can deliver the setup writes to a watcher opened right after them. fs.watch has no
  // ready or flush event to wait on, so give the setup writes a fixed interval to pass first.
  await new Promise(resolve => setTimeout(resolve, 200));
  return { root, directory, local, file, record, host, hosts, connection, binding, selection, reports, batches,
    resolved: () => resolved, revoke: () => { allowed = false; } };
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
