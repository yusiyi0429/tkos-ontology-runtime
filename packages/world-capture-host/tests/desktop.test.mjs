import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createServer } from 'node:http';
import { randomUUID } from 'node:crypto';
import { mkdtemp, readFile, readdir, rm, mkdir, writeFile } from 'node:fs/promises';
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
import { savedLogin, stateUntil } from './fixture.mjs';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');

async function files(directory) {
  const found = [];
  for (const entry of await readdir(directory, { withFileTypes: true, recursive: true })) {
    if (entry.isFile()) found.push(join(entry.parentPath, entry.name));
  }
  return found;
}

// Presence of the exact test target without decrypting it (the keychain item belongs to the Electron binary).
// The app reports the deletion once its own store call returned; another process may see it a moment later.
async function gone(metadata) {
  const deadline = Date.now() + 10000;
  while (await stored(metadata)) {
    if (Date.now() > deadline) assert.fail('The deleted test credential is still in the OS store.');
    await new Promise(done => setTimeout(done, 250));
  }
}

async function stored(metadata) {
  const target = secretTarget(metadata, testNames);
  if (process.platform === 'darwin') {
    return promisify(execFile)('/usr/bin/security', ['find-generic-password', '-s', target.service, '-a', target.account])
      .then(() => true, () => false);
  }
  if (process.platform === 'win32') return await osSecretStore(testNames).read(metadata) !== null;
  return false;
}

// The person's own world reads and the source routes the window uses, answered like the Runtime would.
// Waits for the green line; on timeout says what the line and the component showed instead.
async function capturing(page, world, timeout = 30000) {
  await page.getByText('正在采集', { exact: true }).waitFor({ timeout }).catch(async error => {
    const view = await page.evaluate(() => window.worldCapture.state());
    throw new Error(`${error.message}\nline: ${await page.locator('#line-title').textContent()} / ${await page.locator('#line-detail').textContent()}`
      + `\ncomponent state: ${JSON.stringify({ status: view.status, gap: view.gap, enabled: view.enabled, cap: view.capture_enabled, account: view.account.status,
        extraction: view.extraction, auto: view.auto_supported, silent: view.auto_silent })}\n${JSON.stringify(world.calls.slice(-8).map(c => [c.method, c.path]))}`);
  });
}

function syntheticSources(world) {
  const tasks = [{ id: randomUUID(), type: 'Task', title: '合成任务一', mine: true }, { id: randomUUID(), type: 'Task', title: '别人的任务', mine: false },
    { id: randomUUID(), type: 'Mission', title: '合成 Mission', mine: true }];
  const selections = new Map();
  const submissions = [];
  const handle = (path, method, body, query) => {
    if (path === '/v1/world/objects' && method === 'GET') {
      return { items: tasks.filter(item => item.type === query.get('type')).map(item => ({ object_id: item.id, lifecycle: { status: 'in_progress' } })), next_cursor: null };
    }
    const object = tasks.find(item => path === `/v1/world/objects/${item.id}`);
    if (object) {
      return { object_id: object.id, business: { object_type: object.type, title: object.title },
        identity: { responsible: { principals: [{ principal_id: object.mine ? world.person.principal_id : randomUUID() }] } } };
    }
    const binding = { scope_id: world.person.scope_id, principal_id: world.person.principal_id };
    if (path === '/v1/world-app/sources/prepare') {
      if (body.calendar) {
        return { status: 'source_history_requires_confirmation', request: null, history_suggestion: { status: 'suggested', working_dates: [],
          history: { start_at: '2026-10-22T16:00:00+00:00', end_at: null, time_zone: body.calendar.time_zone, calendar_reference: body.calendar.reference } } };
      }
      return { status: 'source_choice_requires_confirmation', request: { interface_version: 'tkos.world-app-sources/0.1', binding,
        choice: body.choice, request_key: `source-choice:${randomUUID()}`, digest: 'b'.repeat(64) } };
    }
    if (path === '/v1/world-app/sources' && method === 'POST') {
      submissions.push(body);
      const selection = { selection_id: randomUUID(), version: 1, status: 'active', binding, choice: body.request.choice,
        confirmation: body.confirmation, authorization_basis: 'reported_component_window' };
      selections.set(selection.selection_id, selection);
      return { selection };
    }
    if (path === '/v1/world-app/sources' && method === 'GET') return { items: [...selections.values()], next_cursor: null };
    const run = path.match(/^\/v1\/world-app\/sources\/([0-9a-f-]{36})\/runs$/);
    if (run && method === 'POST') {
      const selection = selections.get(run[1]);
      return { run: { ...body, selection_id: selection.selection_id, selection_version: selection.version, binding } };
    }
    if (run) return { last_complete_check_at: new Date().toISOString(), latest_observation: null };
    const read = path.match(/^\/v1\/world-app\/sources\/([0-9a-f-]{36})$/);
    if (read && selections.has(read[1])) return { selection: selections.get(read[1]) };
    return null;
  };
  return { handle, submissions, selections };
}

