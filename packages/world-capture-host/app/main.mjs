import { app, autoUpdater, BrowserWindow, clipboard, dialog, ipcMain, Menu, nativeImage, Notification, shell, Tray } from 'electron';
import { existsSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { removeLocalLogin, WorldAccount } from '../account.mjs';
import { runtimeConnection } from '../connection.mjs';
import { CaptureHost, defaultLocations, formats, grokLocation, messages } from '../host.mjs';
import { Updates } from '../updates.mjs';

const here = dirname(fileURLToPath(import.meta.url));
// Tests use a disposable profile; production uses Electron's per-user application directory.
const profile = app.commandLine.getSwitchValue('user-data-dir');
if (profile) app.setPath('userData', profile);
// A loopback (test) world keeps its own state directory and store names, apart from the product's.
const stateDirectory = test => join(app.getPath('userData'), test ? 'capture-test' : 'capture');
// Statuses the person must act on themselves; the system notification stands in until Feishu reminders are connected.
const reminders = {
  login_required: ['world 登录已失效，采集已暂停', '点此重新连接 world，完成后自动恢复采集。'],
  permission_denied: ['来源授权已变化，采集已暂停', '点此打开设置，核对来源选择与本人权限。'],
  source_location_changed: ['来源位置已变化，采集已暂停', '点此打开设置，重新选择采集位置。'],
};
// A plain disk drawn in code: a macOS template image for the menu bar, the brand colour in the Windows tray.
function trayIcon() {
  const image = nativeImage.createEmpty();
  for (const scaleFactor of [1, 2]) {
    const size = 16 * scaleFactor;
    const pixels = Buffer.alloc(size * size * 4);
    for (let y = 0; y < size; y += 1) for (let x = 0; x < size; x += 1) {
      const distance = Math.hypot(x + 0.5 - size / 2, y + 0.5 - size / 2);
      const alpha = Math.round(255 * Math.min(Math.max(size * 0.4 - distance, 0), 1));
      pixels.set([0x6b, 0x54, 0x18, alpha], (y * size + x) * 4);
    }
    image.addRepresentation({ scaleFactor, width: size, height: size, buffer: nativeImage.createFromBitmap(pixels, { width: size, height: size }).toPNG() });
  }
  image.setTemplateImage(true);
  return image;
}
// Squirrel runs the app with --squirrel-uninstall before removing it: delete this component's stored logins first.
if (process.platform === 'win32' && process.argv[1] === '--squirrel-uninstall') {
  for (const test of [false, true]) await removeLocalLogin(stateDirectory(test)).catch(() => {});
}
const { default: squirrelStartup } = await import('electron-squirrel-startup');
if (squirrelStartup) app.quit();
else if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.setAppUserModelId('com.squirrel.WorldCapture.WorldCapture');
  app.whenReady().then(async () => {
    const page = pathToFileURL(join(here, 'index.html')).href;
    const release = JSON.parse(await readFile(join(here, 'release.json'), 'utf8'));
    // Packaged builds take the world only from their release.json. Unpackaged development runs may name a loopback
    // test world on the command line; a loopback world (also from a test-rewritten release.json) uses the test store
    // names and the test state directory.
    const isLoopback = value => typeof value === 'string' && /^http:\/\/127\.0\.0\.1:[0-9]{1,5}$/.test(value);
    const requested = app.isPackaged ? null : app.commandLine.getSwitchValue('world-origin');
    const configured = isLoopback(requested) ? requested : release.world_origin ?? null;
    const loopback = isLoopback(configured);
    const origin = loopback ? configured : configured && new URL(configured).protocol === 'https:' ? new URL(configured).origin : null;
    const directory = stateDirectory(loopback);
    // Test runs (unpackaged, or a packaged copy pointed at a loopback test world) may put the default session folders
    // in a disposable home; a build for a real world always uses the person's own home.
    const home = (!app.isPackaged || loopback) && app.commandLine.getSwitchValue('capture-home') || homedir();
    const window = new BrowserWindow({ width: 460, height: 660, minWidth: 400, minHeight: 520, show: false,
      title: 'world 本机采集', backgroundColor: '#eff5f8',
      webPreferences: { preload: join(here, 'preload.cjs'), contextIsolation: true, sandbox: true, nodeIntegration: false } });
    let tray;
    const notify = () => {
      if (!window.isDestroyed()) window.webContents.send('capture:changed');
      // The tray exists once the host and account are open.
      if (!tray) return;
      tray.setContextMenu(trayMenu());
      applyLoginItem();
      remind();
    };
    let host;
    let account;
    let startupFailed = false;
    // The token stays in this main process: read from the OS store on demand, never sent over IPC.
    const connection = origin ? runtimeConnection({ origin, credential: () => account.credential(),
      onLoginRequired: () => account.loginRequired() }) : null;
    try {
      host = await CaptureHost.open({ directory, version: app.getVersion(), connection, onChange: notify, locations: defaultLocations({ home }) });
      account = await WorldAccount.open({ directory, origin, device_id: host.settings.device_id, namespace: loopback ? 'test' : 'production',
        onChange: notify, onExpired: () => { void host.stop().then(() => host.changed('login_required')); } });
    } catch (error) {
      // Maintainer diagnostics on stderr only; the window shows a fixed message.
      process.stderr.write(`World Capture state could not be opened: ${error?.stack ?? error}\n`);
      startupFailed = true;
    }
    const updates = new Updates({ updater: autoUpdater, feed: release.update_feed, internalTrial: release.internal_trial === true, host, onChange: notify });
    const capture = () => {
      const view = host.view();
      // The library reports a login lost during capture as unavailable authorization; the account knows it was the login.
      return !view.enabled && account.view().status === 'login_required' ? { ...view, status: 'login_required', message: messages.login_required } : view;
    };
    const state = () => startupFailed ? { startup_failed: true, message: '无法读取组件设置，采集未启动。原配置与进度已保留，请联系维护方恢复。',
      version: app.getVersion(), updates: updates.view() } : { ...capture(), account: account.view(), updates: updates.view() };
    // Only the configured world's own authorization page is handed to the system browser.
    const browse = async url => {
      const target = new URL(url);
      if (target.origin !== origin) throw new Error('Only the configured world can be opened.');
      await shell.openExternal(target.href);
    };
    // 「其他位置…」: Codex, Claude Code and pi keep sessions in a folder; for Grok the person may pick a file or a folder
    // (Windows offers only a folder for both) and the component finds updates.jsonl in it. Hidden folders such as
    // ~/.codex are shown; the choice is only remembered once the person confirms.
    const chooseOther = async format => {
      if (!formats.has(format)) throw new TypeError('Select a supported local format.');
      const grok = format === 'grok-updates-jsonl/1';
      const properties = [...(grok ? ['openFile'] : []), 'openDirectory', 'showHiddenFiles', ...(process.platform === 'win32' ? ['dontAddToRecent'] : [])];
      const result = await dialog.showOpenDialog(window, { title: grok ? '选择 Grok 会话所在的位置' : '选择会话所在的文件夹',
        buttonLabel: '选择这个位置', defaultPath: home, properties });
      if (result.canceled) return null;
      return { format, ...(grok ? await grokLocation(result.filePaths[0]) : { path: result.filePaths[0] }) };
    };
    const showWindow = () => {
      if (window.isDestroyed()) return;
      app.dock?.show();
      if (window.isMinimized()) window.restore();
      window.show();
      window.focus();
    };
    // One line of status, the settings window, stop and quit; capture itself no longer depends on the window.
    const trayMenu = () => {
      const view = startupFailed ? null : capture();
      const line = !view ? '需要你处理：组件设置需恢复' : view.enabled ? '采集中'
        : view.capture_enabled && reminders[view.status] ? `需要你处理：${reminders[view.status][0]}`
          : !view.capture_enabled && ['not_connected', 'source_required', 'reconfirm_required', 'source_unsupported'].includes(view.status)
            ? '需要你处理：完成连接与来源设置'
            : view.capture_enabled && view.status === 'connection_unavailable' ? '连接中断，正在自动重试' : '已暂停';
      return Menu.buildFromTemplate([
        { label: `world 来源采集 · ${line}`, enabled: false }, { type: 'separator' },
        { label: '打开设置', click: showWindow },
        { label: '停止采集', enabled: Boolean(view?.capture_enabled), click: () => { void host.disable().catch(() => {}).finally(notify); } },
        // Quitting is not stopping: capture the person enabled resumes on the next start.
        { type: 'separator' }, { label: view?.capture_enabled ? '退出（下次启动自动恢复采集）' : '退出', click: () => app.quit() },
      ]);
    };
    // Remind once per issue while the window is not in front; a cleared issue may be reminded again later.
    let reminded = null;
    const remind = () => {
      const status = startupFailed ? null : capture().status;
      if (!reminders[status] || !host.settings.capture_enabled) { reminded = null; return; }
      if (reminded === status || window.isVisible() || !Notification.isSupported()) return;
      reminded = status;
      const [title, body] = reminders[status];
      const reminder = new Notification({ title, body });
      reminder.on('click', () => {
        showWindow();
        if (status === 'login_required') void actions.connect().catch(() => {});
      });
      reminder.show();
    };
    // Start at login only while the person keeps capture enabled, so a stopped or unfinished setup never opens at login.
    // Packaged product builds only: test worlds and development runs never register a login item.
    let loginItem;
    const applyLoginItem = () => {
      if (!app.isPackaged || loopback || startupFailed) return;
      const openAtLogin = host.settings.capture_enabled === true && host.view().open_at_login;
      if (loginItem === openAtLogin) return;
      loginItem = openAtLogin;
      // A Squirrel install starts through Update.exe, whose path survives version directories.
      const squirrel = process.platform === 'win32' && join(dirname(process.execPath), '..', 'Update.exe');
      app.setLoginItemSettings(squirrel && existsSync(squirrel)
        ? { openAtLogin, path: squirrel, args: ['--processStart', basename(process.execPath)] } : { openAtLogin });
    };
    const actions = {
      state,
      connect: async () => {
        await host.stop();
        void account.connect({ open: browse }).then(async view => {
          await host.resume();
          if (view.status === 'connected') showWindow();
        }).catch(() => {}).finally(notify);
        return state();
      },
      cancelConnect: () => { account.cancel(); return state(); },
      // Stop tasks and new reads first, then delete the exact stored target.
      disconnect: async () => { await host.disable(); await account.disconnect(); await host.refresh(); return state(); },
      setupOptions: () => host.setupOptions(),
      suggest: value => host.suggest(value),
      setup: async value => { await host.setup(value); return state(); },
      relocate: async value => { await host.relocate(value); return state(); },
      chooseOther,
      copyExtract: () => {
        const command = { 'codex-rollout-jsonl/1': '$world-source-extract', 'claude-session-jsonl/1': '/world:world-source-extract',
          'pi-session-jsonl/1': '/skill:world-source-extract' }[host.settings.source_format];
        if (command) clipboard.writeText(command);
        return state();
      },
      retry: async () => { await host.resume(); return state(); },
      start: async () => { await host.enable(); return state(); },
      stop: async () => { await host.disable(); return state(); },
      openAtLogin: async value => { await host.remember({ open_at_login: value === true }); applyLoginItem(); return state(); },
      autoExtract: async value => { await host.remember({ auto_extract: value === true }); return state(); },
      checkUpdate: () => { updates.check(); return state(); },
      installUpdate: async () => { await updates.install(); return state(); },
    };
    ipcMain.handle('capture:action', async (event, action, value) => {
      if (event.sender !== window.webContents || event.senderFrame?.url !== page || !Object.hasOwn(actions, action)
        || startupFailed && action !== 'state') throw new Error('This component action is unavailable.');
      try { return await actions[action](value); }
      catch { if (host) host.changed('connection_unavailable'); return state(); }
    });
    window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    window.webContents.on('will-navigate', event => event.preventDefault());
    window.webContents.session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
    Menu.setApplicationMenu(Menu.buildFromTemplate([
      ...(process.platform === 'darwin' ? [{ label: 'World Capture', submenu: [{ role: 'about' }, { type: 'separator' }, { role: 'quit' }] }] : []),
      { label: '编辑', submenu: [{ role: 'undo' }, { role: 'redo' }, { type: 'separator' }, { role: 'cut' }, { role: 'copy' }, { role: 'paste' }] },
      { label: '窗口', submenu: [{ role: 'minimize' }, { role: 'close' }] },
    ]));
    let quitting = false;
    // Closing the window only hides it; quitting from the menu drains the current request first.
    window.on('close', event => {
      if (quitting) return;
      event.preventDefault();
      window.hide();
      app.dock?.hide();
    });
    // The native updater closes windows before before-quit; let it.
    autoUpdater.on('before-quit-for-update', () => { quitting = true; });
    app.on('before-quit', event => {
      if (quitting) return;
      quitting = true;
      if (!host) return;
      event.preventDefault();
      account?.close();
      void host.stop({ finishCurrent: true }).then(() => app.quit());
    });
    app.on('second-instance', showWindow);
    app.on('activate', showWindow);
    tray = new Tray(trayIcon());
    tray.setToolTip('world 来源采集');
    tray.setContextMenu(trayMenu());
    if (process.platform === 'win32') tray.on('click', showWindow);
    await window.loadFile(join(here, 'index.html'));
    updates.check();
    if (!startupFailed) {
      applyLoginItem();
      if (account.view().status === 'connected') await host.resume();
      // A connection lost at login or during capture is retried while the person still wants capture.
      setInterval(() => {
        if (host.settings.capture_enabled && !host.enabled && !host.busy && host.view().status === 'connection_unavailable'
          && account.view().status === 'connected') void host.resume().catch(() => {});
      }, 60000);
    }
    // The window opens only while setup, a stop or a person's action needs it; enabled capture starts in the background.
    if (startupFailed || !(host.settings.capture_enabled && account.view().status === 'connected' && !reminders[capture().status])) showWindow();
    else app.dock?.hide();
  }).catch(error => {
    process.stderr.write(`World Capture failed to start: ${error?.stack ?? error}\n`);
    dialog.showErrorBox('world 组件未能启动', '采集未启动，原设置与进度保持原样。请联系维护方恢复。');
    app.quit();
  });
}
