const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('pointCutter', {
  chooseInput: () => ipcRenderer.invoke('cut:choose-input'),
  chooseOutput: () => ipcRenderer.invoke('cut:choose-output'),
  run: () => ipcRenderer.invoke('cut:run'),
  load: () => ipcRenderer.invoke('cut:load'),
  reveal: () => ipcRenderer.invoke('cut:reveal'),
  report: () => ipcRenderer.invoke('cut:report'),
  onProgress: (callback) => {
    ipcRenderer.on('cut:progress', (_event, message) => callback(message));
  },
});