test('a new member sets up capture entirely in the window: one browser login, a source, their tasks and a start date', { timeout: 120000 }, async t => {
  const temporary = await mkdtemp(join(tmpdir(), 'world-native-smoke-'));
  const profile = join(temporary, 'profile');
  const home = join(temporary, 'home');
  const sessions = join(home, '.codex', 'sessions', '2026', '11', '03');
  await mkdir(sessions, { recursive: true });
  const at = new Date(Date.now() - 1000).toISOString();
  await writeFile(join(sessions, 'rollout-synthetic.jsonl'), [{ type: 'session_meta', timestamp: at, payload: { id: 'synthetic-session' } },
    { type: 'event_msg', timestamp: at, payload: { type: 'task_complete', turn_id: 'turn-a', last_agent_message: 'RAW_SYNTHETIC_CONTENT_STAYS_LOCAL' } }]
    .map(row => JSON.stringify(row)).join('\n') + '\n');
  let sources;
  const world = await syntheticWorld(t, { source: (...args) => sources.handle(...args) });
  sources = syntheticSources(world);
  const updateServer = createServer((_request, response) => { response.writeHead(503); response.end('Synthetic unavailable update feed.'); });
  await new Promise(resolve => updateServer.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => updateServer.close(resolve)));
  const updateFeed = `http://127.0.0.1:${updateServer.address().port}/unavailable`;
  const packaged = process.env.CAPTURE_TEST_APP;
  const executablePath = packaged || electronPath;
  let args = [...(packaged ? [] : [root]), `--user-data-dir=${profile}`, `--world-origin=${world.origin}`, `--capture-home=${home}`];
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
    args = [`--user-data-dir=${profile}`, `--capture-home=${home}`];
  }
  const application = await electron.launch({ executablePath, args, timeout: 20000 });
  let output = '';
  for (const stream of [application.process().stdout, application.process().stderr]) stream?.on('data', chunk => { output += chunk; });
  const page = await application.firstWindow();
  try {
    await page.getByRole('heading', { name: '设置本机采集' }).waitFor();
    const first = await page.evaluate(() => window.worldCapture.state());
    assert.equal(first.account.test, true);
    assert.equal(first.account.origin, world.origin);
    const isolation = await page.evaluate(() => ({ node: typeof process, require: typeof require, bridge: typeof window.worldCapture.state }));
    assert.deepEqual(isolation, { node: 'undefined', require: 'undefined', bridge: 'function' });
    // Before login nothing in the source steps can be chosen.
    assert.equal(await page.getByRole('button', { name: '确认并开始采集' }).isDisabled(), true);
    assert.equal(world.calls.some(call => call.path.startsWith('/v1/world')), false);

    // Only the system browser is substituted; IPC, OAuth, OS store, renderer and the person's world reads are real.
    await application.evaluate(({ shell }) => { shell.openExternal = async url => { await fetch(url); }; });
    const started = Date.now();
    await page.getByRole('button', { name: '连接 world' }).click();
    await page.getByText('合成测试成员 · synthetic-company', { exact: true }).waitFor();
    const [token] = world.tokens.keys();
    assert.ok(token);
    const metadata = JSON.parse(await readFile(join(profile, 'capture-test/account.json'), 'utf8'));
    assert.equal(metadata.namespace, 'test');
    const settings = JSON.parse(await readFile(join(profile, 'capture-test/settings.json'), 'utf8'));
    assert.equal(world.clients.get(metadata.client_id).client_name, `world-local-capture/${settings.device_id}`);
    if (['darwin', 'win32'].includes(process.platform)) assert.equal(await stored(metadata), true);

    // Step 2: the default folders are only checked for existence.
    assert.equal(await page.getByRole('radio', { name: /Codex/ }).isChecked(), true);
    await page.getByText('在默认位置找到', { exact: true }).waitFor();
    assert.equal(await page.getByRole('radio', { name: /Claude Code/ }).isDisabled(), true);
    // Step 3: the person's in-progress Tasks and Missions, all selected; another person's Task is not listed.
    await page.getByText('你负责的 2 个进行中任务，已选 2 个', { exact: true }).waitFor();
    await page.getByText('送到 synthetic-company，公司成员可见。', { exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: '确认并开始采集' }).isDisabled(), true);
    for (const name of ['周一', '周二', '周三', '周四', '周五']) await page.getByRole('button', { name, exact: true }).click();
    await page.getByText('最近 7 个工作日，可改', { exact: true }).waitFor();
    const tz = await page.evaluate(() => Intl.DateTimeFormat().resolvedOptions().timeZone);
    const calendar = world.calls.filter(call => call.path === '/v1/world-app/sources/prepare').map(call => JSON.parse(call.raw)).at(-1).calendar;
    assert.deepEqual(calendar.working_weekdays, [1, 2, 3, 4, 5]);
    assert.equal(calendar.time_zone, tz);
    assert.equal(await page.locator('#start-date').inputValue(),
      new Intl.DateTimeFormat('en-CA', { timeZone: tz }).format(new Date('2026-10-22T16:00:00Z')));
    assert.equal(await page.getByRole('button', { name: '确认并开始采集' }).isDisabled(), false);
    if (process.env.CAPTURE_SCREENSHOTS) await page.screenshot({ path: join(process.env.CAPTURE_SCREENSHOTS, 'first-run.png') });
    await page.getByRole('button', { name: '确认并开始采集' }).click();

    // One click is the person's consent: the component prepares and submits it itself, then capture runs.
    await capturing(page, world, 8000);
    const elapsed = Date.now() - started;
    assert.ok(elapsed < 60000, `setup took ${elapsed} ms`);
    assert.equal(sources.submissions.length, 1);
    const [submission] = sources.submissions;
    assert.equal(submission.confirmation.mode, 'component_window');
    assert.match(submission.confirmation.text, /确认并开始采集/);
    assert.equal(submission.request.choice.target_task_ids.length, 1);
    assert.equal(submission.request.choice.target_mission_ids.length, 1);
    assert.equal(submission.request.choice.read_evidence.kind, 'own_material');
    assert.equal((await page.locator('#line-detail').textContent()).includes('Codex · 记到 2 个任务'), true);
    // Background rounds handle waiting extraction on macOS, so the line stays green and only says it is waiting.
    if (process.platform === 'darwin') await page.getByText(/条等下次用 Codex 时整理/).waitFor();
    const saved = JSON.parse(await readFile(join(profile, 'capture-test/settings.json'), 'utf8'));
    assert.equal(saved.capture_enabled, true);
    assert.equal(saved.location.root, join(home, '.codex', 'sessions'));
    assert.equal(Object.keys(saved).some(key => /token|credential/i.test(key)), false);

    // Daily: one status line and five settings; no UUID, source id or format name on screen; one screen, no scrolling.
    const visible = await page.locator('body').innerText();
    for (const hidden of [saved.device_id, saved.selection_id, submission.request.choice.source.source_id, 'codex-rollout-jsonl', token]) {
      assert.equal(visible.includes(hidden), false, hidden);
    }
    for (const name of ['采集来源', '记到的任务', '开机时在后台运行', '账号']) await page.getByText(name, { exact: true }).waitFor();
    await page.getByRole('button', { name: '停止采集' }).waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollHeight <= window.innerHeight), true);
    const shot = name => process.env.CAPTURE_SCREENSHOTS ? page.screenshot({ path: join(process.env.CAPTURE_SCREENSHOTS, `${name}.png`) }) : null;
    await shot('daily');

    // The login expires: the line becomes the reason and one button; one click restores capture with the same source.
    world.respond(401);
    await page.evaluate(() => window.worldCapture.retry());
    await page.getByText('采集已暂停：登录到期', { exact: true }).waitFor();
    await shot('login-required');
    // Deletion is confirmed only after the OS store has removed the target.
    await stateUntil(page, state => state.account.message.includes('本机保存的凭证已删除'));
    if (['darwin', 'win32'].includes(process.platform)) await gone(metadata);
    world.respond(200);
    await page.locator('#line-action').filter({ hasText: '重新连接' }).click();
    // A Windows installation writes the new credential through its PowerShell bridge, which can take a while.
    await stateUntil(page, state => state.enabled && state.account.status === 'connected', 60000).catch(async error => {
      const state = await page.evaluate(() => window.worldCapture.state());
      throw new Error(`${error.message} line=${await page.locator('#line-title').textContent()} account=${state.account.status}`
        + ` failure=${state.account.failure} capture=${state.status}/${state.capture_enabled} calls=${JSON.stringify(world.calls.slice(-8).map(call => [call.method, call.path]))}`);
    });
    await capturing(page, world);
    const again = JSON.parse(await savedLogin(join(profile, 'capture-test/account.json')));
    assert.equal(again.client_id, metadata.client_id);
    assert.equal(world.calls.filter(call => call.path === '/register').length, 1);
    const after = JSON.parse(await readFile(join(profile, 'capture-test/settings.json'), 'utf8'));
    assert.equal(after.selection_id, saved.selection_id);
    assert.equal(sources.submissions.length, 1);

    // Changing the source offers to keep the confirmed choice; keeping it only re-points the folder, with no new
    // confirmation sent to world.
    await page.getByRole('button', { name: '修改' }).click();
    await page.getByRole('heading', { name: '设置本机采集' }).waitFor();
    assert.equal(await page.getByRole('radio', { name: /沿用当前设置/ }).isChecked(), true);
    await page.getByRole('button', { name: '确认并开始采集' }).click();
    await stateUntil(page, state => state.enabled && state.selection_id === saved.selection_id);
    await capturing(page, world);
    assert.equal(sources.submissions.length, 1);

    await page.getByRole('button', { name: '断开' }).click();
    await page.getByText('已停止采集并删除本机保存的组件凭证。', { exact: true }).waitFor();
    await stateUntil(page, state => state.account.revocation === '本机交还的凭证已在 world 服务端吊销。');
    if (['darwin', 'win32'].includes(process.platform)) await gone(again);
    assert.deepEqual(world.valid(), []);
    const kept = JSON.parse(await readFile(join(profile, 'capture-test/account.json'), 'utf8'));
    assert.deepEqual(Object.keys(kept).sort(), ['client_id', 'device_id', 'format', 'issuer', 'namespace']);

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
    await page.getByRole('heading', { name: '设置本机采集' }).waitFor();
    // Setup is incomplete, so the window opens by itself.
    assert.equal(await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].isVisible()), true);
    assert.equal((await page.evaluate(() => window.worldCapture.state())).open_at_login, true);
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
