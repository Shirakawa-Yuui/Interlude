/* Interlude 更新助手：主进程退出后替换组件；失败或启动确认超时时恢复上一版本。 */
const fs = require('node:fs')
const path = require('node:path')
const crypto = require('node:crypto')
const { spawn, spawnSync } = require('node:child_process')
const { safeRelative } = require('./updater-core.cjs')

const mode = process.argv[2] || ''
const arg = (name) => {
  const i = process.argv.indexOf('--' + name)
  return i >= 0 ? process.argv[i + 1] : ''
}
const appDir = path.resolve(arg('app-dir'))
const userDataDir = path.resolve(arg('user-data'))
const stateFile = path.resolve(arg('state'))
const launcher = path.resolve(arg('launcher'))
const logFile = path.join(userDataDir, 'update.log')
const confirmFile = path.join(userDataDir, 'update-confirm.json')
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const log = (message) => {
  try { fs.appendFileSync(logFile, `${new Date().toISOString()} ${message}\n`) } catch {}
}
const readJson = (file, fallback = null) => {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')) } catch { return fallback }
}
const writeJson = (file, value) => {
  fs.mkdirSync(path.dirname(file), { recursive: true })
  fs.writeFileSync(file, JSON.stringify(value, null, 2) + '\n', 'utf8')
}
const patchState = (patch) => writeJson(stateFile, {
  schema: 1, ...(readJson(stateFile, {}) || {}), ...patch, updatedAt: new Date().toISOString(),
})
const fileSha256 = (file) => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex')
const abs = (rel) => path.join(appDir, ...safeRelative(rel).split('/'))
const rm = (target) => fs.rmSync(target, { recursive: true, force: true })
const copyInto = (source, target) => {
  rm(target)
  fs.mkdirSync(path.dirname(target), { recursive: true })
  fs.cpSync(source, target, { recursive: true })
}

async function waitForParent(pid) {
  if (!Number.isFinite(pid) || pid <= 0) return
  const deadline = Date.now() + 20000
  while (Date.now() < deadline) {
    try { process.kill(pid, 0) } catch (err) { if (err && err.code === 'ESRCH') return }
    await sleep(200)
  }
  throw new Error('等待主窗口退出超时')
}

function extractZip(zipPath, dest) {
  rm(dest)
  fs.mkdirSync(dest, { recursive: true })
  const systemRoot = process.env.SystemRoot || 'C:\\Windows'
  let result = spawnSync(path.join(systemRoot, 'System32', 'tar.exe'), ['-xf', zipPath, '-C', dest], {
    windowsHide: true, encoding: 'utf8',
  })
  if (result.status === 0) return
  const quote = (s) => String(s).replace(/'/g, "''")
  result = spawnSync('powershell.exe', [
    '-NoProfile', '-NonInteractive', '-Command',
    `Expand-Archive -LiteralPath '${quote(zipPath)}' -DestinationPath '${quote(dest)}' -Force`,
  ], { windowsHide: true, encoding: 'utf8' })
  if (result.status !== 0) throw new Error('解压组件失败：' + String(result.stderr || result.stdout || '').slice(0, 300))
}

function makeBackup(backupDir, version, targets) {
  rm(backupDir)
  fs.mkdirSync(backupDir, { recursive: true })
  const entries = []
  for (const rel of targets) {
    const src = abs(rel)
    const existed = fs.existsSync(src)
    if (existed) {
      const dst = path.join(backupDir, ...rel.split('/'))
      fs.mkdirSync(path.dirname(dst), { recursive: true })
      fs.cpSync(src, dst, { recursive: true })
    }
    entries.push({ path: rel, existed })
  }
  writeJson(path.join(backupDir, 'backup.json'), {
    version, createdAt: new Date().toISOString(), entries,
  })
}

function restoreBackup(backupDir) {
  const backup = readJson(path.join(backupDir, 'backup.json'))
  if (!backup || !Array.isArray(backup.entries)) throw new Error('回滚备份不完整')
  for (const entry of backup.entries) {
    const rel = safeRelative(entry.path)
    const target = abs(rel)
    rm(target)
    if (entry.existed) {
      const source = path.join(backupDir, ...rel.split('/'))
      if (!fs.existsSync(source)) throw new Error('回滚备份缺少文件：' + rel)
      fs.mkdirSync(path.dirname(target), { recursive: true })
      fs.cpSync(source, target, { recursive: true })
    }
  }
  return backup
}

function startLauncher() {
  const env = { ...process.env }
  delete env.ELECTRON_RUN_AS_NODE
  const child = spawn(launcher, [], { cwd: appDir, env, detached: true, stdio: 'ignore', windowsHide: true })
  child.unref()
}

function killOtherCore() {
  try {
    const script = [
      `$me=${process.pid};`,
      "Get-CimInstance Win32_Process -Filter \"Name='InterludeCore.exe'\" | Where-Object { $_.ProcessId -ne $me } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue };",
      "Get-Process -Name 'mujian-reader-server' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue;",
    ].join(' ')
    spawnSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', script], { windowsHide: true })
  } catch {}
}

async function waitForConfirm(version, timeoutMs = 30000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    const confirm = readJson(confirmFile, null)
    if (confirm && String(confirm.version) === String(version)) return true
    await sleep(250)
  }
  return false
}

