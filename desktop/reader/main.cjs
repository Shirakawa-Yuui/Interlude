const { app, BrowserWindow, dialog, ipcMain, shell, net: electronNet } = require('electron')
const { spawn } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')
const net = require('node:net')
const http = require('node:http')
const { migratePortableData } = require('./dataMigration.cjs')
const { createUpdateService } = require('./updater-core.cjs')

let backend = null
let mainWindow = null
let baseUrl = ''
let backendLog = []
let shuttingDown = false

// 轻量诊断日志：仅在设置了 MUJIAN_READER_LOG 时写入，不收集任何用户内容。
const debugLogFile = process.env.MUJIAN_READER_LOG || ''
function dbg(message) {
  if (!debugLogFile) return
  try { fs.appendFileSync(debugLogFile, `${new Date().toISOString()} ${message}\n`) } catch {}
}
dbg(`main start packaged=${app.isPackaged} exec=${process.execPath} runAsNode=${process.env.ELECTRON_RUN_AS_NODE || ''}`)
process.on('uncaughtException', (e) => dbg('uncaughtException: ' + (e && e.stack || e)))
process.on('unhandledRejection', (e) => dbg('unhandledRejection: ' + (e && e.stack || e)))
process.on('exit', (code) => dbg('process exit ' + code))
app.on('will-quit', () => dbg('will-quit'))

if (app.isPackaged) {
  try { migratePortableData(path.dirname(process.execPath), dbg) } catch (e) { dbg('migratePortableData error: ' + (e && e.stack || e)) }
}

