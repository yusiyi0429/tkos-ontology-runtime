import assert from 'node:assert/strict';
import { appendFile, readFile, readdir, stat, writeFile } from 'node:fs/promises';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { join } from 'node:path';
import { test } from 'node:test';
import { CaptureHost } from '../host.mjs';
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
  return { release, entered: () => until(() => receiving), change: async turn => {
    const before = authorizations;
    await appendFile(f.file, f.record(turn));
    await until(() => authorizations > before);
    // Observe the real watcher's authorization, then let its location check finish while receive stays blocked.
    await new Promise(resolve => setTimeout(resolve, 50));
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
    const host = await CaptureHost.open({ directory: f.directory, version, connection: f.connection });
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

test('a changed location or selection must be enabled again; preferences survive in the private settings', async t => {
  const f = await fixture(t);
  await f.host.enable();
  await f.host.remember({ open_at_login: false });
  await f.host.chooseSelection(f.selection.selection_id);
  assert.equal(f.host.view().capture_enabled, false);
  assert.equal(f.host.view().enabled, false);
  await f.host.enable();
  await f.host.chooseLocation(f.local, 'codex-rollout-jsonl/1');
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
    for (const turn of ['busy-b', 'busy-c', 'busy-d']) await blocked.change(turn);
  } finally { blocked.release(); }
  await starting;
  await until(() => f.batches.length === 2 && !f.host.view().busy);
  assert.equal(f.batches[1].increment.items.length, 3);
  assert.equal(f.reports.length, 2);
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
