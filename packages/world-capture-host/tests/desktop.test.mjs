import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createServer } from 'node:http';
import { mkdtemp, readFile, readdir, rm, mkdir, writeFile, realpath } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { test } from 'node:test';
import { _electron as electron } from 'playwright-core';
import electronPath from 'electron';
import { osSecretStore, secretTarget, testNames } from '../secret-store.mjs';
import { syntheticWorld } from './oauth-server.mjs';
import { overrideRelease } from './release-override.mjs';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');

async function files(directory) {
  const found = [];
  for (const entry of await readdir(directory, { withFileTypes: true, recursive: true })) {
    if (entry.isFile()) found.push(join(entry.parentPath, entry.name));
  }
  return found;
}

// Presence of the exact test target without decrypting it (the keychain item belongs to the Electron binary).
async function stored(metadata) {
  const target = secretTarget(metadata, testNames);
  if (process.platform === 'darwin') {
    return promisify(execFile)('/usr/bin/security', ['find-generic-password', '-s', target.service, '-a', target.account])
      .then(() => true, () => false);
  }
  if (process.platform === 'win32') return await osSecretStore(testNames).read(metadata) !== null;
  return false;
}

test('the native application logs in through the system browser, keeps the token out of the UI and deletes it on disconnect', { timeout: 120000 }, async t => {
  const temporary = await mkdtemp(join(tmpdir(), 'world-native-smoke-'));
  const profile = join(temporary, 'profile');
  const source = join(temporary, 'selected');
  await mkdir(source);
  const world = await syntheticWorld(t);
  const updateServer = createServer((_request, response) => { response.writeHead(503); response.end('Synthetic unavailable update feed.'); });
  await new Promise(resolve => updateServer.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => updateServer.close(resolve)));
  const updateFeed = `http://127.0.0.1:${updateServer.address().port}/unavailable`;
  const packaged = process.env.CAPTURE_TEST_APP;
  const executablePath = packaged || electronPath;
  let args = [...(packaged ? [] : [root]), `--user-data-dir=${profile}`, `--world-origin=${world.origin}`];
  if (packaged) {
    // A packaged build ignores the switch: no world, no login, no test state directory.
    const ignored = await electron.launch({ executablePath, args, timeout: 20000 });
    let diagnostics = '';
    for (const stream of [ignored.process().stdout, ignored.process().stderr]) stream?.on('data', chunk => { diagnostics += chunk; });
    try {
      const page = await ignored.firstWindow();
      // No login exists yet in this run, so the page text and process output carry no secret.
      await page.getByText('此版本尚未配置 world 地址', { exact: false }).waitFor().catch(async error => {
        const text = await page.locator('body').innerText().catch(() => '<no page text>');
        throw new Error(`${error.message}\n--- page ---\n${text}\n--- output ---\n${diagnostics}`);
      });
      assert.equal(await page.getByRole('button', { name: '连接 world' }).isDisabled(), true);
      assert.equal((await page.evaluate(() => window.worldCapture.state())).account.configured, false);
    } finally { await ignored.close(); }
    assert.equal(world.calls.length, 0);
    assert.deepEqual((await readdir(profile)).filter(name => name.startsWith('capture')), ['capture']);
    // Tests point this disposable copy at the loopback world through its own release.json.
    await overrideRelease(packaged, { update_feed: null, world_origin: world.origin });
    args = [`--user-data-dir=${profile}`];
  }
  const application = await electron.launch({ executablePath, args, timeout: 20000 });
  let output = '';
  for (const stream of [application.process().stdout, application.process().stderr]) stream?.on('data', chunk => { output += chunk; });
  const page = await application.firstWindow();
  try {
    await page.getByRole('heading', { name: '让工作变化有去处。' }).waitFor();
    await page.getByText('请先连接本人 world 账号', { exact: false }).waitFor();
    await page.getByText(`测试 world：${world.origin}`, { exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: '启用采集' }).isDisabled(), true);
    await page.getByText('提炼由在线 Agent 完成；启用后在此显示待提炼数量。', { exact: true }).waitFor();
    const isolation = await page.evaluate(() => ({ node: typeof process, require: typeof require, bridge: typeof window.worldCapture.state }));
    assert.deepEqual(isolation, { node: 'undefined', require: 'undefined', bridge: 'function' });
    // Only the OS chooser result and the system browser are substituted; IPC, OAuth, OS store and renderer are real.
    await application.evaluate(({ dialog, shell }, selected) => {
      dialog.showOpenDialog = async (_window, options) => {
        if (!options.properties.includes('openDirectory')) throw new Error('Expected the native directory picker.');
        return { canceled: false, filePaths: [selected] };
      };
      shell.openExternal = async url => { await fetch(url); };
    }, source);
    await page.getByRole('button', { name: '选择目录' }).click();
    await page.getByText(source, { exact: true }).waitFor();
    // The stop notification can render the new path while its settings rename is still pending.
    await page.waitForFunction(async root => { const state = await window.worldCapture.state(); return state.location === root && state.status === 'not_connected'; }, source);
    const settings = JSON.parse(await readFile(join(profile, 'capture-test/settings.json'), 'utf8'));
    assert.equal(settings.location.root, source);
    assert.equal(settings.selection_id, null);
    assert.equal(Object.keys(settings).some(key => /token|credential/i.test(key)), false);

    await page.getByRole('button', { name: '连接 world' }).click();
    await page.getByText('已连接。凭证只保存在本机系统安全存储', { exact: false }).waitFor();
    await page.getByText('合成测试成员', { exact: true }).waitFor();
    assert.equal(await page.locator('#selection option').first().textContent(), '尚无获准来源，请在 Agent 中确认');
    await page.getByText('已连接，但尚未登记获准来源。请在 Agent 中确认来源、历史范围和转存范围。', { exact: true }).waitFor();
    await page.getByText('组件先请 world 在服务端吊销本机这枚凭证', { exact: false }).waitFor();
    const [token] = world.tokens.keys();
    assert.ok(token);
    const metadata = JSON.parse(await readFile(join(profile, 'capture-test/account.json'), 'utf8'));
    assert.equal(metadata.namespace, 'test');
    await page.getByText(metadata.client_id, { exact: false }).waitFor();
    assert.equal(world.clients.get(metadata.client_id).client_name, `world-local-capture/${settings.device_id}`);
    if (['darwin', 'win32'].includes(process.platform)) assert.equal(await stored(metadata), true);
    const view = await page.evaluate(() => window.worldCapture.state());
    assert.equal(view.account.status, 'connected');
    assert.equal(JSON.stringify(view).includes(token), false);
    assert.equal(await page.getByRole('button', { name: '启用采集' }).isDisabled(), true);
    const sessionFile = join(source, 'selected-session.jsonl');
    await writeFile(sessionFile, '');
    await application.evaluate(({ dialog }, selected) => {
      dialog.showOpenDialog = async (_window, options) => {
        if (!options.properties.includes('openFile') || options.properties.includes('openDirectory')) throw new Error('Expected a single-file picker.');
        return { canceled: false, filePaths: [selected] };
      };
    }, sessionFile);
    await page.getByRole('button', { name: '选择会话文件', exact: true }).click();
    await page.getByText(sessionFile, { exact: true }).waitFor();
    await page.waitForFunction(async root => { const state = await window.worldCapture.state(); return state.location === root && state.status === 'source_required'; }, sessionFile);
    const fileSettings = JSON.parse(await readFile(join(profile, 'capture-test/settings.json'), 'utf8'));
    assert.equal(fileSettings.location.root, sessionFile);
    assert.equal(fileSettings.location.canonical_root, await realpath(sessionFile));
    assert.equal(fileSettings.selection_id, null);
    assert.equal(await page.getByRole('button', { name: '启用采集' }).isDisabled(), true);
    world.respond(503);
    await page.getByRole('button', { name: '选择会话文件', exact: true }).click();
    await page.getByRole('option', { name: '暂时无法核对获准来源，请重试', exact: true, includeHidden: true }).waitFor({ state: 'attached', timeout: 5000 });
    assert.equal(await page.locator('#selection option').first().textContent(), '暂时无法核对获准来源，请重试');
    assert.equal((await page.locator('#source-hint').textContent()).includes('尚未登记'), false);
    world.respond(403);
    await page.getByRole('button', { name: '选择会话文件', exact: true }).click();
    await page.getByRole('option', { name: '当前无法读取获准来源，请核实权限', exact: true, includeHidden: true }).waitFor({ state: 'attached', timeout: 5000 });
    assert.equal(await page.locator('#selection option').first().textContent(), '当前无法读取获准来源，请核实权限');
    assert.equal((await page.locator('#source-hint').textContent()).includes('尚未登记'), false);
    world.respond(200);
    if (process.env.CAPTURE_SCREENSHOT) await page.screenshot({ path: process.env.CAPTURE_SCREENSHOT });

    // The server rejects the component credential: the next check pauses, deletes it and asks for a new login.
    world.respond(401);
    await page.getByRole('button', { name: '选择会话文件', exact: true }).click();
    await page.getByRole('button', { name: '重新连接 world' }).waitFor();
    assert.equal(await page.locator('#status').textContent(), '需重新登录');
    // Deletion is confirmed in the UI only after the OS store has removed the target.
    await page.getByText('本机保存的凭证已删除', { exact: false }).waitFor();
    await page.getByText('本机交还的凭证已在 world 服务端吊销。', { exact: true }).waitFor();
    if (['darwin', 'win32'].includes(process.platform)) assert.equal(await stored(metadata), false);
    world.respond(200);

    await page.getByRole('button', { name: '重新连接 world' }).click();
    await page.getByText('已连接。凭证只保存在本机系统安全存储', { exact: false }).waitFor();
    // The same device client logs in again; world ends nothing else, the disconnect revokes the new token there.
    const again = JSON.parse(await readFile(join(profile, 'capture-test/account.json'), 'utf8'));
    assert.equal(again.client_id, metadata.client_id);
    assert.equal(world.calls.filter(call => call.path === '/register').length, 1);
    await page.getByRole('button', { name: '断开并删除本机凭证' }).click();
    await page.getByText('已停止采集并删除本机保存的组件凭证。', { exact: true }).waitFor();
    await page.getByText('本机交还的凭证已在 world 服务端吊销。', { exact: true }).waitFor();
    if (['darwin', 'win32'].includes(process.platform)) assert.equal(await stored(again), false);
    assert.deepEqual(world.valid(), []);
    const kept = JSON.parse(await readFile(join(profile, 'capture-test/account.json'), 'utf8'));
    assert.deepEqual(Object.keys(kept).sort(), ['client_id', 'device_id', 'format', 'issuer', 'namespace']);
    assert.equal(await page.locator('#status').textContent(), '未连接');

    assert.equal(await page.getByRole('button', { name: '检查更新' }).isDisabled(), true);
    const before = await readFile(join(profile, 'capture-test/settings.json'), 'utf8');
    const version = await application.evaluate(({ app }) => app.getVersion());
    const failed = await application.evaluate(async ({ autoUpdater }, feed) => new Promise(resolve => {
      const timeout = setTimeout(() => resolve(false), 45000);
      autoUpdater.once('error', () => { clearTimeout(timeout); resolve(true); });
      try { autoUpdater.setFeedURL({ url: feed }); autoUpdater.checkForUpdates(); }
      catch { clearTimeout(timeout); resolve(true); }
    }), updateFeed);
    assert.equal(failed, true, 'The actual native updater must fail without replacing this unsigned test application.');
    assert.equal(await application.evaluate(({ app }) => app.getVersion()), version);
    assert.equal(await readFile(join(profile, 'capture-test/settings.json'), 'utf8'), before);

    // No issued token in the profile (settings, progress, account metadata, Chromium storage, logs) or process output.
    for (const file of await files(profile)) {
      const content = await readFile(file).catch(() => Buffer.alloc(0));
      for (const issued of world.tokens.keys()) assert.equal(content.includes(issued), false, file);
    }
    for (const issued of world.tokens.keys()) assert.equal(output.includes(issued), false);
  } finally {
    // A failed run still removes its test-named secret through the application that owns it.
    await page.evaluate(() => window.worldCapture.disconnect()).catch(() => {});
    await application.close();
    await rm(temporary, { recursive: true, force: true });
  }
});

test('closing the settings window keeps the component running; only quitting from its menu ends it', { timeout: 60000 }, async () => {
  const profile = await mkdtemp(join(tmpdir(), 'world-native-tray-'));
  const application = await electron.launch({ executablePath: electronPath, args: [root, `--user-data-dir=${profile}`], timeout: 20000 });
  try {
    const page = await application.firstWindow();
    await page.getByRole('heading', { name: '让工作变化有去处。' }).waitFor();
    // Setup is incomplete, so the window opens by itself.
    assert.equal(await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].isVisible()), true);
    assert.equal(await page.getByLabel('开机时在后台自动运行').isChecked(), true);
    let exited = false;
    application.process().once('exit', () => { exited = true; });
    await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close());
    await new Promise(resolve => setTimeout(resolve, 1500));
    assert.equal(exited, false);
    assert.equal(await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().map(window => window.isVisible())).then(String), 'false');
    // Opening again shows the same window and state.
    await application.evaluate(({ app }) => app.emit('second-instance'));
    assert.equal(await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].isVisible()), true);
  } finally {
    await application.close();
    await rm(profile, { recursive: true, force: true });
  }
});
