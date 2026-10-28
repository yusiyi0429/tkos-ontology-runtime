import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { test } from 'node:test';
import { Updates } from '../updates.mjs';
import { fixture } from './fixture.mjs';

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
  f.host.busy = Promise.resolve();
  assert.equal((await updates.install()).status, 'busy');
  assert.equal(native.installs, 0);
  f.host.busy = null;
  await updates.install();
  assert.equal(native.installs, 1);
  assert.equal(f.host.enabled, false);
});
