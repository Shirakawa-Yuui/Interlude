const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('mujian', {
  pickFolder: (title) => ipcRenderer.invoke('mujian:pick-folder', title),
  pickFile: (title, filters) => ipcRenderer.invoke('mujian:pick-file', title, filters),
  getAppInfo: () => ipcRenderer.invoke('mujian:app-info'),
  checkUpdate: () => ipcRenderer.invoke('mujian:update-check'),
  downloadUpdate: () => ipcRenderer.invoke('mujian:update-download'),
  installUpdate: () => ipcRenderer.invoke('mujian:update-install'),
  rollbackUpdate: () => ipcRenderer.invoke('mujian:update-rollback'),
  getUpdateState: () => ipcRenderer.invoke('mujian:update-state'),
  onUpdateProgress: (callback) => {
    const handler = (_event, progress) => callback(progress)
    ipcRenderer.on('mujian-update-progress', handler)
    return () => ipcRenderer.removeListener('mujian-update-progress', handler)
  },
})