async function applyUpdate() {
  const plan = readJson(path.resolve(arg('plan')), null)
  if (!plan || !Array.isArray(plan.components) || !plan.toVersion) throw new Error('更新计划不完整')
  const previousState = readJson(stateFile, {}) || {}
  await waitForParent(Number(arg('parent-pid')))
  const backupDir = path.join(userDataDir, 'updates', `backup-${Date.now()}`)
  let backupMade = false
  try {
    const targets = [...new Set([
      ...plan.components.flatMap((comp) => (comp.targets || []).map(safeRelative)),
      'resources/components.json',
    ])]
    makeBackup(backupDir, plan.fromVersion, targets)
    backupMade = true
    patchState({
      schema: 1, status: 'applying', version: plan.toVersion, fromVersion: plan.fromVersion,
      backup: { version: plan.fromVersion, dir: backupDir, createdAt: new Date().toISOString() },
      planPath: '', message: '正在安装更新…',
    })
    const workDir = path.join(userDataDir, 'updates', `work-${Date.now()}`)
    rm(workDir)
    const toHex = (v) => String(v || '').toLowerCase()
    for (const comp of plan.components) {
      if (toHex(fileSha256(comp.zipPath)) !== toHex(comp.sha256)) throw new Error(`组件校验失败：${comp.name}`)
      const extractDir = path.join(workDir, comp.name)
      extractZip(comp.zipPath, extractDir)
      for (const relRaw of comp.targets || []) {
        const rel = safeRelative(relRaw)
        const incoming = path.join(extractDir, ...rel.split('/'))
        if (!fs.existsSync(incoming)) throw new Error(`更新包缺少目标：${rel}`)
        copyInto(incoming, abs(rel))
      }
    }
    writeJson(path.join(appDir, 'resources', 'components.json'), {
      format: 'interlude.components', format_version: 1,
      name: plan.name || 'Interlude', version: plan.toVersion, channel: plan.channel || 'stable',
      components: plan.manifestComponents || {},
    })
    rm(workDir)
    rm(confirmFile)
    startLauncher()
    if (!(await waitForConfirm(plan.toVersion, 30000))) {
      killOtherCore()
      await sleep(1000)
      throw new Error('新版本启动确认超时')
    }
    rm(confirmFile)
    patchState({
      schema: 1, status: 'success', version: plan.toVersion, fromVersion: plan.fromVersion,
      backup: { version: plan.fromVersion, dir: backupDir, createdAt: new Date().toISOString() },
      planPath: '', message: `已更新到 ${plan.toVersion}`,
    })
    if (previousState.backup && previousState.backup.dir && path.resolve(previousState.backup.dir) !== path.resolve(backupDir)) {
      try { rm(previousState.backup.dir) } catch {}
    }
    try { rm(path.dirname(path.resolve(arg('plan')))) } catch {}
    log(`success ${plan.fromVersion} -> ${plan.toVersion}`)
  } catch (err) {
    log('apply failed: ' + (err && err.stack || err))
    if (backupMade) {
      try { restoreBackup(backupDir) } catch (restoreErr) { log('restore failed: ' + (restoreErr && restoreErr.stack || restoreErr)) }
      patchState({
        schema: 1, status: 'failed', version: plan.fromVersion, fromVersion: plan.fromVersion,
        backup: null, planPath: '', message: `更新失败，已恢复到 ${plan.fromVersion}：${err && err.message || err}`,
      })
      startLauncher()
      process.exit(1)
    }
    patchState({
      schema: 1, status: 'failed', version: plan.fromVersion, fromVersion: plan.fromVersion,
      backup: null, planPath: '', message: `更新失败：${err && err.message || err}`,
    })
    process.exit(1)
  }
}

async function rollbackUpdate() {
  const backupDir = path.resolve(arg('backup'))
  await waitForParent(Number(arg('parent-pid')))
  try {
    const backup = restoreBackup(backupDir)
    patchState({
      schema: 1, status: 'rolled-back', version: backup.version, fromVersion: backup.version,
      backup: null, planPath: '', message: `已回滚到 ${backup.version}`,
    })
    log(`rolled back to ${backup.version}`)
    startLauncher()
    process.exit(0)
  } catch (err) {
    log('rollback failed: ' + (err && err.stack || err))
    patchState({ schema: 1, status: 'failed', message: `回滚失败：${err && err.message || err}` })
    startLauncher()
    process.exit(1)
  }
}

;(async () => {
  try {
    if (mode === 'apply') await applyUpdate()
    else if (mode === 'rollback') await rollbackUpdate()
    else throw new Error('未知更新助手模式')
  } catch (err) {
    log('helper error: ' + (err && err.stack || err))
    process.exit(1)
  }
})()
