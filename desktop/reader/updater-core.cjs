const fs = require('node:fs')
const path = require('node:path')
const crypto = require('node:crypto')
const { spawn } = require('node:child_process')

function readJson(file, fallback = null) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')) } catch { return fallback }
}
function writeJson(file, value) {
  fs.mkdirSync(path.dirname(file), { recursive: true })
  fs.writeFileSync(file, JSON.stringify(value, null, 2) + '\n', 'utf8')
}
function sha256(buffer) { return crypto.createHash('sha256').update(buffer).digest('hex') }
function normalizeVersion(value) { return String(value || '').trim().replace(/^v/i, '') }
function compareVersions(left, right) {
  const parse = (value) => {
    const raw = normalizeVersion(value)
    const [main, pre = ''] = raw.split('-', 2)
    return { nums: main.split('.').slice(0, 3).map((x) => parseInt(x, 10) || 0), pre }
  }
  const a = parse(left); const b = parse(right)
  for (let i = 0; i < 3; i++) {
    if (a.nums[i] !== b.nums[i]) return a.nums[i] < b.nums[i] ? -1 : 1
  }
  if (a.pre === b.pre) return 0
  if (!a.pre) return 1
  if (!b.pre) return -1
  return a.pre < b.pre ? -1 : 1
}
function targetsOf(meta) {
  if (!meta) return []
  if (Array.isArray(meta.targets) && meta.targets.length) return meta.targets
  return meta.target ? [meta.target] : []
}
function safeRelative(rel) {
  const raw = String(rel || '').replace(/\\/g, '/')
  if (!raw || raw.startsWith('/') || /^[A-Za-z]:/.test(raw)) throw new Error(`不安全的更新目标路径：${rel}`)
  const parts = raw.split('/')
  if (parts.some((part) => !part || part === '..')) throw new Error(`不安全的更新目标路径：${rel}`)
  return parts.join('/')
}

