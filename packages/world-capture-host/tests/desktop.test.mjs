import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createServer } from 'node:http';
import { randomUUID } from 'node:crypto';
import { mkdtemp, readFile, readdir, realpath, rm, mkdir, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import zlib from 'node:zlib';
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

const progressing = () => [{ id: randomUUID(), type: 'Task', title: '合成任务一', mine: true }, { id: randomUUID(), type: 'Task', title: '别人的任务', mine: false },
  { id: randomUUID(), type: 'Mission', title: '合成 Mission', mine: true }];

// Objects default to in progress; a test may give each its own lifecycle state and change who is responsible.
function syntheticSources(world, tasks = progressing()) {
  const selections = new Map();
  const submissions = [];
  const handle = (path, method, body, query) => {
    if (path === '/v1/world/objects' && method === 'GET') {
      return { items: tasks.filter(item => item.type === query.get('type')).map(item => ({ object_id: item.id,
        lifecycle: { status: item.status ?? 'in_progress', display_name: item.display_name ?? '进行中' } })), next_cursor: null };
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
  return { handle, submissions, selections, tasks };
}

// The window against a synthetic world, logged in through the real browser flow; close() disconnects and removes the
// test credential before the world goes away.
async function connectedWindow(t, { tasks, prepare = async () => {} } = {}) {
  const temporary = await mkdtemp(join(tmpdir(), 'world-native-window-'));
  const profile = join(temporary, 'profile');
  const home = join(temporary, 'home');
  await mkdir(join(home, '.codex', 'sessions'), { recursive: true });
  let sources;
  const world = await syntheticWorld(t, { source: (...args) => sources.handle(...args) });
  sources = syntheticSources(world, tasks);
  await prepare({ world, sources, profile, home });
  const application = await electron.launch({ executablePath: electronPath,
    args: [root, `--user-data-dir=${profile}`, `--world-origin=${world.origin}`, `--capture-home=${home}`], timeout: 20000 });
  const page = await application.firstWindow();
  const close = async () => {
    await page.evaluate(() => window.worldCapture.disconnect()).catch(() => {});
    await application.close();
    await rm(temporary, { recursive: true, force: true });
  };
  try {
    await page.getByRole('heading', { name: '设置本机采集' }).waitFor();
    await application.evaluate(({ shell }) => { shell.openExternal = async url => { await fetch(url); }; });
    await page.getByRole('button', { name: '连接 world' }).click();
    await stateUntil(page, state => state.account.status === 'connected' && !!state.person);
  } catch (error) { await close(); throw error; }
  return { application, page, world, sources, profile, home, close };
}

const shot = (page, name) => process.env.CAPTURE_SCREENSHOTS ? page.screenshot({ path: join(process.env.CAPTURE_SCREENSHOTS, `${name}.png`) }) : null;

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
    // Only sessions exists in this home: the window still names both folders, as the confirmation will, and says what
    // happens when the archive appears.
    await page.getByText('读取 sessions 和 archived_sessions 两个文件夹里的会话，包括压缩过的（.jsonl.zst）。archived_sessions 现在还没有，有了之后重启本组件才会一起读。', { exact: true }).waitFor();
    await page.getByText('点确认即本人同意：读取本机 Codex 会话（Codex 数据目录（$CODEX_HOME，默认 ~/.codex）下的 sessions 和 archived_sessions 两个文件夹，包括压缩过的 .jsonl.zst 会话文件），进展记到这些任务。', { exact: true }).waitFor();
    assert.equal(await page.getByRole('radio', { name: /Claude Code/ }).isDisabled(), true);
    // Step 3: the person's open Tasks and Missions, all selected; another person's Task is not listed.
    await page.getByText('你负责的 2 个未关闭任务，已选 2 个', { exact: true }).waitFor();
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
    assert.match(submission.confirmation.text, /读取本机 Codex 会话（Codex 数据目录（\$CODEX_HOME，默认 ~\/\.codex）下的 sessions 和 archived_sessions 两个文件夹，包括压缩过的 \.jsonl\.zst 会话文件），从 /);
    assert.equal(submission.confirmation.text.includes(home), false, 'the confirmation names folders, not the person\'s paths');
    assert.equal(submission.request.choice.target_task_ids.length, 1);
    assert.equal(submission.request.choice.target_mission_ids.length, 1);
    assert.equal(submission.request.choice.read_evidence.kind, 'own_material');
    assert.equal((await page.locator('#line-detail').textContent()).includes('Codex · 记到 2 个任务'), true);
    // Background rounds handle waiting extraction on macOS, so the line stays green and only says it is waiting.
    if (process.platform === 'darwin') await page.getByText(/等下次用 Codex 时整理/).waitFor();
    // The green line always carries the backlog, whether or not background rounds handle it.
    await page.getByText(/已采到 \d+ 条 · 待整理 \d+ · 已送出 0（含判为无需写入的）/).waitFor();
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
    await shot(page, 'daily');

    // The login expires: the line becomes the reason and one button; one click restores capture with the same source.
    world.respond(401);
    await page.evaluate(() => window.worldCapture.retry());
    await page.getByText('采集已暂停：登录到期', { exact: true }).waitFor();
    await shot(page, 'login-required');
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

test('the Codex row names both folders and compressed files, and a compressed archived session is read in the window\'s own Node', { timeout: 120000 }, async t => {
  const at = new Date(Date.now() - 1000).toISOString();
  const session = (id, turn) => [{ type: 'session_meta', timestamp: at, payload: { id } },
    { type: 'event_msg', timestamp: at, payload: { type: 'task_complete', turn_id: turn, last_agent_message: 'RAW_SYNTHETIC_CONTENT_STAYS_LOCAL' } }]
    .map(row => JSON.stringify(row)).join('\n') + '\n';
  const opened = await connectedWindow(t, { prepare: async ({ home }) => {
    const codex = join(home, '.codex');
    await mkdir(join(codex, 'sessions', '2026', '11', '03'), { recursive: true });
    await mkdir(join(codex, 'archived_sessions'));
    await writeFile(join(codex, 'sessions', '2026', '11', '03', 'rollout-a.jsonl'), session('synthetic-a', 'turn-a'));
    await writeFile(join(codex, 'archived_sessions', 'rollout-b.jsonl.zst'), zlib.zstdCompressSync(Buffer.from(session('synthetic-b', 'turn-b'))));
  } });
  const { application, page, sources, home } = opened;
  try {
    await page.getByText('读取 sessions 和 archived_sessions 两个文件夹里的会话，包括压缩过的（.jsonl.zst）。', { exact: true }).waitFor();
    await page.getByText('点确认即本人同意：读取本机 Codex 会话（Codex 数据目录（$CODEX_HOME，默认 ~/.codex）下的 sessions 和 archived_sessions 两个文件夹，包括压缩过的 .jsonl.zst 会话文件），进展记到这些任务。', { exact: true }).waitFor();
    assert.equal((await page.locator('body').innerText()).includes(home), false, 'step 2 shows folder names, not the person\'s paths');
    await shot(page, 'step2-codex-folders');
    // A folder picked under 「其他位置…」 is read alone, and the sentence beside the button says so.
    const custom = join(home, 'my-codex-sessions');
    await mkdir(custom);
    await page.getByRole('button', { name: '其他位置…' }).click();
    await application.evaluate(({ dialog }, picked) => { dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [picked] }); }, custom);
    await page.getByRole('button', { name: '选择位置' }).click();
    await page.getByText(`已选：${custom}`, { exact: true }).waitFor();
    await page.getByText('点确认即本人同意：读取本机 Codex 会话（你选的那个文件夹，包括压缩过的 .jsonl.zst 会话文件），进展记到这些任务。', { exact: true }).waitFor();
    await shot(page, 'step2-codex-picked');
    // Back to the default location, then confirm: both entries wait for extraction, one of them inside a .zst.
    await page.getByRole('radio', { name: /Codex/ }).check();
    for (const name of ['周一', '周二', '周三', '周四', '周五']) await page.getByRole('button', { name, exact: true }).click();
    await page.getByText('最近 7 个工作日，可改', { exact: true }).waitFor();
    await page.getByRole('button', { name: '确认并开始采集' }).click();
    const state = await stateUntil(page, view => view.enabled && view.extraction?.pending === 2);
    assert.equal(state.also_locations.length, 1);
    assert.equal(basename(state.also_locations[0]), 'archived_sessions');
    assert.match(sources.submissions[0].confirmation.text, /sessions 和 archived_sessions 两个文件夹，包括压缩过的 \.jsonl\.zst 会话文件/);
    t.diagnostic(`Node in this Electron: ${await application.evaluate(() => process.versions.node)}`);
  } finally { await opened.close(); }
});

test('an established Mission the person leads is listed with its state, can be ticked, and capture starts on it', { timeout: 60000 }, async t => {
  const mission = { id: randomUUID(), type: 'Mission', title: '企业经营 Context 建模（合成）', mine: true, status: 'established', display_name: '已成立' };
  const opened = await connectedWindow(t, { tasks: [mission] });
  const { page, sources } = opened;
  try {
    await page.getByText('你负责的 1 个未关闭任务，已选 1 个', { exact: true }).waitFor();
    await page.getByRole('button', { name: '查看 / 修改' }).click();
    const entry = page.locator('#targets li', { hasText: mission.title });
    assert.equal(await entry.locator('.state').textContent(), '已成立');
    assert.equal(await entry.getByRole('checkbox').isChecked(), true);
    for (const name of ['周一', '周二', '周三', '周四', '周五']) await page.getByRole('button', { name, exact: true }).click();
    await page.getByText('最近 7 个工作日，可改', { exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: '确认并开始采集' }).isDisabled(), false);
    await shot(page, 'targets-established');
    await page.getByRole('button', { name: '确认并开始采集' }).click();
    await stateUntil(page, state => state.capture_enabled && !!state.selection_id);
    assert.deepEqual(sources.submissions.map(item => item.request.choice.target_mission_ids), [[mission.id]]);
    assert.deepEqual(sources.submissions[0].request.choice.target_task_ids, []);
  } finally { await opened.close(); }
});

