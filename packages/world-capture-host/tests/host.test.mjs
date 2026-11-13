import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { appendFile, mkdir, readFile, readdir, rename, stat, writeFile } from 'node:fs/promises';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { join } from 'node:path';
import { test } from 'node:test';
import { CaptureHost, defaultLocations, grokLocation, ownSelection, zonedDate, zonedMidnight } from '../host.mjs';
import { fixture, until } from './fixture.mjs';

function blockedReceive(f) {
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const receive = f.connection.receive;
  const authorize = f.connection.authorize;
  let receiving = false;
  let authorizations = 0;
  f.connection.receive = async batch => { receiving = true; await gate; return receive(batch); };
  f.connection.authorize = async context => { if (receiving) authorizations += 1; return authorize(context); };
  // The watcher asks once for the first change and then waits for the round it started; later changes only wait.
  return { release, entered: () => until(() => receiving), change: async (turn, { first = true } = {}) => {
    const before = authorizations;
    await appendFile(f.file, f.record(turn));
    if (first) await until(() => authorizations > before);
    // Observe the real watcher's authorization, then let its location check finish while receive stays blocked.
    await new Promise(resolve => setTimeout(resolve, first ? 50 : 150));
  } };
}

test('a member can choose a directory without reading its contents; missing login cannot start capture', async t => {
  const f = await fixture(t);
  await f.host.stop();
  const host = await CaptureHost.open({ directory: f.directory, version: '0.1.0' });
  assert.equal((await host.start()).status, 'not_connected');
  assert.equal(f.resolved(), 0);
  assert.deepEqual(await readdir(f.directory), ['settings.json']);
  assert.equal((await readFile(join(f.directory, 'settings.json'), 'utf8')).includes('RAW_SYNTHETIC'), false);
});

test('the managed host actually watches selected files and persists acknowledged progress across a restart', async t => {
  const f = await fixture(t);
  assert.equal((await f.host.start()).status, 'accepted');
  assert.equal(f.batches.length, 1);
  assert.equal(f.host.view().enabled, true);
  await appendFile(f.file, f.record('turn-b'));
  // FSEvents may also replay the fixture's pre-watch write, so wait for the appended change itself.
  await until(() => f.batches.length === 2 && !f.host.busy);
  await f.host.stop();
  const original = JSON.parse(await readFile(join(f.directory, 'settings.json'), 'utf8'));
  const restarted = await CaptureHost.open({ directory: f.directory, version: '0.1.1', connection: f.connection });
  f.hosts.push(restarted);
  await restarted.start();
  assert.equal(restarted.view().device_id, original.device_id);
  assert.equal(restarted.view().version, '0.1.1');
  assert.equal(f.batches.length, 2);
  assert.equal(f.reports.at(-1).planned_batches, 0);
  assert.equal((await readFile(join(f.directory, `source-${f.selection.selection_id}.json`), 'utf8')).includes('RAW_SYNTHETIC'), false);
});

test('enabled capture resumes after a restart or replacement until the person stops it', async t => {
  const f = await fixture(t);
  const reopen = async version => {
    const host = await CaptureHost.open({ directory: f.directory, version, connection: f.connection, timing: f.timing });
    f.hosts.push(host);
    return host;
  };
  assert.equal(f.host.view().capture_enabled, false);
  assert.equal(f.host.view().open_at_login, true);
  assert.equal((await f.host.enable()).status, 'accepted');
  // Quitting or a manual replacement drains the request; it is not the person's stop.
  await f.host.stop({ finishCurrent: true });
  const replaced = await reopen('0.1.1');
  assert.equal((await replaced.resume()).enabled, true);
  assert.equal(replaced.view().capture_enabled, true);

  // A pause the person did not choose keeps the intent; the next resume rechecks authorization first.
  f.revoke();
  await appendFile(f.file, f.record('after-revocation'));
  await until(() => !replaced.view().enabled && replaced.view().status === 'permission_denied');
  assert.equal(replaced.view().capture_enabled, true);
  const paused = await reopen('0.1.1');
  assert.equal((await paused.resume()).enabled, false);
  assert.equal(paused.view().status, 'permission_denied');
  assert.equal(paused.view().capture_enabled, true);

  // After the person stops, a restart stays stopped.
  assert.equal((await paused.disable()).capture_enabled, false);
  const stopped = await reopen('0.1.1');
  assert.equal((await stopped.resume()).enabled, false);
  const saved = JSON.parse(await readFile(join(f.directory, 'settings.json'), 'utf8'));
  assert.equal(saved.capture_enabled, false);
});

