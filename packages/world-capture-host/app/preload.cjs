const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('worldCapture', {
  state: () => ipcRenderer.invoke('capture:action', 'state'),
  connect: () => ipcRenderer.invoke('capture:action', 'connect'),
  cancelConnect: () => ipcRenderer.invoke('capture:action', 'cancelConnect'),
  disconnect: () => ipcRenderer.invoke('capture:action', 'disconnect'),
  chooseFolder: format => ipcRenderer.invoke('capture:action', 'folder', format),
  chooseFile: format => ipcRenderer.invoke('capture:action', 'file', format),
  chooseSelection: id => ipcRenderer.invoke('capture:action', 'select', id),
  start: () => ipcRenderer.invoke('capture:action', 'start'),
  stop: () => ipcRenderer.invoke('capture:action', 'stop'),
  openAtLogin: value => ipcRenderer.invoke('capture:action', 'openAtLogin', value),
  checkUpdate: () => ipcRenderer.invoke('capture:action', 'checkUpdate'),
  installUpdate: () => ipcRenderer.invoke('capture:action', 'installUpdate'),
  onChange: callback => ipcRenderer.on('capture:changed', () => callback()),
});
