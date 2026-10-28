import { app, autoUpdater, BrowserWindow, dialog, ipcMain, Menu } from 'electron';
import squirrelStartup from 'electron-squirrel-startup';
import { readFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { CaptureHost } from '../host.mjs';
import { Updates } from '../updates.mjs';

const here = dirname(fileURLToPath(import.meta.url));
// Tests use a disposable profile; production uses Electron's per-user application directory.
const profile = app.commandLine.getSwitchValue('user-data-dir');
if (profile) app.setPath('userData', profile);
if (squirrelStartup) app.quit();
else if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.setAppUserModelId('com.squirrel.WorldCapture.WorldCapture');
  app.whenReady().then(async () => {
    const page = pathToFileURL(join(here, 'index.html')).href;
    const window = new BrowserWindow({ width: 960, height: 840, minWidth: 780, minHeight: 650,
      title: 'world · 来源采集', backgroundColor: '#eff5f8',
      webPreferences: { preload: join(here, 'preload.cjs'), contextIsolation: true, sandbox: true, nodeIntegration: false } });
    const notify = () => { if (!window.isDestroyed()) window.webContents.send('capture:changed'); };
    let host;
    let startupFailed = false;
    try { host = await CaptureHost.open({ directory: join(app.getPath('userData'), 'capture'), version: app.getVersion(), onChange: notify }); }
    catch { startupFailed = true; }
    const release = JSON.parse(await readFile(join(here, 'release.json'), 'utf8'));
    const updates = new Updates({ updater: autoUpdater, feed: release.update_feed, host, onChange: notify });
    const state = () => startupFailed ? { startup_failed: true, message: '无法读取组件设置，采集未启动。原配置与进度已保留，请联系维护方恢复。',
      version: app.getVersion(), updates: updates.view() } : { ...host.view(), updates: updates.view() };
    const actions = {
      state,
      folder: async format => {
        const properties = ['openDirectory', ...(process.platform === 'win32' ? ['dontAddToRecent'] : [])];
        const result = await dialog.showOpenDialog(window, { title: '选择与公司工作有关的来源目录', buttonLabel: '选择这个来源', properties });
        if (!result.canceled) await host.chooseLocation(result.filePaths[0], format);
        return state();
      },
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
        void host.stop().then(() => app.quit());
      }
    });
    app.on('second-instance', () => { if (window.isMinimized()) window.restore(); window.focus(); });
    app.on('window-all-closed', () => app.quit());
    await window.loadFile(join(here, 'index.html'));
  }).catch(() => {
    dialog.showErrorBox('world 组件未能启动', '采集未启动，原设置与进度保持原样。请联系维护方恢复。');
    app.quit();
  });
}
