const assert = require('node:assert/strict')
const crypto = require('node:crypto')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { spawnSync } = require('node:child_process')

const repo = path.resolve(__dirname, '..')
const helper = path.join(repo, 'desktop', 'reader', 'apply-update.cjs')
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const sha = (buffer) => crypto.createHash('sha256').update(buffer).digest('hex')

function makeZip(dest, files) {
  const code = [
    'import sys, zipfile',
    'with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as z:',
    '    for name, src in zip((sys.argv[2::2]), (sys.argv[3::2])): z.write(src, name)',
  ].join('\n')
  const args = ['-X', 'utf8', '-c', code, dest]
  for (const [name, content] of Object.entries(files)) {
    const source = dest + '.' + Object.keys(files).indexOf(name) + '.tmp'
    fs.writeFileSync(source, content)
    args.push(name, source)
  }
  const result = spawnSync('python', args, { encoding: 'utf8' })
  if (result.status !== 0) throw new Error(result.stderr || result.stdout)
}

function runDetachedHelper(args, env) {
  const driver = [
    "const {spawn}=require('node:child_process');",
    'const child=spawn(process.execPath,process.argv.slice(1),{detached:true,stdio:"ignore",env:process.env,windowsHide:true});',
    'child.unref(); setTimeout(()=>process.exit(0),250);',
  ].join('')
  const result = spawnSync(process.execPath, ['-e', driver, helper, ...args], { env, encoding: 'utf8', timeout: 15000 })
  if (result.status !== 0) throw new Error('driver failed: ' + (result.stderr || result.stdout))
}

async function waitFor(predicate, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (predicate()) return
    await sleep(150)
  }
  throw new Error('timed out waiting for updater helper')
}

async function main() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'interlude-apply-test-'))
  const appDir = path.join(root, 'Interlude-win32-x64')
  const userData = path.join(root, 'user-data')
  const resources = path.join(appDir, 'resources')
  const appResources = path.join(resources, 'app')
  const web = path.join(resources, 'web')
  fs.mkdirSync(appResources, { recursive: true })
  fs.mkdirSync(web, { recursive: true })
  fs.mkdirSync(userData, { recursive: true })
  fs.writeFileSync(path.join(web, 'index.html'), 'old-web')
  fs.writeFileSync(path.join(appResources, 'marker.txt'), 'old-shell')
  const oldComponents = { format: 'interlude.components', format_version: 1, name: 'Interlude', version: '1.0.0', components: { web: { sha256: 'old' } } }
  fs.writeFileSync(path.join(resources, 'components.json'), JSON.stringify(oldComponents))
  fs.copyFileSync(process.execPath, path.join(appDir, 'Interlude.exe'))

  // Simulate the new app confirming startup: when Node runs with no script, the preload writes the confirm file.
  const confirmScript = path.join(root, 'confirm-preload.cjs')
  const confirmFile = path.join(userData, 'update-confirm.json')
  fs.writeFileSync(confirmScript, [
    "const fs=require('node:fs');",
    "if (!process.argv[1]) { fs.writeFileSync(process.env.INTERLUDE_TEST_CONFIRM_FILE, JSON.stringify({ version: process.env.INTERLUDE_TEST_CONFIRM_VERSION })); process.exit(0); }",
  ].join('\n'))
  const env = { ...process.env, NODE_OPTIONS: '--require ' + JSON.stringify(confirmScript), INTERLUDE_TEST_CONFIRM_FILE: confirmFile }

  const stateFile = path.join(userData, 'update-state.json')
  const planFile = path.join(userData, 'updates', 'stage', 'plan.json')
  fs.mkdirSync(path.dirname(planFile), { recursive: true })
  const webZip = path.join(path.dirname(planFile), 'web.zip')
  const shellZip = path.join(path.dirname(planFile), 'shell.zip')
  makeZip(webZip, { 'resources/web/index.html': 'new-web' })
  makeZip(shellZip, { 'resources/app/marker.txt': 'new-shell' })
  const plan = {
    schema: 1, name: 'Interlude', fromVersion: '1.0.0', toVersion: '1.0.2', channel: 'stable',
    components: [
      { name: 'web', zipPath: webZip, sha256: sha(fs.readFileSync(webZip)), targets: ['resources/web'] },
      { name: 'shell', zipPath: shellZip, sha256: sha(fs.readFileSync(shellZip)), targets: ['resources/app'] },
    ],
    manifestComponents: { web: { sha256: 'new-web-hash' }, shell: { sha256: 'new-shell-hash' } },
  }
  fs.writeFileSync(planFile, JSON.stringify(plan, null, 2))
  fs.writeFileSync(stateFile, JSON.stringify({ schema: 1, status: 'ready', planPath: planFile, version: '1.0.2' }))

  runDetachedHelper(['apply', '--plan', planFile, '--app-dir', appDir, '--user-data', userData, '--state', stateFile, '--confirm', confirmFile, '--launcher', path.join(appDir, 'Interlude.exe'), '--parent-pid', '0'], { ...env, INTERLUDE_TEST_CONFIRM_VERSION: '1.0.2' })
  // parent-pid=0 skips waiting so the driver is only a fast launcher; this still exercises backup, extract, replace, confirm and state.
  await waitFor(() => {
    try { return JSON.parse(fs.readFileSync(stateFile, 'utf8')).status === 'success' } catch { return false }
  })
  assert.equal(fs.readFileSync(path.join(web, 'index.html'), 'utf8'), 'new-web')
  assert.equal(fs.readFileSync(path.join(appResources, 'marker.txt'), 'utf8'), 'new-shell')
  const updated = JSON.parse(fs.readFileSync(path.join(resources, 'components.json'), 'utf8'))
  assert.equal(updated.version, '1.0.2')
  assert.equal(updated.components.web.sha256, 'new-web-hash')
  const successState = JSON.parse(fs.readFileSync(stateFile, 'utf8'))
  assert.ok(successState.backup && fs.existsSync(successState.backup.dir))
  assert.ok(!fs.existsSync(path.dirname(planFile)), 'staging files should be cleaned after success')

  const backupArg = successState.backup.dir
  runDetachedHelper(['rollback', '--backup', backupArg, '--app-dir', appDir, '--user-data', userData, '--state', stateFile, '--launcher', path.join(appDir, 'Interlude.exe'), '--parent-pid', '0'], { ...env, INTERLUDE_TEST_CONFIRM_VERSION: '1.0.0' })
  await waitFor(() => {
    try { return JSON.parse(fs.readFileSync(stateFile, 'utf8')).status === 'rolled-back' } catch { return false }
  })
  assert.equal(fs.readFileSync(path.join(web, 'index.html'), 'utf8'), 'old-web')
  assert.equal(fs.readFileSync(path.join(appResources, 'marker.txt'), 'utf8'), 'old-shell')
  assert.equal(JSON.parse(fs.readFileSync(path.join(resources, 'components.json'), 'utf8')).version, '1.0.0')

  fs.rmSync(root, { recursive: true, force: true })
  console.log('updater apply/rollback integration: OK')
}

main().catch((err) => { console.error(err); process.exit(1) })