test('with nothing open to record on, step 3 says why and what to do, and reads again once the person is made responsible', { timeout: 60000 }, async t => {
  const others = { id: randomUUID(), type: 'Mission', title: '别人负责的 Mission', mine: false, status: 'established', display_name: '已成立' };
  const closed = { id: randomUUID(), type: 'Task', title: '已关闭的任务', mine: true, status: 'closed', display_name: '已关闭' };
  const opened = await connectedWindow(t, { tasks: [others, closed] });
  const { page } = opened;
  try {
    await page.getByText('你还没有负责的、没关闭的 Task 或 Mission', { exact: true }).waitFor();
    assert.match(await page.locator('#targets-empty').innerText(), /成为某个 Task 或 Mission 的负责人，或请上级把任务指派给你/);
    for (const name of ['周一', '周二', '周三']) await page.getByRole('button', { name, exact: true }).click();
    await page.getByText('最近 7 个工作日，可改', { exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: '确认并开始采集' }).isDisabled(), true);
    await shot(page, 'targets-none');
    others.mine = true;
    await page.getByRole('button', { name: '重新读取' }).click();
    await page.getByText('你负责的 1 个未关闭任务，已选 1 个', { exact: true }).waitFor();
    assert.equal(await page.locator('#targets-empty').isHidden(), true);
    assert.equal(await page.getByRole('button', { name: '确认并开始采集' }).isDisabled(), false);
  } finally { await opened.close(); }
});