test('a changed location must be enabled again; preferences survive in the private settings', async t => {
  const f = await fixture(t);
  await f.host.enable();
  await f.host.remember({ open_at_login: false });
  await f.host.chooseLocation(f.local, 'codex-rollout-jsonl/1');
  assert.equal(f.host.view().enabled, false);
  assert.equal(f.host.view().capture_enabled, false);
  const reopened = await CaptureHost.open({ directory: f.directory, version: '0.1.0', connection: f.connection });
  f.hosts.push(reopened);
  assert.equal(reopened.view().open_at_login, false);
  assert.equal((await reopened.resume()).enabled, false);
});

test('the last real file change during the first external receive is processed without another event', async t => {
  const f = await fixture(t);
  const blocked = blockedReceive(f);
  const starting = f.host.start();
  try {
    await blocked.entered();
    await blocked.change('last-change-during-receive');
  } finally { blocked.release(); }
  await starting;
  await until(() => f.batches.length === 2 && !f.host.view().busy);
  assert.equal(f.reports.length, 2);
  assert.equal(f.batches[1].increment.items.length, 1);
  assert.notEqual(f.batches[1].increment.items[0].item_id, f.batches[0].increment.items[0].item_id);
});

test('multiple real watcher events during receive coalesce into one complete follow-up scan', async t => {
  const f = await fixture(t);
  const blocked = blockedReceive(f);
  const starting = f.host.start();
  try {
    await blocked.entered();
    await blocked.change('busy-b');
    for (const turn of ['busy-c', 'busy-d']) await blocked.change(turn, { first: false });
  } finally { blocked.release(); }
  await starting;
  await until(() => f.batches.length === 2 && !f.host.view().busy);
  assert.equal(f.batches[1].increment.items.length, 3);
  // Changes that arrive while a round runs may earn one more scan after the gap; it finds nothing to send.
  await new Promise(resolve => setTimeout(resolve, 300));
  assert.equal(f.batches.length, 2);
  assert.equal(f.reports.filter(report => report.planned_batches > 0).length, 2);
});

test('a final file change during a lost end-of-day reply replays that report and then reads the new change', async t => {
  const f = await fixture(t);
  await f.host.start();
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const report = f.connection.report;
  const authorize = f.connection.authorize;
  let reporting = false;
  let authorizations = 0;
  f.connection.authorize = async context => { if (reporting) authorizations += 1; return authorize(context); };
  f.connection.report = async (id, body) => {
    if (body.trigger === 'end_of_day' && !reporting) {
      reporting = true;
      await gate;
      await report(id, body);
      throw new Error('Synthetic lost operational reply');
    }
    return report(id, body);
  };
  const checking = f.host.run('end_of_day');
  try {
    await until(() => reporting);
    const before = authorizations;
    await appendFile(f.file, f.record('last-change-during-end-of-day'));
    await until(() => authorizations > before);
    await new Promise(resolve => setTimeout(resolve, 50));
  } finally { release(); }
  await checking;
  await until(() => f.batches.length === 2 && !f.host.view().busy);
  assert.equal(f.reports.length, 4);
  assert.deepEqual(f.reports[2], f.reports[1]);
  assert.equal(f.reports.at(-1).trigger, 'source_change');
  const checkpoint = JSON.parse(await readFile(join(f.directory, `source-${f.selection.selection_id}.json`), 'utf8'));
  assert.equal(checkpoint.pending, null);
  assert.equal(Object.keys(checkpoint.progress.entries).length, 2);
});

