const { app, BrowserWindow, dialog, ipcMain, shell, net: electronNet, session } = require('electron')
const { spawn } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')
const net = require('node:net')
const http = require('node:http')
const { migratePortableData, migrateReaderData } = require('./dataMigration.cjs')
const { createUpdateService } = require('./updater-core.cjs')
const { isTrustedAppUrl, isAllowedExternalUrl, isAllowedPermission } = require('./security.cjs')

let backend = null
let backendTempDir = ''
let mainWindow = null
let splashWindow = null
let baseUrl = ''
let backendLog = []
let shuttingDown = false
let readerDataMigrationError = ''
const startupProfile = process.env.MUJIAN_STARTUP_PROFILE === '1'

// 轻量诊断日志：仅在设置了 MUJIAN_READER_LOG 时写入，不收集任何用户内容。
const debugLogFile = process.env.MUJIAN_READER_LOG || ''
function dbg(message) {
  if (!debugLogFile) return
  try { fs.appendFileSync(debugLogFile, `${new Date().toISOString()} ${message}\n`) } catch {}
}
function dbgProfile(message) {
  if (startupProfile) dbg('profile ' + message)
}
dbg(`main start packaged=${app.isPackaged} exec=${process.execPath} runAsNode=${process.env.ELECTRON_RUN_AS_NODE || ''}`)
process.on('uncaughtException', (e) => dbg('uncaughtException: ' + (e && e.stack || e)))
process.on('unhandledRejection', (e) => dbg('unhandledRejection: ' + (e && e.stack || e)))
process.on('exit', (code) => dbg('process exit ' + code))
app.on('will-quit', () => dbg('will-quit'))
const hasSingleInstanceLock = app.requestSingleInstanceLock()
if (!hasSingleInstanceLock) {
  dbg('another instance is running; quitting')
  app.quit()
} else {
  app.on('second-instance', () => {
    const target = mainWindow && !mainWindow.isDestroyed() ? mainWindow : splashWindow
    if (target && !target.isDestroyed()) {
      if (target.isMinimized()) target.restore()
      target.show()
      target.focus()
    }
  })
}