test('settings an earlier window built on an Agent\'s one-session choice pause after upgrading and ask only for step 3 again', { timeout: 60000 }, async t => {
  const agent = randomUUID();
  let state;
  const opened = await connectedWindow(t, { prepare: async ({ world, sources, profile, home }) => {
    const projects = join(home, '.claude', 'projects');
    await mkdir(projects, { recursive: true });
    const source_id = 'synthetic-codex-world-01a1';
    sources.selections.set(agent, { selection_id: agent, version: 1, status: 'active',
      binding: { scope_id: world.person.scope_id, principal_id: world.person.principal_id },
      confirmation: { mode: 'current_dialogue', decision: 'confirm' }, authorization_basis: 'reported_current_dialogue',
      choice: { source: { adapter: 'work-increment/0.1', source_id, locator: `local-capture:${source_id}` }, version_scope: 'authorized_increments',
        target_task_ids: [], target_mission_ids: [sources.tasks[2].id], audience: 'current_scope_members',
        read_evidence: { kind: 'own_material', reference: 'codex-session:synthetic-01a1' },
        transfer_evidence: { kind: 'own_material', reference: 'codex-session:synthetic-01a1' },
        history: { start_at: '2026-10-26T16:00:00Z', end_at: null, time_zone: 'Asia/Shanghai' } } });
    // What 0.1.4 left after applying that choice to the Claude Code folder: capture on, entries waiting, a checkpoint.
    state = join(profile, 'capture-test');
    await mkdir(state, { recursive: true });
    await writeFile(join(state, 'settings.json'), JSON.stringify({ format: 'world-capture-host/1', device_id: randomUUID(),
      location: { root: projects, canonical_root: await realpath(projects) }, source_format: 'claude-session-jsonl/1',
      selection_id: agent, capture_enabled: true, open_at_login: true }));
    for (const name of [`extraction-${agent}.json`, `source-${agent}.json`]) await writeFile(join(state, name), '{}');
  } });
  const { page, world, sources } = opened;
  try {
    await page.getByText(/之前用的是在 Agent 里确认的设置，它不覆盖这里要读的内容/).waitFor();
    const paused = await page.evaluate(() => window.worldCapture.state());
    assert.deepEqual([paused.status, paused.enabled, paused.capture_enabled, paused.selection_id], ['reconfirm_required', false, false, null]);
    // The folder and kind of session are kept; nothing offers to keep the Agent's choice.
    assert.equal(await page.getByRole('radio', { name: /Claude Code/ }).isChecked(), true);
    assert.equal(await page.locator('#reuse-choice').isHidden(), true);
    assert.equal(await page.getByRole('radio', { name: /沿用/ }).count(), 0);
    await page.getByText('你负责的 2 个未关闭任务，已选 2 个', { exact: true }).waitFor();
    const saved = JSON.parse(await readFile(join(state, 'settings.json'), 'utf8'));
    assert.deepEqual([saved.selection_id, saved.capture_enabled, saved.source_format], [null, false, 'claude-session-jsonl/1']);
    assert.deepEqual((await readdir(state)).filter(name => name.includes(agent)), []);
    assert.equal(world.calls.some(call => call.method === 'POST' && /\/(imports|runs|revoke)$/.test(call.path)), false);
    await shot(page, 'reconfirm');

    for (const name of ['周一', '周二', '周三', '周四', '周五']) await page.getByRole('button', { name, exact: true }).click();
    await page.getByText('最近 7 个工作日，可改', { exact: true }).waitFor();
    await page.getByRole('button', { name: '确认并开始采集' }).click();
    await stateUntil(page, view => view.capture_enabled && !!view.selection_id);
    const [submission] = sources.submissions;
    assert.equal(submission.confirmation.mode, 'component_window');
    assert.match(submission.request.choice.source.source_id, /^local-capture-claude-/);
    assert.equal(world.calls.some(call => call.path === `/v1/world-app/sources/${agent}/revoke`), false);
  } finally { await opened.close(); }
});