for (const interruption of ['stop', 'revocation', 'login_loss']) {
  test(`${interruption} while receive is busy discards queued changes without restarting capture`, async t => {
    const f = await fixture(t);
    const blocked = blockedReceive(f);
    const starting = f.host.start();
    let stopping;
    try {
      await blocked.entered();
      await blocked.change('queued-before-interruption');
      if (interruption === 'stop') stopping = f.host.stop();
      else {
        if (interruption === 'revocation') f.revoke();
        else {
          const authorize = f.connection.authorize;
          f.connection.authorize = async context => { await authorize(context); throw new Error('login_required'); };
        }
      }
    } finally { blocked.release(); }
    await Promise.all([starting, stopping]);
    assert.equal(f.batches.length, 1);
    assert.equal(f.resolved(), 1);
    assert.equal(f.host.view().enabled, false);
    await appendFile(f.file, f.record('after-stop'));
    await new Promise(resolve => setTimeout(resolve, 50));
    assert.equal(f.resolved(), 1);
  });
}

test('source revocation stops the actual watcher before extracting or uploading new contents', async t => {
  const f = await fixture(t);
  await f.host.start();
  const before = f.resolved();
  f.revoke();
  await appendFile(f.file, f.record('after-revocation'));
  await until(() => !f.host.enabled);
  assert.equal(f.resolved(), before);
  assert.equal(f.batches.length, 1);
  await until(() => f.host.view().status === 'permission_denied');
});

for (const failure of ['refused', 'unavailable']) {
  test(`authorization ${failure} inside a file scan pauses capture and closes its watcher`, async t => {
    const f = await fixture(t);
    let checks = 0;
    f.connection.authorize = async context => {
      if (context.stage === 'read' && ++checks >= 4) {
        if (failure === 'unavailable') throw new Error('Synthetic transport failure');
        return false;
      }
      return true;
    };
    await f.host.start();
    assert.equal(f.reports.at(-1).coverage_code, failure === 'unavailable' ? 'authorization_unavailable' : 'source_authorization_changed');
    assert.equal(f.host.view().enabled, false);
    assert.equal(f.host.view().status, failure === 'unavailable' ? 'connection_unavailable' : 'permission_denied');
    assert.equal(f.batches.length, 0);
    const stopped = checks;
    await appendFile(f.file, f.record('after-read-failure'));
    await new Promise(resolve => setTimeout(resolve, 50));
    assert.equal(checks, stopped);
  });
}

test('source changes never inherit the previous source coverage or history', async t => {
  const f = await fixture(t);
  await f.host.start();
  assert.ok(f.host.view().observed_at);
  await f.host.stop();
  const observed = f.host.view().observed_at;
  assert.ok(observed);
  assert.equal(f.host.view().coverage_current, false);
  await f.host.chooseLocation(f.local, 'claude-session-jsonl/1');
  assert.equal(f.host.view().selection_id, null);
  assert.equal(f.host.view().observed_at, null);
  assert.equal(f.host.view().history, null);
});

test('stopping drains the current request and closes the watcher before any later change is read', async t => {
  const f = await fixture(t);
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const receive = f.connection.receive;
  let received = false;
  f.connection.receive = async batch => { received = true; await gate; return receive(batch); };
  const starting = f.host.start();
  await until(() => received);
  let drained = false;
  const stopping = f.host.stop().then(() => { drained = true; });
  assert.equal(f.host.enabled, false);
  assert.equal(drained, false);
  release();
  await Promise.all([starting, stopping]);
  assert.equal(drained, true);
  const resolved = f.resolved();
  await appendFile(f.file, f.record('after-stop'));
  await new Promise(resolve => setTimeout(resolve, 50));
  assert.equal(f.resolved(), resolved);
  assert.equal(f.host.view().enabled, false);
});

test('invalid component settings are preserved for recovery instead of silently replacing a device or selection', async t => {
  const f = await fixture(t);
  const file = join(f.directory, 'settings.json');
  const invalid = '{incomplete settings';
  await writeFile(file, invalid);
  await assert.rejects(CaptureHost.open({ directory: f.directory, version: '0.1.0' }));
  assert.equal(await readFile(file, 'utf8'), invalid);
  // Settings written before 0.1.4 have no capture or login preference; an unreadable preference is still invalid.
  const earlier = { format: 'world-capture-host/1', device_id: f.host.settings.device_id, location: null,
    source_format: 'codex-rollout-jsonl/1', selection_id: null };
  await writeFile(file, JSON.stringify(earlier));
  const upgraded = await CaptureHost.open({ directory: f.directory, version: '0.1.4' });
  assert.deepEqual([upgraded.view().capture_enabled, upgraded.view().open_at_login], [false, true]);
  const wrong = JSON.stringify({ ...earlier, capture_enabled: 'yes' });
  await writeFile(file, wrong);
  await assert.rejects(CaptureHost.open({ directory: f.directory, version: '0.1.4' }));
  assert.equal(await readFile(file, 'utf8'), wrong);
});

