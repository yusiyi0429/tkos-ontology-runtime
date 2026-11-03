import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';
import { _electron as electron } from 'playwright-core';
import { osSecretStore, testNames } from '../secret-store.mjs';
import { syntheticWorld } from './oauth-server.mjs';
import { overrideRelease } from './release-override.mjs';
import { savedLogin, stateUntil } from './fixture.mjs';

// Only on the disposable Windows CI runner, after test:installed has run the real Squirrel Setup.
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const runnable = process.platform === 'win32' && process.env.CI === 'true';

test('Squirrel uninstall deletes the stored component login before the application is removed', { skip: !runnable && 'Disposable Windows runner only.', timeout: 180000 }, async t => {
  const { version } = JSON.parse(await readFile(join(root, 'package.json'), 'utf8'));
  const installed = join(process.env.LOCALAPPDATA, 'WorldCapture');
  const world = await syntheticWorld(t);
  const executablePath = join(installed, `app-${version}/WorldCapture.exe`);
  // This disposable installation points at the loopback world through its own release.json (packaged builds ignore
  // --world-origin); the default profile is what Squirrel's --squirrel-uninstall run will see.
  await overrideRelease(executablePath, { update_feed: null, world_origin: world.origin });
  const application = await electron.launch({ executablePath, timeout: 20000 });
  let metadata;
  try {
    const page = await application.firstWindow();
    await application.evaluate(({ shell }) => { shell.openExternal = async url => { await fetch(url); }; });
    await page.getByRole('button', { name: '连接 world' }).click();
    await stateUntil(page, state => state.account.status === 'connected');
    metadata = JSON.parse(await savedLogin(join(process.env.APPDATA, 'World Capture/capture-test/account.json')));
  } finally { await application.close(); }
  const store = osSecretStore(testNames);
  assert.notEqual(await store.read(metadata), null);
  await new Promise((done, reject) => {
    const child = spawn(join(installed, 'Update.exe'), ['--uninstall', '-s'], { stdio: 'ignore' });
    child.once('error', reject);
    child.once('exit', done);
  });
  const deadline = Date.now() + 60000;
  while (await store.read(metadata) !== null) {
    assert.ok(Date.now() < deadline, 'The uninstall hook did not delete the stored component login.');
    await new Promise(done => setTimeout(done, 500));
  }
  await assert.rejects(readFile(join(process.env.APPDATA, 'World Capture/capture-test/account.json')));
});