test('a Codex setting confirmed before the archive was read keeps capturing without it, the window says how to add it, and confirming again reads it', { timeout: 90000 }, async t => {
  const at = new Date(Date.now() - 1000).toISOString();
  const session = (id, turn) => [{ type: 'session_meta', timestamp: at, payload: { id } },
    { type: 'event_msg', timestamp: at, payload: { type: 'task_complete', turn_id: turn, last_agent_message: 'RAW_SYNTHETIC_CONTENT_STAYS_LOCAL' } }]
    .map(row => JSON.stringify(row)).join('\n') + '\n';
  const old = randomUUID();
  const device = randomUUID();
  const opened = await connectedWindow(t, { prepare: async ({ world, sources, profile, home }) => {
    const codex = join(home, '.codex');
    await mkdir(join(codex, 'archived_sessions'), { recursive: true });
    await writeFile(join(codex, 'sessions', 'rollout-a.jsonl'), session('synthetic-a', 'turn-a'));
    await writeFile(join(codex, 'archived_sessions', 'rollout-b.jsonl.zst'), zlib.zstdCompressSync(Buffer.from(session('synthetic-b', 'turn-b'))));
    const source_id = `local-capture-codex-${device}`;
    // What 0.1.4 stored for the default location: the window's own confirmation, in words that name no folder.
    sources.selections.set(old, { selection_id: old, version: 1, status: 'active',
      binding: { scope_id: world.person.scope_id, principal_id: world.person.principal_id },
      confirmation: { mode: 'component_window', decision: 'confirm', text: '在 World Capture 窗口点了「确认并开始采集」：读取本机 Codex 会话，从 2026-10-27 起把必要进展送到 synthetic-company（公司成员可见），记到所选 1 个任务。' },
      authorization_basis: 'reported_component_window',
      choice: { source: { adapter: 'work-increment/0.1', source_id, locator: `local-capture:${source_id}` }, version_scope: 'authorized_increments',
        target_task_ids: [sources.tasks[0].id], audience: 'current_scope_members',
        read_evidence: { kind: 'own_material', reference: `world-capture:window/${device}/read` },
        transfer_evidence: { kind: 'own_material', reference: `world-capture:window/${device}/transfer` },
        history: { start_at: '2026-10-26T16:00:00Z', end_at: null, time_zone: 'Asia/Shanghai' } } });
    const state = join(profile, 'capture-test');
    await mkdir(state, { recursive: true });
    const sessions = join(codex, 'sessions');
    await writeFile(join(state, 'settings.json'), JSON.stringify({ format: 'world-capture-host/1', device_id: device,
      location: { root: sessions, canonical_root: await realpath(sessions) }, source_format: 'codex-rollout-jsonl/1',
      selection_id: old, capture_enabled: true, open_at_login: true, workdays: [1, 2, 3, 4, 5] }));
  } });
  const { page, sources } = opened;
  try {
    await capturing(page, opened.world);
    const running = await page.evaluate(() => window.worldCapture.state());
    assert.deepEqual([running.status === 'reconfirm_required', running.enabled, running.selection_id], [false, true, old], 'nothing pauses');
    assert.deepEqual(running.also_locations, [], 'only the confirmed folder is read');
    const hint = page.locator('#archive-hint');
    await hint.waitFor();
    assert.equal(await hint.textContent(), '现在只读 sessions 文件夹，不含 archived_sessions。要连 archived_sessions 里的会话一起读，请点「修改」，在第 3 步选「在这里重新选」并确认。');
    await shot(page, 'archive-hint-daily');
    await page.getByRole('button', { name: '修改' }).click();
    await page.getByText('沿用当前设置只读 sessions 文件夹，不含 archived_sessions。要一起读，请选「在这里重新选」并确认。', { exact: true }).waitFor();
    await page.getByText('点确认：沿用原来的确认，读取范围和任务都不变。', { exact: true }).waitFor();
    await shot(page, 'archive-hint-step3');
    await page.getByRole('radio', { name: /在这里重新选/ }).check();
    assert.equal(await page.locator('#archive-hint-setup').isHidden(), true);
    await page.getByText('点确认即本人同意：读取本机 Codex 会话（Codex 数据目录（$CODEX_HOME，默认 ~/.codex）下的 sessions 和 archived_sessions 两个文件夹，包括压缩过的 .jsonl.zst 会话文件），进展记到这些任务。', { exact: true }).waitFor();
    await page.getByText('最近 7 个工作日，可改', { exact: true }).waitFor();
    await page.getByRole('button', { name: '确认并开始采集' }).click();
    const reading = await stateUntil(page, view => view.enabled && view.selection_id !== old && view.also_locations.length === 1);
    assert.equal(basename(reading.also_locations[0]), 'archived_sessions');
    assert.match(sources.submissions.at(-1).confirmation.text, /sessions 和 archived_sessions 两个文件夹/);
    assert.equal(reading.archive_hint, null);
    await capturing(page, opened.world);
    assert.equal(await page.locator('#archive-hint').isHidden(), true);
  } finally { await opened.close(); }
});

