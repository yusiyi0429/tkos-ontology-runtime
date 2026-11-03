const { contextBridge, ipcRenderer } = require('electron');

const action = name => value => ipcRenderer.invoke('capture:action', name, value);
contextBridge.exposeInMainWorld('worldCapture', {
  state: action('state'),
  connect: action('connect'),
  cancelConnect: action('cancelConnect'),
  disconnect: action('disconnect'),
  setupOptions: action('setupOptions'),
  suggest: action('suggest'),
  setup: action('setup'),
  adopt: action('adopt'),
  relocate: action('relocate'),
  chooseOther: action('chooseOther'),
  copyExtract: action('copyExtract'),
  retry: action('retry'),
  start: action('start'),
  stop: action('stop'),
  openAtLogin: action('openAtLogin'),
  autoExtract: action('autoExtract'),
  checkUpdate: action('checkUpdate'),
  installUpdate: action('installUpdate'),
  onChange: callback => ipcRenderer.on('capture:changed', () => callback()),
});
