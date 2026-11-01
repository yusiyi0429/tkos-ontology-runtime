import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { test } from 'node:test';
import { Updates } from '../updates.mjs';
import { fixture, until } from './fixture.mjs';

function updater() {
  return Object.assign(new EventEmitter(), { checks: 0, installs: 0,
    setFeedURL(feed) { this.feed = feed; }, checkForUpdates() { this.checks += 1; }, quitAndInstall() { this.installs += 1; } });
}

test('without an approved release feed no update network or installation is attempted', async t => {
  const f = await fixture(t);
  const native = updater();
  const updates = new Updates({ updater: native, feed: null, host: f.host });
  assert.equal(updates.check().status, 'not_configured');
  await updates.install();
  assert.equal(native.checks, 0);
  assert.equal(native.installs, 0);
});

test('internal trials display manual replacement and never use a native update feed', async t => {
  const f = await fixture(t);
  const native = updater();
  const updates = new Updates({ updater: native, feed: 'https://updates.example.invalid/ignored', host: f.host, internalTrial: true });
  assert.equal(updates.check().status, 'manual');
  assert.match(updates.view().message, /内部试用版/);
  native.emit('update-downloaded');
  native.emit('error', new Error('A stale native updater event must not change trial mode.'));
  assert.equal(updates.view().status, 'manual');
  await updates.install();
  assert.equal(native.checks, 0);
  assert.equal(native.installs, 0);
});

test('a failed update and retry preserve the actual settings and source checkpoint', async t => {
  const f = await fixture(t);
  await f.host.start();
  const files = ['settings.json', `source-${f.selection.selection_id}.json`];
  const before = await Promise.all(files.map(file => readFile(join(f.directory, file), 'utf8')));
  const native = updater();
  const updates = new Updates({ updater: native, feed: 'https://updates.example.invalid/world', host: f.host });
  updates.check();
  native.emit('error', new Error('Synthetic update failure'));
  assert.equal(updates.view().status, 'failed');
  assert.deepEqual(await Promise.all(files.map(file => readFile(join(f.directory, file), 'utf8'))), before);
  updates.check();
  assert.equal(native.checks, 2);
  assert.equal(native.installs, 0);
});

test('an occupied component defers installation, then stops cleanly before the native updater runs', async t => {
  const f = await fixture(t);
  const native = updater();
  const updates = new Updates({ updater: native, feed: 'https://updates.example.invalid/world', host: f.host });
  native.emit('update-downloaded');
  let finish;
  f.host.busy = new Promise(resolve => { finish = resolve; }).finally(() => { f.host.busy = null; });
  assert.equal((await updates.install()).status, 'busy');
  assert.equal(native.installs, 0);
  assert.equal((await updates.install()).status, 'busy');
  finish();
  await until(() => native.installs === 1);
  await updates.install();
  assert.equal(native.installs, 1);
  assert.equal(f.host.enabled, false);
});

test('a native installation failure resumes enabled capture with the original settings and checkpoint', async t => {
  const f = await fixture(t);
  await f.host.start();
  const files = ['settings.json', `source-${f.selection.selection_id}.json`];
  const before = await Promise.all(files.map(file => readFile(join(f.directory, file), 'utf8')));
  const native = updater();
  native.quitAndInstall = () => { throw new Error('Synthetic installation failure'); };
  const updates = new Updates({ updater: native, feed: 'https://updates.example.invalid/world', host: f.host });
  native.emit('update-downloaded');
  await updates.install();
  assert.equal(updates.view().status, 'failed');
  assert.equal(f.host.enabled, true);
  assert.deepEqual(await Promise.all(files.map(file => readFile(join(f.directory, file), 'utf8'))), before);
});

test('updating while real extraction is in flight finishes its authorized delivery before installing', async t => {
  const f = await fixture(t);
  const resolve = f.connection.resolve;
  let finish;
  let entered;
  const waiting = new Promise(done => { entered = done; });
  const gate = new Promise(done => { finish = done; });
  f.connection.resolve = async entry => { entered(); await gate; return resolve(entry); };
  const running = f.host.start();
  await waiting;
  const native = updater();
  const updates = new Updates({ updater: native, feed: 'https://updates.example.invalid/world', host: f.host });
  native.emit('update-downloaded');
  assert.equal((await updates.install()).status, 'busy');
  assert.equal(f.host.draining, true);
  assert.equal(f.host.enabled, true);
  await f.host.run('source_change');
  finish();
  await running;
  await until(() => native.installs === 1);
  assert.equal(f.batches.length, 1);
  assert.equal(f.reports.at(-1).delivery_status, 'accepted');
  assert.equal(f.host.enabled, false);
  const checkpoint = JSON.parse(await readFile(join(f.directory, `source-${f.selection.selection_id}.json`), 'utf8'));
  assert.equal(checkpoint.pending, null);
  assert.equal(Object.keys(checkpoint.progress.entries).length, 1);
});