test('「其他位置…」 offers one Grok; it finds updates.jsonl itself and explains why chat_history.jsonl alone cannot be captured', { timeout: 60000 }, async t => {
  let history;
  let sessions;
  const opened = await connectedWindow(t, { prepare: async ({ home }) => {
    history = join(home, 'grok-export');
    sessions = join(home, 'grok-sessions');
    for (const folder of [history, sessions]) await mkdir(join(folder, 'session-1'), { recursive: true });
    await writeFile(join(history, 'session-1', 'chat_history.jsonl'), '{}\n');
    await writeFile(join(sessions, 'session-1', 'chat_history.jsonl'), '{}\n');
    await writeFile(join(sessions, 'session-1', 'updates.jsonl'), '{}\n');
  } });
  const { application, page } = opened;
  const pick = path => application.evaluate(({ dialog }, picked) => {
    dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [picked] });
  }, path);
  try {
    await page.getByRole('button', { name: '其他位置…' }).click();
    const options = await page.locator('#other-format option').allTextContents();
    assert.deepEqual(options, ['Codex', 'Claude Code', 'Grok']);
    await page.locator('#other-format').selectOption({ label: 'Grok' });
    await pick(history);
    await page.getByRole('button', { name: '选择位置' }).click();
    // The reason shows in step 2, next to the picker, and nothing is remembered as the location.
    await page.locator('#other-path', { hasText: /只找到 chat_history\.jsonl：这个文件没有逐条时间，不能采集/ }).waitFor();
    assert.equal(await page.getByRole('radio', { name: /Codex/ }).isChecked(), true);
    await shot(page, 'grok-history-only');
    await pick(sessions);
    await page.getByRole('button', { name: '选择位置' }).click();
    await page.getByText(`已选：${sessions}`, { exact: true }).waitFor();
    assert.equal(await page.getByRole('radio', { name: /Codex/ }).isChecked(), false);
  } finally { await opened.close(); }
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