test('component state is private to the OS user on the actual platform', async t => {
  const f = await fixture(t);
  if (process.platform !== 'win32') {
    assert.equal((await stat(f.directory)).mode & 0o777, 0o700);
    assert.equal((await stat(join(f.directory, 'settings.json'))).mode & 0o777, 0o600);
    return;
  }
  const acl = join(f.root, 'state-acl.txt');
  await promisify(execFile)(join(process.env.SystemRoot, 'System32/icacls.exe'), [f.directory, '/save', acl], { windowsHide: true });
  const sddl = (await readFile(acl)).toString('utf16le');
  assert.match(sddl, /D:P/);
  assert.doesNotMatch(sddl, /;;;(?:BU|WD|AU)\)/);
});

test('default session folders follow CODEX_HOME, CLAUDE_CONFIG_DIR and pi\'s two folder variables; the window only learns whether each exists', async t => {
  assert.deepEqual(defaultLocations({ home: '/home/member', env: {} }).map(item => item.path),
    [join('/home/member', '.codex', 'sessions'), join('/home/member', '.claude', 'projects'), join('/home/member', '.pi', 'agent', 'sessions')]);
  assert.deepEqual(defaultLocations({ home: '/home/member', env: { CODEX_HOME: '/data/codex', CLAUDE_CONFIG_DIR: '/data/claude',
    PI_CODING_AGENT_DIR: '/data/pi' } }).map(item => item.path),
    [join('/data/codex', 'sessions'), join('/data/claude', 'projects'), join('/data/pi', 'sessions')]);
  const pi = env => defaultLocations({ home: '/home/member', env }).find(item => item.format === 'pi-session-jsonl/1').path;
  assert.equal(pi({ PI_CODING_AGENT_DIR: '~/pi-agent' }), join('/home/member', 'pi-agent', 'sessions'));
  assert.equal(pi({ PI_CODING_AGENT_DIR: '~' }), join('/home/member', 'sessions'));
  assert.equal(pi({ PI_CODING_AGENT_DIR: '/data/pi', PI_CODING_AGENT_SESSION_DIR: '/data/pi-sessions' }), '/data/pi-sessions');
  assert.equal(pi({ PI_CODING_AGENT_SESSION_DIR: '~/pi-sessions' }), join('/home/member', 'pi-sessions'));
  const f = await fixture(t);
  const host = await CaptureHost.open({ directory: join(f.root, 'other-private'), version: '0.1.0', connection: f.connection,
    locations: [{ format: 'codex-rollout-jsonl/1', path: f.local }, { format: 'claude-session-jsonl/1', path: join(f.root, 'absent') },
      { format: 'pi-session-jsonl/1', path: f.root }] });
  f.hosts.push(host);
  const view = await host.refresh();
  assert.deepEqual(view.locations.map(({ scope, ...item }) => item), [{ format: 'codex-rollout-jsonl/1', label: 'Codex', found: true },
    { format: 'claude-session-jsonl/1', label: 'Claude Code', found: false }, { format: 'pi-session-jsonl/1', label: 'pi', found: true }]);
  assert.deepEqual(view.locations.map(item => item.scope), ['（Codex 数据目录（$CODEX_HOME，默认 ~/.codex）下的 selected 文件夹，包括压缩过的 .jsonl.zst 会话文件）', '', '']);
  assert.equal(JSON.stringify(view.locations).includes(f.local), false);
});

