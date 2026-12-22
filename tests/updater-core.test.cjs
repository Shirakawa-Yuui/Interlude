const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { createUpdateService, compareVersions, sha256, safeRelative } = require('../desktop/reader/updater-core.cjs')

async function main() {
  assert.equal(compareVersions('1.0.1', '1.0.0'), 1)
  assert.equal(compareVersions('v1.0.0', '1.0.0'), 0)
  assert.equal(compareVersions('1.0.0', '1.0.1'), -1)
  assert.equal(safeRelative('resources/web'), 'resources/web')
  assert.throws(() => safeRelative('../escape'))

  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'interlude-updater-test-'))
  const appDir = path.join(root, 'Interlude-win32-x64')
  const resources = path.join(appDir, 'resources')
  const userDataDir = path.join(root, 'user-data')
  fs.mkdirSync(resources, { recursive: true })
  fs.mkdirSync(userDataDir, { recursive: true })
  const sameBackend = sha256(Buffer.from('same-backend'))
  fs.writeFileSync(path.join(resources, 'components.json'), JSON.stringify({
    version: '1.0.0', components: {
      web: { version: '1.0.0', sha256: 'old-web' },
      backend: { version: '1.0.0', sha256: sameBackend },
    },
  }))

  const webZip = Buffer.from('fake-web-zip-for-download-and-sha-test')
  const manifestUrl = 'https://updates.invalid/latest.json'
  const manifest = {
    format: 'interlude.release', format_version: 1, name: 'Interlude', version: '1.0.1', channel: 'stable',
    components: {
      web: { version: '1.0.1', sha256: sha256(webZip), size: webZip.length, url: 'https://updates.invalid/web.zip', targets: ['resources/web'] },
      backend: { version: '1.0.0', sha256: sameBackend, size: 1, url: 'https://updates.invalid/backend.zip', targets: ['resources/backend/mujian-reader-server.exe'] },
    },
  }
  const events = []
  const service = createUpdateService({
    appDir, userDataDir, currentVersion: '1.0.0', manifestUrl,
    notify: (event) => events.push(event),
    fetchImpl: async (url) => {
      if (url === manifestUrl) return { ok: true, status: 200, json: async () => manifest }
      if (url === manifest.components.web.url) return { ok: true, status: 200, arrayBuffer: async () => webZip }
      throw new Error('unexpected URL: ' + url)
    },
  })
  const check = await service.checkUpdate()
  assert.equal(check.available, true)
  assert.equal(check.latestVersion, '1.0.1')
  assert.deepEqual(check.changedComponents, ['web'])
  assert.equal(check.totalBytes, webZip.length)

  const download = await service.downloadUpdate()
  assert.equal(download.ready, true)
  assert.deepEqual(download.downloadedComponents, ['web'])
  const state = service.getState()
  assert.equal(state.status, 'ready')
  assert.equal(state.ready, true)
  const plan = JSON.parse(fs.readFileSync(state.planPath, 'utf8'))
  assert.equal(plan.toVersion, '1.0.1')
  assert.equal(plan.components.length, 1)
  assert.equal(plan.components[0].name, 'web')
  assert.equal(sha256(fs.readFileSync(plan.components[0].zipPath)), sha256(webZip))
  assert.ok(events.some((event) => event.phase === 'download' && event.component === 'web'))
  assert.ok(events.some((event) => event.phase === 'downloaded' && event.component === 'web'))

  // A second check when already on the latest version reports no update.
  const current = createUpdateService({
    appDir, userDataDir, currentVersion: '1.0.1', manifestUrl,
    fetchImpl: async () => ({ ok: true, status: 200, json: async () => manifest }),
  })
  const noUpdate = await current.checkUpdate()
  assert.equal(noUpdate.available, false)

  fs.rmSync(root, { recursive: true, force: true })
  console.log('updater-core tests: OK')
}

main().catch((err) => { console.error(err); process.exit(1) })