// 使用独立、可写的 ASCII 路径保存 Chromium 自身数据。
// 这既隔离了 Electron 系统级默认缓存，也避开了在部分受限环境中默认 userData 目录导致的启动崩溃。
try {
  // 依次尝试：显式指定 -> AppData -> 便携目录（exe 旁边）-> 系统临时目录。
  // 便携目录放在 exe 旁边，管理员双击/受限宿主里通常比 AppData 更可靠。
  const candidates = [
    process.env.MUJIAN_USER_DATA_DIR,
    path.join(app.getPath('appData'), 'mujian-reader-app'),
    path.join(path.dirname(process.execPath), 'InterludeData', 'electron'),
    path.join(require('node:os').tmpdir(), 'mujian-reader-app'),
  ].filter(Boolean)
  const failures = []
  for (const candidate of candidates) {
    try {
      fs.mkdirSync(candidate, { recursive: true })
      const probe = path.join(candidate, '.write-test-' + process.pid)
      fs.writeFileSync(probe, '')
      fs.unlinkSync(probe)
      app.setPath('userData', candidate)
      dbg('userData=' + candidate + (failures.length ? ' (fallbacks: ' + failures.join(' | ') + ')' : ''))
      break
    } catch (e) { failures.push(candidate + ': ' + (e && e.code || e)) }
  }
} catch (e) { dbg('setPath failed ' + e) }

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer()
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const port = server.address().port
      server.close(() => resolve(port))
    })
  })
}
function waitForHealth(url, timeoutMs = 30000) {
  const started = Date.now()
  return new Promise((resolve, reject) => {
    const tick = () => {
      const req = http.get(url + '/api/health', { timeout: 1500 }, (res) => {
        res.resume()
        if (res.statusCode === 200) resolve()
        else if (Date.now() - started > timeoutMs) reject(new Error('后端健康检查超时'))
        else setTimeout(tick, 250)
      })
      req.on('error', () => {
        if (Date.now() - started > timeoutMs) reject(new Error('后端启动超时：' + backendLog.slice(-5).join(' ')))
        else setTimeout(tick, 250)
      })
      req.on('timeout', () => req.destroy())
    }
    tick()
  })
}
function startBackend(port, dataDir) {
  const devRoot = path.resolve(__dirname, '..', '..')
  const packaged = app.isPackaged
  const exeDir = path.dirname(process.execPath)
  let cmd, args, cwd, env
  if (packaged) {
    const backendExe = path.join(process.resourcesPath, 'backend', 'mujian-reader-server.exe')
    if (!fs.existsSync(backendExe)) {
      throw new Error('找不到阅读器后端：' + backendExe + '。请使用 scripts/build_desktop.ps1 完整打包。')
    }
    cmd = backendExe
    cwd = path.dirname(backendExe)
    env = {
      ...process.env,
      MUJIAN_WEB_DIR: path.join(process.resourcesPath, 'web'),
      MUJIAN_TEMPLATES_DIR: path.join(process.resourcesPath, 'templates', 'cleaning-pack-base'),
    }
  } else {
    cmd = process.env.MUJIAN_PYTHON || 'python'
    args = ['-X', 'utf8', '-m', 'mujian.reader_server']
    cwd = devRoot
    env = { ...process.env, PYTHONPATH: path.join(devRoot, 'src') + (process.env.PYTHONPATH ? ';' + process.env.PYTHONPATH : '') }
  }
  args = args || []
  args.push('--host', '127.0.0.1', '--port', String(port), '--data-dir', dataDir)
  backend = spawn(cmd, args, { cwd, env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] })
  const log = (chunk) => { backendLog.push(String(chunk)); if (backendLog.length > 80) backendLog = backendLog.slice(-80); if (!app.isPackaged) process.stdout.write(String(chunk)) }
  backend.stdout.on('data', log)
  backend.stderr.on('data', log)
  backend.on('exit', (code) => {
    backend = null
    if (!shuttingDown && mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('mujian-backend-exit', { code, log: backendLog.slice(-8).join('') })
    }
  })
}
function stopBackend() {
  if (backend) {
    try {
      if (process.platform === 'win32' && backend.pid) {
        // PyInstaller --onefile 是“引导进程 + 真正后端”两层进程；只杀父进程会留下孤儿后端。
        // taskkill /T 结束整个进程树，确保关闭窗口后不残留服务。
        require('node:child_process').spawnSync('taskkill', ['/pid', String(backend.pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' })
      } else {
        backend.kill()
      }
    } catch {}
    backend = null
  }
}

async function createWindow() {
  const port = await freePort()
  const devRoot = path.resolve(__dirname, '..', '..')
  const dataDir = process.env.MUJIAN_DATA_DIR || (app.isPackaged ? path.join(app.getPath('userData'), 'reader-data') : path.join(devRoot, 'data'))
  fs.mkdirSync(dataDir, { recursive: true })
  startBackend(port, dataDir)
  baseUrl = `http://127.0.0.1:${port}`
  await waitForHealth(baseUrl)
  mainWindow = new BrowserWindow({
    width: 1440, height: 920, minWidth: 980, minHeight: 660, show: false,
    title: '幕间', backgroundColor: '#1e1f22', icon: path.join(__dirname, 'assets', 'icon.ico'),
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), contextIsolation: true, nodeIntegration: false, sandbox: true },
  })
  mainWindow.setMenuBarVisibility(false)
  mainWindow.once('ready-to-show', () => { mainWindow.show() })
  mainWindow.webContents.setWindowOpenHandler(({ url }) => { if (/^https?:/i.test(url)) shell.openExternal(url); return { action: 'deny' } })
  mainWindow.on('closed', () => { mainWindow = null })
  try { await mainWindow.loadURL(baseUrl) } catch (e) { dialog.showErrorBox('幕间启动失败', String(e) + '\n\n' + backendLog.slice(-6).join('')) }
}

app.whenReady().then(async () => {
  dbg('app ready')
  let updateService = null
  if (app.isPackaged) {
    try {
      const updateConfig = JSON.parse(fs.readFileSync(path.join(process.resourcesPath, 'update-config.json'), 'utf8'))
      const repository = String(updateConfig.repository || '')
      const manifestUrl = process.env.MUJIAN_UPDATE_MANIFEST_URL || `https://github.com/${repository}/releases/latest/download/${updateConfig.manifest_asset || 'latest.json'}`
      updateService = createUpdateService({
        appDir: path.dirname(process.execPath),
        userDataDir: app.getPath('userData'),
        currentVersion: app.getVersion(),
        manifestUrl,
        fetchImpl: (url, init) => electronNet.fetch(url, init),
        nodeExecutable: process.execPath,
        notify: (progress) => { if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send('mujian-update-progress', progress) },
      })
    } catch (e) { dbg('update service init failed: ' + (e && e.stack || e)) }
  }
  const dialogStateFile = () => path.join(app.getPath('userData'), 'dialog-state.json')
  let lastDialogDir = ''
  try {
    const saved = JSON.parse(fs.readFileSync(dialogStateFile(), 'utf8'))
    if (typeof saved.lastDir === 'string' && saved.lastDir && fs.existsSync(saved.lastDir) && fs.statSync(saved.lastDir).isDirectory()) lastDialogDir = saved.lastDir
  } catch {}
  const dialogDefaultPath = () => {
    if (lastDialogDir && fs.existsSync(lastDialogDir)) return lastDialogDir
    try {
      const docs = app.getPath('documents')
      if (docs && fs.existsSync(docs)) return docs
    } catch {}
    return app.getPath('home')
  }
  const rememberDialogDir = (dir) => {
    if (!dir || !fs.existsSync(dir) || !fs.statSync(dir).isDirectory()) return
    lastDialogDir = dir
    try { fs.mkdirSync(app.getPath('userData'), { recursive: true }); fs.writeFileSync(dialogStateFile(), JSON.stringify({ lastDir: dir }), 'utf8') } catch {}
  }
  ipcMain.handle('mujian:pick-folder', async (_event, title) => {
    const res = await dialog.showOpenDialog(mainWindow, { title: title || '选择标准包目录', defaultPath: dialogDefaultPath(), properties: ['openDirectory'] })
    if (res.canceled || !res.filePaths.length) return null
    rememberDialogDir(res.filePaths[0])
    return res.filePaths[0]
  })
  ipcMain.handle('mujian:pick-file', async (_event, title, filters) => {
    const res = await dialog.showOpenDialog(mainWindow, {
      title: title || '选择文件', defaultPath: dialogDefaultPath(), properties: ['openFile'],
      filters: Array.isArray(filters) && filters.length ? filters : [{ name: 'JSON', extensions: ['json'] }],
    })
    if (res.canceled || !res.filePaths.length) return null
    rememberDialogDir(path.dirname(res.filePaths[0]))
    return res.filePaths[0]
  })
  ipcMain.handle('mujian:app-info', () => ({
    version: app.getVersion(), platform: process.platform, desktop: true,
    dataDir: app.isPackaged ? path.join(app.getPath('userData'), 'reader-data') : path.resolve(__dirname, '..', '..', 'data'),
  }))
  const unavailable = () => { throw new Error('仅桌面安装版支持检查更新') }
  ipcMain.handle('mujian:update-check', () => updateService ? updateService.checkUpdate() : unavailable())
  ipcMain.handle('mujian:update-download', () => updateService ? updateService.downloadUpdate() : unavailable())
  ipcMain.handle('mujian:update-state', () => updateService ? updateService.getState() : { status: 'unavailable', rollbackAvailable: false, ready: false })
  ipcMain.handle('mujian:update-install', () => {
    if (!updateService) return unavailable()
    const result = updateService.installUpdate()
    setTimeout(() => app.quit(), 350)
    return result
  })
  ipcMain.handle('mujian:update-rollback', () => {
    if (!updateService) return unavailable()
    const result = updateService.rollbackUpdate()
    setTimeout(() => app.quit(), 350)
    return result
  })
  try { await createWindow(); dbg('createWindow resolved'); if (updateService) updateService.confirmStarted() } catch (e) {
    dbg('createWindow failed: ' + (e && e.stack || e))
    dialog.showErrorBox('幕间启动失败', String(e) + '\n\n' + backendLog.slice(-10).join('')); app.quit()
  }
})
app.on('before-quit', () => { shuttingDown = true; stopBackend() })
app.on('window-all-closed', () => { dbg('window-all-closed'); shuttingDown = true; stopBackend(); if (process.platform !== 'darwin') app.quit() })
app.on('activate', () => { if (BrowserWindow.getAllWindows().length === 0) createWindow().catch((e) => dialog.showErrorBox('启动失败', String(e))) })