test('a start date is local midnight in the person\'s own time zone, including across a daylight-saving change', () => {
  assert.equal(zonedMidnight('2026-10-23', 'Asia/Shanghai'), '2026-10-22T16:00:00.000Z');
  assert.equal(zonedMidnight('2026-03-08', 'America/New_York'), '2026-03-08T05:00:00.000Z');
  assert.equal(zonedMidnight('2026-03-09', 'America/New_York'), '2026-03-09T04:00:00.000Z');
  assert.equal(zonedDate('2026-10-26T16:00:00+00:00', 'Asia/Shanghai'), '2026-10-27');
});

function windowConnection(f, { refuse = false } = {}) {
  const calls = { prepare: [], choose: [], revoke: [] };
  let selection = null;
  const connection = { ...f.connection,
    targets: async () => [{ id: f.selection.choice.target_task_ids[0], type: 'Task', title: '合成任务' }],
    prepare: async body => {
      calls.prepare.push(body);
      if (body.calendar) {
        return { status: 'source_history_requires_confirmation', request: null, history_suggestion: { status: 'suggested',
          working_dates: ['2026-10-27'], history: { start_at: '2026-10-26T16:00:00+00:00', end_at: null, time_zone: body.calendar.time_zone } } };
      }
      return { status: 'source_choice_requires_confirmation', request: { choice: body.choice, digest: 'a'.repeat(64) } };
    },
    choose: async body => {
      calls.choose.push(body);
      if (refuse) throw new Error('request_refused');
      selection = { ...f.selection, selection_id: randomUUID(), confirmation: body.confirmation,
        choice: { ...body.request.choice, history: { ...body.request.choice.history, start_at: '2026-01-01T00:00:00Z' } } };
      return selection;
    },
    revoke: async (...args) => { calls.revoke.push(args); },
    selection: async id => id === selection?.selection_id ? selection : f.selection,
  };
  return { connection, calls };
}

test('「确认并开始采集」 submits the person\'s own window confirmation, then enables capture without visiting an Agent', async t => {
  const f = await fixture(t);
  const { connection, calls } = windowConnection(f);
  const host = await CaptureHost.open({ directory: join(f.root, 'window-private'), version: '0.1.0', connection,
    locations: [{ format: 'codex-rollout-jsonl/1', path: f.local }] });
  f.hosts.push(host);
  await host.refresh();
  assert.deepEqual((await host.setupOptions()).targets.map(item => item.type), ['Task']);
  const suggested = await host.suggest({ format: 'codex-rollout-jsonl/1', workdays: [6, 1, 2, 3, 4, 5], time_zone: 'Asia/Shanghai' });
  assert.equal(suggested.start_date, '2026-10-27');
  assert.deepEqual(calls.prepare[0].calendar.working_weekdays, [1, 2, 3, 4, 5, 6]);
  assert.equal(calls.prepare[0].calendar.time_zone, 'Asia/Shanghai');
  const task = f.selection.choice.target_task_ids[0];
  const view = await host.setup({ format: 'codex-rollout-jsonl/1', root: null, task_ids: [task], start_date: '2026-10-27',
    time_zone: 'Asia/Shanghai', workdays: [1, 2, 3, 4, 5, 6] });
  const [{ choice }] = calls.prepare.slice(-1);
  assert.deepEqual(choice.target_task_ids, [task]);
  assert.equal(choice.read_evidence.kind, 'own_material');
  assert.equal(choice.transfer_evidence.kind, 'own_material');
  assert.equal(choice.history.start_at, '2026-10-26T16:00:00.000Z');
  assert.equal(choice.source.locator, `local-capture:${choice.source.source_id}`);
  const [submitted] = calls.choose;
  assert.equal(submitted.confirmation.mode, 'component_window');
  assert.equal(submitted.confirmation.approved_digest, submitted.request.digest);
  assert.equal(view.capture_enabled, true);
  assert.equal(view.enabled, true);
  assert.equal(view.status, 'accepted');
  const saved = JSON.parse(await readFile(join(f.root, 'window-private', 'settings.json'), 'utf8'));
  assert.deepEqual(saved.workdays, [1, 2, 3, 4, 5, 6]);
  assert.equal(saved.capture_enabled, true);
  // Replacing the window's own earlier choice on this device revokes it; the Agent's choice is never touched.
  await host.setup({ format: 'codex-rollout-jsonl/1', root: f.local, task_ids: [task], start_date: '2026-10-28', time_zone: 'Asia/Shanghai', workdays: [1, 2] });
  assert.deepEqual(calls.revoke.map(([id]) => id), [view.selection_id]);
});

