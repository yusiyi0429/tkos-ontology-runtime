import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { cp, mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';
import { packager } from '@electron/packager';
import { _electron as electron } from 'playwright-core';
import { fixture, savedLogin, stateUntil } from './fixture.mjs';
import { syntheticWorld } from './oauth-server.mjs';
import { osSecretStore, testNames } from '../secret-store.mjs';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(import.meta.url);

test('an internal app replacement preserves OS login, source choice and a pending exact batch across versions', { timeout: 240000 }, async t => {
  const temporary = await mkdtemp(join(await realpath(tmpdir()), 'world-manual-update-'));
  t.after(() => rm(temporary, { recursive: true, force: true }));
  const world = await syntheticWorld(t);
  const f = await fixture(t);
  Object.assign(f.binding, { scope_id: world.person.scope_id, principal_id: world.person.principal_id });
  f.connection.receive = async () => ({ accepted: false });
  await f.host.start();
  await f.host.stop();
  const checkpointName = `source-${f.selection.selection_id}.json`;
  const originalCheckpoint = JSON.parse(await readFile(join(f.directory, checkpointName), 'utf8'));
  assert.equal(originalCheckpoint.pending.phase, 'prepared');
  const { selection_id, ...expectedBody } = originalCheckpoint.pending.plan.batches[0];
  assert.equal(selection_id, f.selection.selection_id);
  const imports = new Map();
  let lastReport = null;
  let deliveries = 0;
  let reachedImport;
  let releaseImport;
  const importing = new Promise(done => { reachedImport = done; });
  const importAllowed = new Promise(done => { releaseImport = done; });
  world.options.source = async (path, method, body) => {
    const prefix = `/v1/world-app/sources/${selection_id}`;
    if (path === '/v1/world-app/sources') return { items: [f.selection], next_cursor: null };
    if (path === prefix) return { selection: f.selection };
    if (path === prefix + '/runs') {
      if (method === 'POST') {
        lastReport = body;
        return { run: { ...body, binding: f.binding, selection_id, run_id: randomUUID() } };
      }
      return { last_complete_check_at: lastReport?.observed_at ?? null };
    }
    if (path === prefix + '/imports') {
      assert.deepEqual(body, expectedBody);
      reachedImport();
      await importAllowed;
      deliveries += 1;
      for (const item of body.increment.items) {
        if (!imports.has(item.item_id)) imports.set(item.item_id, { import_id: randomUUID(), selection_id,
          selection_version: body.selection_version, source_item_id: item.item_id, source_version: item.item_version });
      }
      return { imports: [...imports.values()] };
    }
    const imported = [...imports.values()].find(item => path === `/v1/world-app/sources/imports/${item.import_id}/result`);
    return imported ? { import: imported } : null;
  };

  const previousOrigin = process.env.WORLD_CAPTURE_ORIGIN;
  process.env.WORLD_CAPTURE_ORIGIN = 'https://world.example.invalid';
  const config = require('../trial.config.cjs');
  if (previousOrigin === undefined) delete process.env.WORLD_CAPTURE_ORIGIN;
  else process.env.WORLD_CAPTURE_ORIGIN = previousOrigin;
  const electronVersion = require('electron/package.json').version;
  const bundles = [];
  for (const version of ['0.1.0', '0.1.1']) {
    const paths = await packager({ ...config.packagerConfig, dir: root, out: join(temporary, version),
      tmpdir: join(temporary, 'packaging'),
      platform: process.platform, arch: process.arch, electronVersion, appVersion: version,
      afterCopy: [async ({ buildPath }) => {
        await config.hooks.packageAfterCopy(null, buildPath);
        const file = join(buildPath, 'package.json');
        const pkg = JSON.parse(await readFile(file, 'utf8'));
        await writeFile(file, JSON.stringify({ ...pkg, version }));
        // Only this disposable test build uses the synthetic loopback world and test-named OS store.
        await writeFile(join(buildPath, 'app/release.json'), JSON.stringify({
          world_origin: world.origin, update_feed: null, internal_trial: true,
        }));
      }],
      afterPrune: [async ({ buildPath, electronVersion, platform }) => config.hooks.packageAfterPrune(null, buildPath, electronVersion, platform)],
    });
    bundles.push(process.platform === 'darwin' ? join(paths[0], 'World Capture.app') : paths[0]);
  }
  const installed = join(temporary, 'Applications', process.platform === 'darwin' ? 'World Capture.app' : 'World Capture');
  await mkdir(dirname(installed), { recursive: true });
  await cp(bundles[0], installed, { recursive: true, verbatimSymlinks: true });
  const profile = join(temporary, 'profile');
  const stateDirectory = join(profile, 'capture-test');
  await cp(f.directory, stateDirectory, { recursive: true });
  const executablePath = process.platform === 'darwin' ? join(installed, 'Contents/MacOS/WorldCapture') : join(installed, 'WorldCapture.exe');
  let application = await electron.launch({ executablePath, args: [`--user-data-dir=${profile}`] });
  try {
    let page = await application.firstWindow();
    await stateUntil(page, state => state.updates.message.startsWith('内部试用版。'));
    assert.equal(await page.locator('#version').textContent(), 'v0.1.0');
    await application.evaluate(({ shell }) => { shell.openExternal = async url => { await fetch(url); }; });
    await page.getByRole('button', { name: '连接 world', exact: true }).click();
    await stateUntil(page, state => state.account.status === 'connected');
    await savedLogin(join(stateDirectory, 'account.json'));
    const before = await page.evaluate(() => window.worldCapture.state());
    assert.equal(before.selection_id, selection_id);
    // The registered client is written first; the login itself is reported before its metadata is renamed into place.
    for (const deadline = Date.now() + 10000; !(await readFile(join(stateDirectory, 'account.json'), 'utf8').catch(() => '')).includes('"scope_id"');) {
      if (Date.now() > deadline) assert.fail('The connected login was not saved.');
      await new Promise(done => setTimeout(done, 50));
    }
    const account = await readFile(join(stateDirectory, 'account.json'), 'utf8');
    const settings = await readFile(join(stateDirectory, 'settings.json'), 'utf8');
    const pending = await readFile(join(stateDirectory, checkpointName), 'utf8');
    await application.close();
    application = null;

    // Replace only the application, as with Finder/ZIP replacement; the per-user state stays in place.
    await rm(installed, { recursive: true, force: true });
    await cp(bundles[1], installed, { recursive: true, verbatimSymlinks: true });
    application = await electron.launch({ executablePath, args: [`--user-data-dir=${profile}`] });
    page = await application.firstWindow();
    await page.getByText('合成测试成员 · synthetic-company', { exact: true }).waitFor();
    assert.equal(await page.locator('#version').textContent(), 'v0.1.1');
    assert.equal((await page.evaluate(() => window.worldCapture.state())).account.status, 'connected');
    assert.equal(world.calls.filter(call => call.path === '/register').length, 1);
    for (const [file, content] of [['account.json', account], ['settings.json', settings], [checkpointName, pending]]) {
      assert.equal(await readFile(join(stateDirectory, file), 'utf8'), content);
    }
    await page.getByRole('button', { name: '开始采集' }).click();
    await importing;
    const quitStarted = new Promise(done => application.process().stdout.on('data', chunk => {
      if (chunk.toString().includes('MANUAL_TRIAL_QUITTING')) done();
    }));
    await application.evaluate(({ app }) => { app.once('before-quit', () => process.stdout.write('MANUAL_TRIAL_QUITTING\n')); });
    const closing = application.close();
    await quitStarted;
    releaseImport();
    await closing;
    application = null;
    assert.equal(deliveries, 1);
    assert.equal(imports.size, expectedBody.increment.items.length);
    assert.equal(JSON.parse(await readFile(join(stateDirectory, checkpointName), 'utf8')).pending, null);
    application = await electron.launch({ executablePath, args: [`--user-data-dir=${profile}`] });
    page = await application.firstWindow();
    // Capture the person enabled before quitting resumes by itself, without opening the window or a click.
    assert.equal((await stateUntil(page, state => state.status === 'accepted')).enabled, true);
    assert.equal(await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].isVisible()), false);
    assert.equal(deliveries, 1);
  } finally {
    releaseImport();
    if (application) {
      const page = await application.firstWindow();
      await page.evaluate(() => window.worldCapture.disconnect()).catch(() => {});
      await application.close();
    }
    const metadata = await readFile(join(stateDirectory, 'account.json'), 'utf8').then(JSON.parse, () => null);
    if (metadata?.namespace === 'test' && metadata.scope_id === world.person.scope_id
      && metadata.principal_id === world.person.principal_id) await osSecretStore(testNames).remove(metadata);
  }
});
