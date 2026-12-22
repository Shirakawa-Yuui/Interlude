const { contextBridge, ipcRenderer, webUtils } = require('electron')

contextBridge.exposeInMainWorld('mujian', {
  pickFolder: (title) => ipcRenderer.invoke('mujian:pick-folder', title),
  pickFile: (title, filters) => ipcRenderer.invoke('mujian:pick-file', title, filters),
  getAppInfo: () => ipcRenderer.invoke('mujian:app-info'),
  checkUpdate: () => ipcRenderer.invoke('mujian:update-check'),
  openRepository: () => ipcRenderer.invoke('mujian:open-repository'),
  getPathForFile: (file) => { try { return webUtils.getPathForFile(file) } catch { return '' } },
})