// Ticking weekdays one after another asks for a suggestion on each click, and every request saves the weekdays (#390):
// overlapping saves must neither fail one another nor leave older weekdays on disk.
test('suggestions asked while earlier ones are still saving all answer, and the last weekdays ticked are the ones kept', async t => {
  const f = await fixture(t);
  const { connection } = windowConnection(f);
  const directory = join(f.root, 'window-private');
  const host = await CaptureHost.open({ directory, version: '0.1.0', connection, locations: [{ format: 'codex-rollout-jsonl/1', path: f.local }] });
  f.hosts.push(host);
  await host.refresh();
  const ticked = [[1], [1, 2], [1, 2, 3], [1, 2, 3, 4], [1, 2, 3, 4, 5]];
  const answers = await Promise.all(ticked.map(workdays => host.suggest({ format: 'codex-rollout-jsonl/1', workdays, time_zone: 'Asia/Shanghai' })));
  assert.deepEqual(answers.map(answer => answer.start_date), ticked.map(() => '2026-10-27'));
  assert.deepEqual(JSON.parse(await readFile(join(directory, 'settings.json'), 'utf8')).workdays, [1, 2, 3, 4, 5]);
  assert.deepEqual((await readdir(directory)).filter(name => name.endsWith('.tmp')), []);
});

test('confirming the same kind of session again keeps when each waiting entry was first seen, not results made under the old choice', async t => {
  const f = await fixture(t, { semantic: false });
  const { connection } = windowConnection(f);
  const directory = join(f.root, 'window-private');
  const host = await CaptureHost.open({ directory, version: '0.1.0', connection,
    locations: [{ format: 'codex-rollout-jsonl/1', path: f.local }] });
  f.hosts.push(host);
  await host.refresh();
  const choice = { format: 'codex-rollout-jsonl/1', root: null, task_ids: [f.selection.choice.target_task_ids[0]],
    start_date: '2026-10-27', time_zone: 'Asia/Shanghai', workdays: [1, 2, 3, 4, 5] };
  const queue = id => join(directory, `extraction-${id}.json`);
  const first = await host.setup(choice);
  await host.stop();
  const saved = JSON.parse(await readFile(queue(first.selection_id), 'utf8'));
  const [before] = saved.pending;
  assert.ok(before.first_observed_at);
  await writeFile(queue(first.selection_id), JSON.stringify({ ...saved, results: [{ item_id: before.item_id, item_version: before.item_version,
    result: null, submitted_at: new Date().toISOString() }] }));
  await new Promise(resolve => setTimeout(resolve, 50));
  const second = await host.setup(choice);
  assert.notEqual(second.selection_id, first.selection_id);
  const [after] = JSON.parse(await readFile(queue(second.selection_id), 'utf8')).pending;
  assert.deepEqual([after.item_id, after.item_version, after.first_observed_at], [before.item_id, before.item_version, before.first_observed_at]);
  assert.deepEqual([second.extraction.pending, second.extraction.submitted, second.extraction.since], [1, 0, before.first_observed_at]);
  assert.equal((await readdir(directory)).includes(`extraction-${first.selection_id}.json`), false, 'the replaced choice leaves no queue behind');
});

test('an older world that refuses window confirmation leaves the original settings and points to the Agent', async t => {
  const f = await fixture(t);
  const { connection } = windowConnection(f, { refuse: true });
  const host = await CaptureHost.open({ directory: join(f.root, 'refused-private'), version: '0.1.0', connection,
    locations: [{ format: 'codex-rollout-jsonl/1', path: f.local }] });
  f.hosts.push(host);
  await host.refresh();
  const before = await readFile(join(f.root, 'refused-private', 'settings.json'), 'utf8');
  const view = await host.setup({ format: 'codex-rollout-jsonl/1', root: null, task_ids: [f.selection.choice.target_task_ids[0]],
    start_date: '2026-10-27', time_zone: 'Asia/Shanghai', workdays: [1, 2, 3, 4, 5] });
  assert.equal(view.status, 'confirmation_unsupported');
  assert.match(view.message, /升级/);
  assert.equal(view.capture_enabled, false);
  assert.equal(await readFile(join(f.root, 'refused-private', 'settings.json'), 'utf8'), before);
  await assert.rejects(host.setup({ format: 'codex-rollout-jsonl/1', root: null, task_ids: [], start_date: '2026-10-27',
    time_zone: 'Asia/Shanghai', workdays: [1] }), /Task or Mission/);
});

