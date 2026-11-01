import { app, autoUpdater, BrowserWindow, dialog, ipcMain, Menu, shell } from 'electron';
import { readFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { removeLocalLogin, WorldAccount } from '../account.mjs';
import { runtimeConnection } from '../connection.mjs';
import { CaptureHost, messages } from '../host.mjs';
import { Updates } from '../updates.mjs';

const here = dirname(fileURLToPath(import.meta.url));
// Tests use a disposable profile; production uses Electron's per-user application directory.
const profile = app.commandLine.getSwitchValue('user-data-dir');
if (profile) app.setPath('userData', profile);
// A loopback (test) world keeps its own state directory and store names, apart from the product's.
const stateDirectory = test => join(app.getPath('userData'), test ? 'capture-test' : 'capture');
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
    const window = new BrowserWindow({ width: 960, height: 840, minWidth: 780, minHeight: 650,
      title: 'world · 来源采集', backgroundColor: '#eff5f8',
      webPreferences: { preload: join(here, 'preload.cjs'), contextIsolation: true, sandbox: true, nodeIntegration: false } });
    const notify = () => { if (!window.isDestroyed()) window.webContents.send('capture:changed'); };
    let host;
    let account;
    let startupFailed = false;
    // The token stays in this main process: read from the OS store on demand, never sent over IPC.
    const connection = origin ? runtimeConnection({ origin, credential: () => account.credential(),
      onLoginRequired: () => account.loginRequired() }) : null;
    try {
      host = await CaptureHost.open({ directory, version: app.getVersion(), connection, onChange: notify });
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
    const chooseLocation = async (format, kind) => {
      const properties = [kind, ...(process.platform === 'win32' ? ['dontAddToRecent'] : [])];
      const result = await dialog.showOpenDialog(window, { title: kind === 'openFile' ? '选择一个公司工作会话文件' : '选择与公司工作有关的来源目录', buttonLabel: '选择这个来源', properties });
      if (!result.canceled) await host.chooseLocation(result.filePaths[0], format);
      return state();
    };
    const actions = {
      state,
      connect: async () => {
        await host.stop();
        void account.connect({ open: browse }).then(async view => {
          await host.refresh();
          if (view.status === 'connected' && !window.isDestroyed()) window.show();
        }).catch(() => {}).finally(notify);
        return state();
      },
      cancelConnect: () => { account.cancel(); return state(); },
      // Stop tasks and new reads first, then delete the exact stored target.
      disconnect: async () => { await host.stop(); await account.disconnect(); await host.refresh(); return state(); },
      folder: format => chooseLocation(format, 'openDirectory'),
      file: format => chooseLocation(format, 'openFile'),
      select: async id => { await host.chooseSelection(id); return state(); },
      start: async () => { await host.start(); return state(); },
      stop: async () => { await host.stop(); return state(); },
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
    app.on('before-quit', event => {
      if (!quitting && host) {
        event.preventDefault();
        quitting = true;
        account?.close();
        void host.stop({ finishCurrent: true }).then(() => app.quit());
      }
    });
    app.on('second-instance', () => { if (window.isMinimized()) window.restore(); window.focus(); });
    app.on('window-all-closed', () => app.quit());
    await window.loadFile(join(here, 'index.html'));
    updates.check();
    if (!startupFailed && account.view().status === 'connected') await host.refresh();
  }).catch(error => {
    process.stderr.write(`World Capture failed to start: ${error?.stack ?? error}\n`);
    dialog.showErrorBox('world 组件未能启动', '采集未启动，原设置与进度保持原样。请联系维护方恢复。');
    app.quit();
  });
}
