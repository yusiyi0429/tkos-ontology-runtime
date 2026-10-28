import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdtemp, readFile, rm, mkdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';
import { _electron as electron } from 'playwright-core';
import electronPath from 'electron';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');

test('the native application opens the member UI, chooses a source, and stays stopped without authentication', { timeout: 90000 }, async t => {
  const temporary = await mkdtemp(join(tmpdir(), 'world-native-smoke-'));
  const profile = join(temporary, 'profile');
  const source = join(temporary, 'selected');
  await mkdir(source);
  const updateServer = createServer((_request, response) => { response.writeHead(503); response.end('Synthetic unavailable update feed.'); });
  await new Promise(resolve => updateServer.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => updateServer.close(resolve)));
  const updateFeed = `http://127.0.0.1:${updateServer.address().port}/unavailable`;
  const executablePath = process.env.CAPTURE_TEST_APP || electronPath;
  const args = [...(process.env.CAPTURE_TEST_APP ? [] : [root]), `--user-data-dir=${profile}`];
  const application = await electron.launch({ executablePath, args, timeout: 20000 });
  try {
    const page = await application.firstWindow();
    await page.getByRole('heading', { name: '让工作变化有去处。' }).waitFor();
    await page.getByText('此版本尚未接通组件登录', { exact: false }).waitFor();
    assert.equal(await page.getByRole('button', { name: '启用采集' }).isDisabled(), true);
    const isolation = await page.evaluate(() => ({ node: typeof process, require: typeof require, bridge: typeof window.worldCapture.state }));
    assert.deepEqual(isolation, { node: 'undefined', require: 'undefined', bridge: 'function' });
    // Only the OS chooser result is substituted; IPC, local metadata and renderer are real.
    await application.evaluate(({ dialog }, selected) => {
      dialog.showOpenDialog = async (_window, options) => {
        if (!options.properties.includes('openDirectory')) throw new Error('Expected the native directory picker.');
        return { canceled: false, filePaths: [selected] };
      };
    }, source);
    await page.getByRole('button', { name: '选择目录' }).click();
    await page.getByText(source, { exact: true }).waitFor();
    const settings = JSON.parse(await readFile(join(profile, 'capture/settings.json'), 'utf8'));
    assert.equal(settings.location.root, source);
    assert.equal(settings.selection_id, null);
    assert.equal(Object.keys(settings).some(key => /token|credential/i.test(key)), false);
    await page.getByRole('button', { name: '启用采集' }).isDisabled().then(value => assert.equal(value, true));
    assert.equal(await page.getByRole('button', { name: '检查更新' }).isDisabled(), true);
    if (process.env.CAPTURE_SCREENSHOT) await page.screenshot({ path: process.env.CAPTURE_SCREENSHOT });
    const before = await readFile(join(profile, 'capture/settings.json'), 'utf8');
    const version = await application.evaluate(({ app }) => app.getVersion());
    const failed = await application.evaluate(async ({ autoUpdater }, feed) => new Promise(resolve => {
      const timeout = setTimeout(() => resolve(false), 45000);
      autoUpdater.once('error', () => { clearTimeout(timeout); resolve(true); });
      try { autoUpdater.setFeedURL({ url: feed }); autoUpdater.checkForUpdates(); }
      catch { clearTimeout(timeout); resolve(true); }
    }), updateFeed);
    assert.equal(failed, true, 'The actual native updater must fail without replacing this unsigned test application.');
    assert.equal(await application.evaluate(({ app }) => app.getVersion()), version);
    assert.equal(await readFile(join(profile, 'capture/settings.json'), 'utf8'), before);
  } finally {
    await application.close();
    await rm(temporary, { recursive: true, force: true });
  }
});