test('only a choice confirmed in this window, on this device, for this kind of session is one the host reads under', async t => {
  const f = await fixture(t);
  const device_id = f.host.settings.device_id;
  const codex = { device_id, format: 'codex-rollout-jsonl/1' };
  assert.equal(ownSelection(f.selection, codex), true);
  assert.equal(ownSelection(f.selection, { ...codex, format: 'claude-session-jsonl/1' }), false);
  assert.equal(ownSelection(f.selection, { ...codex, device_id: randomUUID() }), false);
  assert.equal(ownSelection({ ...f.selection, confirmation: { mode: 'current_dialogue', decision: 'confirm' } }, codex), false);
  assert.equal(ownSelection({ ...f.selection, status: 'revoked' }, codex), false);
  assert.equal(ownSelection({ ...f.selection, choice: { ...f.selection.choice,
    source: { ...f.selection.choice.source, locator: 'local-capture:another-source' } } }, codex), false);
});

// A choice confirmed in an Agent dialogue for one Codex session, which an earlier window applied to a whole folder.
function agentChoice(f) {
  const source_id = 'synthetic-codex-world-01a1';
  return { selection_id: randomUUID(), version: 1, status: 'active', binding: f.binding,
    confirmation: { mode: 'current_dialogue', decision: 'confirm' },
    choice: { source: { adapter: 'work-increment/0.1', source_id, locator: `local-capture:${source_id}` },
      version_scope: 'authorized_increments', target_task_ids: [], target_mission_ids: [randomUUID()], audience: 'current_scope_members',
      read_evidence: { kind: 'own_material', reference: 'codex-session:synthetic-01a1' },
      transfer_evidence: { kind: 'own_material', reference: 'codex-session:synthetic-01a1' },
      history: { start_at: '2026-10-26T16:00:00Z', end_at: null, time_zone: 'Asia/Shanghai' } } };
}

for (const [format, folder] of [['claude-session-jsonl/1', 'Claude Code'], ['codex-rollout-jsonl/1', 'Codex']]) {
  test(`an Agent's one-session choice applied to a ${folder} folder pauses after upgrading: nothing more is read, what was read is dropped`, async t => {
    const f = await fixture(t);
    await f.host.stop();
    const agent = agentChoice(f);
    const settings = JSON.parse(await readFile(join(f.directory, 'settings.json'), 'utf8'));
    await writeFile(join(f.directory, 'settings.json'), JSON.stringify({ ...settings, source_format: format,
      selection_id: agent.selection_id, capture_enabled: true }));
    for (const name of [`extraction-${agent.selection_id}.json`, `source-${agent.selection_id}.json`]) await writeFile(join(f.directory, name), '{}');
    const revoked = [];
    const connection = { ...f.connection, selection: async () => agent, revoke: async id => { revoked.push(id); } };
    const reopen = async () => {
      const host = await CaptureHost.open({ directory: f.directory, version: '0.1.5', connection });
      f.hosts.push(host);
      return host;
    };
    const view = await (await reopen()).resume();
    assert.equal(view.status, 'reconfirm_required');
    assert.match(view.message, /在 Agent 里确认的设置，它不覆盖这里要读的内容。请在第 3 步重新确认从哪天起、记到哪些任务/);
    // Nothing offers the Agent's choice for reuse: no current choice, no dates to keep.
    assert.deepEqual([view.enabled, view.capture_enabled, view.selection_id, view.history], [false, false, null, null]);
    assert.deepEqual([view.location, view.source_format], [settings.location.root, format]);
    assert.deepEqual([f.batches.length, f.reports.length, f.resolved()], [0, 0, 0]);
    assert.deepEqual((await readdir(f.directory)).filter(name => name.includes(agent.selection_id)), []);
    // The choice stays in world, where it still covers the one session it was confirmed for.
    assert.deepEqual(revoked, []);
    const saved = JSON.parse(await readFile(join(f.directory, 'settings.json'), 'utf8'));
    assert.deepEqual([saved.selection_id, saved.capture_enabled, saved.location, saved.source_format],
      [null, false, settings.location, format]);
    assert.equal((await (await reopen()).resume()).enabled, false);
  });
}