if (app.isPackaged && hasSingleInstanceLock) {
  try { migratePortableData(path.dirname(process.execPath), dbg) } catch (e) { dbg('migratePortableData error: ' + (e && e.stack || e)) }
  try {
    const migrated = migrateReaderData(path.dirname(process.execPath), dbg)
    if (migrated && migrated.reason === 'error') readerDataMigrationError = migrated.error || '未知错误'
  } catch (e) {
    readerDataMigrationError = String(e && e.message || e)
    dbg('migrateReaderData error: ' + (e && e.stack || e))
  }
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
function waitForHealth(url, timeoutMs = 180000) {
  const started = Date.now()
  return new Promise((resolve, reject) => {
    const tick = () => {
      const req = http.get(url + '/api/health', { timeout: 1500 }, (res) => {
        res.resume()
        if (res.statusCode === 200) { dbgProfile('backend healthy after ' + (Date.now() - started) + 'ms'); resolve() }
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
function cleanupBackendTemp() {
  const dir = backendTempDir
  backendTempDir = ''
  if (!dir) return
  try { fs.rmSync(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 150 }) } catch {}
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
    // onedir 后端不再每次解压 _MEI* 运行目录；仍为本次后端单独建一个会话临时目录，
    // 退出时 taskkill 后整体清理，限制临时文件残留。
    const runTemp = path.join(exeDir, 'InterludeData', 'tmp', `backend-${process.pid}-${Date.now()}`)
    fs.mkdirSync(runTemp, { recursive: true })
    backendTempDir = runTemp
    env = {
      ...process.env,
      MUJIAN_WEB_DIR: path.join(process.resourcesPath, 'web'),
      MUJIAN_TEMPLATES_DIR: path.join(process.resourcesPath, 'templates', 'cleaning-pack-base'),
      TMP: runTemp, TEMP: runTemp, TMPDIR: runTemp,
    }
  } else {
    cmd = process.env.MUJIAN_PYTHON || 'python'
    args = ['-X', 'utf8', '-m', 'mujian.reader_server']
    cwd = devRoot
    env = { ...process.env, PYTHONPATH: path.join(devRoot, 'src') + (process.env.PYTHONPATH ? ';' + process.env.PYTHONPATH : '') }
  }
  env = { ...env, MUJIAN_DEFER_STARTUP: '1' }
  args = args || []
  args.push('--host', '127.0.0.1', '--port', String(port), '--data-dir', dataDir)
  backend = spawn(cmd, args, { cwd, env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] })
  dbgProfile('backend spawned pid=' + backend.pid)
  const log = (chunk) => { backendLog.push(String(chunk)); if (backendLog.length > 80) backendLog = backendLog.slice(-80); if (!app.isPackaged) process.stdout.write(String(chunk)) }
  backend.stdout.on('data', log)
  backend.stderr.on('data', log)
  backend.on('exit', (code) => {
    backend = null
    cleanupBackendTemp()
    if (!shuttingDown && mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('mujian-backend-exit', { code, log: backendLog.slice(-8).join('') })
    }
  })
}
function stopBackend() {
  if (backend) {
    try {
      if (process.platform === 'win32' && backend.pid) {
        // 结束整个进程树，确保关闭窗口后不残留后端子进程。
        require('node:child_process').spawnSync('taskkill', ['/pid', String(backend.pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' })
      } else {
        backend.kill()
      }
    } catch {}
    backend = null
  }
  cleanupBackendTemp()
}

function createLoadingWindow() {
  const win = new BrowserWindow({
    width: 420, height: 250, useContentSize: true, show: false,
    frame: false, transparent: true, backgroundColor: '#00000000',
    resizable: false, maximizable: false, minimizable: false, fullscreenable: false,
    title: '幕间', icon: path.join(__dirname, 'assets', 'icon.ico'),
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
  })
  splashWindow = win
  win.setMenuBarVisibility(false)
  win.center()
  win.once('ready-to-show', () => {
    if (splashWindow === win && !win.isDestroyed()) {
      win.show()
      dbgProfile('loading-window shown')
    }
  })
  win.on('closed', () => { if (splashWindow === win) splashWindow = null })
  if (process.env.MUJIAN_SPLASH_CAPTURE) {
    win.webContents.once('did-finish-load', () => {
      setTimeout(async () => {
        try {
          const image = await win.webContents.capturePage()
          fs.writeFileSync(process.env.MUJIAN_SPLASH_CAPTURE, image.toPNG())
          dbgProfile('loading-window screenshot saved')
        } catch (e) { dbgProfile('loading-window screenshot failed: ' + (e && e.message || e)) }
      }, 250)
    })
  }
  win.loadFile(path.join(__dirname, 'loading.html'))
    .then(() => dbgProfile('loading-window loaded'))
    .catch((e) => dbgProfile('loading-window failed: ' + (e && e.message || e)))
  return win
}
function closeLoadingWindow() {
  const win = splashWindow
  splashWindow = null
  if (win && !win.isDestroyed()) win.destroy()
}

async function createWindow() {
  const port = await freePort()
  const devRoot = path.resolve(__dirname, '..', '..')
  const dataDir = process.env.MUJIAN_DATA_DIR || (app.isPackaged ? path.join(path.dirname(process.execPath), 'InterludeData', 'reader-data') : path.join(devRoot, 'data'))
  fs.mkdirSync(dataDir, { recursive: true })
  startBackend(port, dataDir)
  baseUrl = `http://127.0.0.1:${port}`
  createLoadingWindow()
  await waitForHealth(baseUrl)
  if (shuttingDown) return
  dbgProfile('creating BrowserWindow')
  mainWindow = new BrowserWindow({
    width: 1440, height: 920, minWidth: 980, minHeight: 660, show: false,
    title: '幕间', backgroundColor: '#1e1f22', icon: path.join(__dirname, 'assets', 'icon.ico'),
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), contextIsolation: true, nodeIntegration: false, sandbox: true },
  })
  dbgProfile('BrowserWindow created')
  mainWindow.setMenuBarVisibility(false)
  mainWindow.once('ready-to-show', () => { dbgProfile('ready-to-show'); mainWindow.show(); closeLoadingWindow() })
  const contents = mainWindow.webContents
  contents.on('did-start-loading', () => dbgProfile('did-start-loading'))
  contents.on('dom-ready', () => dbgProfile('dom-ready'))
  contents.on('did-finish-load', () => dbgProfile('did-finish-load'))
  contents.on('did-fail-load', (_event, code, description) => dbgProfile(`did-fail-load ${code} ${description}`))
  const blockUntrustedNavigation = (event, url) => {
    if (!isTrustedAppUrl(url, baseUrl)) event.preventDefault()
  }
  contents.on('will-navigate', blockUntrustedNavigation)
  contents.on('will-redirect', blockUntrustedNavigation)
  contents.setWindowOpenHandler(({ url }) => {
    if (isAllowedExternalUrl(url)) void shell.openExternal(url)
    return { action: 'deny' }
  })
  const allowPermission = (webContents, permission, requestingUrl) => (
    webContents === contents && isAllowedPermission(permission, requestingUrl, baseUrl)
  )
  contents.session.setPermissionRequestHandler((webContents, permission, callback, details) => {
    callback(allowPermission(webContents, permission, details && details.requestingUrl))
  })
  contents.session.setPermissionCheckHandler((webContents, permission, requestingOrigin) => (
    allowPermission(webContents, permission, requestingOrigin)
  ))
  contents.on('will-attach-webview', (event) => event.preventDefault())
  mainWindow.on('closed', () => { mainWindow = null })
  let allowClose = false
  let closeFlushInFlight = false
  mainWindow.on('close', (event) => {
    if (shuttingDown || allowClose) return
    event.preventDefault()
    if (closeFlushInFlight) return
    closeFlushInFlight = true
    const finish = () => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        allowClose = true
        mainWindow.close()
      }
    }
    const timer = setTimeout(() => { dbgProfile('close flush timeout'); finish() }, 500)
    Promise.resolve()
      .then(() => contents.executeJavaScript('window.__mujianFlushReadingState ? window.__mujianFlushReadingState() : true', true))
      .then(() => dbgProfile('close flush done'))
      .catch((e) => dbgProfile('close flush failed: ' + (e && e.message || e)))
      .finally(() => { clearTimeout(timer); finish() })
  })
  dbgProfile('loadURL start')
  try { await mainWindow.loadURL(baseUrl); dbgProfile('loadURL resolved') } catch (e) {
    closeLoadingWindow()
    dialog.showErrorBox('幕间启动失败', String(e) + '\n\n' + backendLog.slice(-6).join(''))
  }
  if (startupProfile) {
    const perfScript = `(() => {
      const nav = performance.getEntriesByType('navigation')[0] || null
      const resources = performance.getEntriesByType('resource')
      const fonts = resources.filter((e) => /\\.woff2(?:$|[?#])/.test(e.name))
      const mark = performance.getEntriesByName('mujian:booted')[0] || null
      const faces = document.fonts ? Array.from(document.fonts) : []
      const scroller = document.querySelector('.reader-scroll')
      const hit = scroller ? document.elementFromPoint(
        scroller.getBoundingClientRect().left + Math.min(110, scroller.getBoundingClientRect().width / 2),
        scroller.getBoundingClientRect().top + Math.min(135, scroller.getBoundingClientRect().height / 2),
      ) : null
      const mb = (value) => Math.round(value / 1048576 * 10) / 10
      return {
        nowMs: Math.round(performance.now()),
        dclMs: nav ? Math.round(nav.domContentLoadedEventEnd) : null,
        loadMs: nav ? Math.round(nav.loadEventEnd) : null,
        bootedMs: mark ? Math.round(mark.startTime) : null,
        resources: resources.length,
        resourceMB: mb(resources.reduce((a, e) => a + (e.encodedBodySize || 0), 0)),
        fontRequests: fonts.length,
        fontMB: mb(fonts.reduce((a, e) => a + (e.encodedBodySize || 0), 0)),
        fontMaxMs: Math.round(Math.max(0, ...fonts.map((e) => e.duration))),
        fontStatus: document.fonts ? document.fonts.status : null,
        loadedFaces: faces.filter((f) => f.status === 'loaded').length,
        chapter: document.querySelector('.chapter-heading h1')?.textContent?.trim() || null,
        folder: document.querySelector('.game-overview h1')?.textContent?.trim() || null,
        scrollTop: scroller ? Math.round(scroller.scrollTop) : null,
        anchorUid: hit?.closest('[data-line-uid]')?.getAttribute('data-line-uid') || null,
        activeUid: document.querySelector('.reader-line.is-active')?.getAttribute('data-line-uid') || null,
      }
    })()`
    const collect = async (label) => {
      try {
        const info = await contents.executeJavaScript(perfScript, true)
        dbgProfile('renderer ' + label + ' ' + JSON.stringify(info))
      } catch {}
    }
    void collect('at-loadURL-resolved')
    setTimeout(() => { void collect('1000ms-after-loadURL') }, 1000)
    setTimeout(() => { void collect('3000ms-after-loadURL') }, 3000)
    setTimeout(() => { void collect('6000ms-after-loadURL') }, 6000)
  }
}

app.whenReady().then(async () => {
  dbg('app ready')
  if (!hasSingleInstanceLock) return
  if (readerDataMigrationError) {
    dialog.showErrorBox('数据迁移失败', `无法将旧数据迁移到 InterludeData\\reader-data：\n${readerDataMigrationError}\n\n原数据未被删除，请检查文件占用或权限后重试。`)
    app.quit()
    return
  }
  let updateService = null
  let repositoryUrl = 'https://github.com/Shirakawa-Yuui/Interlude'
  if (app.isPackaged) {
    try {
      const updateConfig = JSON.parse(fs.readFileSync(path.join(process.resourcesPath, 'update-config.json'), 'utf8'))
      const repository = String(updateConfig.repository || '')
      if (/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repository)) repositoryUrl = `https://github.com/${repository}`
      if (!isAllowedExternalUrl(repositoryUrl)) repositoryUrl = 'https://github.com/Shirakawa-Yuui/Interlude'
      // 生产包不接受环境变量改写更新清单地址（开发模式仍可用于本地联调）。
      const manifestOverride = app.isPackaged ? '' : (process.env.MUJIAN_UPDATE_MANIFEST_URL || '')
      const manifestAsset = updateConfig.manifest_asset || 'latest.json'
      const manifestUrl = manifestOverride || `https://github.com/${repository}/releases/latest/download/${manifestAsset}`
      // The app's renderer session may hold a stale cache/cookie for GitHub's
      // redirect target. Update checks use a non-persistent session with no
      // cache and omit credentials instead of reusing that state.
      const updateSession = session.fromPartition('interlude:update-check', { cache: false })
      updateService = createUpdateService({
        currentVersion: app.getVersion(),
        manifestUrl,
        manifestAsset,
        fallbackApiUrl: manifestOverride ? '' : `https://api.github.com/repos/${repository}/releases/latest`,
        fetchImpl: (url, init) => updateSession.fetch(url, { ...init, cache: 'no-store', credentials: 'omit' }),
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
  const trustedSender = (event) => Boolean(
    mainWindow && !mainWindow.isDestroyed()
    && event && event.sender === mainWindow.webContents
    && event.senderFrame
    && isTrustedAppUrl(event.senderFrame.url, baseUrl)
  )
  const handleTrusted = (channel, handler) => {
    ipcMain.handle(channel, (event, ...args) => {
      if (!trustedSender(event)) throw new Error('拒绝来自不受信任页面的请求')
      return handler(...args)
    })
  }
  handleTrusted('mujian:pick-folder', async (title) => {
    const res = await dialog.showOpenDialog(mainWindow, { title: title || '选择标准包目录', defaultPath: dialogDefaultPath(), properties: ['openDirectory'] })
    if (res.canceled || !res.filePaths.length) return null
    rememberDialogDir(res.filePaths[0])
    return res.filePaths[0]
  })
  handleTrusted('mujian:pick-file', async (title, filters) => {
    const res = await dialog.showOpenDialog(mainWindow, {
      title: title || '选择文件', defaultPath: dialogDefaultPath(), properties: ['openFile'],
      filters: Array.isArray(filters) && filters.length ? filters : [{ name: 'JSON', extensions: ['json'] }],
    })
    if (res.canceled || !res.filePaths.length) return null
    rememberDialogDir(path.dirname(res.filePaths[0]))
    return res.filePaths[0]
  })
  handleTrusted('mujian:app-info', () => ({
    version: app.getVersion(), platform: process.platform, desktop: true,
    dataDir: app.isPackaged ? path.join(path.dirname(process.execPath), 'InterludeData', 'reader-data') : path.resolve(__dirname, '..', '..', 'data'),
  }))
  const unavailable = () => { throw new Error('仅桌面安装版支持检查更新') }
  handleTrusted('mujian:update-check', () => updateService ? updateService.checkUpdate() : unavailable())
  handleTrusted('mujian:open-repository', async () => {
    if (!isAllowedExternalUrl(repositoryUrl)) throw new Error('仓库地址不受信任')
    await shell.openExternal(repositoryUrl)
    return true
  })
  try { await createWindow(); dbg('createWindow resolved') } catch (e) {
    dbg('createWindow failed: ' + (e && e.stack || e))
    closeLoadingWindow()
    dialog.showErrorBox('幕间启动失败', String(e) + '\n\n' + backendLog.slice(-10).join('')); app.quit()
  }
})
app.on('before-quit', () => { shuttingDown = true; stopBackend() })
app.on('window-all-closed', () => { dbg('window-all-closed'); shuttingDown = true; stopBackend(); if (process.platform !== 'darwin') app.quit() })
app.on('activate', () => { if (BrowserWindow.getAllWindows().length === 0) createWindow().catch((e) => dialog.showErrorBox('启动失败', String(e))) })