function createUpdateService(options) {
  const {
    appDir, userDataDir, currentVersion, manifestUrl,
    fetchImpl, notify = () => {}, nodeExecutable = process.execPath,
  } = options || {}
  if (!appDir || !userDataDir || !currentVersion || !manifestUrl) throw new Error('更新服务配置不完整')
  const resourcesDir = path.join(appDir, 'resources')
  const updatesDir = path.join(userDataDir, 'updates')
  const stateFile = path.join(userDataDir, 'update-state.json')
  const confirmFile = path.join(userDataDir, 'update-confirm.json')
  const launcherExe = path.join(appDir, 'Interlude.exe')
  const helperPath = path.join(resourcesDir, 'app', 'apply-update.cjs')
  let lastCheck = null
  let downloading = false
  const current = () => normalizeVersion(currentVersion)

  function getState() {
    const state = readJson(stateFile, {}) || {}
    const backupExists = !!(state.backup && state.backup.dir && fs.existsSync(state.backup.dir))
    return {
      ...state,
      rollbackAvailable: backupExists,
      ready: state.status === 'ready' && !!state.planPath && fs.existsSync(state.planPath),
      currentVersion: current(),
    }
  }
  function patchState(patch) {
    const next = { schema: 1, ...(readJson(stateFile, {}) || {}), ...patch, updatedAt: new Date().toISOString() }
    writeJson(stateFile, next)
    return next
  }

  async function fetchOk(url, what) {
    let response
    try { response = await fetchImpl(url, { redirect: 'follow', headers: { 'Accept': 'application/json, application/zip, application/octet-stream', 'Cache-Control': 'no-cache' } }) }
    catch (err) { throw new Error(`${what}失败：${err && err.message || err}`) }
    if (!response || !response.ok) throw new Error(`${what}失败：HTTP ${response ? response.status : '?'}`)
    return response
  }

  async function checkUpdate() {
    const response = await fetchOk(manifestUrl, '检查更新')
    let manifest
    try { manifest = await response.json() } catch { throw new Error('更新清单不是有效的 JSON') }
    if (!manifest || manifest.format !== 'interlude.release' || !manifest.version) throw new Error('更新清单格式不正确')
    const latest = normalizeVersion(manifest.version)
    const available = compareVersions(latest, current()) > 0
    const local = readJson(path.join(resourcesDir, 'components.json'), {})
    const remoteComponents = manifest.components && typeof manifest.components === 'object' ? manifest.components : {}
    const changed = []
    if (available) {
      for (const [name, meta] of Object.entries(remoteComponents)) {
        if (!meta || !meta.url || !/^[a-f0-9]{64}$/i.test(String(meta.sha256 || ''))) throw new Error(`更新清单组件不完整：${name}`)
        if (targetsOf(meta).length === 0) throw new Error(`更新清单缺少目标路径：${name}`)
        const old = local && local.components ? local.components[name] : null
        if (!old || String(old.sha256 || '').toLowerCase() !== String(meta.sha256).toLowerCase()) changed.push(name)
      }
      if (!changed.length) throw new Error('清单已是最新组件但没有更高的版本号，请使用完整包')
    }
    lastCheck = { manifest, latest, available, changed }
    return {
      currentVersion: current(),
      latestVersion: latest,
      available,
      channel: manifest.channel || '',
      changedComponents: changed,
      totalBytes: changed.reduce((sum, name) => sum + Number(remoteComponents[name].size || 0), 0),
    }
  }

  async function downloadUpdate() {
    if (!lastCheck || !lastCheck.available) throw new Error('请先检查更新')
    if (downloading) throw new Error('正在下载更新')
    downloading = true
    const { manifest, latest, changed } = lastCheck
    const stageDir = path.join(updatesDir, latest)
    try {
      fs.rmSync(stageDir, { recursive: true, force: true })
      fs.mkdirSync(stageDir, { recursive: true })
      const entries = []
      for (let i = 0; i < changed.length; i++) {
        const name = changed[i]
        const meta = manifest.components[name]
        notify({ phase: 'download', component: name, index: i + 1, total: changed.length })
        const response = await fetchOk(meta.url, `下载组件 ${name} `)
        const bytes = Buffer.from(await response.arrayBuffer())
        if (meta.size !== undefined && bytes.length !== Number(meta.size)) throw new Error(`组件 ${name} 大小不符`)
        if (sha256(bytes).toLowerCase() !== String(meta.sha256).toLowerCase()) throw new Error(`组件 ${name} SHA-256 校验失败`)
        const zipPath = path.join(stageDir, `${name}.zip`)
        fs.writeFileSync(zipPath, bytes)
        entries.push({ name, zipPath, sha256: meta.sha256, size: bytes.length, targets: targetsOf(meta).map(safeRelative) })
        notify({ phase: 'downloaded', component: name, index: i + 1, total: changed.length })
      }
      const planPath = path.join(stageDir, 'plan.json')
      const plan = {
        schema: 1,
        name: manifest.name || 'Interlude',
        fromVersion: current(),
        toVersion: latest,
        channel: manifest.channel || 'stable',
        components: entries,
        manifestComponents: Object.fromEntries(Object.entries(manifest.components).map(([name, meta]) => [name, {
          version: normalizeVersion(meta.version || manifest.version), sha256: meta.sha256, size: meta.size,
        }])),
      }
      writeJson(planPath, plan)
      const previous = getState()
      patchState({
        status: 'ready', version: latest, fromVersion: current(), planPath,
        backup: previous.backup || null, message: `更新 ${latest} 已下载，待安装`,
      })
      return { ready: true, toVersion: latest, downloadedComponents: entries.map((x) => x.name) }
    } catch (err) {
      try { fs.rmSync(stageDir, { recursive: true, force: true }) } catch {}
      throw err
    } finally { downloading = false }
  }

  function spawnHelper(args) {
    if (!fs.existsSync(helperPath)) throw new Error('更新助手文件缺失')
    if (!fs.existsSync(launcherExe)) throw new Error('应用启动器缺失')
    const child = spawn(nodeExecutable, [helperPath, ...args], {
      cwd: appDir, detached: true, stdio: 'ignore', windowsHide: true,
      env: { ...process.env, ELECTRON_RUN_AS_NODE: '1' },
    })
    child.unref()
  }

  function installUpdate() {
    const state = readJson(stateFile, {}) || {}
    if (state.status !== 'ready' || !state.planPath || !fs.existsSync(state.planPath)) throw new Error('没有已下载的更新')
    spawnHelper([
      'apply', '--plan', state.planPath, '--app-dir', appDir, '--user-data', userDataDir,
      '--state', stateFile, '--confirm', confirmFile, '--launcher', launcherExe,
      '--parent-pid', String(process.pid),
    ])
    return { started: true }
  }

  function rollbackUpdate() {
    const state = readJson(stateFile, {}) || {}
    if (!state.backup || !state.backup.dir || !fs.existsSync(state.backup.dir)) throw new Error('没有可回滚的版本')
    spawnHelper([
      'rollback', '--backup', state.backup.dir, '--app-dir', appDir, '--user-data', userDataDir,
      '--state', stateFile, '--launcher', launcherExe, '--parent-pid', String(process.pid),
    ])
    return { started: true }
  }

  function confirmStarted() {
    const state = readJson(stateFile, {}) || {}
    if (state.status === 'applying' && normalizeVersion(state.version) === current()) {
      writeJson(confirmFile, { version: current(), confirmedAt: new Date().toISOString() })
      patchState({ status: 'success', version: current(), message: `已更新到 ${current()}` })
      return true
    }
    return false
  }

  return { checkUpdate, downloadUpdate, installUpdate, rollbackUpdate, getState, confirmStarted }
}

module.exports = { createUpdateService, compareVersions, normalizeVersion, targetsOf, safeRelative, sha256 }