test('Grok is found by its updates.jsonl; a folder or file with only chat_history.jsonl says it has no times and cannot be captured', async t => {
  const f = await fixture(t);
  const both = join(f.root, 'grok-sessions');
  const history = join(f.root, 'grok-export');
  for (const folder of [both, history]) await mkdir(join(folder, 'session-1'), { recursive: true });
  for (const file of [join(both, 'session-1', 'chat_history.jsonl'), join(both, 'session-1', 'updates.jsonl'),
    join(history, 'session-1', 'chat_history.jsonl')]) await writeFile(file, 'NOT_JSON_AND_NEVER_READ\n');
  assert.deepEqual(await grokLocation(both), { path: both });
  assert.deepEqual(await grokLocation(join(both, 'session-1', 'chat_history.jsonl')), { path: join(both, 'session-1', 'updates.jsonl') });
  for (const picked of [history, join(history, 'session-1', 'chat_history.jsonl')]) {
    const { path, problem } = await grokLocation(picked);
    assert.equal(path, undefined);
    assert.match(problem, /chat_history\.jsonl：这个文件没有逐条时间，不能采集/);
  }
  assert.match((await grokLocation(f.local)).problem, /没有找到 Grok 的会话记录 updates\.jsonl/);
});

test('settings saved on the Grok history export stop and ask to choose a source again', async t => {
  const f = await fixture(t);
  await f.host.stop();
  const settings = JSON.parse(await readFile(join(f.directory, 'settings.json'), 'utf8'));
  await writeFile(join(f.directory, 'settings.json'), JSON.stringify({ ...settings, source_format: 'grok-history-jsonl/1', capture_enabled: true }));
  for (const name of [`extraction-${f.selection.selection_id}.json`, `source-${f.selection.selection_id}.json`]) await writeFile(join(f.directory, name), '{}');
  const host = await CaptureHost.open({ directory: f.directory, version: '0.1.5', connection: f.connection });
  f.hosts.push(host);
  const view = await host.resume();
  assert.equal(view.status, 'source_unsupported');
  assert.match(view.message, /Grok 历史导出.*没有逐条时间，不能采集/);
  assert.deepEqual([view.enabled, view.capture_enabled, view.selection_id, view.location, view.source_label], [false, false, null, null, 'Codex']);
  assert.deepEqual([f.batches.length, f.resolved()], [0, 0]);
  assert.deepEqual((await readdir(f.directory)).filter(name => name.includes(f.selection.selection_id)), []);
});

test('a moved source folder keeps the confirmed choice: no new confirmation, the same entries, capture resumes', async t => {
  const f = await fixture(t);
  assert.equal((await f.host.enable()).status, 'accepted');
  const delivered = f.batches.flatMap(batch => batch.increment.items.map(item => item.item_id));
  const moved = join(f.root, 'moved');
  await rename(f.local, moved);
  const view = await f.host.relocate({ root: moved });
  assert.equal(view.selection_id, f.selection.selection_id);
  assert.equal(view.capture_enabled, true);
  assert.equal(view.enabled, true);
  assert.equal(view.status, 'accepted');
  assert.equal(view.location, moved);
  // Reading the new folder starts over with the same entry identities, so world can answer with its original receipts.
  assert.deepEqual(f.batches.at(-1).increment.items.map(item => item.item_id), delivered);
  const saved = JSON.parse(await readFile(join(f.directory, 'settings.json'), 'utf8'));
  assert.equal(saved.selection_id, f.selection.selection_id);
  assert.equal(saved.location.root, moved);
});
